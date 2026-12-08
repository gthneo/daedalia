"""Configuration loading, validation, and secret separation.

The whole point of Daedalia: program code never carries environment specifics.
Everything environment-specific arrives through :class:`Config`.

The configuration directory holds several YAML files. Each file owns a set of
top-level sections:

===================  ==========================================
file                 sections
===================  ==========================================
``network.yaml``     ``version``, ``sites``, ``dialers``, ...
``checks.yaml``      ``checks``
``actions.yaml``     ``actions``
``secrets.yaml``     (never merged; read only through ``secret``)
===================  ==========================================

:class:`Config` exposes the merged view in :attr:`Config.data` because that is
what most commands want, while :meth:`Config.save_section` writes a section
back to the file that owns it. Without that split, saving a check would dump
every check into ``network.yaml`` and the directory would slowly stop meaning
anything.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

#: Configuration schema version understood by this build.
CURRENT_VERSION = 1

#: Files that live inside a configuration directory.
CONFIG_FILES = ("network.yaml", "checks.yaml", "actions.yaml")
SECRET_FILE = "secrets.yaml"

#: File that owns sections not claimed by a more specific rule.
DEFAULT_FILE = "network.yaml"

#: Sections that live in their own file rather than in ``network.yaml``.
SECTION_FILES = {"checks": "checks.yaml", "actions": "actions.yaml"}

#: ``${secret:key}`` and ``${env:NAME}`` references.
SECRET_REF = re.compile(r"^\$\{secret:([A-Za-z0-9_][A-Za-z0-9_.\-]*)\}$")
ENV_REF = re.compile(r"^\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}$")


class ConfigError(Exception):
    """Raised when configuration is missing, malformed, or inconsistent."""


class SecretError(ConfigError):
    """Raised when a secret reference cannot be resolved."""


def default_config_dir() -> Path:
    """Return the directory Daedalia uses when the caller does not pick one.

    Honours ``DAEDALIA_CONFIG_DIR`` first, then ``XDG_CONFIG_HOME``, then the
    platform convention. Keeping this in one place means every command agrees
    on where state lives.
    """
    env = os.environ.get("DAEDALIA_CONFIG_DIR")
    if env:
        return Path(env).expanduser().resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser().resolve() / "daedalia"
    return Path.home() / ".config" / "daedalia"


@dataclass
class Config:
    """A loaded configuration directory.

    Attributes are kept as plain nested dicts rather than typed models on
    purpose: the tool must round-trip a configuration file that a human edited
    by hand, preserving comments is impossible with YAML round-tripping but
    preserving *unknown keys* is achievable and matters for forward
    compatibility.
    """

    root: Path
    data: dict[str, Any] = field(default_factory=dict)
    secrets: dict[str, Any] = field(default_factory=dict)
    #: Raw content of every file that was read, keyed by file name.
    files: dict[str, dict[str, Any]] = field(default_factory=dict)

    # -- accessors -------------------------------------------------------
    def get(self, *path: str, default: Any = None) -> Any:
        """Fetch a nested value by path, returning ``default`` when absent.

        ``cfg.get("sites", "gateway", "address")`` reads
        ``data["sites"]["gateway"]["address"]``.
        """
        node: Any = self.data
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def secret(self, *path: str, default: Any = None) -> Any:
        """Fetch a value from the secrets file."""
        node: Any = self.secrets
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def has_secret(self, *path: str) -> bool:
        """Return True when the secrets file defines this path."""
        sentinel = object()
        return self.secret(*path, default=sentinel) is not sentinel

    @property
    def version(self) -> int:
        value = self.data.get("version", CURRENT_VERSION)
        try:
            return int(value)
        except (TypeError, ValueError):
            return CURRENT_VERSION

    def sites(self) -> dict[str, Any]:
        sites = self.data.get("sites")
        return sites if isinstance(sites, dict) else {}

    def dialers(self) -> dict[str, Any]:
        dialers = self.data.get("dialers")
        return dialers if isinstance(dialers, dict) else {}

    def resolvers(self) -> dict[str, Any]:
        """Named DNS resolvers discovered on this host."""
        resolvers = self.data.get("resolvers")
        return resolvers if isinstance(resolvers, dict) else {}

    def checks(self) -> dict[str, Any]:
        checks = self.data.get("checks")
        return checks if isinstance(checks, dict) else {}

    def actions(self) -> dict[str, Any]:
        actions = self.data.get("actions")
        return actions if isinstance(actions, dict) else {}

    # -- saving ----------------------------------------------------------
    def section_file(self, section: str) -> str:
        """Return the file that owns ``section``."""
        return SECTION_FILES.get(section, DEFAULT_FILE)

    def save_section(self, section: str, payload: Any = None) -> Path:
        """Write one top-level section into the file that owns it.

        Other keys already present in that file are preserved: the tool edits
        one section at a time and must not drop what a human put there.
        """
        filename = self.section_file(section)
        existing = _read_yaml(self.root / filename)
        if payload is None:
            payload = self.data.get(section)
        existing[section] = payload if payload is not None else {}
        return save(self, filename, existing)

    def save_network(self, extra: dict[str, Any] | None = None) -> Path:
        """Write the network-owned portion of the configuration."""
        payload: dict[str, Any] = {
            key: value
            for key, value in self.data.items()
            if self.section_file(key) == DEFAULT_FILE
        }
        if extra:
            payload.update(extra)
        return save(self, DEFAULT_FILE, payload)

    def ensure_version(self) -> None:
        """Make sure the configuration declares a version.

        A configuration without a version cannot be migrated, so discovery
        fills it in rather than leaving a file that cannot be reasoned about.
        """
        if "version" not in self.data:
            self.data = {"version": CURRENT_VERSION, **self.data}


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    try:
        loaded = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"malformed YAML in {path}: {exc}") from exc
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return loaded


def load(config_dir: Path | str | None = None) -> Config:
    """Load a configuration directory.

    A missing directory is not an error: it yields an empty configuration so
    that ``daedalia init`` and ``daedalia discover`` can operate on a fresh
    machine.
    """
    root = Path(config_dir).expanduser().resolve() if config_dir else default_config_dir()
    data: dict[str, Any] = {}
    files: dict[str, dict[str, Any]] = {}
    for name in CONFIG_FILES:
        part = _read_yaml(root / name)
        files[name] = part
        if part:
            # Later files may extend earlier ones; merge shallowly per top key.
            for key, value in part.items():
                if isinstance(value, dict) and isinstance(data.get(key), dict):
                    data[key] = {**data[key], **value}
                else:
                    data[key] = value
    secrets = _read_yaml(root / SECRET_FILE)
    cfg = Config(root=root, data=data, secrets=secrets, files=files)
    if cfg.version > CURRENT_VERSION:
        raise ConfigError(
            f"configuration version {cfg.version} is newer than supported "
            f"version {CURRENT_VERSION}; upgrade daedalia"
        )
    return cfg


def save(cfg: Config, filename: str, payload: dict[str, Any]) -> Path:
    """Write one YAML file into the configuration directory.

    Writes UTF-8 without a BOM, because a BOM breaks some YAML readers and
    adds noise to diffs.
    """
    cfg.root.mkdir(parents=True, exist_ok=True)
    target = cfg.root / filename
    text = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True, default_flow_style=False)
    target.write_text(text, encoding="utf-8", newline="\n")
    return target


# -- secret references ----------------------------------------------------
def is_secret_ref(value: Any) -> bool:
    """Return True when ``value`` is a ``${secret:...}`` reference."""
    return isinstance(value, str) and SECRET_REF.match(value) is not None


def is_env_ref(value: Any) -> bool:
    """Return True when ``value`` is a ``${env:...}`` reference."""
    return isinstance(value, str) and ENV_REF.match(value) is not None


def resolve_refs(cfg: Config, node: Any) -> Any:
    """Replace ``${secret:key}`` and ``${env:NAME}`` references in ``node``.

    Works on nested dicts and lists so a check can carry a whole header map
    with one secret inside it. A reference may stand alone or sit inside a
    larger string (``"Bearer ${secret:api_key}"``).

    A reference that cannot be resolved is an error, not an empty string:
    silently substituting a blank credential would turn a configuration error
    into a mysterious runtime failure.
    """
    if isinstance(node, str):
        return _resolve_string(cfg, node)
    if isinstance(node, dict):
        return {key: resolve_refs(cfg, value) for key, value in node.items()}
    if isinstance(node, list):
        return [resolve_refs(cfg, value) for value in node]
    return node


def _resolve_string(cfg: Config, value: str) -> Any:
    """Resolve every reference inside one string."""
    whole = SECRET_REF.match(value) or ENV_REF.match(value)
    if whole:
        return _resolve_one(cfg, value, whole)
    if "${" not in value:
        return value
    # Embedded reference: rebuild the string around the resolved values.
    out: list[str] = []
    rest = value
    while "${" in rest:
        head, _, tail = rest.partition("${")
        out.append(head)
        body, _, rest = tail.partition("}")
        if not body:
            # Unterminated reference; leave it alone rather than guess.
            out.append("${" + body)
            break
        candidate = "${" + body + "}"
        match = SECRET_REF.match(candidate) or ENV_REF.match(candidate)
        if match is None:
            # Not a reference form we know; keep it verbatim.
            out.append(candidate)
            continue
        out.append(str(_resolve_one(cfg, candidate, match)))
    out.append(rest)
    return "".join(out)


def _resolve_one(cfg: Config, value: str, match: re.Match[str]) -> Any:
    """Resolve a single whole-string reference."""
    secret_match = SECRET_REF.match(value)
    if secret_match:
        key = secret_match.group(1)
        resolved = cfg.secret(*key.split("."))
        if resolved is None:
            raise SecretError(
                f"secret '{key}' is referenced but not defined in {SECRET_FILE}"
            )
        return resolved
    env_match = ENV_REF.match(value)
    if env_match:
        name = env_match.group(1)
        if name not in os.environ:
            raise SecretError(f"environment variable '{name}' is referenced but not set")
        return os.environ[name]
    return value
