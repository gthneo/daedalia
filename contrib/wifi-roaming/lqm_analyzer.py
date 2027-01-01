#!/usr/bin/env python3
"""Parse macOS airportd LQM / AMPDU / AWDL compact logs into per-channel metrics.

Reads log text from stdin or a local file path. Emits structured JSON, JSONL, or a
Markdown comparison table. Does not access the network or modify system interfaces.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

LQM_RE = re.compile(
    r"rssi=(-?\d+)dBm.*?"
    r"(?:per_ant_rssi=\((-?\d+)dBm,\s*(-?\d+)dBm\).*?)?"
    r"noise=(-?\d+)dBm\s+snr=(\d+)\s+"
    r"cca=([\d.]+)%\s+ccaSelfTotal=(\d+)\s+ccaOtherTotal=(\d+)\s+interferenceTotal=(\d+)\s+"
    r"txRate=([\d.]+)Mbps\s+txFrames=(\d+)\s+txFail=(\d+)\s+txRetrans=(\d+).*?"
    r"rxRate=([\d.]+)Mbps\s+rxFrames=(\d+).*?"
    r"beaconRecv=(\d+)\s+beaconSched=(\d+)\s+"
    r"txFwFrames=(\d+)\s+txFwFail=(\d+)\s+txFwRetrans=(\d+).*?"
    r"channel\s*=\s*(\d+)"
)
AMPDU_RE = re.compile(
    r"rxAmpdu=(\d+).*?rxholes=(\d+)\s+rxdup=(\d+)\s+rxstuck=(\d+)"
)
SCORE_RE = re.compile(
    r"p95-lat\s*=\s*(\d+).*?p50-lat\s*=\s*(\d+),\s*est-max-thput\s*=\s*(\d+)"
)
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})")


def _stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"min": 0.0, "avg": 0.0, "max": 0.0}
    return {
        "min": round(min(values), 1),
        "avg": round(sum(values) / len(values), 1),
        "max": round(max(values), 1),
    }


def parse_logs(lines: list[str]) -> dict[str, Any]:
    """Aggregate LQM, RX-AMPDU duplicate frames, latency scores, and AWDL transitions."""
    by_ch: dict[str, dict[str, list[Any]]] = {}
    awdl_events: list[dict[str, str]] = []
    cur_ch: str | None = None

    def bucket(ch: str) -> dict[str, list[Any]]:
        if ch not in by_ch:
            by_ch[ch] = {"lqm": [], "ampdu": [], "score": []}
        return by_ch[ch]

    for line in lines:
        ts_match = TS_RE.match(line)
        ts = ts_match.group(1) if ts_match else ""

        if "AWDL is no longer active" in line:
            awdl_events.append({"ts": ts, "channel": cur_ch or "unknown", "event": "awdl_inactive"})
            continue
        if "AWDL is active" in line:
            awdl_events.append({"ts": ts, "channel": cur_ch or "unknown", "event": "awdl_active"})
            continue
        if "Processing 'State:/Network/Interface/en0/AirPort/AWDLRealTimeMode'" in line:
            awdl_events.append(
                {"ts": ts, "channel": cur_ch or "unknown", "event": "awdl_realtime_mode"}
            )
            continue

        lqm_m = LQM_RE.search(line)
        if lqm_m:
            (
                rssi,
                ant0,
                ant1,
                noise,
                snr,
                cca,
                cca_self,
                cca_other,
                intf,
                tx_rate,
                tx_frames,
                tx_fail,
                tx_retrans,
                rx_rate,
                rx_frames,
                bcn_recv,
                bcn_sched,
                fw_frames,
                fw_fail,
                fw_retrans,
                ch,
            ) = lqm_m.groups()
            cur_ch = ch
            ant_diff = abs(int(ant0) - int(ant1)) if ant0 is not None and ant1 is not None else None
            tf = max(1, int(tx_frames))
            bs = max(1, int(bcn_sched))
            bucket(ch)["lqm"].append(
                {
                    "ts": ts,
                    "rssi": float(rssi),
                    "noise": float(noise),
                    "snr": float(snr),
                    "ant_diff_db": float(ant_diff) if ant_diff is not None else None,
                    "cca": float(cca),
                    "cca_self": float(cca_self),
                    "cca_other": float(cca_other),
                    "intf": float(intf),
                    "tx_rate": float(tx_rate),
                    "rx_rate": float(rx_rate),
                    "tx_fail": float(tx_fail),
                    "tx_retrans_pct": 100.0 * int(tx_retrans) / tf,
                    "bcn_recv_pct": 100.0 * int(bcn_recv) / bs if int(bcn_sched) > 0 else None,
                    "fw_retrans": float(fw_retrans),
                    "fw_frames": float(fw_frames),
                    "fw_fail": float(fw_fail),
                }
            )
            continue

        ampdu_m = AMPDU_RE.search(line)
        if ampdu_m and cur_ch is not None:
            rx_ampdu, rx_holes, rx_dup, rx_stuck = map(int, ampdu_m.groups())
            bucket(cur_ch)["ampdu"].append(
                {
                    "rx_ampdu": float(rx_ampdu),
                    "rx_holes": float(rx_holes),
                    "rx_dup": float(rx_dup),
                    "rx_stuck": float(rx_stuck),
                }
            )
            continue

        score_m = SCORE_RE.search(line)
        if score_m and cur_ch is not None:
            p95, p50, max_tp = map(int, score_m.groups())
            bucket(cur_ch)["score"].append(
                {"p95_lat": float(p95), "p50_lat": float(p50), "max_thput": float(max_tp)}
            )

    summary: dict[str, dict[str, Any]] = {}
    for ch, groups in sorted(by_ch.items(), key=lambda kv: int(kv[0])):
        lqms = groups["lqm"]
        ampdus = groups["ampdu"]
        scores = groups["score"]
        bcn_vals = [x["bcn_recv_pct"] for x in lqms if x["bcn_recv_pct"] is not None]
        ant_vals = [x["ant_diff_db"] for x in lqms if x["ant_diff_db"] is not None]
        summary[ch] = {
            "samples_lqm": len(lqms),
            "rssi_dbm": _stats([x["rssi"] for x in lqms]),
            "noise_dbm": _stats([x["noise"] for x in lqms]),
            "snr_db": _stats([x["snr"] for x in lqms]),
            "ant_diff_db": _stats(ant_vals) if ant_vals else None,
            "cca_pct": _stats([x["cca"] for x in lqms]),
            "intf_pct": _stats([x["intf"] for x in lqms]),
            "tx_rate_mbps": _stats([x["tx_rate"] for x in lqms]),
            "rx_rate_mbps": _stats([x["rx_rate"] for x in lqms]),
            "tx_retrans_pct": _stats([x["tx_retrans_pct"] for x in lqms]),
            "beacon_recv_pct": _stats(bcn_vals) if bcn_vals else None,
            "fw_retrans": _stats([x["fw_retrans"] for x in lqms]),
            "rx_dup": _stats([x["rx_dup"] for x in ampdus]) if ampdus else None,
            "rx_holes": _stats([x["rx_holes"] for x in ampdus]) if ampdus else None,
            "p95_lat_ms": _stats([x["p95_lat"] for x in scores]) if scores else None,
            "p50_lat_ms": _stats([x["p50_lat"] for x in scores]) if scores else None,
        }

    return {"channels": summary, "awdl_events": awdl_events}


def render_markdown(report: dict[str, Any]) -> str:
    """Render parsed channel metrics as a compact Markdown comparison table."""
    lines = [
        "| Channel | Samples | RSSI avg | Noise avg | Beacon% avg | rxdup avg/max | txRetr% avg | fwRetr avg | p95-lat avg |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for ch, m in report["channels"].items():
        bcn = f"{m['beacon_recv_pct']['avg']:.1f}%" if m["beacon_recv_pct"] else "n/a"
        dup = f"{m['rx_dup']['avg']:.1f}/{m['rx_dup']['max']:.0f}" if m["rx_dup"] else "n/a"
        p95 = f"{m['p95_lat_ms']['avg']:.1f} ms" if m["p95_lat_ms"] else "n/a"
        lines.append(
            f"| {ch} | {m['samples_lqm']} | {m['rssi_dbm']['avg']:.1f} | "
            f"{m['noise_dbm']['avg']:.1f} | {bcn} | {dup} | "
            f"{m['tx_retrans_pct']['avg']:.1f}% | {m['fw_retrans']['avg']:.1f} | {p95} |"
        )
    lines.append("")
    lines.append(f"AWDL state transitions recorded: {len(report['awdl_events'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Summarize macOS airportd LQM, rxdup, and AWDL logs by channel."
    )
    parser.add_argument("--input", help="Log file path (defaults to stdin).")
    parser.add_argument(
        "--format",
        choices=("json", "jsonl", "markdown"),
        default="json",
        help="Output format.",
    )
    args = parser.parse_args(argv)

    text = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
    report = parse_logs(text.splitlines())
    if args.format == "markdown":
        print(render_markdown(report))
    elif args.format == "jsonl":
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
