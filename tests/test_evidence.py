"""Tests for the evidence trail."""

from __future__ import annotations

from pathlib import Path

from daedalia.config import load
from daedalia.evidence import Record, append, log_dir, read_all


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
