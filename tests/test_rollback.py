"""Tests for the rollback journal and the rollback command."""

from __future__ import annotations

from pathlib import Path

from daedalia import rollback
from daedalia.actions import run_action
from daedalia.cli import _run_rollback as run_rollback
from daedalia.config import load


def _prepare(cfg, target: Path, content: str = "original\n") -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def test_entry_roundtrip(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    entry = rollback.RollbackEntry(id="abc", action="publish", kind="copy")
    rollback.append_entry(cfg, entry)
    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    assert entries[0].id == "abc"
    assert entries[0].action == "publish"


def test_copy_action_records_a_rollback_entry(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")

    assert run_action(cfg, "publish", confirmed=True) == 0
    assert target.read_text(encoding="utf-8") == "new\n"

    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    assert entries[0].target == str(target)
    assert entries[0].backup


def test_rollback_restores_the_previous_content(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    run_action(cfg, "publish", confirmed=True)

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert target.read_text(encoding="utf-8") == "original\n"


def test_rollback_refuses_without_confirmation(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    run_action(cfg, "publish", confirmed=True)

    assert run_rollback(cfg, last=1, confirmed=False) == 3
    assert target.read_text(encoding="utf-8") == "new\n"


def test_rollback_list_shows_pending_entries(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    run_action(cfg, "publish", confirmed=True)

    assert run_rollback(cfg, list_only=True) == 0
    out = capsys.readouterr().out
    assert "publish" in out


def test_rollback_removes_a_file_that_did_not_exist_before(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "created.txt"
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    run_action(cfg, "publish", confirmed=True)
    assert target.exists()

    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert not target.exists()


def test_rollback_refuses_when_the_backup_is_gone(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    run_action(cfg, "publish", confirmed=True)

    for backup in (tmp_path / "backups" / "files").glob("*.bak"):
        backup.unlink()

    assert run_rollback(cfg, last=1, confirmed=True) == 1
    # the current content must survive a rollback that could not happen
    assert target.read_text(encoding="utf-8") == "new\n"


def test_rollback_by_id(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    run_action(cfg, "publish", confirmed=True)
    entry_id = rollback.read_entries(cfg)[0].id

    assert run_rollback(cfg, entry_id=entry_id, confirmed=True) == 0
    assert target.read_text(encoding="utf-8") == "original\n"


def test_rollback_of_an_unknown_id_is_refused(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    assert run_rollback(cfg, entry_id="nope", confirmed=True) == 2


def test_a_rolled_back_entry_is_not_pending(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    (tmp_path / "src.txt").write_text("new\n", encoding="utf-8")
    run_action(cfg, "publish", confirmed=True)
    run_rollback(cfg, last=1, confirmed=True)

    assert rollback.pending_entries(cfg) == []
    # a second rollback has nothing to do
    assert run_rollback(cfg, last=1, confirmed=True) == 0


def test_action_refuses_to_run_without_confirmation(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = tmp_path / "target.txt"
    _prepare(cfg, target)
    cfg.data["actions"] = {
        "publish": {"type": "copy", "src": str(tmp_path / "src.txt"), "dst": str(target)}
    }
    assert run_action(cfg, "publish", confirmed=False) == 3
    assert target.read_text(encoding="utf-8") == "original\n"
    assert rollback.read_entries(cfg) == []


def test_unknown_action_is_refused(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    assert run_action(cfg, "nope", confirmed=True) == 2


def test_command_action_with_an_inverse_is_journalled(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    marker = tmp_path / "marker.txt"
    cfg.data["actions"] = {
        "touch": {
            "type": "command",
            "argv": ["python", "-c", f"open({str(marker)!r}, 'w').write('x')"],
            "undo_argv": ["python", "-c", f"import os; os.remove({str(marker)!r})"],
        }
    }
    assert run_action(cfg, "touch", confirmed=True) == 0
    assert marker.exists()
    entries = rollback.read_entries(cfg)
    assert len(entries) == 1
    assert entries[0].undo_kind == "command"
    assert entries[0].undo_argv


def test_rollback_re_runs_the_inverse_command(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    marker = tmp_path / "marker.txt"
    cfg.data["actions"] = {
        "touch": {
            "type": "command",
            "argv": ["python", "-c", f"open({str(marker)!r}, 'w').write('x')"],
            "undo_argv": ["python", "-c", f"import os; os.remove({str(marker)!r})"],
        }
    }
    run_action(cfg, "touch", confirmed=True)
    assert marker.exists()
    assert run_rollback(cfg, last=1, confirmed=True) == 0
    assert not marker.exists()


def test_command_action_without_an_inverse_is_refused(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    cfg.data["actions"] = {
        "danger": {"type": "command", "argv": ["python", "-c", "print('x')"]}
    }
    assert run_action(cfg, "danger", confirmed=True) == 1
    # no journal entry: nothing was changed
    assert rollback.read_entries(cfg) == []
