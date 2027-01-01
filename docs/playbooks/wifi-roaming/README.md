# Multi-AP Wi-Fi Roaming Operations Playbook

This playbook captures a vendor-agnostic, reproducible method for auditing multi-floor
Wi-Fi deployments, optimizing channels and roaming thresholds, diagnosing client-side
latency spikes, and maintaining clean IP inventories without leaking site data into
source control.

Companion tools live in [`contrib/wifi-roaming/`](../../../contrib/wifi-roaming/README.md).

## 1. Boundary: keep data external

| Stays local / private doc | Goes into open-source Git |
|---|---|
| Site names, floor plans, room labels, owner names | Generic planning and diagnostic scripts |
| Real IPs, MACs, BSSIDs, SSIDs, public egress | RFC 5737 / locally administered synthetic examples |
| Controller credentials, PPPoE, cloud, mesh keys | `${secret:name}` references and redaction helpers |
| Raw controller dumps, syslog files, screenshots | Unit tests and vendor-agnostic playbooks |

## 2. Six-step operational loop

### Step 1: TUN-safe reachability check

When an operator workstation runs a TUN/VPN client that hijacks broad prefixes, plain
`nc -z` can falsely report closed or unreachable ports as `OPEN`. Always bind active
probes to the physical interface:

```bash
python3 contrib/wifi-roaming/iface_probe.py \
  --host 192.0.2.1 --ports 22,23,80,443 --iface en0 --jsonl
```

On macOS this sets `IP_BOUND_IF`; on Linux it sets `SO_BINDTODEVICE`.

### Step 2: Read-only baseline inventory & randomized-MAC hygiene

Before tuning RF, record one consistent snapshot covering:

1. Gateway / AC model, firmware, WAN mode/MTU, IPv6 state, open management ports.
2. Wired PoE AP inventory (IP, MAC, model, firmware, role, current channel/width/power).
3. Active clients vs DHCP leases vs local ARP table.
4. Roaming/client history logs to build an undirected AP-to-AP roaming edge matrix.

Tip: modern phones enable rotating private Wi-Fi addresses by default, leaving stale
DHCP leases behind after switching SSIDs. Check the IEEE locally administered bit
(second hex digit in `{2, 6, A, E}` of the first octet) to separate randomized mobile
leases from fixed OUI hardware (APs, cameras, printers, IoT modules). For repeatable
multi-zone testing, ask operators to record current test IPs or temporarily switch test
devices to a fixed private MAC.

### Step 3: Graph-coloring channel plan (with Wi-Fi 6 sticky check)

Export the AP list and undirected roaming edge weights to an external JSON file matching
`contrib/wifi-roaming/examples/site.example.json`, then run `channel_planner.py`.

Practical heuristics:

- **2.4 GHz**: lock every AP to `20 MHz` on non-overlapping `{1, 6, 11}` and use medium
  power to reduce cross-floor co-channel contention and sticky 2.4 GHz clients. Disable
  overnight auto-RRM channel shuffling once a manual coloring is applied, or constrain its
  candidate set to `{1, 6, 11}`.
- **5 GHz**: compare a **high-throughput 80 MHz dual non-DFS plan** (e.g. `{44, 157}`)
  against a **low-interference 40 MHz quad non-DFS plan** (e.g. `{36, 44, 149, 157}`)
  using the roaming conflict weight.
- **Mixed Wi-Fi 5/6 sticky-channel trap**: if a site has a *single* Wi-Fi 6 AP placed on
  a client-preferred channel (e.g. UNII-1 channel `44`), dual-band clients may cling to it
  at weak RSSI rather than roaming to a closer Wi-Fi 5 AP. Mirror-swapping the two 5 GHz
  channels (`44 <-> 157`) keeps the graph-coloring conflict weight mathematically
  identical while freeing the high-load Wi-Fi 5 zones.

### Step 4: Canary write, minimal patch, diff verification, rollback

Pitfall observed on embedded web controllers (such as TP-Link SLP-style APIs): GET
endpoints often serialize unsupported capabilities as literal `"null"` strings, and POST
writers reject the full object back (for example with a parameter error code).

Always follow the closed-loop write discipline:

1. Store a secret-free pre-change backup JSON file locally.
2. Run `ac_patch.py plan --current before.json --desired desired.json --backup bak.json`
   to strip `"null"` sentinels and produce both `patch` and `rollback`.
3. Apply to **one canary AP** first, confirm `error_code == 0`, then expand.
4. Run `ac_patch.py diff --before before.json --after after.json --expect channel,bandwidth,power`
   to confirm zero unintended field drift.
5. Keep the `rollback` payload and backup file until multi-zone walk tests pass.

### Step 5: Power balancing & roaming threshold tuning

- When a strong adjacent AP steals clients from the room directly below/beside it, lower
  only that neighbor's 5 GHz power one tier (for example `high -> mid`) and raise the
  5 GHz roam trigger cautiously (for example `-70 -> -65 dBm`) rather than lowering
  every AP globally at once.
- Check vendor capability matrices before enabling `802.11r`: if any AP model in the
  fleet lacks fast-transition support, keep `802.11r` off while keeping `11k`/`11v` on.
- Hidden EasyMesh/backhaul BSS entries can still appear on 5 GHz radios even when every
  AP is wired; verify wired uplink counters before attributing interference to mesh hops.

### Step 6: Diagnosing client-side jitter (`airportd`, `awdl0`, `rxdup`)

When a client reports high ping jitter or low MCS on *one* specific 5 GHz channel even at
strong RSSI (for example `-37 dBm`), compare channels quantitatively instead of guessing:

```bash
/usr/bin/log show --last 30m \
  --predicate 'process == "airportd" AND (eventMessage CONTAINS "LQM: rssi=" OR eventMessage CONTAINS "LQM-WiFi: RX AMPDU" OR eventMessage CONTAINS "p95-lat" OR eventMessage CONTAINS "AWDL")' \
  --info --style compact \
| python3 contrib/wifi-roaming/lqm_analyzer.py --format markdown
```

Interpretation guide:

- **Elevated `p95_lat_ms` only during `AWDLRealTimeMode` / active peer sessions**:
  consistent with single-radio off-channel hopping between the infra channel and the
  AWDL social channel.
- **Persistent missed beacons (`beacon_recv_pct < 85%`), elevated `noise_dbm`, or high
  `rx_dup` even after `AWDL is no longer active`**: suspect either idle off-channel
  scanning on that channel, external adjacent interference, or AP firmware/PHY
  compatibility (isolate by testing a non-Apple client on the same AP and comparing an
  alternate `802.11ax` AP such as a hotspot).

Optional closed-loop verification on macOS (requires operator approval and `sudo`; restores
`awdl0` immediately after measurement):

```bash
ifconfig awdl0 | grep -E "awdl0:|status:" \
&& ping -c 20 -i 0.2 --apple-time 192.0.2.1 \
&& sudo ifconfig awdl0 down \
&& ifconfig awdl0 | grep -E "awdl0:|status:" \
&& ping -c 20 -i 0.2 --apple-time 192.0.2.1 \
&& sudo ifconfig awdl0 up \
&& ifconfig awdl0 | grep -E "awdl0:|status:"
```

If interrupted with `Ctrl+C`, restore `awdl0` explicitly:

```bash
sudo ifconfig awdl0 up && ifconfig awdl0 | grep status:
```

## 3. Repeatable multi-zone walk test

1. Anchor a coordinate system at the wiring closet / main gateway `(0, 0, 0)`.
2. Walk with at least two devices simultaneously: pause **15-30 seconds** directly below
   each AP, near exterior windows (to spot neighbor bleed), and in edge zones (garages,
   courtyards) where concrete attenuation may exceed 40 dB.
3. Keep floor coordinates and interactive visual maps in external local storage, never
   hardcoded in reusable scripts.
4. For legacy 2.4 GHz repeaters with unknown attached IoT devices, prefer an approved
   temporary MAC block over blind power-off so any dependent IoT node surfaces cleanly.
