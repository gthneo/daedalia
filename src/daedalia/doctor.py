"""Installation and configuration self-check.

``doctor`` answers one question: can this installation be trusted to run
commands and to be believed when it reports them? That means four things:

* the configuration is valid against the schema;
* secrets are separated from ordinary configuration;
* the log directory is writable;
* no configuration value is still the shipped example value.

A doctor that only checks that the program imports is theatre.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import yaml

from daedalia import __version__
from daedalia.config import Config, load
from daedalia.evidence import Record, append, log_dir
from daedalia.schema import ERROR, ValidationResult, validate

#: Values that ship in ``examples/network.example.yaml``. A configuration
#: that still carries one of them was never edited, and probably was never
#: read either.
PLACEHOLDER_ADDRESSES = ("192.0.2.1", "192.0.2.10", "198.51.100.7")

#: Values that are obviously placeholders whatever their key is called.
PLACEHOLDER_KEYS = ("REPLACE_ME", "CHANGE_ME", "TODO", "example")


def run_doctor(cfg: Config) -> int:
    """Verify that the installation and the configuration are coherent."""
    problems = 0
    warnings = 0

    print(f"daedalia      : {__version__}")
    print(f"python        : {sys.version.split()[0]}")
    print(f"yaml          : {yaml.__version__}")
    print(f"config dir    : {cfg.root}")

    if not cfg.root.exists():
        print("  [WARN] configuration directory does not exist yet; run 'daedalia init'")
        warnings += 1
    else:
        print("  [OK]   configuration directory exists")

    if cfg.version == 0:
        print("  [WARN] configuration has no version field")
        problems += 1
    else:
        print(f"  [OK]   configuration version {cfg.version}")

    result = validate(cfg)
    problems += _check_validity(result)
    problems += _check_secret_separation(result)
    problems += _check_log_directory(cfg)
    problems += _check_placeholders(cfg)

    if problems:
        print(f"\n{problems} problem(s) found")
    else:
        print("\nno problems found")
    if warnings:
        print(f"{warnings} warning(s) found")

    append(
        cfg,
        Record(
            command="doctor",
            action="read",
            status="ok" if problems == 0 else "warn",
            detail={"problems": problems, "warnings": warnings},
        ),
    )
    return 0 if problems == 0 else 1


def _check_validity(result: ValidationResult) -> int:
    """Validate the configuration against the schema."""
    if not result.findings:
        print("  [OK]   configuration is valid against the schema")
        return 0
    for finding in result.findings:
        mark = "[FAIL]" if finding.severity == ERROR else "[WARN]"
        print(f"  {mark} {finding.message()}")
    print(f"  [INFO] {len(result.errors)} error(s), {len(result.warnings)} warning(s)")
    return len(result.errors)


def _check_secret_separation(result: ValidationResult) -> int:
    """Report credential-shaped values that live outside ``secrets.yaml``."""
    findings = [
        finding
        for finding in result.findings
        if finding.hint == "this value looks like a credential"
    ]
    if not findings:
        print("  [OK]   no credential-shaped value found outside secrets.yaml")
        return 0
    for finding in findings:
        print(f"  [FAIL] {finding.message()}")
    print("  [INFO] move the value into secrets.yaml and reference it as ${secret:...}")
    return len(findings)


def _check_log_directory(cfg: Config) -> int:
    """Check that the evidence trail can actually be written."""
    directory = log_dir(cfg)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".doctor-", delete=True):
            pass
    except OSError as exc:
        print(f"  [FAIL] log directory {directory} is not writable: {exc}")
        return 1
    print(f"  [OK]   log directory {directory} is writable")
    return 0


def _check_placeholders(cfg: Config) -> int:
    """Report configuration values that are still the shipped examples."""
    hits = 0
    for filename, payload in cfg.files.items():
        if filename == "secrets.yaml":
            continue
        for path, value in _walk(payload):
            if not isinstance(value, str):
                continue
            if value in PLACEHOLDER_ADDRESSES:
                print(f"  [FAIL] {filename}: {path}: still the example value '{value}'")
                hits += 1
            elif value.strip().upper() in PLACEHOLDER_KEYS:
                print(f"  [FAIL] {filename}: {path}: still a placeholder '{value}'")
                hits += 1
    if not hits:
        print("  [OK]   no example value left in the configuration")
    return hits


def _walk(node: object, prefix: str = "") -> list[tuple[str, object]]:
    """Return ``(path, value)`` for every scalar in a nested structure."""
    found: list[tuple[str, object]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found.extend(_walk(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_walk(value, f"{prefix}[{index}]"))
    else:
        found.append((prefix, node))
    return found


def check_install() -> int:
    """Verify that a fresh configuration can be created and loaded."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = load(Path(tmp))
        if cfg.data:
            return 1
        print("  [OK]   a fresh configuration directory loads cleanly")
    return 0


__all__ = ["PLACEHOLDER_ADDRESSES", "check_install", "run_doctor"]
