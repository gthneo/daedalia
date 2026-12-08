"""Evidence trail.

Every run appends a structured record. The rule is simple: if a conclusion
is not backed by a record, it is a guess.

Records are newline-delimited JSON, one file per day, under
``<config-dir>/logs`` or the configured log directory.

Each record carries a *correlation id*. One logical operation may produce
several records (a check that tries three servers, an action that fails and
then logs), and the correlation id is what lets them be pulled out together.
"""

from __future__ import annotations

import json
import os
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from daedalia.config import Config


def log_dir(cfg: Config) -> Path:
    """Return the directory holding evidence records.

    The log directory lives *inside* the configuration directory by default, so
    a configuration directory is self-contained: copy it and you have copied
    both the settings and the evidence they produced. Keeping the trail
    outside the config dir means two configurations on the same machine share
    one log, which makes the trail meaningless.
    """
    configured = cfg.get("logging", "directory")
    if configured:
        return Path(str(configured)).expanduser().resolve()
    return cfg.root / "logs"


def new_correlation_id() -> str:
    """Return a fresh correlation id for one logical operation."""
    return uuid.uuid4().hex[:12]


@dataclass
class Record:
    """One evidence record."""

    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    command: str = ""
    target: str = ""
    action: str = "read"
    status: str = "ok"
    detail: dict[str, Any] = field(default_factory=dict)
    #: Groups the records of one logical operation together.
    correlation_id: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Record:
        known = {key: payload.get(key) for key in cls.__dataclass_fields__}
        return cls(**{key: value for key, value in known.items() if value is not None})


def append(cfg: Config, record: Record) -> Path:
    """Append a record to today's evidence file."""
    directory = log_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    target = directory / f"{day}.jsonl"
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(record.to_json() + "\n")
    return target


def read_all(cfg: Config) -> list[dict[str, Any]]:
    """Read every record, oldest first."""
    directory = log_dir(cfg)
    if not directory.exists():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.jsonl")):
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    return records


def parse_since(text: str) -> timedelta:
    """Turn a duration string such as ``2h`` or ``30m`` into a timedelta.

    Accepts ``s``, ``m``, ``h``, ``d`` suffixes and a bare number of seconds.
    """
    raw = text.strip().lower()
    if not raw:
        raise ValueError("empty duration")
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if raw[-1] in units:
        amount_text, unit = raw[:-1], raw[-1]
    else:
        amount_text, unit = raw, "s"
    try:
        amount = float(amount_text)
    except ValueError as exc:
        raise ValueError(f"not a duration: {text!r}") from exc
    return timedelta(seconds=amount * units[unit])


def filter_since(records: list[dict[str, Any]], since: timedelta | None,
                 now: datetime | None = None) -> list[dict[str, Any]]:
    """Return the records newer than ``now - since``."""
    if since is None:
        return list(records)
    reference = now or datetime.now(timezone.utc)
    cutoff = reference - since
    kept: list[dict[str, Any]] = []
    for record in records:
        stamp = record.get("timestamp")
        if not stamp:
            continue
        try:
            parsed = datetime.fromisoformat(str(stamp))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        if parsed >= cutoff:
            kept.append(record)
    return kept


def filter_correlation(records: list[dict[str, Any]], correlation_id: str) -> list[dict[str, Any]]:
    """Return the records that share one correlation id."""
    return [
        record
        for record in records
        if str(record.get("correlation_id", "")) == correlation_id
    ]


def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise records by command and by status."""
    by_command: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    for record in records:
        by_command[str(record.get("command", "?"))] += 1
        by_status[str(record.get("status", "?"))] += 1
    return {
        "total": len(records),
        "by_command": dict(sorted(by_command.items())),
        "by_status": dict(sorted(by_status.items())),
    }


def show_log(
    cfg: Config,
    last: int = 20,
    since: timedelta | None = None,
    as_json: bool = False,
    summary: bool = False,
    correlation_id: str = "",
) -> int:
    """Print the evidence trail.

    ``last`` limits the tail, ``since`` limits by age, ``as_json`` prints
    machine-readable records and ``summary`` prints counts by command and
    status.
    """
    records = read_all(cfg)
    if since is not None:
        records = filter_since(records, since)
    if correlation_id:
        records = filter_correlation(records, correlation_id)

    if as_json:
        payload = records if not summary else summarise(records)
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    if summary:
        if not records:
            print("no evidence records yet")
            return 0
        stats = summarise(records)
        print(f"  total records : {stats['total']}")
        print("  by command")
        for command, count in stats["by_command"].items():
            print(f"    {command:12} {count}")
        print("  by status")
        for status, count in stats["by_status"].items():
            print(f"    {status:12} {count}")
        return 0

    if not records:
        print("no evidence records yet")
        return 0
    tail = records[-last:] if last > 0 else records
    for rec in tail:
        detail = rec.get("detail") or {}
        detail_text = ""
        if detail:
            detail_text = "  " + " ".join(f"{k}={v}" for k, v in sorted(detail.items()))
        correlation = rec.get("correlation_id") or ""
        print(
            f"  {rec.get('timestamp', '?')}  {rec.get('command', '?'):<10} "
            f"{rec.get('target', '-'):<24} {rec.get('status', '?'):<8}{detail_text}"
            + (f"  [{correlation}]" if correlation else "")
        )
    return 0


def record_env() -> dict[str, Any]:
    """Capture a small, non-sensitive description of the environment."""
    return {
        "cwd": os.getcwd(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "platform": os.name,
    }


__all__ = [
    "Record",
    "append",
    "filter_correlation",
    "filter_since",
    "log_dir",
    "new_correlation_id",
    "parse_since",
    "read_all",
    "record_env",
    "show_log",
    "summarise",
]
