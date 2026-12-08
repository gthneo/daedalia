"""The ``rollback`` command.

Restoring a previous state is a mutation, so it obeys the same rule as
``daedalia run``: it refuses without an explicit ``--yes``.
"""

from __future__ import annotations

from daedalia import rollback
from daedalia.config import Config
from daedalia.evidence import Record, append


def _state(entry: rollback.RollbackEntry) -> str:
    """Describe how an entry would be undone."""
    if entry.undo_kind == "command":
        return "inverse command"
    if entry.created:
        return f"created {entry.target}"
    return f"changed {entry.target}"


def run_rollback(
    cfg: Config,
    last: int = 1,
    entry_id: str = "",
    confirmed: bool = False,
    list_only: bool = False,
) -> int:
    """Roll back the most recent mutation, or a named one.

    * ``list_only`` shows what can be undone and changes nothing.
    * ``entry_id`` selects one entry.
    * ``last`` selects the N most recent pending entries.
    """
    entries = rollback.pending_entries(cfg)

    if list_only:
        if not entries:
            print("nothing to roll back")
            return 0
        print(f"{len(entries)} pending rollback(s):")
        for entry in entries:
            print(f"  {entry.id}  {entry.timestamp}  {entry.action:20} {_state(entry)}")
        return 0

    if entry_id:
        match = next((item for item in entries if item.id == entry_id), None)
        if match is None:
            print(f"no pending rollback with id {entry_id}")
            return 2
        targets = [match]
    else:
        if last <= 0:
            print("nothing to roll back")
            return 0
        targets = list(reversed(entries))[:last]

    if not targets:
        print("nothing to roll back")
        return 0

    print(f"{len(targets)} rollback(s) selected:")
    for entry in targets:
        print(f"  {entry.id}  {entry.action:20} {_state(entry)}")

    if not confirmed:
        print("\nrefusing to roll back without --yes")
        print("  re-run with --yes to restore")
        return 3

    failures = 0
    for entry in targets:
        ok, message = rollback.restore(cfg, entry)
        if ok:
            rollback.mark_rolled_back(cfg, entry)
        else:
            failures += 1
        print(f"  [{'OK' if ok else 'FAIL'}] {entry.id}: {message}")
        append(
            cfg,
            Record(
                command="rollback",
                target=entry.action,
                action="write",
                status="ok" if ok else "fail",
                detail={"rollback_id": entry.id, "message": message},
            ),
        )
    return 0 if failures == 0 else 1


__all__ = ["run_rollback"]
