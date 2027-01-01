#!/usr/bin/env python3
"""Graph-coloring Wi-Fi channel planner driven by roaming-adjacency weights.

Reads externalized JSON site definitions (AP inventory + undirected roam counts),
evaluates 2.4 GHz (1/6/11, 20 MHz) and 5 GHz (80 MHz dual vs 40 MHz quad) plans,
and checks Wi-Fi 6 sticky-channel mirror swaps. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

CHANNELS_2G_DEFAULT = (1, 6, 11)
CHANNELS_5G_80M_DEFAULT = (44, 157)
CHANNELS_5G_40M_DEFAULT = (36, 44, 149, 157)


def build_adjacency(
    ap_ids: list[str],
    edges: list[dict[str, Any]],
) -> dict[str, dict[str, int]]:
    """Build a symmetric undirected weighted adjacency map from roaming edges."""
    adj: dict[str, dict[str, int]] = {ap_id: defaultdict(int) for ap_id in ap_ids}
    valid = set(ap_ids)
    for edge in edges:
        src = str(edge["a"])
        dst = str(edge["b"])
        weight = int(edge.get("weight", 1))
        if src == dst or weight <= 0 or src not in valid or dst not in valid:
            continue
        adj[src][dst] += weight
        adj[dst][src] += weight
    return {k: dict(v) for k, v in adj.items()}


def conflict_weight(
    assignment: dict[str, int],
    edges: list[dict[str, Any]],
) -> int:
    """Return total roaming weight shared by AP pairs assigned to the same channel."""
    total = 0
    for edge in edges:
        src = str(edge["a"])
        dst = str(edge["b"])
        weight = int(edge.get("weight", 1))
        if src != dst and weight > 0 and assignment.get(src) == assignment.get(dst):
            total += weight
    return total


def solve_coloring(
    ap_ids: list[str],
    edges: list[dict[str, Any]],
    palette: tuple[int, ...],
    *,
    exact_limit: int = 12,
) -> dict[str, Any]:
    """Assign channels from palette minimizing same-channel roaming edge weight.

    Uses exact branch-and-bound up to ``exact_limit`` APs (with symmetry breaking on
    the first node), and deterministic weighted-degree greedy for larger graphs.
    """
    if not ap_ids:
        return {"assignment": {}, "conflict_weight": 0, "total_weight": 0, "method": "exact"}
    if not palette:
        raise ValueError("channel palette must not be empty")

    adj = build_adjacency(ap_ids, edges)
    total_w = sum(
        int(e.get("weight", 1))
        for e in edges
        if e.get("a") != e.get("b") and int(e.get("weight", 1)) > 0
    )
    order = sorted(ap_ids, key=lambda n: (-sum(adj[n].values()), n))

    if len(order) > exact_limit:
        chosen: dict[str, int] = {}
        for node in order:
            best_ch = min(
                palette,
                key=lambda ch: (
                    sum(w for nb, w in adj[node].items() if chosen.get(nb) == ch),
                    palette.index(ch),
                ),
            )
            chosen[node] = best_ch
        return {
            "assignment": dict(sorted(chosen.items())),
            "conflict_weight": conflict_weight(chosen, edges),
            "total_weight": total_w,
            "method": "greedy",
        }

    best_cost = total_w + 1
    best_assign: dict[str, int] = {}
    current: dict[str, int] = {}

    def dfs(idx: int, cost: int) -> None:
        nonlocal best_cost, best_assign
        if cost >= best_cost:
            return
        if idx == len(order):
            best_cost = cost
            best_assign = dict(current)
            return
        node = order[idx]
        choices = (palette[0],) if idx == 0 else palette
        for ch in choices:
            delta = sum(w for nb, w in adj[node].items() if current.get(nb) == ch)
            current[node] = ch
            dfs(idx + 1, cost + delta)
            del current[node]

    dfs(0, 0)
    return {
        "assignment": dict(sorted(best_assign.items())),
        "conflict_weight": best_cost,
        "total_weight": total_w,
        "method": "exact",
    }


def mirror_swap_palette(
    assignment: dict[str, int],
    palette: tuple[int, ...],
) -> dict[str, int]:
    """Reverse-map a channel assignment within the same palette (conflict-preserving)."""
    if len(palette) != 2:
        return dict(assignment)
    first, second = palette
    return {ap: (second if ch == first else first) for ap, ch in assignment.items()}


def evaluate_wifi6_mirror(
    aps: list[dict[str, Any]],
    assignment_5g: dict[str, int],
    palette_5g: tuple[int, ...],
    preferred_channel: int | None = None,
) -> dict[str, Any]:
    """Detect when a lone Wi-Fi 6 AP occupies a client-preferred 5 GHz channel.

    In mixed Wi-Fi 5/6 fleets, some clients cling to a distant lone Wi-Fi 6 AP when it
    sits on their preferred channel (e.g. UNII-1 ch 44) instead of roaming to a closer
    Wi-Fi 5 AP. For a 2-channel palette, mirroring preserves conflict weight exactly.
    """
    ax_aps = [str(ap["id"]) for ap in aps if bool(ap.get("is_wifi6", False))]
    if len(palette_5g) != 2 or len(ax_aps) != 1 or preferred_channel is None:
        return {"recommend_mirror": False, "wifi6_aps": ax_aps, "reason": "not applicable"}
    sole_ax = ax_aps[0]
    if assignment_5g.get(sole_ax) == preferred_channel:
        return {
            "recommend_mirror": True,
            "wifi6_aps": ax_aps,
            "preferred_channel": preferred_channel,
            "mirrored_assignment": mirror_swap_palette(assignment_5g, palette_5g),
            "reason": (
                f"sole Wi-Fi 6 AP '{sole_ax}' occupies preferred channel {preferred_channel}; "
                "mirror-swap palette to avoid sticky weak-RSSI associations"
            ),
        }
    return {
        "recommend_mirror": False,
        "wifi6_aps": ax_aps,
        "preferred_channel": preferred_channel,
        "reason": f"sole Wi-Fi 6 AP '{sole_ax}' is not on preferred channel {preferred_channel}",
    }


def plan_site(
    site_data: dict[str, Any],
    *,
    preferred_5g_channel: int | None = 44,
) -> dict[str, Any]:
    """Produce a complete 2.4 GHz and 5 GHz comparison plan for a site JSON config."""
    aps = site_data.get("aps", [])
    edges_2g = site_data.get("edges_2g") or site_data.get("edges", [])
    edges_5g = site_data.get("edges_5g") or site_data.get("edges", [])
    ap_ids = [str(ap["id"]) for ap in aps]

    plan_2g = solve_coloring(ap_ids, edges_2g, CHANNELS_2G_DEFAULT)
    plan_5g_80 = solve_coloring(ap_ids, edges_5g, CHANNELS_5G_80M_DEFAULT)
    plan_5g_40 = solve_coloring(ap_ids, edges_5g, CHANNELS_5G_40M_DEFAULT)
    mirror_note = evaluate_wifi6_mirror(
        aps,
        plan_5g_80["assignment"],
        CHANNELS_5G_80M_DEFAULT,
        preferred_channel=preferred_5g_channel,
    )

    return {
        "site": site_data.get("site", "unnamed"),
        "ap_count": len(ap_ids),
        "plan_2g_20mhz": plan_2g,
        "plan_5g_80mhz": plan_5g_80,
        "plan_5g_40mhz": plan_5g_40,
        "wifi6_sticky_check": mirror_note,
        "recommendations": {
            "2g_bandwidth_mhz": 20,
            "2g_power_tier": "mid",
            "5g_high_throughput_palette": list(CHANNELS_5G_80M_DEFAULT),
            "5g_low_interference_palette": list(CHANNELS_5G_40M_DEFAULT),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Plan non-overlapping Wi-Fi channels from a roaming adjacency file."
    )
    parser.add_argument("--input", required=True, help="Path to external site JSON.")
    parser.add_argument(
        "--preferred-5g-channel",
        type=int,
        default=44,
        help="Preferred 5 GHz channel for Wi-Fi 6 sticky check (0 to disable).",
    )
    parser.add_argument("--jsonl", action="store_true", help="Emit single-line JSON.")
    args = parser.parse_args(argv)

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    preferred = args.preferred_5g_channel or None
    result = plan_site(data, preferred_5g_channel=preferred)
    if args.jsonl:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
