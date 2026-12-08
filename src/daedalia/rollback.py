"""Rollback journal.

A mutation that cannot be undone is not a mutation; it is a liability. Every
action Daedalia performs records a rollback entry *before* it changes
anything, so the change can be walked back later.

The journal is newline-delimited JSON, one file per day, under
``<config-dir>/backups/journal``. Each entry names:

* an id,
* the time it was recorded,
* what changed (the action name and the file it touched),
* where the previous content lives (the backup path), or that the file did
  not exist before,
* whether the mutation has already been rolled back.

Rolling back is itself a mutation, so it needs the same confirmation as
``daedalia run``.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from daedalia.config import Config


def journal_dir(cfg: Config) -> Path:
    """Return the directory holding the rollback journal."""
    return cfg.root / "backups" / "journal"


def backup_dir(cfg: Config) -> Path:
    """Return the directory holding rollback payloads."""
    return cfg.root / "backups" / "files"


@dataclass
class RollbackEntry:
    """One recorded mutation and how to undo it."""

    id: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    action: str = ""
    kind: str = ""
    summary: str = ""
    #: The file that was changed.
    target: str = ""
    #: Where the previous content was stored, empty when the file is new.
    backup: str = ""
    #: True when the target did not exist before the mutation.
    created: bool = False
    #: The action's own description of the change.
    detail: str = ""
    #: How to undo: "backup" restores a file, "command" re-runs an inverse.
    undo_kind: str = ""
    #: The inverse command, when ``undo_kind`` is "command".
    undo_argv: list[str] = field(default_factory=list)
    #: Set once the entry has been rolled back.
    rolled_back: bool = False
    rolled_back_at: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RollbackEntry:
        known = {key: payload.get(key) for key in cls.__dataclass_fields__}
        return cls(**{key: value for key, value in known.items() if value is not None})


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
    """Return the entries that have not been rolled back, oldest first."""
    return [entry for entry in read_entries(cfg) if not entry.rolled_back]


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


def restore(cfg: Config, entry: RollbackEntry) -> tuple[bool, str]:
    """Undo one recorded mutation.

    * A mutation with an inverse command re-runs that command.
    * A mutation that created a file removes the file again.
    * A mutation that changed a file restores the backup copy.

    Refuses when the backup is gone: restoring from a missing backup would
    silently destroy the current content.
    """
    if entry.rolled_back:
        return False, f"entry {entry.id} was already rolled back"
    if entry.undo_kind == "command":
        return _run_undo(entry)
    target = Path(entry.target) if entry.target else None
    if target is None:
        return False, f"entry {entry.id} names no target file"
    if entry.created:
        if not target.exists():
            return True, f"{target} already absent"
        try:
            target.unlink()
        except OSError as exc:
            return False, f"cannot remove {target}: {exc}"
        return True, f"removed {target}"
    if not entry.backup:
        return False, f"entry {entry.id} has no backup to restore from"
    backup = Path(entry.backup)
    if not backup.exists():
        return False, f"backup {backup} no longer exists; refusing to restore"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup, target)
    except OSError as exc:
        return False, f"cannot restore {target}: {exc}"
    return True, f"restored {target} from {backup}"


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
    """Mark an entry as rolled back, in place, and in the journal."""
    entry.rolled_back = True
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
    "RollbackEntry",
    "append_entry",
    "backup_dir",
    "backup_file",
    "journal_dir",
    "mark_rolled_back",
    "new_id",
    "pending_entries",
    "read_entries",
    "restore",
]
