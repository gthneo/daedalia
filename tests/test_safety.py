"""Tests for the safety properties the tool promises.

These cover the failures that a reviewer found by running the tool rather
than reading it: a check that reported a broken service as healthy, a
diagnostic that printed the secret it was complaining about, and a console
that could not encode the configuration it was asked about.
"""

from __future__ import annotations

import http.server
import os
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from daedalia.checks import run_check
from daedalia.cli import main
from daedalia.config import load
from daedalia.evidence import read_all

#: A secret that must never appear in any output.
SECRET = "s3cret-value-that-must-never-appear"


@pytest.fixture(scope="module")
def http_server():
    """A local HTTP server that answers 200, 503 and 404 on demand."""
    port = 18765

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the name is fixed by the base class
            code = {"ok": 200, "down": 503, "gone": 404}.get(self.path.strip("/"), 200)
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b"body")

        def log_message(self, *args: object) -> None:
            pass

    server = socketserver.TCPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# -- HTTP status semantics ------------------------------------------------
def test_a_503_is_a_failure(tmp_path: Path, http_server: str, capsys) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/down\n",
    )
    cfg = load(tmp_path)
    assert run_check(cfg, "health") == 1
    assert "[FAIL]" in capsys.readouterr().out


def test_a_404_is_a_failure(tmp_path: Path, http_server: str) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/gone\n",
    )
    cfg = load(tmp_path)
    assert run_check(cfg, "health") == 1


def test_a_200_is_a_pass(tmp_path: Path, http_server: str) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/ok\n",
    )
    cfg = load(tmp_path)
    assert run_check(cfg, "health") == 0


def test_an_explicit_expect_status_may_be_a_non_2xx(tmp_path: Path, http_server: str) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/down\n    expect_status: 503\n",
    )
    cfg = load(tmp_path)
    assert run_check(cfg, "health") == 0


def test_an_explicit_expect_status_that_does_not_match_fails(
    tmp_path: Path, http_server: str
) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/ok\n    expect_status: 503\n",
    )
    cfg = load(tmp_path)
    assert run_check(cfg, "health") == 1


def test_a_failed_http_check_is_recorded_as_fail(tmp_path: Path, http_server: str) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/down\n",
    )
    cfg = load(tmp_path)
    run_check(cfg, "health")
    records = read_all(cfg)
    assert records
    assert records[-1]["status"] == "fail"
    assert records[-1]["target"] == "health"


def test_a_passed_http_check_is_recorded_as_ok(tmp_path: Path, http_server: str) -> None:
    _write(
        tmp_path / "checks.yaml",
        f"checks:\n  health:\n    type: http\n    url: {http_server}/ok\n",
    )
    cfg = load(tmp_path)
    run_check(cfg, "health")
    assert read_all(cfg)[-1]["status"] == "ok"


# -- credential redaction -------------------------------------------------
def test_doctor_never_prints_the_credential(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "network.yaml",
        f'version: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n    api_password: "{SECRET}"\n',
    )
    code = main(["doctor", "--config-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert SECRET not in out
    assert "<redacted>" in out


def test_doctor_names_the_path_and_the_remedy(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "network.yaml",
        f'version: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n    api_password: "{SECRET}"\n',
    )
    main(["doctor", "--config-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert "sites.gateway.api_password" in out
    assert "${secret:" in out


def test_the_secret_is_absent_from_the_evidence_trail(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "network.yaml",
        f'version: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n    api_password: "{SECRET}"\n',
    )
    main(["doctor", "--config-dir", str(tmp_path)])
    capsys.readouterr()
    for record in read_all(load(tmp_path)):
        assert SECRET not in str(record)


def test_the_schema_finding_redacts_the_value(tmp_path: Path) -> None:
    from daedalia.schema import validate

    _write(
        tmp_path / "network.yaml",
        f'version: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n    api_password: "{SECRET}"\n',
    )
    result = validate(load(tmp_path))
    flagged = [f for f in result.findings if f.hint == "this value looks like a credential"]
    assert flagged
    for finding in flagged:
        assert SECRET not in finding.message()
        assert SECRET not in finding.found


# -- console safety -------------------------------------------------------
def _run_cli(args: list[str], config_dir: Path, encoding: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = encoding
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent / "src")
    return subprocess.run(
        [sys.executable, "-m", "daedalia", *args, "--config-dir", str(config_dir)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


@pytest.fixture()
def non_ascii_config(tmp_path: Path) -> Path:
    _write(
        tmp_path / "checks.yaml",
        "checks:\n  nonascii:\n    type: tcp\n    address: 192.0.2.1\n    port: 9\n"
        '    description: "arrow \u2192 omega \u03a9 emoji \U0001f600 caf\u00e9"\n',
    )
    return tmp_path


def test_a_non_utf8_console_does_not_crash_the_check_listing(non_ascii_config: Path) -> None:
    proc = _run_cli(["check"], non_ascii_config, "cp936")
    assert proc.returncode == 0
    assert "nonascii" in proc.stdout


def test_a_non_utf8_console_does_not_crash_a_named_check(non_ascii_config: Path) -> None:
    proc = _run_cli(["check", "nonascii"], non_ascii_config, "cp936")
    assert proc.returncode == 0
    assert "[PASS]" in proc.stdout


def test_a_non_utf8_console_does_not_crash_the_error_path(non_ascii_config: Path) -> None:
    proc = _run_cli(["check", "does-not-exist"], non_ascii_config, "cp936")
    assert proc.returncode == 2
    assert "unknown check" in proc.stdout + proc.stderr


def test_json_output_stays_ascii_so_it_survives_any_console(
    non_ascii_config: Path, http_server: str
) -> None:
    _write(
        non_ascii_config / "checks.yaml",
        f"checks:\n  nonascii:\n    type: http\n    url: {http_server}/ok\n"
        '    description: "arrow \u2192 emoji \U0001f600"\n',
    )
    proc = _run_cli(["check", "nonascii"], non_ascii_config, "cp936")
    assert proc.returncode == 0
    log = _run_cli(["log", "--json"], non_ascii_config, "cp936")
    assert log.returncode == 0
    log.stdout.encode("ascii")  # must not raise


# -- refusals are recorded ------------------------------------------------
def test_an_unknown_check_leaves_a_record(tmp_path: Path) -> None:
    _write(tmp_path / "checks.yaml", "checks:\n  real:\n    type: tcp\n")
    cfg = load(tmp_path)
    assert run_check(cfg, "nope") == 2
    records = read_all(cfg)
    assert records
    assert records[-1]["status"] == "refused"
    assert records[-1]["detail"]["reason"] == "unknown check"


def test_an_unknown_check_type_leaves_a_record(tmp_path: Path) -> None:
    _write(tmp_path / "checks.yaml", "checks:\n  weird:\n    type: quantum\n")
    cfg = load(tmp_path)
    assert run_check(cfg, "weird") == 2
    records = read_all(cfg)
    assert records
    assert records[-1]["status"] == "refused"
    assert records[-1]["detail"]["reason"] == "unknown check type"


def test_a_refused_action_leaves_a_record(tmp_path: Path) -> None:
    _write(
        tmp_path / "actions.yaml",
        "actions:\n  publish:\n    type: copy\n    src: /tmp/a\n    dst: /tmp/b\n",
    )
    cfg = load(tmp_path)
    from daedalia.actions import run_action

    assert run_action(cfg, "publish", confirmed=False) == 3
    records = read_all(cfg)
    assert records
    assert records[-1]["status"] == "refused"


def test_an_unknown_action_leaves_a_record(tmp_path: Path) -> None:
    cfg = load(tmp_path)
    from daedalia.actions import run_action

    assert run_action(cfg, "nope", confirmed=True) == 2
    records = read_all(cfg)
    assert records
    assert records[-1]["status"] == "refused"


# -- idempotence ----------------------------------------------------------
def test_discover_with_no_changes_does_not_rewrite_the_file(tmp_path: Path) -> None:
    _write(
        tmp_path / "network.yaml",
        "# a comment a human wrote\nversion: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n",
    )
    cfg = load(tmp_path)
    before = (tmp_path / "network.yaml").read_bytes()

    from daedalia import discover

    # Every proposal matches what is already configured.
    proposals = [
        discover.Proposal(
            path=("sites", "gateway", "address"),
            value="192.0.2.1",
            source="stub",
            confidence="high",
            unchanged=True,
        )
    ]
    target, changed = discover._write(cfg, proposals)
    assert changed == 0
    assert target is None
    assert (tmp_path / "network.yaml").read_bytes() == before
