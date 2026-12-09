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

# 6. Undo the last thing that changed something
daedalia rollback --list
daedalia rollback --last 1 --yes
```

---

## Configuration

Configuration lives in `~/.config/daedalia/` by default, or `--config-dir` to
override. It is plain YAML so it diffs cleanly and can be committed to a
repository as an example.

```
<config-dir>/
  network.yaml     version, sites, dialers, resolvers, logging
  checks.yaml      checks
  actions.yaml     actions
  secrets.yaml     credentials (never committed)
  logs/            evidence trail, one JSON-lines file per day
  backups/         rollback journal and backup payloads
```

```yaml
# config/network.yaml
version: 1

sites:
  gateway:
    address: 192.0.2.1
    ports:
      dns: 53
      api: 9090
    notes: "main gateway"

dialers:
  seoul:
    address: 198.51.100.7
    port: 11080
    egress_country: KR
```

Rules:

- Every address is a **named site or dialer**, never a literal in code.
- Secrets live in `secrets.yaml`, which is `.gitignore`d; `secrets.example.yaml`
  ships the shape. A check or action refers to one as `${secret:key}`.
- A configuration declares `version:` and is migrated, not silently reinterpreted.
- Each file owns its own sections, so editing one check never rewrites the
  whole directory.

The full reference is in [`docs/configuration.md`](docs/configuration.md); the
design is in [`docs/architecture.md`](docs/architecture.md).

---

## Discovery

`daedalia discover` reads the local machine and turns what it finds into
*proposals*. It never writes anything without a human saying yes.

It looks for the local interfaces and their addresses, the default gateway and
the services that answer on it, the machine's DNS servers, and the local ports
that look like named services. Each proposal carries where the value came from
and how confident the tool is:

```
KEY                            VALUE           CONFIDENCE  SOURCE
-----------------------------  --------------  ----------  --------------------------------
resolvers.resolver.address     '192.0.2.53'    medium      system DNS configuration
sites.gateway.address          '192.0.2.1'     high        default route via eth0
sites.gateway.ports.dns        53              high        TCP probe 192.0.2.1:53
sites.thishost.address         '192.0.2.10'    high        local interface eth0
```

| Flag | What it does |
|---|---|
| `--dry-run` | Print the proposals and write nothing. |
| `--interactive` | Ask about each proposal: `y` accepts, `n` rejects, `a` accepts the rest, `r` rejects the rest, `q` stops. |
| `--yes` | Accept every proposal. |

Without `--yes` or `--interactive`, discovery writes nothing at all. Running it
twice reports `wrote 0 value(s)`: discovery is idempotent.

---

## Rollback

Every mutation records a rollback entry *before* it changes anything, so the
change can be walked back later.

```bash
# What can be undone?
daedalia rollback --list

# Undo the most recent change
daedalia rollback --last 1 --yes

# Undo one specific change
daedalia rollback --id 20260101T120000-a1b2c3 --yes
```

`rollback` is itself a mutation, so it refuses without `--yes` exactly as
`run` does. It refuses to restore from a backup that no longer exists, rather
than silently destroying the current content.

A journal entry is in one of three states:

| State | Meaning |
|---|---|
| `attempted` | Journalled before the change, outcome unknown. A command that timed out leaves this state |
| `applied` | The change ran and the tool believes it completed |
| `undone` | The change was rolled back |

An `attempted` entry stays roll-back-able, because a command that was killed
on a timeout may well have changed something before it died.

`init` and a confirmed `discover` are journalled too: they write
configuration files, and the original bytes of every file they touch are
stored. A rollback on a freshly initialised configuration root removes
`network.yaml` again.

An action must be reversible to be allowed to run. A `command` action declares
either `undo_argv` (the inverse command) or `backup_file` (a file to copy
aside and restore); a `copy` action is reversible by construction.

---

## Commands

| Command | Purpose |
|---|---|
| `daedalia init` | Create a configuration skeleton, interactively. |
| `daedalia discover` | Probe the environment and propose configuration values. |
| `daedalia status` | Report current known state. Read-only. |
| `daedalia check <name>` | Run a named check. Read-only. |
| `daedalia run <name>` | Run a named action. Requires an explicit `--yes`. |
| `daedalia log` | Show the evidence trail. |
| `daedalia rollback` | Undo a recorded mutation. Requires an explicit `--yes`. |
| `daedalia doctor` | Verify the installation and configuration. |

### Checks

A check asks a question and answers it. Four types ship: `tcp`, `dns`,
`http` and `tls`.

An `http` check expects a **2xx** status by default: a 503 is a failure with
a non-zero exit code, not a pass. An explicit `expect_status` overrides the
default and may name a non-2xx code.

### The evidence trail

```bash
daedalia log --last 20          # the tail of the trail
daedalia log --since 2h         # only the last two hours
daedalia log --summary          # counts by command and by status
daedalia log --json             # machine-readable records
daedalia log --correlation <id> # every record of one logical operation
```

Every record carries a correlation id, so the records of a single operation
can be pulled out together.

---

## Safety model

- `check` and `status` are always read-only.
- `run` refuses to execute without `--yes`.
- Every mutation records a rollback entry before it executes, and a mutation
  that cannot be undone is refused rather than performed.
- `rollback` refuses without `--yes`.
- `discover` never writes without confirmation; `--dry-run` prints the proposal
  only.
- A diagnostic never prints a credential value; it names the path, states
  the remedy, and shows a fixed `<redacted>` marker.
- The CLI survives a console that cannot represent every character in the
  configuration: the value is degraded rather than the command crashing.
- No command writes outside the configuration directory and the log directory
  unless a config entry explicitly grants it.

---

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
mypy src
```

---

## License

MIT — see [LICENSE](LICENSE).
