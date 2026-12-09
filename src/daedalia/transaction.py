"""Configuration transactions.

``daedalia init`` and ``daedalia discover`` write configuration files. Those
writes are mutations like any other, so they are journalled: the original
bytes of every file that is created or changed are stored, and
``daedalia rollback`` puts them back.

The helper exists so the two commands cannot drift apart. Both go through
:func:`record_transaction`, which:

* takes a copy of every file it is about to touch *before* touching it;
* writes the journal entry before the first byte is written;
* records the files it created, so a rollback removes them again.

A transaction that fails half way still leaves a usable entry: the operator
can roll back to the state before the command ran, not to some state in the
middle of it.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from daedalia import rollback
from daedalia.config import Config


def snapshot_files(cfg: Config, entry: rollback.RollbackEntry, paths: list[Path]) -> None:
    """Copy the current content of each path aside, before anything is written.

    The copies are the recovery information. They are taken first so that a
    failure later on still leaves the operator able to get back.
    """
    for path in paths:
        try:
            record = rollback.prepare_file(cfg, entry, path)
        except OSError:
            # A file that cannot be copied is a file that cannot be
            # restored. The transaction refuses rather than pretending.
            raise
        entry.add_file(record)


def record_transaction(
    cfg: Config,
    action: str,
    kind: str,
    summary: str,
    paths: list[Path],
    payload: dict[str, Any] | None = None,
) -> rollback.RollbackEntry:
    """Prepare and journal one configuration write.

    ``paths`` are the files the write will touch. Their current content is
    copied aside and the journal entry is written before the caller performs
    the write.

    Returns the journal entry, so the caller can move it to the ``applied``
    state once the write is done.
    """
    entry = rollback.RollbackEntry(
        id=rollback.new_id(cfg),
        action=action,
        kind=kind,
        summary=summary,
        detail="",
        state=rollback.ATTEMPTED,
    )
    snapshot_files(cfg, entry, paths)
    if payload:
        entry.detail = ", ".join(sorted(payload))
    rollback.append_entry(cfg, entry)
    return entry


def mark_applied(cfg: Config, entry: rollback.RollbackEntry, outcome: str) -> None:
    """Record that the write finished."""
    entry.state = rollback.APPLIED
    entry.outcome = outcome
    rollback.update_entry(cfg, entry)


def mark_attempted(cfg: Config, entry: rollback.RollbackEntry, outcome: str) -> None:
    """Record that the write failed part way through.

    The entry stays roll-back-able: the operator can still get back to the
    state before the command ran.
    """
    entry.state = rollback.ATTEMPTED
    entry.outcome = outcome
    rollback.update_entry(cfg, entry)


def write_bytes(path: Path, text: str) -> None:
    """Write a file, creating its parent directory if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def copy_aside(source: Path, destination: Path) -> None:
    """Copy a file, creating the parent directory if needed."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


__all__ = [
    "copy_aside",
    "mark_applied",
    "mark_attempted",
    "record_transaction",
    "snapshot_files",
    "write_bytes",
]
