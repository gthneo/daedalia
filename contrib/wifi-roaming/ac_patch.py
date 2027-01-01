#!/usr/bin/env python3
"""Minimal-patch planner, backup verifier, and post-change diff tool for AP/AC configs.

All inputs come from external JSON files. No controller addresses, credentials, or
site data are embedded in this module. Standard library only (Python 3.10+).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_REDACT_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "token",
        "stok",
        "api_key",
        "apikey",
        "psk",
        "key",
        "auth",
        "credential",
    }
)
DEFAULT_SENTINELS = frozenset({"null", "NULL", "None", ""})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def redact_mapping(data: Any, redact_keys: frozenset[str] = DEFAULT_REDACT_KEYS) -> Any:
    """Recursively replace sensitive key values with a fixed '<redacted>' marker."""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for key, value in data.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in redact_keys):
                out[key] = "<redacted>"
            else:
                out[key] = redact_mapping(value, redact_keys)
        return out
    if isinstance(data, list):
        return [redact_mapping(item, redact_keys) for item in data]
    return data


def compute_minimal_patch(
    current: dict[str, Any],
    desired: dict[str, Any],
    *,
    drop_null_sentinels: bool = True,
    sentinels: frozenset[str] = DEFAULT_SENTINELS,
    drop_none: bool = True,
) -> dict[str, Any]:
    """Return only fields whose values change, dropping null-like sentinel strings.

    Many embedded AP/AC web APIs return string ``"null"`` placeholders for unsupported
    features and reject write requests that echo those placeholders back verbatim.
    """
    patch: dict[str, Any] = {}
    for key, target_val in desired.items():
        if drop_none and target_val is None:
            continue
        if drop_null_sentinels and isinstance(target_val, str) and target_val in sentinels:
            continue
        if current.get(key) != target_val:
            patch[key] = target_val
    return patch


def build_rollback_patch(
    current: dict[str, Any],
    patch: dict[str, Any],
) -> dict[str, Any]:
    """Construct the inverse patch required to restore modified fields."""
    return {key: current[key] for key in patch if key in current}


def diff_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    expected_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Compare before/after snapshots and flag any unintended field drift."""
    all_keys = sorted(set(before) | set(after))
    changed: dict[str, dict[str, Any]] = {}
    unexpected: list[str] = []
    for key in all_keys:
        if before.get(key) != after.get(key):
            changed[key] = {"before": before.get(key), "after": after.get(key)}
            if expected_keys is not None and key not in expected_keys:
                unexpected.append(key)
    return {
        "changed_count": len(changed),
        "changed": changed,
        "unexpected_keys": unexpected,
        "ok": len(unexpected) == 0,
    }


def file_sha256(path: Path) -> str:
    """Compute SHA-256 digest of a file for backup integrity evidence."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def make_evidence_record(
    command: str,
    status: str,
    payload: dict[str, Any],
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Build a redacted JSONL evidence record compatible with Daedalia logs."""
    return {
        "ts": _utc_now(),
        "correlation_id": correlation_id or uuid.uuid4().hex[:12],
        "tool": "wifi-roaming.ac_patch",
        "command": command,
        "status": status,
        "data": redact_mapping(payload),
    }


def _load_json(path: str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object at top level")
    return data


def _write_json_out(obj: dict[str, Any], *, jsonl: bool) -> None:
    if jsonl:
        print(json.dumps(obj, ensure_ascii=False))
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compute minimal reversible patches and verify AP/AC config diffs."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    plan_p = sub.add_parser("plan", help="Compute minimal patch and inverse rollback.")
    plan_p.add_argument("--current", required=True, help="Current JSON snapshot path.")
    plan_p.add_argument("--desired", required=True, help="Desired JSON target path.")
    plan_p.add_argument("--backup", help="Optional backup file path to hash-verify.")
    plan_p.add_argument("--correlation-id", help="Optional correlation id.")
    plan_p.add_argument("--jsonl", action="store_true", help="Emit single-line JSONL.")

    diff_p = sub.add_parser("diff", help="Verify before/after snapshot drift.")
    diff_p.add_argument("--before", required=True, help="Pre-change JSON snapshot.")
    diff_p.add_argument("--after", required=True, help="Post-change JSON snapshot.")
    diff_p.add_argument(
        "--expect",
        default="",
        help="Comma-separated field names allowed to change.",
    )
    diff_p.add_argument("--correlation-id", help="Optional correlation id.")
    diff_p.add_argument("--jsonl", action="store_true", help="Emit single-line JSONL.")

    args = parser.parse_args(argv)

    if args.cmd == "plan":
        current = _load_json(args.current)
        desired = _load_json(args.desired)
        patch = compute_minimal_patch(current, desired)
        rollback = build_rollback_patch(current, patch)
        payload: dict[str, Any] = {
            "patch": patch,
            "rollback": rollback,
            "changed_fields": sorted(patch),
        }
        if args.backup:
            backup_path = Path(args.backup)
            if not backup_path.is_file():
                rec = make_evidence_record(
                    "plan",
                    "error",
                    {"error": f"backup file missing: {backup_path}"},
                    args.correlation_id,
                )
                _write_json_out(rec, jsonl=args.jsonl)
                return 2
            payload["backup_sha256"] = file_sha256(backup_path)
            payload["backup_path"] = str(backup_path)
        rec = make_evidence_record("plan", "ok", payload, args.correlation_id)
        _write_json_out(rec, jsonl=args.jsonl)
        return 0

    before = _load_json(args.before)
    after = _load_json(args.after)
    expected = {item.strip() for item in args.expect.split(",") if item.strip()} or None
    result = diff_snapshots(before, after, expected_keys=expected)
    status = "ok" if result["ok"] else "drift_detected"
    rec = make_evidence_record("diff", status, result, args.correlation_id)
    _write_json_out(rec, jsonl=args.jsonl)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
