"""Tests for the evidence trail."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from daedalia.config import load
from daedalia.evidence import (
    Record,
    append,
    filter_correlation,
    filter_since,
    log_dir,
    new_correlation_id,
    parse_since,
    read_all,
    show_log,
    summarise,
)


def test_append_and_read(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    append(cfg, Record(command="check", target="gw", status="ok", detail={"n": 1}))
    append(cfg, Record(command="check", target="dns", status="fail", detail={"n": 2}))
    records = read_all(cfg)
    assert len(records) == 2
    assert records[0]["target"] == "gw"
    assert records[1]["status"] == "fail"


def test_log_dir_is_inside_config(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    assert log_dir(cfg).is_relative_to(cfg.root)


def test_records_are_json_lines(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = append(cfg, Record(command="x", target="y"))
    text = target.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert text.count("\n") == 1


def test_records_carry_a_correlation_id(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    correlation = new_correlation_id()
    append(cfg, Record(command="check", target="gw", correlation_id=correlation))
    records = read_all(cfg)
    assert records[0]["correlation_id"] == correlation


def test_correlation_ids_are_unique() -> None:
    assert new_correlation_id() != new_correlation_id()


def test_records_of_one_operation_can_be_pulled_out(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    correlation = new_correlation_id()
    append(cfg, Record(command="run", target="a", correlation_id=correlation))
    append(cfg, Record(command="run", target="b", correlation_id=correlation))
    append(cfg, Record(command="run", target="c", correlation_id="other"))

    matched = filter_correlation(read_all(cfg), correlation)
    assert len(matched) == 2
    assert {item["target"] for item in matched} == {"a", "b"}


def test_parse_since_understands_units() -> None:
    assert parse_since("30m") == timedelta(minutes=30)
    assert parse_since("2h") == timedelta(hours=2)
    assert parse_since("7d") == timedelta(days=7)
    assert parse_since("45") == timedelta(seconds=45)


def test_parse_since_rejects_nonsense() -> None:
    import pytest

    with pytest.raises(ValueError):
        parse_since("later")
    with pytest.raises(ValueError):
        parse_since("")


def test_filter_since_keeps_only_recent_records(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=5)).isoformat()
    new = (now - timedelta(minutes=5)).isoformat()
    append(cfg, Record(command="check", target="old", timestamp=old))
    append(cfg, Record(command="check", target="new", timestamp=new))

    kept = filter_since(read_all(cfg), timedelta(hours=1), now=now)
    assert [item["target"] for item in kept] == ["new"]


def test_summary_counts_by_command_and_status(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    append(cfg, Record(command="check", target="a", status="ok"))
    append(cfg, Record(command="check", target="b", status="fail"))
    append(cfg, Record(command="run", target="c", status="ok"))
    stats = summarise(read_all(cfg))
    assert stats["total"] == 3
    assert stats["by_command"] == {"check": 2, "run": 1}
    assert stats["by_status"] == {"fail": 1, "ok": 2}


def test_json_output_is_machine_readable(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    append(cfg, Record(command="check", target="gw", status="ok"))
    assert show_log(cfg, as_json=True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    assert payload[0]["target"] == "gw"


def test_summary_output_prints_counts(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    append(cfg, Record(command="check", target="gw", status="ok"))
    assert show_log(cfg, summary=True) == 0
    out = capsys.readouterr().out
    assert "by command" in out
    assert "check" in out


def test_log_of_an_empty_trail_is_not_an_error(tmp_path: Path, capsys) -> None:
    cfg = load(tmp_path)
    assert show_log(cfg) == 0
    assert "no evidence records" in capsys.readouterr().out


def test_a_corrupt_line_does_not_break_the_trail(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    append(cfg, Record(command="check", target="good"))
    day_file = next((tmp_path / "logs").glob("*.jsonl"))
    with day_file.open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")
    records = read_all(cfg)
    assert [item["target"] for item in records] == ["good"]
