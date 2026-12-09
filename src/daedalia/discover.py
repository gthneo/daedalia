"""Supervised discovery.

Discovery proposes configuration values. It never writes them without a human
saying yes. That is the whole point: auto-detection is a convenience, not an
authority.

The engine has three layers:

1. :mod:`daedalia.netinfo` reads raw facts off the machine (interfaces, the
   default gateway, DNS servers, listening ports).
2. This module turns those facts into :class:`Proposal` objects. Every
   proposal carries *where the value came from* and *how confident we are*,
   because a proposal without provenance is just a guess with extra steps.
3. The confirmation flow lets the operator accept or reject each proposal
   individually, accept everything, or reject everything.

Nothing is written unless the operator confirms, and the write itself is
idempotent: a value that already matches the configuration is reported as
unchanged and is not rewritten.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from daedalia import netinfo, transaction
from daedalia.config import Config
from daedalia.evidence import Record, append

#: Confidence levels, highest first.
CONFIDENCE_ORDER = ("high", "medium", "low")

#: Ports worth probing on a discovered gateway. These are IANA well-known
#: ports, not environment specifics: the point is to learn *which* services
#: a candidate answers on, not to encode a particular network.
CANDIDATE_PORTS = (22, 53, 80, 443, 8080, 9090)

#: Timeout for a probe during discovery. Short on purpose: discovery runs
#: over a list of candidates and must not feel like a hang.
PROBE_TIMEOUT = 0.6


@dataclass
class Proposal:
    """A single discovered value awaiting confirmation."""

    path: tuple[str, ...]
    value: Any
    source: str
    confidence: str = "medium"
    #: Extra context shown in the table, e.g. "already configured".
    note: str = ""
    #: Set when the proposal matches the current configuration exactly.
    unchanged: bool = False

    @property
    def dotted(self) -> str:
        return ".".join(self.path)

    def describe(self) -> str:
        suffix = f"  [{self.note}]" if self.note else ""
        return (
            f"{self.dotted} = {self.value!r}  "
            f"(from {self.source}, confidence={self.confidence}){suffix}"
        )


@dataclass
class DiscoveryResult:
    """The outcome of a discovery pass."""

    proposals: list[Proposal] = field(default_factory=list)
    #: Observations that are interesting but not worth proposing.
    notes: list[str] = field(default_factory=list)


def _confidence_rank(confidence: str) -> int:
    try:
        return CONFIDENCE_ORDER.index(confidence)
    except ValueError:
        return len(CONFIDENCE_ORDER)


def _existing_value(cfg: Config, path: tuple[str, ...]) -> Any:
    return cfg.get(*path)


def _proposal(
    cfg: Config,
    path: tuple[str, ...],
    value: Any,
    source: str,
    confidence: str,
    note: str = "",
) -> Proposal:
    """Build a proposal, flagging it when it matches what is configured."""
    current = _existing_value(cfg, path)
    unchanged = current is not None and current == value
    return Proposal(
        path=path,
        value=value,
        source=source,
        confidence=confidence,
        note=note,
        unchanged=unchanged,
    )


# -- collectors -----------------------------------------------------------
def _collect_interfaces(cfg: Config, result: DiscoveryResult) -> None:
    """Propose the address of the local host's primary interface.

    The interface that owns the default route wins, because that is the one
    the host actually talks to the network through. Failing that, the first
    non-loopback address is used.
    """
    found = netinfo.interfaces()
    if not found:
        result.notes.append("no local interface address could be read")
        return
    gateway, gateway_iface = netinfo.default_gateway()
    primary = None
    for item in found:
        if gateway_iface and item.name == gateway_iface:
            primary = item
            break
    if primary is None:
        primary = found[0]
    confidence = "high" if gateway_iface and primary.name == gateway_iface else "medium"
    result.proposals.append(
        _proposal(
            cfg,
            ("sites", "thishost", "address"),
            primary.address,
            f"local interface {primary.name} via {primary.source}",
            confidence,
            note="local host address",
        )
    )
    for item in found:
        if item.name == primary.name:
            continue
        result.notes.append(f"interface {item.name} has address {item.address} (not proposed)")


def _collect_gateway(cfg: Config, result: DiscoveryResult) -> None:
    """Propose the default gateway and the services it answers on."""
    gateway, iface = netinfo.default_gateway()
    if not gateway:
        result.notes.append("no default gateway could be read")
        return
    result.proposals.append(
        _proposal(
            cfg,
            ("sites", "gateway", "address"),
            gateway,
            f"default route{f' via {iface}' if iface else ''}",
            "high",
            note="default gateway",
        )
    )
    for port in CANDIDATE_PORTS:
        if not netinfo.probe_tcp(gateway, port, timeout=PROBE_TIMEOUT):
            continue
        service = netinfo.service_name(port)
        if not service:
            continue
        result.proposals.append(
            _proposal(
                cfg,
                ("sites", "gateway", "ports", service),
                port,
                f"TCP probe {gateway}:{port}",
                "high",
                note=f"gateway answers on {service}",
            )
        )


def _collect_resolvers(cfg: Config, result: DiscoveryResult) -> None:
    """Propose the DNS servers this machine is configured to use."""
    servers = netinfo.dns_servers()
    if not servers:
        result.notes.append("no DNS server could be read")
        return
    for index, address in enumerate(servers):
        name = f"resolver{index + 1}" if index else "resolver"
        result.proposals.append(
            _proposal(
                cfg,
                ("resolvers", name, "address"),
                address,
                "system DNS configuration",
                "medium",
                note="DNS resolver",
            )
        )


def _collect_listening(cfg: Config, result: DiscoveryResult) -> None:
    """Propose ports on the local host that look like named services."""
    listeners = netinfo.listening_ports()
    if not listeners:
        result.notes.append("no listening TCP port could be read")
        return
    seen: set[int] = set()
    for listener in sorted(listeners, key=lambda item: item.port):
        if listener.port in seen:
            continue
        seen.add(listener.port)
        if netinfo.is_dynamic_port(listener.port):
            result.notes.append(f"port {listener.port} is in a dynamic range; not proposed")
            continue
        service = netinfo.service_name(listener.port)
        if not service:
            result.notes.append(
                f"port {listener.port} has no well-known service name; not proposed"
            )
            continue
        result.proposals.append(
            _proposal(
                cfg,
                ("sites", "thishost", "ports", service),
                listener.port,
                f"listening socket via {listener.source}",
                "medium",
                note=f"local {service} service",
            )
        )


def _collect_configured_sites(cfg: Config, result: DiscoveryResult) -> None:
    """Re-probe configured sites so discovery refreshes rather than duplicates."""
    for name, spec in cfg.sites().items():
        if not isinstance(spec, dict):
            continue
        address = spec.get("address")
        if not address:
            continue
        for port_name, port in (spec.get("ports") or {}).items():
            if not isinstance(port, int) or isinstance(port, bool):
                continue
            if netinfo.probe_tcp(str(address), port, timeout=PROBE_TIMEOUT):
                result.proposals.append(
                    _proposal(
                        cfg,
                        ("sites", name, "ports", port_name),
                        port,
                        f"TCP probe {address}:{port}",
                        "high",
                        note="configured site answers",
                    )
                )


def collect(cfg: Config) -> list[Proposal]:
    """Gather candidate configuration values from the live environment."""
    return discover(cfg).proposals


def discover(cfg: Config) -> DiscoveryResult:
    """Run every collector and return the proposals plus incidental notes."""
    result = DiscoveryResult()
    _collect_interfaces(cfg, result)
    _collect_gateway(cfg, result)
    _collect_resolvers(cfg, result)
    _collect_listening(cfg, result)
    _collect_configured_sites(cfg, result)
    result.proposals.sort(
        key=lambda item: (item.path[0], item.path[1:], -_confidence_rank(item.confidence))
    )
    return result


# -- rendering ------------------------------------------------------------
def render_table(proposals: Iterable[Proposal]) -> list[str]:
    """Render proposals as an aligned table.

    Kept as a separate function so the table can be reused by other commands
    and asserted on in tests without going through the terminal.
    """
    items = list(proposals)
    if not items:
        return []
    headers = ("KEY", "VALUE", "CONFIDENCE", "SOURCE")
    rows = [
        (
            item.dotted,
            repr(item.value),
            item.confidence,
            item.source,
        )
        for item in items
    ]
    widths = [max(len(headers[index]), max(len(row[index]) for row in rows)) for index in range(4)]
    lines = ["  ".join(headers[i].ljust(widths[i]) for i in range(4)).rstrip()]
    lines.append("  ".join("-" * widths[i] for i in range(4)))
    for row in rows:
        lines.append("  ".join(row[i].ljust(widths[i]) for i in range(4)).rstrip())
    return lines


# -- confirmation ---------------------------------------------------------
def _read_answer(prompt: str) -> str | None:
    """Read one answer, returning None when input is unavailable."""
    try:
        return input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def confirm(proposals: list[Proposal]) -> list[Proposal]:
    """Ask the operator about each proposal.

    Answers: ``y`` accepts, ``n`` rejects, ``a`` accepts everything that
    follows, ``r`` rejects everything that follows, ``q`` stops. Works from a
    terminal and from a pipe: the only difference is that an exhausted pipe
    behaves like a rejection rather than an error.
    """
    accepted: list[Proposal] = []
    accept_rest = False
    reject_rest = False
    for index, item in enumerate(proposals):
        if reject_rest:
            continue
        if accept_rest:
            accepted.append(item)
            continue
        if item.unchanged:
            print(
                f"  [{index + 1}/{len(proposals)}] {item.dotted} = {item.value!r} (unchanged, kept)"
            )
            accepted.append(item)
            continue
        answer = _read_answer(
            f"  [{index + 1}/{len(proposals)}] write {item.dotted} = {item.value!r}? [y/N/a/r/q] "
        )
        if answer is None:
            print("    skipped (no input)")
            continue
        if answer in ("y", "yes"):
            accepted.append(item)
        elif answer in ("a", "all"):
            accept_rest = True
            accepted.append(item)
        elif answer in ("r", "reject"):
            reject_rest = True
        elif answer in ("n", "no", ""):
            continue
        elif answer in ("q", "quit"):
            print("    stopped")
            break
        else:
            print("    not understood; skipped")
    return accepted


def _merge(cfg: Config, accepted: list[Proposal]) -> None:
    """Merge accepted proposals into the configuration data, in place."""
    for prop in accepted:
        node = cfg.data
        for key in prop.path[:-1]:
            nxt = node.get(key)
            if not isinstance(nxt, dict):
                nxt = {}
                node[key] = nxt
            node = nxt
        node[prop.path[-1]] = prop.value


def _write(cfg: Config, accepted: list[Proposal]) -> tuple[Path | None, int]:
    """Write accepted proposals to the file that owns each section.

    The write is journalled: the original bytes of every file that is
    touched are stored and the journal entry is written before the first
    byte is written, so the change can be undone.

    Returns the last written path and the number of values that actually
    changed, so a repeated run reports "0 changed" instead of rewriting.
    """
    changed = 0
    last: Path | None = None
    sections: dict[str, dict[str, Any]] = {}
    for prop in accepted:
        if prop.unchanged:
            continue
        section = prop.path[0]
        node = sections.setdefault(section, {})
        cursor = node
        for key in prop.path[1:-1]:
            nxt = cursor.get(key)
            if not isinstance(nxt, dict):
                nxt = {}
                cursor[key] = nxt
            cursor = nxt
        cursor[prop.path[-1]] = prop.value
        changed += 1

    if changed == 0:
        # Nothing changed, so nothing is written. Rewriting the file would
        # strip the comments a human put in it for nothing.
        return last, 0

    # The version belongs to network.yaml even when no proposal touches it,
    # so the network file is always written with the sections that own it.
    network_sections = {
        key: value for key, value in cfg.data.items() if cfg.section_file(key) == "network.yaml"
    }
    for section, payload in sections.items():
        if cfg.section_file(section) != "network.yaml":
            continue
        merged = dict(network_sections.get(section) or {})
        _merge_dict(merged, payload)
        network_sections[section] = merged

    targets = [cfg.root / "network.yaml"]
    for section in sections:
        if cfg.section_file(section) != "network.yaml":
            targets.append(cfg.root / cfg.section_file(section))

    entry = transaction.record_transaction(
        cfg,
        action="discover",
        kind="config",
        summary="write the discovered values",
        paths=targets,
    )

    try:
        if network_sections:
            last = cfg.save_network(network_sections)
        for section, payload in sections.items():
            if cfg.section_file(section) == "network.yaml":
                continue
            merged = dict(cfg.data.get(section) or {})
            _merge_dict(merged, payload)
            last = cfg.save_section(section, merged)
    except OSError as exc:
        transaction.mark_attempted(cfg, entry, f"write failed: {exc}")
        print(f"  [FAIL] cannot write the configuration: {exc}")
        return last, 0

    transaction.mark_applied(cfg, entry, f"wrote {changed} value(s)")
    return last, changed


def _merge_dict(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge_dict(target[key], value)
        else:
            target[key] = value


def run_discover(
    cfg: Config,
    interactive: bool = False,
    dry_run: bool = False,
    confirmed: bool = False,
) -> int:
    """Discover, then optionally write the proposal into configuration.

    * ``dry_run`` prints the proposal and writes nothing.
    * ``confirmed`` (``--yes``) accepts every proposal.
    * ``interactive`` asks about each proposal one at a time.
    * None of the above: nothing is written. Discovery never guesses.
    """
    result = discover(cfg)
    proposals = result.proposals
    if not proposals:
        print("nothing discovered")
        append(cfg, Record(command="discover", action="read", status="ok", detail={"proposed": 0}))
        return 0

    print(f"discovered {len(proposals)} value(s):")
    for line in render_table(proposals):
        print(line)
    for note in result.notes:
        print(f"  note: {note}")

    if dry_run:
        print("\ndry run: nothing written")
        append(
            cfg,
            Record(
                command="discover",
                action="read",
                status="ok",
                detail={"proposed": len(proposals), "written": 0},
            ),
        )
        return 0

    if not interactive and not confirmed:
        print(
            "\nnothing written: pass --yes to accept every proposal, "
            "or --interactive to choose one by one"
        )
        append(
            cfg,
            Record(
                command="discover",
                action="read",
                status="refused",
                detail={"proposed": len(proposals), "written": 0},
            ),
        )
        return 3

    accepted = confirm(proposals) if interactive and not confirmed else list(proposals)

    if not accepted:
        print("\nnothing written")
        append(
            cfg,
            Record(
                command="discover",
                action="read",
                status="skipped",
                detail={"proposed": len(proposals), "written": 0},
            ),
        )
        return 0

    _merge(cfg, accepted)
    cfg.ensure_version()
    target, changed = _write(cfg, accepted)
    print(f"\nwrote {changed} value(s)" + (f" to {target}" if target else ""))
    append(
        cfg,
        Record(
            command="discover",
            action="write",
            status="ok",
            detail={"proposed": len(proposals), "written": changed},
        ),
    )
    return 0


def _stdin_is_tty() -> bool:
    """Return True when standard input is an interactive terminal."""
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError):
        return False


__all__ = [
    "CANDIDATE_PORTS",
    "CONFIDENCE_ORDER",
    "DiscoveryResult",
    "Proposal",
    "collect",
    "confirm",
    "discover",
    "render_table",
    "run_discover",
]
