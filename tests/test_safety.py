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
#: The console encoding the tests force on the child process. It is a
#: legacy code page that cannot represent every character, which is the
#: whole point: the tool must survive a console that cannot show its data.
CONSOLE_ENCODING = "cp936"

#: The fallback used when the platform has no such code page.
FALLBACK_ENCODING = "latin-1"


def _console_encoding() -> str:
    """Return an encoding this platform actually has.

    ``cp936`` is a Windows code page. On a platform without it the test
    still means something with any single-byte code page, because the
    failure mode is the same: a character the console cannot represent.
    """
    import codecs

    for candidate in (CONSOLE_ENCODING, "gbk", FALLBACK_ENCODING):
        try:
            codecs.lookup(candidate)
        except LookupError:
            continue
        return candidate
    return "ascii"  # pragma: no cover - every platform has ascii


def _run_cli(args: list[str], config_dir: Path, encoding: str) -> subprocess.CompletedProcess[str]:
    """Run the CLI in a child process with a forced console encoding.

    The child's bytes are decoded explicitly rather than through
    ``text=True``: the point of the test is a console that cannot encode
    every character, and the harness must not decode it any better than
    that console would.
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = encoding
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "daedalia", *args, "--config-dir", str(config_dir)],
        capture_output=True,
        timeout=120,
        env=env,
    )
    return subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode(encoding, errors="replace"),
        proc.stderr.decode(encoding, errors="replace"),
    )


@pytest.fixture()
def non_ascii_config(tmp_path: Path, http_server: str) -> Path:
    """A check whose name and description hold characters a console may not have.

    The check is served by the local fixture server, so the test needs no
    network and no timing luck.
    """
    _write(
        tmp_path / "checks.yaml",
        "checks:\n  nonascii-check-\u2192:\n    type: http\n"
        f"    url: {http_server}/ok\n"
        '    description: "arrow \u2192 omega \u03a9 emoji \U0001f600 caf\u00e9"\n',
    )
    return tmp_path


def test_a_non_utf8_console_does_not_crash_the_check_listing(non_ascii_config: Path) -> None:
    proc = _run_cli(["check"], non_ascii_config, _console_encoding())
    assert proc.returncode == 0
    assert "nonascii-check-" in proc.stdout
    assert "Traceback" not in proc.stderr
    assert "UnicodeEncodeError" not in proc.stderr


def test_a_non_utf8_console_does_not_crash_a_named_check(non_ascii_config: Path) -> None:
    proc = _run_cli(["check", "nonascii-check-\u2192"], non_ascii_config, _console_encoding())
    assert proc.returncode == 0
    assert "[PASS]" in proc.stdout
    assert "Traceback" not in proc.stderr
    assert "UnicodeEncodeError" not in proc.stderr


def test_a_non_utf8_console_does_not_crash_the_error_path(non_ascii_config: Path) -> None:
    proc = _run_cli(["check", "does-not-exist"], non_ascii_config, _console_encoding())
    assert proc.returncode == 2
    assert "unknown check" in proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr


def test_a_non_utf8_console_does_not_crash_stderr(non_ascii_config: Path) -> None:
    """The error path must not fail while writing to stderr."""
    proc = _run_cli(["check", "does-not-exist"], non_ascii_config, _console_encoding())
    assert proc.stderr == "" or "Traceback" not in proc.stderr


def test_json_output_stays_ascii_so_it_survives_any_console(
    non_ascii_config: Path, http_server: str
) -> None:
    proc = _run_cli(["check", "nonascii-check-\u2192"], non_ascii_config, _console_encoding())
    assert proc.returncode == 0
    log = _run_cli(["log", "--json"], non_ascii_config, _console_encoding())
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
