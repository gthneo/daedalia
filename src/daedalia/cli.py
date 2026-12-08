"""Minimal command line interface.

Built on the standard library only. A daemon that has to run on a locked-down
host should not need a dependency tree to say hello.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from daedalia import __version__
from daedalia.config import Config, default_config_dir, load


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config-dir",
        default=None,
        help="configuration directory (default: %(default)s or $DAEDALIA_CONFIG_DIR)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="daedalia",
        description="Config-driven host and network operations toolkit.",
    )
    parser.add_argument("--version", action="version", version=f"daedalia {__version__}")
    _add_common(parser)
    sub = parser.add_subparsers(dest="command")

    p_init = sub.add_parser("init", help="create a configuration skeleton interactively")
    _add_common(p_init)

    p_disc = sub.add_parser("discover", help="probe the environment and propose configuration")
    _add_common(p_disc)
    p_disc.add_argument(
        "--interactive",
        action="store_true",
        help="confirm each proposed value before it is written",
    )
    p_disc.add_argument("--dry-run", action="store_true", help="print proposals without writing")

    p_status = sub.add_parser("status", help="report current known state (read-only)")
    _add_common(p_status)

    p_check = sub.add_parser("check", help="run a named check (read-only)")
    _add_common(p_check)
    p_check.add_argument("name", nargs="?", help="check name; omit to list available checks")

    p_run = sub.add_parser("run", help="run a named action")
    _add_common(p_run)
    p_run.add_argument("name", help="action name")
    p_run.add_argument(
        "--yes",
        action="store_true",
        help="confirm execution; without it the action is refused",
    )

    p_log = sub.add_parser("log", help="show the evidence trail")
    _add_common(p_log)
    p_log.add_argument("--last", type=int, default=20, help="number of records to show")

    p_doctor = sub.add_parser("doctor", help="verify installation and configuration")
    _add_common(p_doctor)

    return parser


def _resolve_config(args: argparse.Namespace) -> Config:
    return load(args.config_dir or default_config_dir())


def _cmd_init(args: argparse.Namespace) -> int:
    from daedalia.setup import run_init

    return run_init(_resolve_config(args), interactive=True)


def _cmd_discover(args: argparse.Namespace) -> int:
    from daedalia.discover import run_discover

    cfg = _resolve_config(args)
    return run_discover(cfg, interactive=args.interactive, dry_run=args.dry_run)


def _cmd_status(args: argparse.Namespace) -> int:
    from daedalia.status import run_status

    return run_status(_resolve_config(args))


def _cmd_check(args: argparse.Namespace) -> int:
    from daedalia.checks import run_check

    cfg = _resolve_config(args)
    if not args.name:
        for name, spec in cfg.checks().items():
            desc = spec.get("description", "") if isinstance(spec, dict) else ""
            print(f"  {name:24} {desc}")
        return 0
    return run_check(cfg, args.name)


def _cmd_run(args: argparse.Namespace) -> int:
    from daedalia.actions import run_action

    return run_action(_resolve_config(args), args.name, confirmed=args.yes)


def _cmd_log(args: argparse.Namespace) -> int:
    from daedalia.evidence import show_log

    return show_log(_resolve_config(args), last=args.last)


def _cmd_doctor(args: argparse.Namespace) -> int:
    from daedalia.doctor import run_doctor

    return run_doctor(_resolve_config(args))


COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "init": _cmd_init,
    "discover": _cmd_discover,
    "status": _cmd_status,
    "check": _cmd_check,
    "run": _cmd_run,
    "log": _cmd_log,
    "doctor": _cmd_doctor,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    handler = COMMANDS.get(args.command)
    if handler is None:  # pragma: no cover - argparse guards this
        parser.print_help()
        return 2
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 1
