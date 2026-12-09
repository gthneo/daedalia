"""Tests for the discovery engine.

The engine's own collectors read the live machine, so the tests stub
:mod:`daedalia.netinfo` rather than probing the machine the tests run on.
That keeps the tests hermetic: they assert on the *logic* (provenance,
confidence, confirmation, idempotence), never on the host's real addresses.
"""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from daedalia import discover, netinfo
from daedalia.config import load, save


@pytest.fixture()
def cfg(tmp_path: Path):
    return load(tmp_path)


def _stub_netinfo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace every netinfo reader with a fixed, documented answer."""
    monkeypatch.setattr(
        netinfo,
        "interfaces",
        lambda: [netinfo.Interface("eth0", "192.0.2.10", 24, "stub")],
    )
    monkeypatch.setattr(
        netinfo,
        "default_gateway",
        lambda: ("192.0.2.1", "eth0"),
    )
    monkeypatch.setattr(netinfo, "dns_servers", lambda: ["192.0.2.53"])
    monkeypatch.setattr(
        netinfo,
        "listening_ports",
        lambda: [
            netinfo.ListeningPort("192.0.2.10", 53, source="stub"),
            netinfo.ListeningPort("192.0.2.10", 443, source="stub"),
            netinfo.ListeningPort("127.0.0.1", 54321, source="stub"),
        ],
    )
    monkeypatch.setattr(netinfo, "probe_tcp", lambda host, port, timeout=2.0: port == 53)


def test_proposals_carry_source_and_confidence(cfg, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_netinfo(monkeypatch)
    proposals = discover.discover(cfg).proposals
    assert proposals
    for proposal in proposals:
        assert proposal.source
        assert proposal.confidence in discover.CONFIDENCE_ORDER


def test_gateway_address_is_proposed(cfg, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_netinfo(monkeypatch)
    proposals = discover.discover(cfg).proposals
    dotted = {item.dotted: item for item in proposals}
    assert dotted["sites.gateway.address"].value == "192.0.2.1"
    assert dotted["sites.gateway.address"].confidence == "high"


def test_dynamic_ports_are_not_proposed(cfg, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_netinfo(monkeypatch)
    proposals = discover.discover(cfg).proposals
    values = {item.value for item in proposals}
    assert 54321 not in values


def test_unknown_service_port_is_not_proposed(cfg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        netinfo,
        "listening_ports",
        lambda: [netinfo.ListeningPort("192.0.2.10", 1234, source="stub")],
    )
    monkeypatch.setattr(netinfo, "interfaces", lambda: [])
    monkeypatch.setattr(netinfo, "default_gateway", lambda: (None, None))
    monkeypatch.setattr(netinfo, "dns_servers", lambda: [])
    result = discover.discover(cfg)
    assert result.proposals == []
    assert any("no well-known service name" in note for note in result.notes)


def test_table_renders_all_proposals(cfg, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_netinfo(monkeypatch)
    proposals = discover.discover(cfg).proposals
    lines = discover.render_table(proposals)
    assert lines[0].startswith("KEY")
    assert len(lines) == len(proposals) + 2
    assert any("sites.gateway.address" in line for line in lines)


def test_nothing_is_written_without_confirmation(cfg, monkeypatch, capsys) -> None:
    _stub_netinfo(monkeypatch)
    code = discover.run_discover(cfg)
    assert code == 3
    assert cfg.data == {}
    out = capsys.readouterr().out
    assert "--yes" in out


def test_dry_run_writes_nothing(cfg, monkeypatch, capsys) -> None:
    _stub_netinfo(monkeypatch)
    code = discover.run_discover(cfg, dry_run=True)
    assert code == 0
    assert cfg.data == {}
    assert "nothing written" in capsys.readouterr().out


def test_yes_writes_the_accepted_values(cfg, monkeypatch) -> None:
    _stub_netinfo(monkeypatch)
    code = discover.run_discover(cfg, confirmed=True)
    assert code == 0
    assert cfg.get("sites", "gateway", "address") == "192.0.2.1"
    assert cfg.get("resolvers", "resolver", "address") == "192.0.2.53"


def test_written_values_land_in_the_right_file(cfg, monkeypatch) -> None:
    _stub_netinfo(monkeypatch)
    discover.run_discover(cfg, confirmed=True)
    network = (cfg.root / "network.yaml").read_text(encoding="utf-8")
    assert "gateway" in network
    assert "resolvers" in network
    # discovery writes no checks and no actions
    assert not (cfg.root / "checks.yaml").exists()


def test_second_run_reports_no_change(cfg, monkeypatch, capsys) -> None:
    _stub_netinfo(monkeypatch)
    discover.run_discover(cfg, confirmed=True)
    capsys.readouterr()
    discover.run_discover(cfg, confirmed=True)
    out = capsys.readouterr().out
    assert "wrote 0 value(s)" in out


def test_confirm_rejects_one_and_accepts_another(monkeypatch: pytest.MonkeyPatch) -> None:
    proposals = [
        discover.Proposal(path=("sites", "a"), value="192.0.2.1", source="stub", confidence="high"),
        discover.Proposal(path=("sites", "b"), value="192.0.2.2", source="stub", confidence="high"),
    ]
    answers = iter(["n", "y"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    accepted = discover.confirm(proposals)
    assert [item.dotted for item in accepted] == ["sites.b"]


def test_confirm_accept_all(monkeypatch: pytest.MonkeyPatch) -> None:
    proposals = [
        discover.Proposal(path=("sites", "a"), value="192.0.2.1", source="stub", confidence="high"),
        discover.Proposal(path=("sites", "b"), value="192.0.2.2", source="stub", confidence="high"),
    ]
    answers = iter(["a"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    accepted = discover.confirm(proposals)
    assert len(accepted) == 2


def test_confirm_rejects_all(monkeypatch: pytest.MonkeyPatch) -> None:
    proposals = [
        discover.Proposal(path=("sites", "a"), value="192.0.2.1", source="stub", confidence="high"),
        discover.Proposal(path=("sites", "b"), value="192.0.2.2", source="stub", confidence="high"),
    ]
    answers = iter(["r"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    accepted = discover.confirm(proposals)
    assert accepted == []


def test_confirm_treats_exhausted_input_as_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    proposals = [
        discover.Proposal(path=("sites", "a"), value="192.0.2.1", source="stub", confidence="high"),
    ]

    def _raise(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr(builtins, "input", _raise)
    assert discover.confirm(proposals) == []


def test_save_section_writes_to_the_owning_file(cfg) -> None:
    cfg.data.setdefault("checks", {})["demo"] = {"type": "tcp"}
    cfg.save_section("checks")
    assert "checks" in (cfg.root / "checks.yaml").read_text(encoding="utf-8")
    # the network file is untouched by a section that is not its own
    assert not (cfg.root / "network.yaml").exists()


def test_discovery_never_writes_secrets(cfg, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_netinfo(monkeypatch)
    discover.run_discover(cfg, confirmed=True)
    secrets = cfg.root / "secrets.yaml"
    assert not secrets.exists() or secrets.read_text(encoding="utf-8").strip() == ""


def test_save_helper_writes_utf8_without_bom(cfg) -> None:
    target = save(cfg, "network.yaml", {"version": 1})
    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
