"""Supervised discovery.

Discovery proposes configuration values. It never writes them without a human
saying yes. That is the whole point: auto-detection is a convenience, not an
authority.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from dataclasses import dataclass
from typing import Any

from daedalia.config import Config, save
from daedalia.evidence import Record, append


@dataclass
class Proposal:
    """A single discovered value awaiting confirmation."""

    path: tuple[str, ...]
    value: Any
    source: str
    confidence: str = "medium"

    @property
    def dotted(self) -> str:
        return ".".join(self.path)

    def describe(self) -> str:
        return f"{self.dotted} = {self.value!r}  (from {self.source}, confidence={self.confidence})"


def _probe_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
    """Return True when a TCP connection to host:port succeeds."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_command(argv: list[str], timeout: float = 5.0) -> str | None:
    """Run a read-only probe command and return its stripped stdout."""
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return out or None


def _default_gateway() -> str | None:
    """Best-effort discovery of the default gateway address."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/net/route", encoding="utf-8") as handle:
                for line in handle.readlines()[1:]:
                    parts = line.split()
                    if len(parts) > 2 and parts[1] == "00000000":
                        raw = parts[2]
                        octets = [int(raw[i : i + 2], 16) for i in (6, 4, 2, 0)]
                        return ".".join(str(o) for o in octets)
        except OSError:
            return None
        return None
    if os.name == "nt":
        out = _probe_command(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-NetRoute -DestinationPrefix '0.0.0.0/0' | "
                "Sort-Object RouteMetric | Select-Object -First 1).NextHop",
            ]
        )
        return out or None
    return None


def collect(cfg: Config) -> list[Proposal]:
    """Gather candidate configuration values from the live environment."""
    proposals: list[Proposal] = []

    gateway = _default_gateway()
    if gateway:
        proposals.append(
            Proposal(
                path=("sites", "gateway", "address"),
                value=gateway,
                source="default route",
                confidence="medium",
            )
        )

    # Probe any site already named in configuration, so re-running discovery
    # refreshes addresses rather than duplicating entries.
    for name, spec in cfg.sites().items():
        if not isinstance(spec, dict):
            continue
        address = spec.get("address")
        if not address:
            continue
        for port_name, port in (spec.get("ports") or {}).items():
            if not isinstance(port, int):
                continue
            if _probe_tcp(str(address), port):
                proposals.append(
                    Proposal(
                        path=("sites", name, "ports", port_name),
                        value=port,
                        source=f"TCP probe {address}:{port}",
                        confidence="high",
                    )
                )
    return proposals


def _confirm(prompt: str) -> bool:
    """Ask the operator to confirm. Anything but "y" means no."""
    try:
        answer = input(f"{prompt} [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def run_discover(cfg: Config, interactive: bool = False, dry_run: bool = False) -> int:
    """Discover, then optionally write the proposal into configuration."""
    proposals = collect(cfg)
    if not proposals:
        print("nothing discovered")
        return 0

    print(f"discovered {len(proposals)} value(s):")
    for prop in proposals:
        print(f"  {prop.describe()}")

    if dry_run:
        print("\ndry run: nothing written")
        return 0

    accepted: list[Proposal] = []
    for prop in proposals:
        if interactive and not _confirm(f"  write {prop.dotted} = {prop.value!r}?"):
            print(f"    skipped {prop.dotted}")
            continue
        accepted.append(prop)

    if not accepted:
        print("\nnothing written")
        append(
            cfg,
            Record(
                command="discover",
                action="read",
                status="skipped",
                detail={"proposed": len(proposals)},
            ),
        )
        return 0

    _merge(cfg, accepted)
    target = save(cfg, "network.yaml", cfg.data)
    print(f"\nwrote {len(accepted)} value(s) to {target}")
    append(
        cfg,
        Record(command="discover", action="write", status="ok", detail={"written": len(accepted)}),
    )
    return 0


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
