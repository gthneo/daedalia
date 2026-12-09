"""Rollback journal.

A mutation that cannot be undone is not a mutation; it is a liability. Every
action Daedalia performs records a rollback entry *before* it changes
anything, so the change can be walked back later.

The journal is newline-delimited JSON, one file per day, under
``<config-dir>/backups/journal``. Each entry names:

* an id,
* the time it was recorded,
* what changed (the action name and the files it touched),
* where the previous content lives (the backup path), or that the file did
  not exist before,
* the state it is in.

Three states matter, and they exist because "did it work?" is not the only
question that matters after a failure:

``attempted``
    The mutation was prepared and the journal entry was written, but the
    outcome is unknown. A command that timed out leaves this state: it may
    have changed something, and the operator must be able to roll back
    regardless.

``applied``
    The mutation ran and the tool believes it completed.

``undone``
    The mutation was rolled back.

An entry is written in the ``attempted`` state *before* the child process
starts. It is moved to ``applied`` only once the tool knows the outcome.
That ordering is the whole point: an entry that exists is an entry the
operator can use.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from daedalia.config import Config

#: The journal entry states.
ATTEMPTED = "attempted"
APPLIED = "applied"
UNDONE = "undone"


def journal_dir(cfg: Config) -> Path:
    """Return the directory holding the rollback journal."""
    return cfg.root / "backups" / "journal"


def backup_dir(cfg: Config) -> Path:
    """Return the directory holding rollback payloads."""
    return cfg.root / "backups" / "files"


@dataclass
class FileRecord:
    """One file touched by a mutation, and how to put it back."""

    #: The absolute path of the file.
    path: str = ""
    #: Where the previous content was stored, empty when the file is new.
    backup: str = ""
    #: True when the file did not exist before the mutation.
    created: bool = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> FileRecord:
        return cls(
            path=str(payload.get("path", "")),
            backup=str(payload.get("backup", "")),
            created=bool(payload.get("created", False)),
        )


@dataclass
class RollbackEntry:
    """One recorded mutation and how to undo it."""

    id: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    action: str = ""
    kind: str = ""
    summary: str = ""
    #: The action's own description of the change.
    detail: str = ""
    #: "attempted", "applied" or "undone".
    state: str = ATTEMPTED
    #: The primary file that was changed.
    target: str = ""
    #: Where the previous content was stored, empty when the file is new.
    backup: str = ""
    #: True when the target did not exist before the mutation.
    created: bool = False
    #: Every file the mutation touched, primary target first.
    files: list[FileRecord] = field(default_factory=list)
    #: Directories the mutation created, outermost first.
    created_dirs: list[str] = field(default_factory=list)
    #: How to undo: "backup" restores files, "command" re-runs an inverse.
    undo_kind: str = ""
    #: The inverse command, when ``undo_kind`` is "command".
    undo_argv: list[str] = field(default_factory=list)
    #: Set once the entry has been rolled back.
    rolled_back: bool = False
    rolled_back_at: str = ""
    #: Why the mutation ended the way it did.
    outcome: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RollbackEntry:
        known = {key: payload.get(key) for key in cls.__dataclass_fields__}
        files = payload.get("files")
        if isinstance(files, list):
            known["files"] = [
                item if isinstance(item, FileRecord) else FileRecord.from_dict(item)
                for item in files
                if isinstance(item, dict)
            ]
        created_dirs = payload.get("created_dirs")
        if isinstance(created_dirs, list):
            known["created_dirs"] = [str(item) for item in created_dirs]
        undo_argv = payload.get("undo_argv")
        if isinstance(undo_argv, list):
            known["undo_argv"] = [str(item) for item in undo_argv]
        return cls(**{key: value for key, value in known.items() if value is not None})

    def add_file(self, record: FileRecord) -> None:
        """Record another file this mutation touched."""
        self.files.append(record)
        if not self.target:
            self.target = record.path
            self.backup = record.backup
            self.created = record.created


def new_id(cfg: Config) -> str:
    """Return a short, sortable, unique id for a mutation.

    The id carries a timestamp so entries sort chronologically as strings, and
    a random suffix so two mutations in the same second cannot collide.
    """
    import uuid  # noqa: PLC0415 - only needed here

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def append_entry(cfg: Config, entry: RollbackEntry) -> Path:
    """Append a rollback entry to today's journal file."""
    directory = journal_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    target = directory / f"{day}.jsonl"
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(entry.to_json() + "\n")
    return target


def update_entry(cfg: Config, entry: RollbackEntry) -> None:
    """Write the current state of an entry back to the journal.

    The entry is replaced in place by id, so the journal keeps one line per
    mutation rather than growing a second line per state change.
    """
    _rewrite_journal(cfg, entry)


def read_entries(cfg: Config) -> list[RollbackEntry]:
    """Read every journal entry, oldest first."""
    directory = journal_dir(cfg)
    if not directory.exists():
        return []
    entries: list[RollbackEntry] = []
    for path in sorted(directory.glob("*.jsonl")):
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(payload, dict):
                        entries.append(RollbackEntry.from_dict(payload))
        except OSError:
            continue
    return entries


def pending_entries(cfg: Config) -> list[RollbackEntry]:
    """Return the entries that have not been undone, oldest first.

    An entry in the ``attempted`` state counts as pending: the outcome is
    unknown, so the operator must still be able to roll it back.
    """
    return [entry for entry in read_entries(cfg) if entry.state != UNDONE]


def backup_file(cfg: Config, entry: RollbackEntry, target: Path) -> Path | None:
    """Copy the current content of ``target`` into the backup area.

    Returns the backup path, or None when the target does not exist. The
    backup file name is derived from the entry id so it can never be confused
    with another mutation's payload.
    """
    if not target.exists():
        return None
    directory = backup_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{entry.id}.bak"
    shutil.copy2(target, destination)
    return destination


def prepare_file(cfg: Config, entry: RollbackEntry, target: Path) -> FileRecord:
    """Prepare one file for a mutation, without changing it.

    The previous content is copied aside *before* anything is written, so
    the recovery information exists even if the mutation then fails.

    Returns a :class:`FileRecord` describing how to put the file back.
    """
    if target.exists():
        saved = backup_file(cfg, entry, target)
        return FileRecord(path=str(target), backup=str(saved) if saved else "", created=False)
    return FileRecord(path=str(target), backup="", created=True)


def prepare_dirs(cfg: Config, entry: RollbackEntry, target: Path) -> list[str]:
    """Note the directories a mutation will have to create.

    Only the directories that do not exist yet are recorded, outermost
    first. On rollback they are removed again, deepest first, and only while
    they are still empty.
    """
    missing: list[str] = []
    parent = target.parent
    while not parent.exists() and parent != parent.parent:
        missing.append(str(parent))
        parent = parent.parent
    missing.reverse()
    entry.created_dirs = missing
    return missing


def restore(cfg: Config, entry: RollbackEntry) -> tuple[bool, str]:
    """Undo one recorded mutation.

    * A mutation with an inverse command re-runs that command.
    * A mutation that created a file removes the file again.
    * A mutation that changed a file restores the backup copy.
    * Directories the mutation created are removed, deepest first, and only
      while they are still empty.

    Refuses when the backup is gone: restoring from a missing backup would
    silently destroy the current content.
    """
    if entry.state == UNDONE:
        return False, f"entry {entry.id} was already rolled back"
    if entry.undo_kind == "command":
        ok, message = _run_undo(entry)
        if ok:
            _remove_dirs(entry)
        return ok, message

    records = entry.files or _legacy_records(entry)
    if not records:
        return False, f"entry {entry.id} names no file to restore"

    problems: list[str] = []
    for record in records:
        ok, message = _restore_one(record)
        if not ok:
            problems.append(message)
    _remove_dirs(entry)
    if problems:
        return False, "; ".join(problems)
    return True, f"restored {len(records)} file(s)"


def _legacy_records(entry: RollbackEntry) -> list[FileRecord]:
    """Build a file record from the pre-``files`` fields.

    Entries written by an older build carry a single target and backup.
    """
    if not entry.target:
        return []
    return [FileRecord(path=entry.target, backup=entry.backup, created=entry.created)]


def _restore_one(record: FileRecord) -> tuple[bool, str]:
    """Put one file back the way it was."""
    target = Path(record.path) if record.path else None
    if target is None:
        return False, "a record names no file"
    if record.created:
        if not target.exists():
            return True, f"{target} already absent"
        try:
            target.unlink()
        except OSError as exc:
            return False, f"cannot remove {target}: {exc}"
        return True, f"removed {target}"
    if not record.backup:
        return False, f"{target} has no backup to restore from"
    backup = Path(record.backup)
    if not backup.exists():
        return False, f"backup {backup} no longer exists; refusing to restore"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup, target)
    except OSError as exc:
        return False, f"cannot restore {target}: {exc}"
    return True, f"restored {target} from {backup}"


def _remove_dirs(entry: RollbackEntry) -> None:
    """Remove the directories the mutation created, deepest first.

    A directory that is not empty is left alone: something else put
    something in it, and removing it would destroy data that has nothing to
    do with this mutation.
    """
    for path in sorted(entry.created_dirs, key=len, reverse=True):
        directory = Path(path)
        if not directory.is_dir():
            continue
        try:
            next(directory.iterdir())
        except StopIteration:
            try:
                directory.rmdir()
            except OSError:
                continue
        except OSError:
            continue
        else:
            entry.outcome = (entry.outcome + "; " if entry.outcome else "") + (
                f"{directory} not empty; left in place"
            )


def _run_undo(entry: RollbackEntry) -> tuple[bool, str]:
    """Re-run the inverse command recorded with the mutation."""
    if not entry.undo_argv:
        return False, f"entry {entry.id} records no inverse command"
    import subprocess  # noqa: PLC0415 - only needed on the undo path

    try:
        proc = subprocess.run(
            list(entry.undo_argv),
            capture_output=True,
            text=True,
            timeout=120.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"inverse command failed: {exc}"
    if proc.returncode != 0:
        return False, f"inverse command exited {proc.returncode}"
    return True, f"inverse command exited 0: {' '.join(entry.undo_argv)}"


def mark_rolled_back(cfg: Config, entry: RollbackEntry) -> None:
    """Mark an entry as undone, in place, and in the journal."""
    entry.rolled_back = True
    entry.state = UNDONE
    entry.rolled_back_at = datetime.now(timezone.utc).isoformat()
    _rewrite_journal(cfg, entry)


def _rewrite_journal(cfg: Config, updated: RollbackEntry) -> None:
    """Write the journal back, carrying the new state of one entry.

    The journal is re-read from disk because the in-memory objects this
    process holds are the ones that just changed; the entry with the
    matching id is replaced by its current state and the file is written
    back. Everything else in the file is preserved.
    """
    directory = journal_dir(cfg)
    if not directory.exists():
        return
    for path in sorted(directory.glob("*.jsonl")):
        try:
            with path.open("r", encoding="utf-8") as handle:
                lines = [line for line in handle.read().splitlines() if line.strip()]
        except OSError:
            continue
        entries: list[RollbackEntry] = []
        for line in lines:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            found = RollbackEntry.from_dict(payload)
            if found.id == updated.id:
                found = updated
            entries.append(found)
        if not entries:
            continue
        text = "".join(entry.to_json() + "\n" for entry in entries)
        try:
            path.write_text(text, encoding="utf-8", newline="\n")
        except OSError:
            continue


__all__ = [
    "APPLIED",
    "ATTEMPTED",
    "FileRecord",
    "RollbackEntry",
    "UNDONE",
    "append_entry",
    "backup_dir",
    "backup_file",
    "journal_dir",
    "mark_rolled_back",
    "new_id",
    "pending_entries",
    "prepare_dirs",
    "prepare_file",
    "read_entries",
    "restore",
    "update_entry",
]
