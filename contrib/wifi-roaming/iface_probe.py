#!/usr/bin/env python3
"""Interface-bound TCP reachability probe that bypasses TUN/VPN catch-all routes.

Standard probes (for example ``nc -z``) can return false-positive OPEN results when a
local TUN proxy intercepts large route prefixes. Binding the socket directly to a
physical interface exposes true L3 reachability. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any

# macOS IPPROTO_IP option IP_BOUND_IF; Linux SOL_SOCKET option SO_BINDTODEVICE.
IP_BOUND_IF = 25
SO_BINDTODEVICE = 25


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def bind_socket_to_interface(
    sock: socket.socket,
    iface: str,
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    """Bind ``sock`` to ``iface`` using platform-specific socket options."""
    plat = platform or sys.platform
    if plat == "darwin":
        if_index = socket.if_nametoindex(iface)
        sock.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, struct.pack("I", if_index))
        return {"platform": plat, "interface": iface, "if_index": if_index, "option": "IP_BOUND_IF"}
    if plat.startswith("linux"):
        sock.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, iface.encode("utf-8") + b"\0")
        return {"platform": plat, "interface": iface, "option": "SO_BINDTODEVICE"}
    raise NotImplementedError(f"interface binding is unsupported on platform '{plat}'")


def probe_tcp(
    host: str,
    port: int,
    *,
    iface: str | None = None,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Perform a single TCP connect probe, optionally bound to ``iface``."""
    start = time.monotonic()
    bound_meta: dict[str, Any] | None = None
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        if iface:
            bound_meta = bind_socket_to_interface(sock, iface)
        err = sock.connect_ex((host, port))
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 2)
        status = "open" if err == 0 else "closed"
        return {
            "host": host,
            "port": port,
            "interface": iface,
            "binding": bound_meta,
            "status": status,
            "errno": err,
            "latency_ms": elapsed_ms,
        }
    except TimeoutError:
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 2)
        return {
            "host": host,
            "port": port,
            "interface": iface,
            "binding": bound_meta,
            "status": "timeout",
            "latency_ms": elapsed_ms,
        }
    except OSError as exc:
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 2)
        return {
            "host": host,
            "port": port,
            "interface": iface,
            "binding": bound_meta,
            "status": "error",
            "error": str(exc),
            "latency_ms": elapsed_ms,
        }
    finally:
        sock.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Probe TCP ports bound to a physical interface (avoids TUN false positives)."
    )
    parser.add_argument("--host", required=True, help="Target IPv4 address or hostname.")
    parser.add_argument(
        "--ports",
        required=True,
        help="Comma-separated TCP ports (e.g. 22,23,80,443).",
    )
    parser.add_argument("--iface", help="Physical interface name (e.g. en0, eth0).")
    parser.add_argument("--timeout", type=float, default=2.0, help="Per-port timeout seconds.")
    parser.add_argument("--correlation-id", help="Optional correlation id.")
    parser.add_argument("--jsonl", action="store_true", help="Emit one JSONL line per port.")
    args = parser.parse_args(argv)

    corr = args.correlation_id or uuid.uuid4().hex[:12]
    ports = [int(p.strip()) for p in args.ports.split(",") if p.strip()]
    results = []
    for port in ports:
        record = {
            "ts": _utc_now(),
            "correlation_id": corr,
            "tool": "wifi-roaming.iface_probe",
            "data": probe_tcp(args.host, port, iface=args.iface, timeout=args.timeout),
        }
        results.append(record)
        if args.jsonl:
            print(json.dumps(record, ensure_ascii=False))

    if not args.jsonl:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
