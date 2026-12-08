"""Tests for the schema validation layer."""

from __future__ import annotations

from pathlib import Path

from daedalia.config import load
from daedalia.schema import ERROR, WARNING, validate


def _write(tmp_path: Path, name: str, text: str) -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")


def test_valid_configuration_has_no_errors(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "network.yaml",
        """
version: 1
sites:
  gateway:
    role: gateway
    address: 192.0.2.1
    ports:
      dns: 53
dialers:
  seoul:
    address: 198.51.100.7
    port: 11080
""",
    )
    _write(
        tmp_path,
        "checks.yaml",
        """
checks:
  gateway-api:
    type: http
    url: "http://192.0.2.1:9090/version"
""",
    )
    _write(
        tmp_path,
        "actions.yaml",
        """
actions:
  publish:
    type: copy
    src: /tmp/a
    dst: /tmp/b
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    assert result.errors == []
    assert result.ok


def test_missing_version_is_an_error(tmp_path: Path) -> None:
    _write(tmp_path, "network.yaml", "sites: {}\n")
    cfg = load(tmp_path)
    result = validate(cfg)
    assert any(
        finding.path == "version" and finding.severity == ERROR for finding in result.findings
    )


def test_site_without_address_is_a_warning(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "network.yaml",
        """
version: 1
sites:
  gateway:
    role: gateway
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    warnings = [f for f in result.findings if f.severity == WARNING]
    assert any(f.path == "sites.gateway.address" for f in warnings)
    assert result.ok


def test_bad_port_is_named(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "network.yaml",
        """
version: 1
sites:
  gateway:
    address: 192.0.2.1
    ports:
      dns: "fifty three"
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    finding = next(f for f in result.findings if f.path == "sites.gateway.ports.dns")
    assert finding.severity == ERROR
    assert "an integer port" in finding.expected
    assert "'fifty three'" in finding.found
    assert finding.file == "network.yaml"


def test_check_referencing_unknown_site_is_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "network.yaml",
        """
version: 1
sites:
  gateway:
    address: 192.0.2.1
""",
    )
    _write(
        tmp_path,
        "checks.yaml",
        """
checks:
  gateway-api:
    type: http
    url: "http://192.0.2.1:9090/version"
    site: nas
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    finding = next(f for f in result.findings if f.path == "checks.gateway-api.site")
    assert finding.file == "checks.yaml"
    assert "gateway" in finding.expected
    assert "'nas'" in finding.found


def test_unknown_check_type_is_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "checks.yaml",
        """
checks:
  weird:
    type: quantum
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    finding = next(f for f in result.findings if f.path == "checks.weird.type")
    assert "tcp" in finding.expected and "http" in finding.expected


def test_missing_required_check_key_is_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "checks.yaml",
        """
checks:
  tcpish:
    type: tcp
    address: 192.0.2.1
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    finding = next(f for f in result.findings if f.path == "checks.tcpish.port")
    assert finding.severity == ERROR


def test_secret_shaped_value_outside_secrets_is_flagged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "network.yaml",
        """
version: 1
sites:
  gateway:
    address: 192.0.2.1
    api_token: "hunter2"
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    flagged = [f for f in result.findings if f.hint == "this value looks like a credential"]
    assert flagged
    assert flagged[0].path == "sites.gateway.api_token"


def test_secret_reference_is_not_flagged_as_a_leak(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "network.yaml",
        """
version: 1
sites:
  gateway:
    address: 192.0.2.1
    api_token: "${secret:api_token}"
""",
    )
    _write(tmp_path, "secrets.yaml", "api_token: hunter2\n")
    cfg = load(tmp_path)
    result = validate(cfg)
    flagged = [f for f in result.findings if f.hint == "this value looks like a credential"]
    assert flagged == []


def test_missing_secret_reference_is_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "checks.yaml",
        """
checks:
  gw:
    type: dns
    name: api.example.com
    server: "${secret:resolver}"
""",
    )
    cfg = load(tmp_path)
    result = validate(cfg)
    finding = next(f for f in result.findings if f.path == "checks.gw.server")
    assert finding.severity == ERROR


def test_finding_message_names_file_path_expected_and_found(tmp_path: Path) -> None:
    _write(tmp_path, "network.yaml", "version: 1\n")
    _write(tmp_path, "checks.yaml", "checks:\n  x:\n    type: tcp\n")
    cfg = load(tmp_path)
    result = validate(cfg)
    finding = next(f for f in result.findings if f.path == "checks.x.address")
    message = finding.message()
    assert "checks.yaml" in message
    assert "checks.x.address" in message
    assert "expected" in message and "found" in message
