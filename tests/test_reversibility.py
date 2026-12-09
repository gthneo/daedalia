"""Tests for the reversibility guarantees.

Every mutation Daedalia performs must be recoverable. These tests hold the
tool to that: the journal entry exists before the change, a failure still
leaves a usable entry, and a rollback puts the world back.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from daedalia import rollback
from daedalia.actions import run_action
from daedalia.cli import _run_rollback as run_rollback
from daedalia.config import load
from daedalia.setup import run_init


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# -- init is journalled ---------------------------------------------------
def test_init_records_a_transaction(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    assert run_init(cfg, interactive=False) == 0
    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    assert entries[0].action == "init"
    assert entries[0].state == rollback.APPLIED


def test_rollback_removes_a_freshly_initialised_network_file(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    run_init(cfg, interactive=False)
    assert (tmp_path / "network.yaml").exists()

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert not (tmp_path / "network.yaml").exists()


def test_rollback_removes_every_file_init_created(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    run_init(cfg, interactive=False)
    for name in ("network.yaml", "checks.yaml", "actions.yaml", "secrets.yaml"):
        assert (tmp_path / name).exists()

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    for name in ("network.yaml", "checks.yaml", "actions.yaml", "secrets.yaml"):
        assert not (tmp_path / name).exists()


def test_rollback_restores_the_state_before_init(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    run_init(cfg, interactive=False)
    # the file did not exist before the transaction, so rolling it back
    # removes it again
    _write(tmp_path / "network.yaml", "version: 1\nsites: {}\n")
    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert not (tmp_path / "network.yaml").exists()


def test_rollback_restores_the_bytes_of_a_file_init_rewrote(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    run_init(cfg, interactive=False)
    first = (tmp_path / "network.yaml").read_text(encoding="utf-8")

    # a second init rewrites the file; the transaction keeps the bytes
    _write(tmp_path / "network.yaml", "version: 1\nsites:\n  edited: {}\n")
    edited = (tmp_path / "network.yaml").read_text(encoding="utf-8")
    assert edited != first

    run_init(cfg, interactive=False)
    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert (tmp_path / "network.yaml").read_text(encoding="utf-8") == edited


def test_init_does_not_rewrite_files_it_does_not_own(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    _write(tmp_path / "checks.yaml", "checks:\n  mine:\n    type: tcp\n")
    before = (tmp_path / "checks.yaml").read_bytes()

    assert run_init(cfg, interactive=False) == 0
    assert (tmp_path / "checks.yaml").read_bytes() == before


# -- the journal entry exists before the change ----------------------------
def test_journal_entry_is_written_before_the_copy(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _write(target, "original\n")
    _write(tmp_path / "src.txt", "new\n")
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }

    assert run_action(cfg, "publish", confirmed=True) == 0
    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    assert entries[0].state == rollback.APPLIED
    assert entries[0].backup
    assert Path(entries[0].backup).exists()


def test_a_failed_copy_still_leaves_a_recoverable_entry(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _write(target, "original\n")
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "missing.txt"), "dst": str(target)}
    }

    assert run_action(cfg, "publish", confirmed=True) == 1
    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    assert entries[0].state == rollback.ATTEMPTED
    # the target was not touched, and the backup can still restore it
    assert target.read_text(encoding="utf-8") == "original\n"
    assert run_rollback(cfg, last=1, confirmed=True) == 0


def test_a_timed_out_command_leaves_a_recoverable_entry(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    marker = tmp_path / "marker.txt"
    _write(marker, "before\n")
    cfg.data["actions"] = {
        "slow": {
            "type": "command",
            "argv": [
                sys.executable,
                "-c",
                "import time,sys; open(sys.argv[1],'w').write('after'); time.sleep(30)",
                str(marker),
            ],
            "backup_file": str(marker),
            "timeout": 2,
        }
    }

    assert run_action(cfg, "slow", confirmed=True) == 1
    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    # the outcome is unknown, so the entry must stay roll-back-able
    assert entries[0].state == rollback.ATTEMPTED
    assert entries[0].backup

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert marker.read_text(encoding="utf-8") == "before\n"


def test_an_attempted_entry_is_pending(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    marker = tmp_path / "marker.txt"
    _write(marker, "before\n")
    cfg.data["actions"] = {
        "slow": {
            "type": "command",
            "argv": [
                sys.executable,
                "-c",
                "import time,sys; open(sys.argv[1],'w').write('after'); time.sleep(30)",
                str(marker),
            ],
            "backup_file": str(marker),
            "timeout": 2,
        }
    }
    run_action(cfg, "slow", confirmed=True)
    assert len(rollback.pending_entries(cfg)) == 1


# -- states ---------------------------------------------------------------
def test_states_move_from_attempted_to_applied(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _write(target, "original\n")
    _write(tmp_path / "src.txt", "new\n")
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    run_action(cfg, "publish", confirmed=True)
    entry = rollback.read_entries(cfg)[0]
    assert entry.state == rollback.APPLIED

    run_rollback(cfg, last=1, confirmed=True)
    entry = rollback.read_entries(cfg)[0]
    assert entry.state == rollback.UNDONE
    assert rollback.pending_entries(cfg) == []


def test_the_journal_records_the_state_change_in_place(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _write(target, "original\n")
    _write(tmp_path / "src.txt", "new\n")
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    run_action(cfg, "publish", confirmed=True)
    # one line per mutation, not one line per state
    files = list((tmp_path / "backups" / "journal").glob("*.jsonl"))
    lines = [line for f in files for line in f.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1


# -- directories ----------------------------------------------------------
def test_rollback_removes_the_directories_a_copy_created(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    _write(tmp_path / "src.txt", "new\n")
    destination = tmp_path / "new" / "deep" / "target.txt"
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(destination)}
    }

    assert run_action(cfg, "publish", confirmed=True) == 0
    assert (tmp_path / "new" / "deep").is_dir()

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert not destination.exists()
    assert not (tmp_path / "new" / "deep").exists()
    assert not (tmp_path / "new").exists()


def test_a_directory_that_is_not_empty_is_left_in_place(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    _write(tmp_path / "src.txt", "new\n")
    destination = tmp_path / "new" / "deep" / "target.txt"
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(destination)}
    }
    run_action(cfg, "publish", confirmed=True)
    # something else put something in the directory
    _write(tmp_path / "new" / "other.txt", "someone else's\n")

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert not destination.exists()
    # the directory survives, and the tool says so rather than claiming an
    # exact restoration
    assert (tmp_path / "new").is_dir()
    assert (tmp_path / "new" / "other.txt").exists()
    entry = rollback.read_entries(cfg)[0]
    assert "not empty" in entry.outcome


# -- timeout validation ---------------------------------------------------
def test_a_non_numeric_timeout_is_refused(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    cfg.data["actions"] = {
        "bad": {
            "type": "command",
            "argv": ["python", "-c", "print('x')"],
            "undo_argv": ["python", "-c", "print('y')"],
            "timeout": "soon",
        }
    }
    assert run_action(cfg, "bad", confirmed=True) == 2
    assert "timeout" in capsys.readouterr().out
    assert rollback.read_entries(cfg) == []


def test_a_negative_timeout_is_refused(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    cfg.data["actions"] = {
        "bad": {
            "type": "command",
            "argv": ["python", "-c", "print('x')"],
            "undo_argv": ["python", "-c", "print('y')"],
            "timeout": -1,
        }
    }
    assert run_action(cfg, "bad", confirmed=True) == 2
    assert "timeout" in capsys.readouterr().out


def test_an_out_of_range_timeout_is_refused(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    cfg.data["actions"] = {
        "bad": {
            "type": "command",
            "argv": ["python", "-c", "print('x')"],
            "undo_argv": ["python", "-c", "print('y')"],
            "timeout": 999999999,
        }
    }
    assert run_action(cfg, "bad", confirmed=True) == 2
    assert "timeout" in capsys.readouterr().out


def test_a_valid_timeout_is_accepted(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    cfg.data["actions"] = {
        "fine": {
            "type": "command",
            "argv": [sys.executable, "-c", "print('x')"],
            "undo_argv": [sys.executable, "-c", "print('y')"],
            "timeout": 30,
        }
    }
    assert run_action(cfg, "fine", confirmed=True) == 0


@pytest.mark.parametrize("bad", ["soon", 0, -5, 1e9, True])
def test_bad_timeouts_never_execute(tmp_path: Path, bad: object) -> None:
    cfg = load(tmp_path)
    marker = tmp_path / "touched.txt"
    cfg.data["actions"] = {
        "bad": {
            "type": "command",
            "argv": [sys.executable, "-c", "open(sys.argv[1],'w').write('x')", str(marker)],
            "undo_argv": [sys.executable, "-c", "pass"],
            "timeout": bad,
        }
    }
    assert run_action(cfg, "bad", confirmed=True) == 2
    assert not marker.exists()
