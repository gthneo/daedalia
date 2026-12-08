"""Read-only status reporting."""

from __future__ import annotations

import socket
from typing import Any

from daedalia.config import Config
from daedalia.evidence import Record, append


def run_status(cfg: Config) -> int:
    """Report what the configuration says and which endpoints answer."""
    print(f"configuration: {cfg.root}")
    print(f"version      : {cfg.version}")

    sites = cfg.sites()
    dialers = cfg.dialers()
    print(f"sites        : {len(sites)}")
    print(f"dialers      : {len(dialers)}")

    if sites:
        print("\nsites")
        for name, spec in sites.items():
            if not isinstance(spec, dict):
                continue
            address = spec.get("address")
            print(f"  {name}  role={spec.get('role', '-')}  address={address or '(unknown)'}")
            for port_name, port in (spec.get("ports") or {}).items():
                reachable = _ping(str(address), int(port)) if address else False
                mark = "up" if reachable else "unreachable"
                print(f"      {port_name:12} {port:<7} {mark}")

    if dialers:
        print("\ndialers")
        for name, spec in dialers.items():
            if not isinstance(spec, dict):
                continue
            address = spec.get("address")
            port = spec.get("port")
            print(f"  {name}  address={address or '(unknown)'}  port={port or '(unset)'}")
            if address and port:
                mark = "up" if _ping(str(address), int(port)) else "unreachable"
                print(f"      egress {'reachable' if mark == 'up' else 'unreachable'}")

    append(
        cfg,
        Record(
            command="status",
            action="read",
            status="ok",
            detail={"sites": len(sites), "dialers": len(dialers)},
        ),
    )
    return 0


def _ping(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def summary(cfg: Config) -> dict[str, Any]:
    """Return a machine-readable status summary."""
    return {
        "root": str(cfg.root),
        "version": cfg.version,
        "sites": sorted(cfg.sites()),
        "dialers": sorted(cfg.dialers()),
    }
