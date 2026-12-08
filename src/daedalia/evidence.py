"""Evidence trail.

Every run appends a structured record. The rule is simple: if a conclusion is
not backed by a record, it is a guess.

Records are newline-delimited JSON, one file per day, under
``<config-dir>/../daedalia-logs`` or the configured log directory.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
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


@dataclass
class Record:
    """One evidence record."""

    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    command: str = ""
    target: str = ""
    action: str = "read"
    status: str = "ok"
    detail: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)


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


def show_log(cfg: Config, last: int = 20) -> int:
    """Print the most recent records."""
    records = read_all(cfg)
    if not records:
        print("no evidence records yet")
        return 0
    tail = records[-last:] if last > 0 else records
    for rec in tail:
        detail = rec.get("detail") or {}
        detail_text = ""
        if detail:
            detail_text = "  " + " ".join(f"{k}={v}" for k, v in sorted(detail.items()))
        print(
            f"  {rec.get('timestamp', '?')}  {rec.get('command', '?'):<10} "
            f"{rec.get('target', '-'):<24} {rec.get('status', '?'):<8}{detail_text}"
        )
    return 0


def record_env() -> dict[str, Any]:
    """Capture a small, non-sensitive description of the environment."""
    return {
        "cwd": os.getcwd(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "platform": os.name,
    }
