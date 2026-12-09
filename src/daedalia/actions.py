"""Mutating actions.

An action changes something, so it is held to a higher bar than a check:

* it refuses to run without explicit confirmation;
* it prepares the recovery information and writes the journal entry
  *before* it changes anything, so the change is reversible even when the
  mutation then fails or times out;
* it logs evidence afterwards.

An action that cannot be described as reversible is refused outright. That
rule is enforced here, not left to the operator's judgement: a journal entry
without a backup path and without a "this file is new" marker is a promise
the tool cannot keep.

The ordering is deliberate. Preparation comes first, the child process
second, the journal update last. A command that times out leaves the entry in
the ``attempted`` state, because the tool genuinely does not know whether the
child changed anything — and the operator must still be able to roll back.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from daedalia import rollback
from daedalia.config import Config, SecretError, resolve_refs
from daedalia.evidence import Record, append

#: Action types this build knows how to execute.
KNOWN_TYPES = ("command", "copy")

#: The longest timeout an action may declare, in seconds.
MAX_TIMEOUT = 86400.0


class ActionError(Exception):
    """Raised when an action cannot be prepared or executed."""


def run_action(cfg: Config, name: str, confirmed: bool = False) -> int:
    """Run one named action, if the operator confirms."""
    spec = cfg.actions().get(name)
    if not isinstance(spec, dict):
        print(f"unknown action: {name}")
        available = ", ".join(sorted(cfg.actions())) or "none"
        print(f"  known actions: {available}")
        append(
            cfg,
            Record(
                command="run",
                target=name,
                action="none",
                status="refused",
                detail={"reason": "unknown action"},
            ),
        )
        return 2

    kind = str(spec.get("type", "command"))
    summary = str(spec.get("summary") or f"{kind} {name}")

    if kind not in KNOWN_TYPES:
        print(f"unknown action type: {kind}")
        print(f"  known types: {', '.join(KNOWN_TYPES)}")
        append(
            cfg,
            Record(
                command="run",
                target=name,
                action="none",
                status="refused",
                detail={"reason": "unknown action type", "type": kind},
            ),
        )
        return 2

    if not confirmed:
        print(f"refusing to run '{name}' without --yes")
        print(f"  action : {summary}")
        print("  re-run with --yes to execute")
        append(
            cfg,
            Record(
                command="run",
                target=name,
                action="none",
                status="refused",
                detail={"summary": summary},
            ),
        )
        return 3

    try:
        resolved = resolve_refs(cfg, spec)
    except SecretError as exc:
        print(f"cannot run '{name}': {exc}")
        append(
            cfg,
            Record(
                command="run",
                target=name,
                action="none",
                status="fail",
                detail={"summary": summary, "message": str(exc)},
            ),
        )
        return 2

    timeout, timeout_error = _read_timeout(resolved)
    if timeout_error is not None:
        print(f"cannot run '{name}': {timeout_error}")
        append(
            cfg,
            Record(
                command="run",
                target=name,
                action="none",
                status="fail",
                detail={"summary": summary, "message": timeout_error},
            ),
        )
        return 2

    entry = rollback.RollbackEntry(
        id=rollback.new_id(cfg),
        action=name,
        kind=kind,
        summary=summary,
        detail=str(spec.get("description") or ""),
    )

    if kind == "copy":
        ok, message = _exec_copy(cfg, resolved, entry)
    else:
        ok, message = _exec_command(cfg, resolved, entry, timeout)

    append(
        cfg,
        Record(
            command="run",
            target=name,
            action="write",
            status="ok" if ok else "fail",
            detail={
                "summary": summary,
                "message": message,
                "rollback_id": entry.id,
                "backup": entry.backup,
                "state": entry.state,
            },
        ),
    )
    print(f"  [{'OK' if ok else 'FAIL'}] {name}: {message}")
    if entry.state != rollback.UNDONE:
        print(f"  rollback: entry {entry.id} ({entry.state})")
        if entry.backup:
            print(f"    backup at {entry.backup}")
    else:  # pragma: no cover - an action never undoes itself
        print("  no rollback entry: nothing was changed")
    return 0 if ok else 1


def _read_timeout(spec: dict[str, Any]) -> tuple[float, str | None]:
    """Read and validate the ``timeout`` field.

    A timeout that is not a number, or is out of range, is refused before
    the action runs: a bad timeout would otherwise turn into a confusing
    failure at the worst possible moment.
    """
    raw = spec.get("timeout")
    if raw is None:
        return 60.0, None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 60.0, f"timeout must be a number of seconds, found {type(raw).__name__}"
    value = float(raw)
    if value <= 0:
        return 60.0, f"timeout must be greater than zero, found {value}"
    if value > MAX_TIMEOUT:
        return 60.0, f"timeout must be at most {MAX_TIMEOUT:.0f} seconds, found {value}"
    return value, None


def _exec_command(
    cfg: Config,
    spec: dict[str, Any],
    entry: rollback.RollbackEntry,
    timeout: float,
) -> tuple[bool, str]:
    argv = spec.get("argv")
    if not isinstance(argv, list) or not argv:
        return False, "missing argv"

    watch = spec.get("backup_file")
    undo_argv = spec.get("undo_argv")
    undo_list = [str(a) for a in undo_argv] if isinstance(undo_argv, list) else []
    has_undo = bool(undo_list)

    # A command action must be reversible. Without either an inverse command
    # or a file to restore, the change cannot be walked back, so the action is
    # refused rather than performed.
    if not watch and not has_undo:
        return False, (
            "not reversible: declare 'undo_argv' (the inverse command) or "
            "'backup_file' (a file to restore) so the change can be rolled back"
        )

    # Preparation: take the backup and write the journal entry *before* the
    # child process starts. If preparation fails, nothing has been changed
    # and the action is abandoned.
    if has_undo:
        entry.undo_kind = "command"
        entry.undo_argv = undo_list
    elif watch:
        target = Path(str(watch))
        try:
            record = rollback.prepare_file(cfg, entry, target)
        except OSError as exc:
            return False, f"cannot prepare a backup of {target}: {exc}"
        entry.add_file(record)

    try:
        rollback.append_entry(cfg, entry)
    except OSError as exc:
        return False, f"cannot write the rollback journal: {exc}"

    try:
        proc = subprocess.run(
            [str(a) for a in argv],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # The child may have changed something before it was killed, so the
        # entry stays in the attempted state and the operator can roll back.
        entry.state = rollback.ATTEMPTED
        entry.outcome = f"timed out after {timeout} seconds; the outcome is unknown"
        rollback.update_entry(cfg, entry)
        return False, f"timed out after {timeout} seconds; the outcome is unknown"
    except (OSError, subprocess.SubprocessError) as exc:
        entry.state = rollback.ATTEMPTED
        entry.outcome = f"failed to execute: {exc}"
        rollback.update_entry(cfg, entry)
        return False, f"failed to execute: {exc}"

    detail = (proc.stdout or proc.stderr or "").strip().splitlines()
    tail = detail[-1][:200] if detail else ""
    entry.state = rollback.APPLIED
    entry.outcome = f"exit {proc.returncode}"
    rollback.update_entry(cfg, entry)
    if proc.returncode != 0:
        return False, f"exit {proc.returncode}: {tail}"
    return True, f"exit 0: {tail}"


def _exec_copy(
    cfg: Config,
    spec: dict[str, Any],
    entry: rollback.RollbackEntry,
) -> tuple[bool, str]:
    src = spec.get("src")
    dst = spec.get("dst")
    if not src or not dst:
        return False, "missing src or dst"
    source = Path(str(src))
    destination = Path(str(dst))

    # Preparation: note the directories that will have to be created and
    # copy the previous content of the destination aside. Nothing is written
    # yet.
    try:
        rollback.prepare_dirs(cfg, entry, destination)
        record = rollback.prepare_file(cfg, entry, destination)
    except OSError as exc:
        return False, f"cannot prepare the rollback of {destination}: {exc}"
    entry.add_file(record)

    try:
        rollback.append_entry(cfg, entry)
    except OSError as exc:
        return False, f"cannot write the rollback journal: {exc}"

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    except OSError as exc:
        entry.state = rollback.ATTEMPTED
        entry.outcome = f"copy failed: {exc}"
        rollback.update_entry(cfg, entry)
        return False, f"copy failed: {exc}"

    entry.state = rollback.APPLIED
    entry.outcome = "copied"
    rollback.update_entry(cfg, entry)
    return True, f"copied {src} -> {dst}"


__all__ = ["ActionError", "KNOWN_TYPES", "MAX_TIMEOUT", "run_action"]
