"""Schema validation for the configuration directory.

Every file in the configuration directory has a shape, and an operator who
breaks that shape needs a message that says *where* and *what*. This module
turns raw YAML into a list of findings, each of which names:

* the file that holds the value,
* the key path inside that file,
* what was expected,
* what was actually found.

A check that names a site that does not exist is the classic failure, and it
is caught here rather than at run time.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from daedalia.config import (
    CONFIG_FILES,
    SECRET_FILE,
    SECTION_FILES,
    Config,
    is_secret_ref,
)

#: Severity levels a finding can carry.
ERROR = "error"
WARNING = "warning"


@dataclass
class Finding:
    """One problem found in the configuration."""

    file: str
    path: str
    expected: str
    found: str
    severity: str = ERROR
    hint: str = ""

    def message(self) -> str:
        """Render the finding as one actionable line."""
        text = f"{self.file}: {self.path}: expected {self.expected}, found {self.found}"
        if self.hint:
            text += f" ({self.hint})"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "path": self.path,
            "expected": self.expected,
            "found": self.found,
            "severity": self.severity,
            "hint": self.hint,
        }


@dataclass
class ValidationResult:
    """The outcome of validating a configuration directory."""

    findings: list[Finding] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == ERROR]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == WARNING]

    @property
    def ok(self) -> bool:
        """True when nothing blocks use of the configuration."""
        return not self.errors

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)

    def extend(self, findings: Iterable[Finding]) -> None:
        self.findings.extend(findings)

    def messages(self) -> list[str]:
        return [f.message() for f in self.findings]


#: The marker used instead of a credential value. It is fixed, so a reader
#: can recognise a redacted value without having to guess.
REDACTED = "<redacted>"


def _describe(value: Any) -> str:
    """Describe a value in a way a human can act on."""
    if value is None:
        return "nothing"
    if isinstance(value, str):
        if not value:
            return "an empty string"
        return f"'{value}'"
    if isinstance(value, (int, float, bool)):
        return repr(value)
    if isinstance(value, dict):
        return f"a mapping with {len(value)} key(s)"
    if isinstance(value, list):
        return f"a list with {len(value)} item(s)"
    return type(value).__name__


def _describe_secret(value: Any) -> str:
    """Describe a credential-shaped value without revealing it.

    A finding that quotes the value it is complaining about puts the secret
    into a log file, a terminal scrollback and a CI transcript. The finding
    only needs to say where the value is and what to do about it, so the
    value is replaced by a fixed marker.
    """
    return REDACTED


def _owner_file(section: str) -> str:
    return SECTION_FILES.get(section, "network.yaml")


# -- individual file validators ------------------------------------------
def validate_network(cfg: Config) -> list[Finding]:
    """Validate ``network.yaml``: version, sites, dialers, resolvers."""
    findings: list[Finding] = []
    file = "network.yaml"

    version = cfg.get("version")
    if version is None:
        findings.append(
            Finding(
                file,
                "version",
                "an integer version",
                "nothing",
                hint="run 'daedalia init' to create one",
            )
        )
    elif not isinstance(version, int) or isinstance(version, bool):
        findings.append(Finding(file, "version", "an integer version", _describe(version)))

    for name, spec in cfg.sites().items():
        findings.extend(_validate_site(file, name, spec))
    for name, spec in cfg.dialers().items():
        findings.extend(_validate_dialer(file, name, spec))
    for name, spec in cfg.resolvers().items():
        findings.extend(_validate_resolver(file, name, spec))
    return findings


def _validate_site(file: str, name: str, spec: Any) -> list[Finding]:
    findings: list[Finding] = []
    path = f"sites.{name}"
    if not isinstance(spec, dict):
        findings.append(Finding(file, path, "a mapping", _describe(spec)))
        return findings
    address = spec.get("address")
    if address is None:
        findings.append(
            Finding(
                file,
                f"{path}.address",
                "an address",
                "nothing",
                severity=WARNING,
                hint="discovery can fill this in",
            )
        )
    elif not isinstance(address, str):
        findings.append(Finding(file, f"{path}.address", "a string address", _describe(address)))
    ports = spec.get("ports")
    if ports is not None:
        if not isinstance(ports, dict):
            findings.append(
                Finding(file, f"{path}.ports", "a mapping of name to port", _describe(ports))
            )
        else:
            for port_name, port in ports.items():
                if not isinstance(port, int) or isinstance(port, bool):
                    findings.append(
                        Finding(
                            file, f"{path}.ports.{port_name}", "an integer port", _describe(port)
                        )
                    )
                elif not 1 <= int(port) <= 65535:
                    findings.append(
                        Finding(
                            file,
                            f"{path}.ports.{port_name}",
                            "a port between 1 and 65535",
                            str(port),
                        )
                    )
    return findings


def _validate_dialer(file: str, name: str, spec: Any) -> list[Finding]:
    findings: list[Finding] = []
    path = f"dialers.{name}"
    if not isinstance(spec, dict):
        findings.append(Finding(file, path, "a mapping", _describe(spec)))
        return findings
    if not isinstance(spec.get("address"), str):
        findings.append(
            Finding(file, f"{path}.address", "a string address", _describe(spec.get("address")))
        )
    port = spec.get("port")
    if port is not None and (not isinstance(port, int) or isinstance(port, bool)):
        findings.append(Finding(file, f"{path}.port", "an integer port", _describe(port)))
    return findings


def _validate_resolver(file: str, name: str, spec: Any) -> list[Finding]:
    findings: list[Finding] = []
    path = f"resolvers.{name}"
    if not isinstance(spec, dict):
        findings.append(Finding(file, path, "a mapping", _describe(spec)))
        return findings
    if not isinstance(spec.get("address"), str):
        findings.append(
            Finding(file, f"{path}.address", "a string address", _describe(spec.get("address")))
        )
    return findings


#: Check types this build understands, and the keys each one needs.
CHECK_REQUIRED: dict[str, tuple[str, ...]] = {
    "tcp": ("address", "port"),
    "dns": ("name",),
    "http": ("url",),
    "tls": ("host",),
}

#: Action types this build understands, and the keys each one needs.
ACTION_REQUIRED: dict[str, tuple[str, ...]] = {
    "command": ("argv",),
    "copy": ("src", "dst"),
}


def validate_checks(cfg: Config) -> list[Finding]:
    """Validate ``checks.yaml``."""
    findings: list[Finding] = []
    file = "checks.yaml"
    checks = cfg.checks()
    if not checks:
        return findings
    known_sites = set(cfg.sites())
    known_dialers = set(cfg.dialers())
    for name, spec in checks.items():
        path = f"checks.{name}"
        if not isinstance(spec, dict):
            findings.append(Finding(file, path, "a mapping", _describe(spec)))
            continue
        kind = spec.get("type")
        if kind is None:
            findings.append(
                Finding(
                    file,
                    f"{path}.type",
                    "one of " + ", ".join(sorted(CHECK_REQUIRED)),
                    "nothing",
                    hint="every check declares what it asks",
                )
            )
            continue
        kind = str(kind)
        if kind not in CHECK_REQUIRED:
            findings.append(
                Finding(
                    file,
                    f"{path}.type",
                    "one of " + ", ".join(sorted(CHECK_REQUIRED)),
                    _describe(kind),
                    hint="unknown check type",
                )
            )
            continue
        for required in CHECK_REQUIRED[kind]:
            if spec.get(required) is None:
                findings.append(
                    Finding(file, f"{path}.{required}", f"a value for type '{kind}'", "nothing")
                )
        findings.extend(_validate_references(cfg, file, path, spec, known_sites, known_dialers))
    return findings


def validate_actions(cfg: Config) -> list[Finding]:
    """Validate ``actions.yaml``."""
    findings: list[Finding] = []
    file = "actions.yaml"
    actions = cfg.actions()
    if not actions:
        return findings
    known_sites = set(cfg.sites())
    known_dialers = set(cfg.dialers())
    for name, spec in actions.items():
        path = f"actions.{name}"
        if not isinstance(spec, dict):
            findings.append(Finding(file, path, "a mapping", _describe(spec)))
            continue
        kind = spec.get("type")
        if kind is None:
            findings.append(
                Finding(
                    file, f"{path}.type", "one of " + ", ".join(sorted(ACTION_REQUIRED)), "nothing"
                )
            )
            continue
        kind = str(kind)
        if kind not in ACTION_REQUIRED:
            findings.append(
                Finding(
                    file,
                    f"{path}.type",
                    "one of " + ", ".join(sorted(ACTION_REQUIRED)),
                    _describe(kind),
                    hint="unknown action type",
                )
            )
            continue
        for required in ACTION_REQUIRED[kind]:
            if spec.get(required) is None:
                findings.append(
                    Finding(file, f"{path}.{required}", f"a value for type '{kind}'", "nothing")
                )
        if kind == "command":
            argv = spec.get("argv")
            if isinstance(argv, list) and argv and not all(isinstance(a, str) for a in argv):
                findings.append(Finding(file, f"{path}.argv", "a list of strings", _describe(argv)))
        findings.extend(_validate_references(cfg, file, path, spec, known_sites, known_dialers))
    return findings


def _validate_references(
    cfg: Config,
    file: str,
    path: str,
    spec: dict[str, Any],
    known_sites: set[str],
    known_dialers: set[str],
) -> list[Finding]:
    """Check that referenced sites and dialers exist.

    A check that points at ``sites.gateway`` when no such site is configured
    is a configuration error, not a runtime surprise.
    """
    findings: list[Finding] = []
    site = spec.get("site")
    if site is not None and str(site) not in known_sites:
        findings.append(
            Finding(
                file,
                f"{path}.site",
                f"a site that exists (known: {', '.join(sorted(known_sites)) or 'none'})",
                _describe(site),
                hint="the referenced site is not configured",
            )
        )
    dialer = spec.get("dialer")
    if dialer is not None and str(dialer) not in known_dialers:
        findings.append(
            Finding(
                file,
                f"{path}.dialer",
                f"a dialer that exists (known: {', '.join(sorted(known_dialers)) or 'none'})",
                _describe(dialer),
                hint="the referenced dialer is not configured",
            )
        )
    server = spec.get("server")
    if isinstance(server, str) and is_secret_ref(server):
        key = server[len("${secret:") : -1]
        if not cfg.has_secret(*key.split(".")):
            findings.append(
                Finding(
                    file,
                    f"{path}.server",
                    f"a secret defined in {SECRET_FILE} (key '{key}')",
                    "a reference to it",
                    hint="the referenced secret is missing",
                )
            )
    return findings


def validate_secrets(cfg: Config) -> list[Finding]:
    """Check that the secrets file holds only secret-shaped entries.

    A secret that lives in ``network.yaml`` is a leak; a secret that lives in
    ``secrets.yaml`` under a name that looks like a normal setting is a leak
    waiting to happen.
    """
    findings: list[Finding] = []
    file = SECRET_FILE
    for key, value in cfg.secrets.items():
        if key.startswith("#"):
            continue
        if isinstance(value, (dict, list)):
            findings.append(Finding(file, key, "a scalar secret value", _describe(value)))
    return findings


def validate(cfg: Config) -> ValidationResult:
    """Validate the whole configuration directory."""
    result = ValidationResult()
    result.extend(validate_network(cfg))
    result.extend(validate_checks(cfg))
    result.extend(validate_actions(cfg))
    result.extend(validate_secrets(cfg))
    result.extend(_validate_secret_leaks(cfg))
    return result


#: Keys whose names look like credentials.
SECRET_KEY_HINTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "credential",
)


def _validate_secret_leaks(cfg: Config) -> list[Finding]:
    """Find credential-shaped values stored outside ``secrets.yaml``."""
    findings: list[Finding] = []
    for filename, payload in cfg.files.items():
        if filename == SECRET_FILE:
            continue
        for path, value in _walk(payload, ""):
            key = path.rsplit(".", 1)[-1].lower()
            if not any(hint in key for hint in SECRET_KEY_HINTS):
                continue
            if isinstance(value, str) and value.startswith("${"):
                continue
            if isinstance(value, (dict, list)):
                continue
            findings.append(
                Finding(
                    filename,
                    path,
                    "no credential; reference ${secret:...} instead",
                    _describe_secret(value),
                    severity=WARNING,
                    hint="this value looks like a credential",
                )
            )
    return findings


def _walk(node: Any, prefix: str) -> Iterable[tuple[str, Any]]:
    """Yield ``(path, value)`` for every scalar in a nested structure.

    The path is relative to the file it lives in: the file is named in the
    finding's ``file`` field, so repeating it in the path would only make the
    message longer.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _walk(value, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{prefix}[{index}]")
    else:
        yield prefix, node


def check_files_present(cfg: Config) -> list[Finding]:
    """Report configuration files that are absent.

    Missing files are not fatal: a fresh machine has none of them. They are
    warnings, so ``doctor`` can nudge without blocking.
    """
    findings: list[Finding] = []
    for name in CONFIG_FILES:
        if not (cfg.root / name).exists():
            findings.append(
                Finding(
                    name,
                    name,
                    "an existing file",
                    "no such file",
                    severity=WARNING,
                    hint="run 'daedalia init' to create it",
                )
            )
    return findings


__all__ = [
    "ACTION_REQUIRED",
    "CHECK_REQUIRED",
    "ERROR",
    "Finding",
    "REDACTED",
    "ValidationResult",
    "WARNING",
    "check_files_present",
    "validate",
    "validate_actions",
    "validate_checks",
    "validate_network",
    "validate_secrets",
]
