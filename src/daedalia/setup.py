"""Interactive configuration bootstrap."""

from __future__ import annotations

from typing import Any

from daedalia.config import Config, save
from daedalia.evidence import Record, append

NETWORK_TEMPLATE: dict[str, Any] = {
    "version": 1,
    "sites": {},
    "dialers": {},
}

SECRET_TEMPLATE: dict[str, Any] = {
    "#": "Secrets live here and are never committed. Copy to secrets.yaml.",
}


def run_init(cfg: Config, interactive: bool = True) -> int:
    """Create a configuration skeleton, asking the operator what to call things.

    The wizard asks for *names* and *roles*, never for raw addresses unless the
    operator wants to type them. That keeps the resulting file free of
    environment-specific guesses.
    """
    cfg.root.mkdir(parents=True, exist_ok=True)
    print(f"configuration directory: {cfg.root}")

    if "version" not in cfg.data:
        cfg.data = {**NETWORK_TEMPLATE, **cfg.data}

    if interactive:
        _ask_sites(cfg)
        _ask_dialers(cfg)

    target = save(cfg, "network.yaml", cfg.data)
    print(f"wrote {target}")

    secrets_path = cfg.root / "secrets.yaml"
    if not secrets_path.exists():
        save(cfg, "secrets.yaml", dict(SECRET_TEMPLATE))
        print(f"wrote {secrets_path}")

    append(cfg, Record(command="init", action="write", status="ok",
                       detail={"root": str(cfg.root)}))
    return 0


def _ask_sites(cfg: Config) -> None:
    print("\nsites (named machines you talk to)")
    while True:
        name = _prompt("  site name (blank to finish)", "")
        if not name:
            break
        role = _prompt(f"  role of '{name}' (e.g. gateway, server, workstation)", "host")
        entry = {"role": role}
        address = _prompt(f"  address for '{name}' (blank to let discovery find it)", "")
        if address:
            entry["address"] = address
        cfg.data.setdefault("sites", {})[name] = entry


def _ask_dialers(cfg: Config) -> None:
    print("\ndialers (egress endpoints)")
    while True:
        name = _prompt("  dialer name (blank to finish)", "")
        if not name:
            break
        entry: dict[str, Any] = {}
        address = _prompt(f"  address for '{name}'", "")
        if address:
            entry["address"] = address
        port = _prompt(f"  port for '{name}'", "")
        if port:
            try:
                entry["port"] = int(port)
            except ValueError:
                print("    (not a number, skipping)")
                continue
        cfg.data.setdefault("dialers", {})[name] = entry


def _prompt(text: str, default: str) -> str:
    try:
        answer = input(f"{text} [{default}]: ").strip()
    except EOFError:
        return default
    return answer or default
