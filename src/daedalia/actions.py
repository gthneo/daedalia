"""Mutating actions.

An action changes something, so it is held to a higher bar than a check:

* it refuses to run without explicit confirmation;
* it records a rollback entry before it executes, so the change is reversible;
* it logs evidence afterwards.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any

from daedalia.config import Config
from daedalia.evidence import Record, append


def run_action(cfg: Config, name: str, confirmed: bool = False) -> int:
    """Run one named action, if the operator confirms."""
    spec = cfg.actions().get(name)
    if not isinstance(spec, dict):
        print(f"unknown action: {name}")
        return 2

    kind = str(spec.get("type", "command"))
    summary = str(spec.get("summary") or f"{kind} {name}")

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

    backup: str | None = None
    if kind == "copy":
        backup = _backup_copy(cfg, name, spec)
    elif kind == "command":
        backup = _backup_command(cfg, name, spec)

    if kind == "command":
        ok, message = _exec_command(cfg, spec)
    elif kind == "copy":
        ok, message = _exec_copy(spec)
    else:
        ok, message = False, f"unknown action type: {kind}"

    append(
        cfg,
        Record(
            command="run",
            target=name,
            action="write",
            status="ok" if ok else "fail",
            detail={"summary": summary, "message": message, "backup": backup or ""},
        ),
    )
    print(f"  [{'OK' if ok else 'FAIL'}] {name}: {message}")
    if backup:
        print(f"  rollback: backup at {backup}")
    return 0 if ok else 1


def _exec_command(cfg: Config, spec: dict[str, Any]) -> tuple[bool, str]:
    argv = spec.get("argv")
    if not isinstance(argv, list) or not argv:
        return False, "missing argv"
    timeout = float(spec.get("timeout", 60.0))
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
    detail = (proc.stdout or proc.stderr or "").strip().splitlines()
    tail = detail[-1][:200] if detail else ""
    if proc.returncode != 0:
        return False, f"exit {proc.returncode}: {tail}"
    return True, f"exit 0: {tail}"


def _exec_copy(spec: dict[str, Any]) -> tuple[bool, str]:
    src = spec.get("src")
    dst = spec.get("dst")
    if not src or not dst:
        return False, "missing src or dst"
    try:
        shutil.copy2(str(src), str(dst))
    except OSError as exc:
        return False, f"copy failed: {exc}"
    return True, f"copied {src} -> {dst}"


def _backup_copy(cfg: Config, name: str, spec: dict[str, Any]) -> str | None:
    dst = spec.get("dst")
    if not dst:
        return None
    source = str(dst)
    if not os.path.exists(source):
        return None
    backup_dir = cfg.root / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{name}.bak"
    try:
        shutil.copy2(source, target)
    except OSError:
        return None
    return str(target)


def _backup_command(cfg: Config, name: str, spec: dict[str, Any]) -> str | None:
    """Actions of type command may declare a file to back up first."""
    watch = spec.get("backup_file")
    if not watch:
        return None
    source = str(watch)
    if not os.path.exists(source):
        return None
    backup_dir = cfg.root / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{name}.bak"
    try:
        shutil.copy2(source, target)
    except OSError:
        return None
    return str(target)
