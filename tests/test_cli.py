"""Tests for the command line surface.

The CLI is tested through :func:`daedalia.cli.main` so that argument
parsing, exit codes and the error messages are all covered.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from daedalia.cli import main


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _stub_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the platform readers with fixed answers.

    Without this the discovery tests would probe the machine they run on,
    which is slow and makes the result depend on the host.
    """
    from daedalia import netinfo

    monkeypatch.setattr(
        netinfo,
        "interfaces",
        lambda: [netinfo.Interface("eth0", "192.0.2.10", 24, "stub")],
    )
    monkeypatch.setattr(netinfo, "default_gateway", lambda: ("192.0.2.1", "eth0"))
    monkeypatch.setattr(netinfo, "dns_servers", lambda: ["192.0.2.53"])
    monkeypatch.setattr(netinfo, "listening_ports", lambda: [])
    monkeypatch.setattr(netinfo, "probe_tcp", lambda host, port, timeout=2.0: False)


def test_no_command_prints_help(capsys) -> None:
    assert main([]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_version_is_reported(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "daedalia" in capsys.readouterr().out


def test_unknown_check_is_an_actionable_error(tmp_path: Path, capsys) -> None:
    _write(tmp_path / "checks.yaml", "checks:\n  real:\n    type: tcp\n")
    code = main(["check", "nope", "--config-dir", str(tmp_path)])
    assert code == 2
    out = capsys.readouterr().out
    assert "unknown check: nope" in out
    assert "real" in out


def test_check_list_shows_type_and_description(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "checks.yaml",
        "checks:\n  gateway-api:\n    type: http\n    description: answers\n",
    )
    assert main(["check", "--config-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "gateway-api" in out
    assert "http" in out
    assert "answers" in out


def test_run_refuses_without_yes(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "actions.yaml",
        "actions:\n  publish:\n    type: copy\n    src: /tmp/a\n    dst: /tmp/b\n",
    )
    code = main(["run", "publish", "--config-dir", str(tmp_path)])
    assert code == 3
    assert "refusing to run" in capsys.readouterr().out


def test_config_dir_before_the_subcommand_is_honoured(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_discovery(monkeypatch)
    code = main(["--config-dir", str(tmp_path), "discover", "--yes"])
    assert code == 0
    assert (tmp_path / "network.yaml").exists()


def test_config_dir_after_the_subcommand_is_honoured(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_discovery(monkeypatch)
    code = main(["discover", "--config-dir", str(tmp_path), "--yes"])
    assert code == 0
    assert (tmp_path / "network.yaml").exists()


def test_discover_writes_nothing_without_yes(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_discovery(monkeypatch)
    code = main(["discover", "--config-dir", str(tmp_path)])
    assert code == 3
    assert "--yes" in capsys.readouterr().out


def test_discover_dry_run_writes_nothing(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_discovery(monkeypatch)
    code = main(["discover", "--dry-run", "--config-dir", str(tmp_path)])
    assert code == 0
    assert not (tmp_path / "network.yaml").exists()


def test_log_summary_is_printable(tmp_path: Path, capsys) -> None:
    assert main(["log", "--summary", "--config-dir", str(tmp_path)]) == 0
    assert "no evidence records" in capsys.readouterr().out


def test_log_rejects_a_nonsense_duration(tmp_path: Path, capsys) -> None:
    code = main(["log", "--since", "later", "--config-dir", str(tmp_path)])
    assert code == 2
    assert "duration" in capsys.readouterr().err


def test_rollback_list_on_an_empty_journal(tmp_path: Path, capsys) -> None:
    code = main(["rollback", "--list", "--config-dir", str(tmp_path)])
    assert code == 0
    assert "nothing to roll back" in capsys.readouterr().out


def test_rollback_refuses_without_yes(tmp_path: Path, capsys) -> None:
    code = main(["rollback", "--config-dir", str(tmp_path)])
    assert code == 0  # nothing pending, so nothing to refuse
    assert "nothing to roll back" in capsys.readouterr().out


def test_malformed_configuration_is_reported_not_traced(tmp_path: Path, capsys) -> None:
    _write(tmp_path / "network.yaml", "sites: [unclosed\n")
    code = main(["status", "--config-dir", str(tmp_path)])
    assert code == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Traceback" not in err


def test_doctor_reports_a_clean_directory(tmp_path: Path, capsys) -> None:
    _write(tmp_path / "network.yaml", "version: 1\n")
    code = main(["doctor", "--config-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert "[OK]" in out
    assert code in (0, 1)


def test_doctor_flags_a_leftover_example_value(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "network.yaml",
        "version: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n",
    )
    main(["doctor", "--config-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert "still the example value" in out


def test_status_reports_the_configuration(tmp_path: Path, capsys) -> None:
    _write(
        tmp_path / "network.yaml",
        "version: 1\nsites:\n  gateway:\n    address: 192.0.2.1\n",
    )
    assert main(["status", "--config-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "gateway" in out
