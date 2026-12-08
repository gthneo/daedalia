"""Tests for the configuration layer."""

from __future__ import annotations

from pathlib import Path

import pytest

from daedalia.config import Config, ConfigError, load, save


def test_missing_directory_loads_empty(tmp_path: Path) -> None:
    cfg = load(tmp_path / "absent")
    assert cfg.data == {}
    assert cfg.version == 1


def test_get_nested_path(tmp_path: Path) -> None:
    cfg = Config(root=tmp_path, data={"sites": {"gw": {"address": "10.0.0.1"}}})
    assert cfg.get("sites", "gw", "address") == "10.0.0.1"
    assert cfg.get("sites", "missing", "address", default="none") == "none"
    assert cfg.get("nope") is None


def test_save_and_reload_roundtrip(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    payload = {"version": 1, "sites": {"gw": {"address": "10.0.0.1"}}}
    target = save(cfg, "network.yaml", payload)
    assert target.exists()
    reloaded = load(tmp_path)
    assert reloaded.get("sites", "gw", "address") == "10.0.0.1"


def test_secret_is_separate_from_data(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "network.yaml", {"version": 1})
    save(cfg, "secrets.yaml", {"token": "abc"})
    reloaded = load(tmp_path)
    assert reloaded.secret("token") == "abc"
    assert reloaded.get("token") is None


def test_malformed_yaml_raises(tmp_path: Path) -> None:
    (tmp_path / "network.yaml").write_text("sites: [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(tmp_path)


def test_future_version_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "network.yaml").write_text("version: 99\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(tmp_path)


def test_multiple_files_merge_shallowly(tmp_path: Path) -> None:
    (tmp_path / "network.yaml").write_text(
        "version: 1\nsites:\n  a:\n    address: 1.1.1.1\n", encoding="utf-8"
    )
    (tmp_path / "checks.yaml").write_text(
        "checks:\n  c:\n    type: tcp\n", encoding="utf-8"
    )
    cfg = load(tmp_path)
    assert cfg.get("sites", "a", "address") == "1.1.1.1"
    assert cfg.get("checks", "c", "type") == "tcp"
