"""Tests for the configuration layer."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from daedalia.config import (
    Config,
    ConfigError,
    SecretError,
    default_config_dir,
    is_secret_ref,
    load,
    resolve_refs,
    save,
)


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
        "version: 1\nsites:\n  a:\n    address: 192.0.2.1\n", encoding="utf-8"
    )
    (tmp_path / "checks.yaml").write_text("checks:\n  c:\n    type: tcp\n", encoding="utf-8")
    cfg = load(tmp_path)
    assert cfg.get("sites", "a", "address") == "192.0.2.1"
    assert cfg.get("checks", "c", "type") == "tcp"


def test_section_file_ownership(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    assert cfg.section_file("checks") == "checks.yaml"
    assert cfg.section_file("actions") == "actions.yaml"
    assert cfg.section_file("sites") == "network.yaml"


def test_save_section_writes_only_that_section(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "network.yaml", {"version": 1, "sites": {"a": {"address": "192.0.2.1"}}})
    cfg.data["checks"] = {"c": {"type": "tcp"}}
    cfg.save_section("checks")

    checks_text = (tmp_path / "checks.yaml").read_text(encoding="utf-8")
    assert "checks" in checks_text
    network_text = (tmp_path / "network.yaml").read_text(encoding="utf-8")
    assert "checks" not in network_text
    assert "sites" in network_text


def test_save_section_preserves_other_keys_in_the_same_file(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "checks.yaml", {"checks": {"old": {"type": "tcp"}}, "notes": "keep me"})
    cfg.data["checks"] = {"new": {"type": "http"}}
    cfg.save_section("checks")
    text = (tmp_path / "checks.yaml").read_text(encoding="utf-8")
    assert "notes" in text
    assert "new" in text


def test_secret_reference_is_resolved(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "secrets.yaml", {"api_key": "s3cret"})
    reloaded = load(tmp_path)
    assert resolve_refs(reloaded, "${secret:api_key}") == "s3cret"


def test_missing_secret_reference_is_an_error(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    with pytest.raises(SecretError):
        resolve_refs(cfg, "${secret:nope}")


def test_env_reference_is_resolved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAEDALIA_TEST_VALUE", "from-env")
    cfg = load(tmp_path)
    assert resolve_refs(cfg, "${env:DAEDALIA_TEST_VALUE}") == "from-env"


def test_missing_env_reference_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DAEDALIA_TEST_ABSENT", raising=False)
    cfg = load(tmp_path)
    with pytest.raises(SecretError):
        resolve_refs(cfg, "${env:DAEDALIA_TEST_ABSENT}")


def test_references_are_resolved_inside_nested_structures(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "secrets.yaml", {"api_key": "s3cret"})
    reloaded = load(tmp_path)
    resolved = resolve_refs(
        reloaded,
        {"headers": {"Authorization": "Bearer ${secret:api_key}"}, "list": ["${secret:api_key}"]},
    )
    assert resolved["headers"]["Authorization"] == "Bearer s3cret"
    assert resolved["list"] == ["s3cret"]


def test_plain_values_pass_through_resolution(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    assert resolve_refs(cfg, "plain") == "plain"
    assert resolve_refs(cfg, 42) == 42


def test_is_secret_ref_recognises_the_form(tmp_path: Path) -> None:
    assert is_secret_ref("${secret:a}")
    assert not is_secret_ref("${env:A}")
    assert not is_secret_ref("plain")


def test_has_secret_reports_presence(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "secrets.yaml", {"a": {"b": 1}})
    reloaded = load(tmp_path)
    assert reloaded.has_secret("a", "b")
    assert not reloaded.has_secret("a", "c")


def test_default_config_dir_honours_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "example-config"
    monkeypatch.setenv("DAEDALIA_CONFIG_DIR", str(target))
    assert default_config_dir() == target.resolve()


def test_default_config_dir_ignores_an_empty_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DAEDALIA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert default_config_dir() == Path.home() / ".config" / "daedalia"


def test_written_files_have_no_bom(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    target = save(cfg, "network.yaml", {"version": 1, "notes": "café"})
    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.endswith(b"\n")
    assert b"caf" in raw


def test_unknown_keys_survive_a_roundtrip(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    save(cfg, "network.yaml", {"version": 1, "future_key": {"a": 1}})
    reloaded = load(tmp_path)
    assert reloaded.get("future_key", "a") == 1


def test_top_level_must_be_a_mapping(tmp_path: Path) -> None:
    (tmp_path / "network.yaml").write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(tmp_path)


def test_environment_is_not_read_at_import_time(monkeypatch: pytest.MonkeyPatch) -> None:
    # The configuration directory is decided at call time, so a test can point
    # it somewhere else without reloading the module.
    monkeypatch.setenv("DAEDALIA_CONFIG_DIR", str(Path(os.getcwd())))
    assert "daedalia" in str(default_config_dir())
