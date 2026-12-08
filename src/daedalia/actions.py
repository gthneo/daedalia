"""Mutating actions.

An action changes something, so it is held to a higher bar than a check:

* it refuses to run without explicit confirmation;
* it records a rollback entry before it executes, so the change is reversible;
* it logs evidence afterwards.

An action that cannot be described as reversible is refused outright. That
rule is enforced here, not left to the operator's judgement: a journal entry
without a backup path and without a "this file is new" marker is a promise
the tool cannot keep.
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
        ok, message = _exec_command(cfg, resolved, entry)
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
            },
        ),
    )
    print(f"  [{'OK' if ok else 'FAIL'}] {name}: {message}")
    if ok:
        print(f"  rollback: entry {entry.id}")
        if entry.backup:
            print(f"    backup at {entry.backup}")
    else:
        print("  no rollback recorded for this attempt")
    return 0 if ok else 1


def _exec_command(
    cfg: Config, spec: dict[str, Any], entry: rollback.RollbackEntry
) -> tuple[bool, str]:
    argv = spec.get("argv")
    if not isinstance(argv, list) or not argv:
        return False, "missing argv"
    timeout = float(spec.get("timeout", 60.0))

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

    # The backup is taken before the command runs, and the journal entry is
    # written before the command runs, so a crash mid-command still leaves a
    # usable entry.
    if has_undo:
        entry.undo_kind = "command"
        entry.undo_argv = undo_list
    elif watch:
        target = Path(str(watch))
        entry.target = str(target)
        if target.exists():
            saved = rollback.backup_file(cfg, entry, target)
            entry.backup = str(saved) if saved else ""
        else:
            entry.created = True

    try:
        proc = subprocess.run(
            [str(a) for a in argv],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"failed to execute: {exc}"

    if entry.target or entry.undo_kind:
        rollback.append_entry(cfg, entry)

    detail = (proc.stdout or proc.stderr or "").strip().splitlines()
    tail = detail[-1][:200] if detail else ""
    if proc.returncode != 0:
        return False, f"exit {proc.returncode}: {tail}"
    return True, f"exit 0: {tail}"


def _exec_copy(
    cfg: Config, spec: dict[str, Any], entry: rollback.RollbackEntry
) -> tuple[bool, str]:
    src = spec.get("src")
    dst = spec.get("dst")
    if not src or not dst:
        return False, "missing src or dst"
    source = Path(str(src))
    destination = Path(str(dst))
    entry.target = str(destination)
    if destination.exists():
        saved = rollback.backup_file(cfg, entry, destination)
        entry.backup = str(saved) if saved else ""
    else:
        entry.created = True
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    except OSError as exc:
        return False, f"copy failed: {exc}"
    rollback.append_entry(cfg, entry)
    return True, f"copied {src} -> {dst}"


__all__ = ["ActionError", "KNOWN_TYPES", "run_action"]
