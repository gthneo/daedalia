"""Installation and configuration self-check."""

from __future__ import annotations

import sys

import yaml

from daedalia import __version__
from daedalia.config import Config, load
from daedalia.evidence import Record, append


def run_doctor(cfg: Config) -> int:
    """Verify that the installation and the configuration are coherent."""
    problems = 0

    print(f"daedalia      : {__version__}")
    print(f"python        : {sys.version.split()[0]}")
    print(f"yaml          : {yaml.__version__}")
    print(f"config dir    : {cfg.root}")

    if not cfg.root.exists():
        print("  [WARN] configuration directory does not exist yet; run 'daedalia init'")
    else:
        print("  [OK]   configuration directory exists")

    if cfg.version == 0:
        print("  [WARN] configuration has no version field")
        problems += 1
    else:
        print(f"  [OK]   configuration version {cfg.version}")

    named_sites = 0
    for name, spec in cfg.sites().items():
        if not isinstance(spec, dict):
            print(f"  [WARN] site '{name}' is not a mapping")
            problems += 1
            continue
        if not spec.get("address"):
            print(f"  [WARN] site '{name}' has no address; discovery can fill it")
            problems += 1
        else:
            named_sites += 1

    named_dialers = 0
    for name, spec in cfg.dialers().items():
        if not isinstance(spec, dict):
            print(f"  [WARN] dialer '{name}' is not a mapping")
            problems += 1
            continue
        if not spec.get("address"):
            print(f"  [WARN] dialer '{name}' has no address")
            problems += 1
        else:
            named_dialers += 1

    print(f"  [INFO] sites with an address: {named_sites}")
    print(f"  [INFO] dialers with an address: {named_dialers}")

    if problems:
        print(f"\n{problems} problem(s) found")
    else:
        print("\nno problems found")

    append(
        cfg,
        Record(
            command="doctor",
            action="read",
            status="ok" if problems == 0 else "warn",
            detail={"problems": problems},
        ),
    )
    return 0 if problems == 0 else 1


def check_install() -> int:
    """Verify that a fresh configuration can be created and loaded."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        cfg = load(Path(tmp))
        if cfg.data:
            return 1
        print("  [OK]   a fresh configuration directory loads cleanly")
    return 0
