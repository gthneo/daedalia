# Wi-Fi Roaming Operations Toolkit (`contrib/wifi-roaming`)

Config-driven, standard-library-only tools for auditing multi-AP Wi-Fi roaming, planning
non-overlapping channels from real roaming telemetry, diagnosing macOS client anomalies,
and generating minimal reversible AP/AC patches.

All site inventories, addresses, credentials, logs, and measurements stay **outside**
this directory. Only synthetic RFC 5737 / locally administered documentation examples are
committed.

Full operational playbook: [`docs/playbooks/wifi-roaming/README.md`](../../docs/playbooks/wifi-roaming/README.md)  
Agent workflow definition: [`SKILL.md`](SKILL.md)

## Tools

| Script | Purpose | Mutates state? |
|---|---|---|
| `ac_patch.py` | Compute minimal changed-field patches (dropping `"null"` sentinel strings), verify backup SHA-256, build inverse rollback patches, and diff before/after snapshots with secret redaction | No (prints JSON/JSONL) |
| `channel_planner.py` | Solve 2.4 GHz (`1/6/11`, 20 MHz) and 5 GHz (`80 MHz` dual vs `40 MHz` quad) graph coloring from roaming edge weights, plus lone Wi-Fi 6 sticky-channel mirror check | No |
| `lqm_analyzer.py` | Parse macOS `airportd` compact logs (`LQM: rssi=`, `RX AMPDU`, `p95-lat`, `AWDL`) into per-channel comparisons (`noise`, `beacon_recv_pct`, `rx_dup`, `tx_retrans_pct`, latency) | No |
| `iface_probe.py` | Bind TCP connect probes directly to a physical interface (`IP_BOUND_IF` / `SO_BINDTODEVICE`) to eliminate false-positive `OPEN` results behind TUN/VPN proxies | No |

## Quick start (synthetic example)

```bash
# 1. Plan channels from an external roaming-adjacency JSON file
python3 contrib/wifi-roaming/channel_planner.py \
  --input contrib/wifi-roaming/examples/site.example.json

# 2. Compute a minimal reversible patch and verify backup digest
python3 contrib/wifi-roaming/ac_patch.py plan \
  --current /path/to/before.json \
  --desired /path/to/desired.json \
  --backup /path/to/backup.json \
  --jsonl

# 3. Verify post-change drift matches only intended fields
python3 contrib/wifi-roaming/ac_patch.py diff \
  --before /path/to/before.json \
  --after /path/to/after.json \
  --expect channel,bandwidth,power \
  --jsonl

# 4. Summarize macOS airportd compact logs into a Markdown comparison table
python3 contrib/wifi-roaming/lqm_analyzer.py \
  --input /path/to/airportd.log \
  --format markdown

# 5. Probe a host bypassing local TUN/VPN catch-all routes
python3 contrib/wifi-roaming/iface_probe.py \
  --host 192.0.2.1 --ports 22,23,80,443 --iface en0 --jsonl
```

## Safety and evidence model

- Zero external dependencies (Python 3.10+ stdlib only).
- Read-only by default: these utilities never send write requests to controllers or alter
  host interfaces. Operators or agents apply approved patches separately and log results.
- Every output record in `ac_patch.py` and `iface_probe.py` carries a UTC timestamp,
  `correlation_id`, tool identifier, and redacted fields (`<redacted>`).

## Run tests

```bash
python3 -m unittest discover -s contrib/wifi-roaming/tests -v
```
