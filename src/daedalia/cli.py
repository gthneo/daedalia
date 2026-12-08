"""Minimal command line interface.

Built on the standard library only. A daemon that has to run on a locked-down
host should not need a dependency tree to say hello.

The CLI boundary is kept clean on purpose: every command returns an exit
code and prints a message a human can act on. A traceback is a bug report
about the tool, never an answer to the operator's question.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from daedalia import __version__
from daedalia.config import Config, ConfigError, default_config_dir, load


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config-dir",
        default=None,
        help="configuration directory (default: %(default)s or $DAEDALIA_CONFIG_DIR)",
    )


def _add_global(parser: argparse.ArgumentParser) -> None:
    """Add the top-level ``--config-dir``.

    It is stored under a different name from the subcommand's own option so
    that ``daedalia --config-dir X discover --config-dir Y`` can be told
    apart: the subcommand value wins, the global one is the fallback.
    """
    parser.add_argument(
        "--config-dir",
        dest="global_config_dir",
        default=None,
        help="configuration directory (default: $DAEDALIA_CONFIG_DIR)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="daedalia",
        description="Config-driven host and network operations toolkit.",
    )
    parser.add_argument("--version", action="version", version=f"daedalia {__version__}")
    _add_global(parser)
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
    p_disc.add_argument(
        "--yes",
        action="store_true",
        help="accept every proposal; without it or --interactive nothing is written",
    )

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
    p_log.add_argument(
        "--since",
        default=None,
        help="only records newer than this duration, e.g. 2h, 30m, 7d",
    )
    p_log.add_argument("--json", action="store_true", help="print records as JSON")
    p_log.add_argument("--summary", action="store_true", help="print counts by command and status")
    p_log.add_argument("--correlation", default="", help="only records with this correlation id")

    p_rb = sub.add_parser("rollback", help="restore a previous state")
    _add_common(p_rb)
    p_rb.add_argument("--list", action="store_true", help="show what can be undone")
    p_rb.add_argument("--last", type=int, default=1, help="roll back the N most recent mutations")
    p_rb.add_argument("--id", default="", help="roll back one entry by id")
    p_rb.add_argument(
        "--yes",
        action="store_true",
        help="confirm the restore; without it the rollback is refused",
    )

    p_doctor = sub.add_parser("doctor", help="verify installation and configuration")
    _add_common(p_doctor)

    return parser


def _resolve_config(args: argparse.Namespace) -> Config:
    """Load the configuration the arguments point at.

    ``--config-dir`` may be given before or after the subcommand. argparse
    gives the subcommand's own value the last word, so an explicit
    subcommand value wins and the top-level one is the fallback.
    """
    chosen = getattr(args, "config_dir", None) or getattr(args, "global_config_dir", None)
    return load(chosen or default_config_dir())


def _cmd_init(args: argparse.Namespace) -> int:
    from daedalia.setup import run_init

    return run_init(_resolve_config(args), interactive=True)


def _cmd_discover(args: argparse.Namespace) -> int:
    from daedalia.discover import run_discover

    cfg = _resolve_config(args)
    return run_discover(
        cfg,
        interactive=args.interactive,
        dry_run=args.dry_run,
        confirmed=args.yes,
    )


def _cmd_status(args: argparse.Namespace) -> int:
    from daedalia.status import run_status

    return run_status(_resolve_config(args))


def _cmd_check(args: argparse.Namespace) -> int:
    from daedalia.checks import run_check

    cfg = _resolve_config(args)
    if not args.name:
        if not cfg.checks():
            print("no checks configured")
            return 0
        for name, spec in cfg.checks().items():
            desc = spec.get("description", "") if isinstance(spec, dict) else ""
            kind = spec.get("type", "") if isinstance(spec, dict) else ""
            print(f"  {name:24} {kind:8} {desc}")
        return 0
    return run_check(cfg, args.name)


def _cmd_run(args: argparse.Namespace) -> int:
    from daedalia.actions import run_action

    return run_action(_resolve_config(args), args.name, confirmed=args.yes)


def _cmd_log(args: argparse.Namespace) -> int:
    from daedalia.evidence import parse_since, show_log

    since = None
    if args.since:
        try:
            since = parse_since(args.since)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("  expected a duration such as 30m, 2h or 7d", file=sys.stderr)
            return 2
    return show_log(
        _resolve_config(args),
        last=args.last,
        since=since,
        as_json=args.json,
        summary=args.summary,
        correlation_id=args.correlation,
    )


def _cmd_rollback(args: argparse.Namespace) -> int:
    from daedalia.rollback_cli import run_rollback

    return run_rollback(
        _resolve_config(args),
        last=args.last,
        entry_id=args.id,
        confirmed=args.yes,
        list_only=args.list,
    )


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
    "rollback": _cmd_rollback,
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
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        print(f"  ({type(exc).__name__})", file=sys.stderr)
        return 1
