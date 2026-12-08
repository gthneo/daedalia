# Daedalia

**Config-driven host and network operations toolkit.**

Daedalia separates *what* a system is from *what the program does*. Addresses, ports,
paths, and credentials live in versioned YAML configuration. The program reads
configuration and never hardcodes environment specifics.

Named for Daedalia, the daughter of Daedalus — the builder of the Labyrinth whose
thread guided Theseus out. A daemon's job is the same: thread a path through a
maze of unknowns so the operator can walk out.

---

## Why

Operational scripts usually rot in two ways:

1. **Environment data is welded into the code.** A script that knows `192.168.31.2`
   can only ever run on one network. Change the network and you must edit code,
   which means the script stops being a script and becomes a transcript of one
   particular evening.
2. **The working state is invisible.** You cannot tell whether a script succeeded
   because the network was healthy or because a retry loop hid a real fault.

Daedalia fixes both: externalised configuration, and every run produces an
evidence trail.

---

## Design principles

| Principle | What it means |
|---|---|
| **Data external** | No IPs, ports, or paths in source. `config/` holds them. |
| **Discovery is supervised** | Auto-detection may fill configuration, but only after a human sees the proposal and confirms it. |
| **Evidence over claims** | Every action writes a structured record. "It worked" is not a finding. |
| **Read-only first** | Inspection never mutates. Mutation is a separate, explicit, logged step. |
| **Reversible** | Every mutation has a recorded inverse, or it is refused. |
| **No hidden state** | `daedalia status` must be able to explain the current state from files alone. |

---

## Install

```bash
pip install daedalia
```

From a checkout:

```bash
pip install -e .
```

Requires Python 3.10+. The only runtime dependency is PyYAML.

---

## Quick start

```bash
# 1. Create a configuration skeleton (interactive; asks only what it must)
daedalia init

# 2. Or: let Daedalia discover the environment, and confirm before it writes
daedalia discover --interactive

# 3. Inspect what it found, without changing anything
daedalia status

# 4. Run a check
daedalia check connectivity

# 5. See the evidence trail
daedalia log --last 20
```

---

## Configuration

Configuration lives in `~/.config/daedalia/` by default, or `--config-dir` to
override. It is plain YAML so it diffs cleanly and can be committed to a
repository as an example.

```yaml
# config/network.yaml
version: 1

sites:
  gateway:
    address: 192.168.31.2
    ports:
      dns: 53
      api: 9090
    notes: "main gateway"

dialers:
  seoul:
    address: 10.10.11.187
    port: 11080
    egress_country: KR
```

Rules:

- Every address is a **named site or dialer**, never a literal in code.
- Secrets live in `secrets.yaml`, which is `.gitignore`d; `secrets.example.yaml`
  ships the shape.
- A configuration declares `version:` and is migrated, not silently reinterpreted.

---

## Commands

| Command | Purpose |
|---|---|
| `daedalia init` | Create a configuration skeleton, interactively. |
| `daedalia discover` | Probe the environment and propose configuration values. |
| `daedalia status` | Report current known state. Read-only. |
| `daedalia check <name>` | Run a named check. |
| `daedalia run <name>` | Run a named action. Requires an explicit `--yes`. |
| `daedalia log` | Show the evidence trail. |
| `daedalia doctor` | Verify the installation and configuration. |

---

## Safety model

- `check` and `status` are always read-only.
- `run` refuses to execute without `--yes`.
- Every mutation records a rollback entry before it executes.
- `discover` never writes without confirmation; `--dry-run` prints the proposal only.
- No command writes outside the configuration directory and the log directory
  unless a config entry explicitly grants it.

---

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check .
mypy src
```

---

## License

MIT — see [LICENSE](LICENSE).
