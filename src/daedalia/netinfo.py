"""Low-level network introspection.

Everything in this module is a *read* of the local machine. Nothing here
mutates anything, and nothing here decides anything: the results are raw
observations that :mod:`daedalia.discover` turns into proposals for a human
to accept or reject.

Only the standard library is used. Platform differences are handled by
branching on :data:`sys.platform` inside each function, so the caller never
has to care which operating system it is on.
"""

from __future__ import annotations

import re
import socket
import struct
import subprocess
import sys
from dataclasses import dataclass

#: Ports that are worth naming when they show up listening.
KNOWN_SERVICES: dict[int, str] = {
    21: "ftp",
    22: "ssh",
    23: "telnet",
    25: "smtp",
    53: "dns",
    80: "http",
    110: "pop3",
    111: "sunrpc",
    123: "ntp",
    135: "msrpc",
    139: "netbios",
    143: "imap",
    389: "ldap",
    443: "https",
    445: "smb",
    465: "smtps",
    587: "submission",
    636: "ldaps",
    993: "imaps",
    995: "pop3s",
    1433: "mssql",
    1521: "oracle",
    3306: "mysql",
    3389: "rdp",
    5432: "postgres",
    5672: "amqp",
    6379: "redis",
    8080: "http-alt",
    8443: "https-alt",
    9090: "api",
    9200: "elasticsearch",
    27017: "mongodb",
}

#: Port ranges that are dynamic and therefore never interesting to name.
DYNAMIC_RANGES = ((32768, 60999), (49152, 65535))


@dataclass
class Interface:
    """One local network interface with an IPv4 address."""

    name: str
    address: str
    prefix: int = 0
    source: str = ""


@dataclass
class ListeningPort:
    """A TCP port in LISTEN state on the local host."""

    address: str
    port: int
    loopback: bool = False
    source: str = ""


def _run(argv: list[str], timeout: float = 8.0) -> str | None:
    """Run a read-only command and return its stdout, or None on failure.

    The child's stdout is decoded as UTF-8 when it looks like UTF-8 and as
    the console code page otherwise. A Windows console running code page 936
    turns a non-ASCII interface name into mojibake; the fallback keeps the
    output usable rather than dropping the record.
    """
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return _decode(proc.stdout)


def _decode(raw: bytes) -> str | None:
    """Decode child output, preferring UTF-8 over the console code page."""
    if not raw:
        return None
    for encoding in ("utf-8", "gbk", "cp1252"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        # Windows tools emit CRLF; normalise it so a line is a line.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return text.strip() or None
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return text.strip() or None


# -- interfaces -----------------------------------------------------------
def _windows_interfaces() -> list[Interface]:
    """Read IPv4 addresses from ``Get-NetIPAddress``.

    The interface *index* is read as well as the alias: the alias may be
    non-ASCII and therefore garbled by a non-UTF-8 console, while the index
    is always a number. The index is used to match the default route.
    """
    out = _run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { "
            '"$($_.InterfaceIndex)|$($_.IPAddress)|$($_.PrefixLength)" }',
        ]
    )
    if not out:
        return []
    found: list[Interface] = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2 or not parts[1]:
            continue
        try:
            prefix = int(parts[2]) if len(parts) > 2 and parts[2] else 0
        except ValueError:
            prefix = 0
        found.append(
            Interface(name=parts[0], address=parts[1], prefix=prefix, source="Get-NetIPAddress")
        )
    return found


def _linux_interfaces() -> list[Interface]:
    """Read IPv4 addresses through the ``SIOCGIFADDR`` ioctl."""
    try:
        import fcntl  # noqa: PLC0415 - POSIX only
    except ImportError:  # pragma: no cover - non-POSIX
        return []
    found: list[Interface] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:  # pragma: no cover - no socket support
        return []
    try:
        for _, name in socket.if_nameindex():
            packed = struct.pack("256s", name.encode("utf-8")[:15])
            for request, prefix_len in ((0x8915, 0), (0x891B, 0)):
                try:
                    raw = fcntl.ioctl(sock.fileno(), request, packed)  # type: ignore[attr-defined]
                except OSError:
                    continue
                if request == 0x8915:
                    address = socket.inet_ntoa(raw[20:24])
                    found.append(
                        Interface(
                            name=name,
                            address=address,
                            prefix=prefix_len,
                            source="ioctl SIOCGIFADDR",
                        )
                    )
                else:
                    mask = socket.inet_ntoa(raw[20:24])
                    prefix_len = _prefix_from_mask(mask)
                    for item in found:
                        if item.name == name:
                            item.prefix = prefix_len
    finally:
        sock.close()
    return found


def _prefix_from_mask(mask: str) -> int:
    try:
        packed = struct.unpack(">I", socket.inet_aton(mask))[0]
    except OSError:  # pragma: no cover - malformed mask
        return 0
    bits = f"{packed:032b}"
    return len(bits) - len(bits.rstrip("0"))


def _macos_interfaces() -> list[Interface]:
    out = _run(["ifconfig", "-a"])
    if not out:
        return []
    found: list[Interface] = []
    name = ""
    for line in out.splitlines():
        stripped = line.strip()
        if stripped and not line.startswith(" ") and ":" in stripped:
            name = stripped.split(":", 1)[0]
        match = re.search(r"inet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", stripped)
        if match and name:
            prefix = 0
            prefix_match = re.search(r"prefixlen (\d+)", stripped) or re.search(
                r"netmask (\S+)", stripped
            )
            if prefix_match:
                if prefix_match.group(1).isdigit():
                    prefix = int(prefix_match.group(1))
                else:
                    prefix = _prefix_from_mask(prefix_match.group(1))
            found.append(
                Interface(name=name, address=match.group(1), prefix=prefix, source="ifconfig")
            )
    return found


def _socket_interfaces() -> list[Interface]:
    """Fallback: ask the resolver which addresses belong to this host."""
    found: list[Interface] = []
    try:
        hostname = socket.gethostname()
        infos = socket.getaddrinfo(hostname, None, socket.AF_INET)
    except OSError:
        return found
    seen: set[str] = set()
    for info in infos:
        address = str(info[4][0])
        if address in seen:
            continue
        seen.add(address)
        found.append(Interface(name="hostname", address=address, source="getaddrinfo"))
    return found


def interfaces() -> list[Interface]:
    """Return the local interfaces that carry an IPv4 address."""
    found: list[Interface] = []
    if sys.platform.startswith("linux"):
        found = _linux_interfaces()
    elif sys.platform == "darwin":
        found = _macos_interfaces()
    elif _is_windows():
        found = _windows_interfaces()
    if not found:
        found = _socket_interfaces()
    return [item for item in found if not item.address.startswith("127.")]


def all_interfaces() -> list[Interface]:
    """Return every interface, including loopback ones."""
    if sys.platform.startswith("linux"):
        found = _linux_interfaces()
    elif sys.platform == "darwin":
        found = _macos_interfaces()
    elif _is_windows():
        found = _windows_interfaces()
    else:
        found = []
    if not found:
        found = _socket_interfaces()
    return found


def _is_windows() -> bool:
    """Return True when running on Windows."""
    return sys.platform.startswith("win")


# -- default gateway ------------------------------------------------------
def _linux_gateway() -> tuple[str | None, str | None]:
    """Read the default route from ``/proc/net/route``."""
    try:
        with open("/proc/net/route", encoding="utf-8") as handle:
            lines = handle.readlines()[1:]
    except OSError:
        return None, None
    best: tuple[int, str, str] | None = None
    for line in lines:
        parts = line.split()
        if len(parts) < 4 or parts[1] != "00000000":
            continue
        raw = parts[2]
        try:
            octets = [int(raw[i : i + 2], 16) for i in (6, 4, 2, 0)]
        except ValueError:
            continue
        address = ".".join(str(o) for o in octets)
        metric = int(parts[6]) if len(parts) > 6 and parts[6].isdigit() else 0
        candidate = (metric, address, parts[0])
        if best is None or candidate[0] < best[0]:
            best = candidate
    if best is None:
        return None, None
    return best[1], best[2]


def _windows_gateway() -> tuple[str | None, str | None]:
    """Read the default route from ``Get-NetRoute``.

    The interface *index* is returned rather than the alias: the alias may
    be non-ASCII and therefore garbled by a non-UTF-8 console.
    """
    out = _run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-NetRoute -DestinationPrefix '0.0.0.0/0' | "
            "Sort-Object RouteMetric | Select-Object -First 1 | "
            'ForEach-Object { "$($_.NextHop)|$($_.InterfaceIndex)" }',
        ]
    )
    if not out:
        return None, None
    parts = [p.strip() for p in out.splitlines()[0].split("|")]
    gateway = parts[0] if parts and parts[0] else None
    iface = parts[1] if len(parts) > 1 and parts[1] else None
    return gateway, iface


def _macos_gateway() -> tuple[str | None, str | None]:
    out = _run(["route", "-n", "get", "default"])
    if not out:
        return None, None
    gateway = None
    iface = None
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.startswith("gateway:"):
            gateway = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("interface:"):
            iface = stripped.split(":", 1)[1].strip()
    return gateway, iface


def default_gateway() -> tuple[str | None, str | None]:
    """Return the default gateway address and the interface that owns it."""
    if sys.platform.startswith("linux"):
        return _linux_gateway()
    if sys.platform == "darwin":
        return _macos_gateway()
    if _is_windows():
        return _windows_gateway()
    return None, None


# -- DNS servers ----------------------------------------------------------
def _resolv_conf_servers() -> list[str]:
    servers: list[str] = []
    try:
        with open("/etc/resolv.conf", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped.startswith("nameserver"):
                    parts = stripped.split()
                    if len(parts) > 1 and parts[1] not in servers:
                        servers.append(parts[1])
    except OSError:
        return servers
    return servers


def _windows_dns_servers() -> list[str]:
    out = _run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-DnsClientServerAddress -AddressFamily IPv4 | "
            "ForEach-Object { \"$($_.InterfaceIndex)|$($_.ServerAddresses -join ',')\" }",
        ]
    )
    if not out:
        return []
    servers: list[str] = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split("|", 1)]
        if len(parts) != 2:
            continue
        for address in parts[1].split(","):
            address = address.strip()
            if address and address not in servers:
                servers.append(address)
    return servers


def dns_servers() -> list[str]:
    """Return the DNS servers this machine is configured to use."""
    if _is_windows():
        found = _windows_dns_servers()
        if found:
            return found
    return _resolv_conf_servers()


# -- listening ports ------------------------------------------------------
def _parse_proc_listening(text: str, source: str) -> list[ListeningPort]:
    found: list[ListeningPort] = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        if parts[3] != "0A":  # TCP_LISTEN
            continue
        local = parts[1]
        if ":" not in local:
            continue
        hex_addr, hex_port = local.split(":", 1)
        try:
            port = int(hex_port, 16)
        except ValueError:
            continue
        try:
            packed = bytes.fromhex(hex_addr)
        except ValueError:
            continue
        address = socket.inet_ntoa(packed[::-1]) if len(packed) == 4 else "::"
        found.append(
            ListeningPort(
                address=address,
                port=port,
                loopback=address.startswith("127.") or address == "::",
                source=source,
            )
        )
    return found


def _linux_listening() -> list[ListeningPort]:
    found: list[ListeningPort] = []
    for name, source in (("/proc/net/tcp", "/proc/net/tcp"), ("/proc/net/tcp6", "/proc/net/tcp6")):
        try:
            with open(name, encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            continue
        found.extend(_parse_proc_listening(text, source))
    return found


def _windows_listening() -> list[ListeningPort]:
    out = _run(["netstat", "-ano", "-p", "TCP"])
    if not out:
        return []
    found: list[ListeningPort] = []
    for line in out.splitlines():
        if "LISTENING" not in line.upper():
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        local = parts[1]
        if ":" not in local:
            continue
        host, _, port_text = local.rpartition(":")
        try:
            port = int(port_text)
        except ValueError:
            continue
        host = host.strip("[]")
        found.append(
            ListeningPort(
                address=host,
                port=port,
                loopback=host.startswith("127.") or host in ("::", "0.0.0.0", ""),
                source="netstat -ano -p TCP",
            )
        )
    return found


def _macos_listening() -> list[ListeningPort]:
    out = _run(["netstat", "-an", "-p", "tcp"])
    if not out:
        return []
    found: list[ListeningPort] = []
    for line in out.splitlines():
        if "LISTEN" not in line.upper():
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        if "." not in local:
            continue
        host, _, port_text = local.rpartition(".")
        try:
            port = int(port_text)
        except ValueError:
            continue
        found.append(
            ListeningPort(
                address=host,
                port=port,
                loopback=host.startswith("127.") or host == "::1",
                source="netstat -an -p tcp",
            )
        )
    return found


def listening_ports() -> list[ListeningPort]:
    """Return the TCP ports in LISTEN state on the local host."""
    if sys.platform.startswith("linux"):
        found = _linux_listening()
    elif sys.platform == "darwin":
        found = _macos_listening()
    elif _is_windows():
        found = _windows_listening()
    else:  # pragma: no cover - unsupported platform
        found = []
    return found


def is_dynamic_port(port: int) -> bool:
    """Return True when a port is in a dynamic range and not worth naming."""
    return any(low <= port <= high for low, high in DYNAMIC_RANGES)


def service_name(port: int) -> str | None:
    """Return a service name for a port, or None when there is no good name."""
    if port in KNOWN_SERVICES:
        return KNOWN_SERVICES[port]
    return None


# -- probing --------------------------------------------------------------
def probe_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
    """Return True when a TCP connection to ``host:port`` succeeds."""
    if not host or not port:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


__all__ = [
    "DYNAMIC_RANGES",
    "Interface",
    "KNOWN_SERVICES",
    "ListeningPort",
    "all_interfaces",
    "default_gateway",
    "dns_servers",
    "interfaces",
    "is_dynamic_port",
    "listening_ports",
    "probe_tcp",
    "service_name",
]
