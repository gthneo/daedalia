"""Configuration loading, validation, and secret separation.

The whole point of Daedalia: program code never carries environment specifics.
Everything environment-specific arrives through :class:`Config`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

#: Configuration schema version understood by this build.
CURRENT_VERSION = 1

#: Files that live inside a configuration directory.
CONFIG_FILES = ("network.yaml", "checks.yaml", "actions.yaml")
SECRET_FILE = "secrets.yaml"


class ConfigError(Exception):
    """Raised when configuration is missing, malformed, or inconsistent."""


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

    def checks(self) -> dict[str, Any]:
        checks = self.data.get("checks")
        return checks if isinstance(checks, dict) else {}

    def actions(self) -> dict[str, Any]:
        actions = self.data.get("actions")
        return actions if isinstance(actions, dict) else {}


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
    for name in CONFIG_FILES:
        part = _read_yaml(root / name)
        if part:
            # Later files may extend earlier ones; merge shallowly per top key.
            for key, value in part.items():
                if isinstance(value, dict) and isinstance(data.get(key), dict):
                    data[key] = {**data[key], **value}
                else:
                    data[key] = value
    secrets = _read_yaml(root / SECRET_FILE)
    cfg = Config(root=root, data=data, secrets=secrets)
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
