"""Interactive configuration bootstrap.

The wizard asks for *names* and *roles*, never for raw addresses unless the
operator wants to type them. That keeps the resulting file free of
environment-specific guesses: discovery fills the addresses in later, and the
operator confirms each one.

``init`` writes configuration files, so it writes them as a journalled
transaction: the original bytes of every file it touches are stored and
``daedalia rollback`` puts them back. A file it does not own is never
rewritten, and running the wizard twice does not churn the directory.
"""

from __future__ import annotations

from typing import Any

from daedalia import rollback, transaction
from daedalia.config import Config
from daedalia.evidence import Record, append

NETWORK_TEMPLATE: dict[str, Any] = {
    "version": 1,
    "sites": {},
    "dialers": {},
}

#: The secrets file ships as prose, not as a mapping. A YAML mapping cannot
#: carry a comment that survives a round trip, so the example file is written
#: verbatim.
SECRETS_TEMPLATE = """# Secrets live here and are never committed.
#
# Refer to a secret from a check or an action with ${secret:key}.
# For example:
#
#   api_key: "..."

"""

#: A starting point for checks.yaml. It is written as a comment so the
#: operator fills it in rather than inheriting someone else's questions.
CHECKS_TEMPLATE = """# Checks are read-only questions about the environment.
#
# checks:
#   gateway-api:
#     type: http
#     url: "http://192.0.2.1:9090/version"
#     description: "the gateway control API answers"
"""

#: A starting point for actions.yaml.
ACTIONS_TEMPLATE = """# Actions change something. They refuse to run without --yes,
# and they record a rollback entry before they execute.
#
# actions:
#   publish:
#     type: copy
#     src: "/path/to/source"
#     dst: "/path/to/target"
#     summary: "publish the new file"
"""


def run_init(cfg: Config, interactive: bool = True) -> int:
    """Create a configuration skeleton, asking the operator what to call things.

    The wizard is safe to run twice: a file that already exists is left
    alone, and the wizard only adds names the operator gave it.
    """
    cfg.root.mkdir(parents=True, exist_ok=True)
    print(f"configuration directory: {cfg.root}")

    if "version" not in cfg.data:
        cfg.data = {**NETWORK_TEMPLATE, **cfg.data}

    if interactive:
        _ask_sites(cfg)
        _ask_dialers(cfg)

    entry = transaction.record_transaction(
        cfg,
        action="init",
        kind="config",
        summary="create the configuration skeleton",
        paths=[cfg.root / "network.yaml"],
    )

    try:
        target = cfg.save_network()
    except OSError as exc:
        transaction.mark_attempted(cfg, entry, f"write failed: {exc}")
        print(f"  [FAIL] cannot write network.yaml: {exc}")
        append(
            cfg,
            Record(
                command="init",
                action="write",
                status="fail",
                detail={"message": str(exc), "rollback_id": entry.id},
            ),
        )
        return 1
    print(f"wrote {target}")

    # The example files are only written when they are missing. A file the
    # operator has since edited is never rewritten. They are journalled too,
    # so a rollback removes them again.
    for name, template in (
        ("secrets.yaml", SECRETS_TEMPLATE),
        ("checks.yaml", CHECKS_TEMPLATE),
        ("actions.yaml", ACTIONS_TEMPLATE),
    ):
        path = cfg.root / name
        if path.exists():
            continue
        try:
            record = rollback.prepare_file(cfg, entry, path)
        except OSError as exc:
            print(f"  [FAIL] cannot prepare {name} for rollback: {exc}")
            continue
        entry.add_file(record)
        try:
            transaction.write_bytes(path, template)
        except OSError as exc:
            transaction.mark_attempted(cfg, entry, f"write failed: {exc}")
            print(f"  [FAIL] cannot write {name}: {exc}")
            continue
        print(f"wrote {path}")

    transaction.mark_applied(cfg, entry, "wrote the configuration skeleton")

    append(
        cfg,
        Record(
            command="init",
            action="write",
            status="ok",
            detail={"root": str(cfg.root), "rollback_id": entry.id},
        ),
    )
    return 0


def _ask_sites(cfg: Config) -> None:
    print("\nsites (named machines you talk to)")
    while True:
        name = _prompt("  site name (blank to finish)", "")
        if not name:
            break
        role = _prompt(f"  role of '{name}' (e.g. gateway, server, workstation)", "host")
        entry: dict[str, Any] = {"role": role}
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


__all__ = [
    "ACTIONS_TEMPLATE",
    "CHECKS_TEMPLATE",
    "NETWORK_TEMPLATE",
    "SECRETS_TEMPLATE",
    "run_init",
]
