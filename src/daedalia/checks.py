"""Read-only checks.

A check answers a question about the environment without changing it. Every
check appends an evidence record, so a pass is a finding and not a feeling.
"""

from __future__ import annotations

import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from daedalia.config import Config, SecretError, resolve_refs
from daedalia.evidence import Record, append, new_correlation_id

#: Registry of check implementations keyed by name.
CHECKS: dict[str, Callable[[Config, dict[str, Any]], tuple[bool, str]]] = {}


def check(
    name: str,
) -> Callable[
    [Callable[[Config, dict[str, Any]], tuple[bool, str]]],
    Callable[[Config, dict[str, Any]], tuple[bool, str]],
]:
    """Register a check implementation."""

    def wrap(func: Callable[[Config, dict[str, Any]], tuple[bool, str]]):
        CHECKS[name] = func
        return func

    return wrap


@check("tcp")
def _check_tcp(cfg: Config, spec: dict[str, Any]) -> tuple[bool, str]:
    """Open a TCP connection to a configured address and port."""
    host = str(spec.get("address", ""))
    port = int(spec.get("port", 0))
    if not host or not port:
        return False, "missing address or port"
    try:
        with socket.create_connection((host, port), timeout=float(spec.get("timeout", 3.0))):
            return True, f"{host}:{port} reachable"
    except OSError as exc:
        return False, f"{host}:{port} failed: {exc}"


@check("dns")
def _check_dns(cfg: Config, spec: dict[str, Any]) -> tuple[bool, str]:
    """Resolve a hostname using a specific server when one is configured."""
    name = str(spec.get("name", ""))
    server = spec.get("server")
    if not name:
        return False, "missing name"
    try:
        if server:
            answers = _resolve_via(name, str(server), float(spec.get("timeout", 3.0)))
        else:
            answers = sorted({str(ai[4][0]) for ai in socket.getaddrinfo(name, None)})
    except OSError as exc:
        return False, f"{name} failed: {exc}"
    if not answers:
        return False, f"{name} resolved to nothing"
    return True, f"{name} -> {', '.join(answers)}"


@check("http")
def _check_http(cfg: Config, spec: dict[str, Any]) -> tuple[bool, str]:
    """Perform an HTTP request and report the status code.

    The expected status defaults to the 2xx range. A 3xx, 4xx or 5xx is a
    failure: an operator asking "does this answer?" wants to hear that the
    service is broken, not that it answered with an error. An explicit
    ``expect_status`` overrides the default, and that override may
    legitimately be a non-2xx code.
    """
    url = str(spec.get("url", ""))
    if not url:
        return False, "missing url"
    expected = spec.get("expect_status")
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": "daedalia/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=float(spec.get("timeout", 10.0))) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except Exception as exc:  # noqa: BLE001 - network failures vary widely
        return False, f"{url} failed: {exc}"
    if expected is not None:
        wanted = int(expected)
        if code != wanted:
            return False, f"{url} returned {code}, expected {wanted}"
        return True, f"{url} returned {code}"
    if not 200 <= code < 300:
        return False, f"{url} returned {code}, expected a 2xx status"
    return True, f"{url} returned {code}"


@check("tls")
def _check_tls(cfg: Config, spec: dict[str, Any]) -> tuple[bool, str]:
    """Complete a TLS handshake and verify the certificate chain."""
    host = str(spec.get("host", ""))
    port = int(spec.get("port", 443))
    server_hostname = str(spec.get("server_hostname") or host)
    if not host:
        return False, "missing host"
    context = ssl.create_default_context()
    try:
        with (
            socket.create_connection((host, port), timeout=float(spec.get("timeout", 8.0))) as sock,
            context.wrap_socket(sock, server_hostname=server_hostname) as tls,
        ):
            cert = tls.getpeercert() or {}
            issuer = ""
            for part in cert.get("issuer", ()) or ():
                if isinstance(part, tuple) and len(part) == 2:
                    key, value = part
                    if key == "organizationName":
                        issuer = str(value)
            return True, f"{server_hostname}:{port} tls ok, issuer={issuer or '?'}"
    except Exception as exc:  # noqa: BLE001 - ssl raises many types
        return False, f"{server_hostname}:{port} tls failed: {exc}"


def _issuer_name(cert: Any) -> str:
    """Return the organisation name from a parsed certificate, if present."""
    if not isinstance(cert, dict):
        return "?"
    issuer = cert.get("issuer") or ()
    for entry in issuer:
        for key, value in entry:
            if key == "organizationName" and isinstance(value, str):
                return value
    return "?"


def _resolve_via(name: str, server: str, timeout: float) -> list[str]:
    """Resolve a name against a specific DNS server, over UDP.

    Only A records are read, which is all the toolkit needs: a check asks
    "does this server resolve this name", not "give me every record type".
    """
    import random
    import struct

    tid = random.randint(0, 65535)
    qname = b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + b"\x00"
    message = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0) + qname + struct.pack(">HH", 1, 1)
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(message, (server, 53))
        data, _ = sock.recvfrom(4096)
    finally:
        sock.close()

    answers: list[str] = []
    if len(data) < 12:
        return answers
    counts = struct.unpack(">HHHHHH", data[:12])
    question_count, answer_count = counts[2], counts[3]
    offset = 12

    # Skip the question section: name, type, class.
    for _ in range(question_count):
        offset = _skip_name(data, offset)
        offset += 4
    if offset > len(data):
        return answers

    for _ in range(answer_count):
        if offset >= len(data):
            break
        offset = _skip_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, _rclass, _ttl, rdlength = struct.unpack(">HHIH", data[offset : offset + 10])
        offset += 10
        rdata = data[offset : offset + rdlength]
        offset += rdlength
        if rtype == 1 and rdlength == 4:
            answers.append(socket.inet_ntoa(rdata))
    return answers


def _skip_name(data: bytes, offset: int) -> int:
    """Return the offset just past the name at ``offset``.

    A name is a sequence of length-prefixed labels. A compression pointer
    (the high two bits set) stands in for a whole name and is two bytes
    long; it is skipped rather than followed, which is enough here because
    only the record *after* the name is of interest.
    """
    while offset < len(data):
        length = data[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        if length == 0:
            return offset + 1
        offset += length + 1
    return offset


def run_check(cfg: Config, name: str) -> int:
    """Run one named check."""
    spec = cfg.checks().get(name)
    if not isinstance(spec, dict):
        print(f"unknown check: {name}")
        available = ", ".join(sorted(cfg.checks())) or "none"
        print(f"  known checks: {available}")
        append(
            cfg,
            Record(
                command="check",
                target=name,
                action="none",
                status="refused",
                detail={"reason": "unknown check", "known": available},
            ),
        )
        return 2

    kind = str(spec.get("type", "tcp"))
    impl = CHECKS.get(kind)
    if impl is None:
        print(f"unknown check type: {kind}")
        known = ", ".join(sorted(CHECKS))
        print(f"  known types: {known}")
        append(
            cfg,
            Record(
                command="check",
                target=name,
                action="none",
                status="refused",
                detail={"reason": "unknown check type", "type": kind, "known": known},
            ),
        )
        return 2

    correlation = new_correlation_id()
    try:
        resolved = resolve_refs(cfg, spec)
    except SecretError as exc:
        print(f"  [FAIL] {name}: {exc}")
        append(
            cfg,
            Record(
                command="check",
                target=name,
                action="read",
                status="fail",
                detail={"type": kind, "message": str(exc)},
                correlation_id=correlation,
            ),
        )
        return 2

    ok, message = impl(cfg, resolved)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {message}")
    append(
        cfg,
        Record(
            command="check",
            target=name,
            action="read",
            status="ok" if ok else "fail",
            detail={"type": kind, "message": message},
            correlation_id=correlation,
        ),
    )
    return 0 if ok else 1
