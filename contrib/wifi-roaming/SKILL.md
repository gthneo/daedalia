---
name: wifi-roaming-ops
description: Audit multi-AP Wi-Fi environments, plan roaming-aware channels from adjacency weights, diagnose macOS airportd LQM/AWDL/rxdup anomalies, run TUN-safe interface-bound probes, and prepare minimal reversible AP/AC patches with JSONL evidence.
---

# Wi-Fi Roaming Operations Skill

Follow Daedalia's core invariants throughout:

1. **Data external**: Never write real IPs, MACs, BSSIDs, SSIDs, room labels, credentials,
   or raw logs into reusable code or public repositories.
2. **Read-only first**: Collect inventory, leases, RF settings, and client logs before
   proposing any configuration change.
3. **Human approval gate**: Present the channel plan, power changes, and rollback patch
   before modifying any AP/AC setting or disabling any network interface.
4. **Minimal reversible mutations**: Back up the pre-change state (without secrets), patch
   only changed non-null fields, diff before vs after, and retain an inverse rollback patch.
5. **Evidence over claims**: Record structured JSONL outputs with a `correlation_id` and
   verify both controller state and real client telemetry across physical zones.

## Standard workflow

1. **Reachability check (avoid TUN false positives)**  
   Use `iface_probe.py --host <gw> --ports 22,23,80,443 --iface <phys_iface> --jsonl`
   instead of raw `nc -z` when the workstation runs a TUN/VPN proxy.

2. **Channel planning from roaming telemetry**  
   Export undirected AP-to-AP roaming edge weights to an external JSON file matching
   `examples/site.example.json`, then run:
   ```bash
   python3 contrib/wifi-roaming/channel_planner.py --input <site.json>
   ```
   Review:
   - `plan_2g_20mhz`: non-overlapping `1/6/11` at 20 MHz, mid power recommendation.
   - `plan_5g_80mhz` vs `plan_5g_40mhz`: compare residual same-channel conflict weight.
   - `wifi6_sticky_check`: if a lone Wi-Fi 6 AP sits on a client-preferred 5 GHz channel
     (for example channel `44`), apply the conflict-preserving `mirrored_assignment`.

3. **Minimal patch & post-change diff**  
   Before writing to any controller API, save a secret-free backup JSON and run:
   ```bash
   python3 contrib/wifi-roaming/ac_patch.py plan \
     --current <before.json> --desired <desired.json> --backup <backup.json> --jsonl
   ```
   Confirm `patch` omits `"null"` placeholders (which strict controllers often reject).
   After an approved single-AP canary and full rollout, verify zero unintended drift:
   ```bash
   python3 contrib/wifi-roaming/ac_patch.py diff \
     --before <before.json> --after <after.json> \
     --expect channel,bandwidth,power --jsonl
   ```

4. **Client-side RF & AWDL diagnosis (macOS)**  
   Collect compact `airportd` logs locally and pass them to `lqm_analyzer.py`:
   ```bash
   /usr/bin/log show --last 30m \
     --predicate 'process == "airportd" AND (eventMessage CONTAINS "LQM: rssi=" OR eventMessage CONTAINS "LQM-WiFi: RX AMPDU" OR eventMessage CONTAINS "p95-lat" OR eventMessage CONTAINS "AWDL")' \
     --info --style compact \
   | python3 contrib/wifi-roaming/lqm_analyzer.py --format markdown
   ```
   Watch for per-channel divergence in `noise_dbm`, `beacon_recv_pct`, `rx_dup`,
   `tx_retrans_pct`, and `p95_lat_ms`. If one channel shows high `rx_dup` or missed
   beacons even when `AWDL is no longer active`, run the closed-loop `awdl0 down/up`
   comparison in `docs/playbooks/wifi-roaming/README.md` alongside a non-Apple client.

5. **Randomized-MAC walk test**  
   Confirm test client identities before walking because modern mobile OSes rotate
   private MAC addresses per SSID. Pause 15-30 seconds per zone so both controller RSSI
   tables and client LQM windows stabilize.

## Hard stop conditions

- Never commit or attach live inventories, credentials, PPPoE/cloud/mesh secrets,
  raw syslog exports, or screenshots to a public repository or Issue.
- Never toggle interfaces, block repeaters, upgrade firmware, or enable Telnet/SSH
  without explicit operator authorization.
