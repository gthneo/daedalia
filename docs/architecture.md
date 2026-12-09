# Architecture

Daedalia is small on purpose. It is a toolkit that has to run on a locked-down
host, so the dependency list is PyYAML and nothing else, and the module count
is kept low enough that a reader can hold the whole thing in their head.

The organizing idea is a strict separation between three things:

1. **What the environment is** — addresses, ports, paths, credentials. This
   lives in YAML and nowhere else.
2. **What the program does** — probes, checks, mutations. This lives in code
   and is generic.
3. **What happened** — the evidence trail. This lives in JSON lines and is
   append-only.

Every module belongs to exactly one of those three.

---

## Module layout

```
src/daedalia/
  cli.py          the command surface; parses arguments, calls one function per command
  config.py       loading, saving, section ownership, secret references
  schema.py       validation of network.yaml / checks.yaml / actions.yaml
  netinfo.py      raw reads of the local machine: interfaces, gateway, DNS, listeners
  discover.py     raw reads turned into proposals for a human to accept
  setup.py        the interactive `init` wizard
  status.py       read-only reporting of the current state
  checks.py       read-only questions about the environment
  actions.py      mutations, each one journalled before it happens
  rollback.py     the rollback journal and the restore machinery
  transaction.py  journalled configuration writes (init, discover)
  doctor.py       installation and configuration self-check
  evidence.py     the JSON-lines evidence trail
  output.py       console safety for a non-UTF-8 terminal
```

### `cli.py` — the command surface

The CLI is the only place that knows about argument parsing. Every command
module exposes a plain function that takes a `Config` and returns an exit
code. That keeps the commands testable without a subprocess and keeps the
argument-parsing knowledge in one file.

The CLI boundary is also where exceptions become messages. A traceback is a
bug report about the tool, never an answer to the operator's question, so
`main` catches everything and prints one line.

### `config.py` — configuration and secret separation

`Config` holds the merged view of the directory in `data` and the secrets
separately in `secrets`. The merged view is what commands want; the
separation is what makes `secret()` the only door to a credential.

Each file owns a set of top-level sections (`SECTION_FILES`). `save_section`
writes a section back to the file that owns it, preserving whatever else that
file already contained. Without that split, editing one check would rewrite
the whole directory into `network.yaml` and the layout would stop meaning
anything.

`resolve_refs` implements the `${secret:key}` and `${env:NAME}` forms. It
walks nested structures, because a credential usually hides inside a header
map rather than sitting alone as a value.

### `schema.py` — validation with actionable messages

Validation returns a list of `Finding` objects rather than raising. A finding
names the file, the key path, what was expected and what was found, plus a
hint. "A check references a site that does not exist" is a configuration
error, and it is cheaper to find it before the run than during it.

Severity separates *broken* from *suspicious*. A missing `version` field is an
error; a site with no address is a warning, because discovery exists precisely
to fill that in.

### `netinfo.py` — raw reads

This module knows how to ask the operating system things: which interfaces
exist, what the default route is, which resolvers are configured, which TCP
ports are listening. It branches on the platform inside each function so the
caller never has to care.

It uses only the standard library. On Windows it shells out to PowerShell for
`Get-NetIPAddress`, `Get-NetRoute` and `Get-DnsClientServerAddress`; on Linux
it reads `/proc/net/route` and `/proc/net/tcp` and uses an ioctl for
interface addresses; on macOS it parses `ifconfig`, `route` and `netstat`.

Nothing here decides anything. It returns observations.

### `discover.py` — proposals, not decisions

Discovery turns observations into `Proposal` objects. Each proposal carries:

* the key path it would write to,
* the value,
* **where the value came from** — a probe result, a system query, a file;
* **how confident it is** — `high`, `medium` or `low`.

The provenance is not decoration. A proposal without it is a guess, and a
guess that writes itself into a configuration file becomes a fact within a
week.

The confirmation flow accepts or rejects each proposal individually, accepts
everything, or rejects everything. It works from a terminal and from a pipe;
an exhausted pipe behaves like a rejection rather than an error. Without
`--yes` or `--interactive`, discovery writes nothing at all.

Writing is idempotent: a proposal that already matches the configuration is
reported as unchanged and is not rewritten, so running discovery twice does
not churn the file.

### `checks.py` — read-only questions

A check asks a question and answers yes or no with a reason. It never mutates.
Four types ship: `tcp`, `dns`, `http` and `tls`. Each is a function in a
registry, so adding a type means adding one function.

Every check appends an evidence record with a correlation id, so a pass is a
finding rather than a feeling.

### `actions.py` — mutations

An action is held to a higher bar than a check. It:

1. refuses to run without `--yes`;
2. records a rollback entry **before** it changes anything;
3. logs evidence afterwards.

A command action that declares neither `backup_file` nor `undo_argv` cannot
be undone, so it is refused rather than performed. "Every mutation is
reversible" is enforced in code, not left to the operator's judgement.

### `rollback.py` — the journal

The journal is newline-delimited JSON, one file per day, under
`backups/journal`. Each entry records the id, the time, the action, the file
that was touched, the backup path or the fact that the file was new, and the
inverse command when there is one.

Restoring is itself a mutation, so `daedalia rollback` needs `--yes` too. It
refuses to restore from a backup that no longer exists: restoring from a
missing backup would silently destroy the current content, which is exactly
the failure the rollback exists to prevent.

A journal entry has one of three states, and the distinction exists because
"did it work?" is not the only question that matters after a failure:

| State | Meaning |
|---|---|
| `attempted` | The mutation was prepared and journalled, but the outcome is unknown. A command that timed out leaves this state |
| `applied` | The mutation ran and the tool believes it completed |
| `undone` | The mutation was rolled back |

An entry is written in the `attempted` state *before* the child process
starts. A command that times out may have changed something before it was
killed; the tool genuinely does not know, and the operator must still be able
to roll back. The entry therefore stays pending and roll-back-able.

### `transaction.py` — configuration writes are mutations too

`init` and a confirmed `discover` write configuration files, so they go
through the same journal. The original bytes of every file they create or
change are copied aside before the first byte is written, and the entry is
journalled before that. A rollback on a freshly initialised configuration
root removes `network.yaml` again.

### `output.py` — the console is not always UTF-8

A console running a legacy code page cannot represent every character in a
configuration value. Rather than letting a read-only command die with a
`UnicodeEncodeError`, the CLI boundary reconfigures the standard streams to
degrade an unrepresentable character instead of raising. The value still
reaches the operator, lossy rather than lost.

Structured output is different: `daedalia log --json` writes pure ASCII, so
the document is byte-identical across machines and survives any console.

### `evidence.py` — the trail

Records are newline-delimited JSON, one file per day. Every record carries a
correlation id that groups the records of one logical operation, so a
multi-step operation can be pulled out of the trail as a unit.

`daedalia log` reads the trail by age (`--since`), by tail (`--last`), by
correlation (`--correlation`), or as JSON (`--json`), and `--summary` prints
counts by command and status.

### `doctor.py` — is this installation trustworthy?

`doctor` answers one question: can this installation be trusted to run
commands and to be believed when it reports them? That is four checks:
configuration validity, secret separation, log directory writability, and
whether any configuration value is still the shipped example value.

A finding never quotes a credential. A diagnostic that prints the secret it
is complaining about puts the secret into a log file, a terminal
scrollback and a CI transcript. The finding names the path, states the
remediation, and shows a fixed `<redacted>` marker in place of the value.

---

## Data flow

```
        network.yaml  checks.yaml  actions.yaml  secrets.yaml
                \            |            |            /
                 \           |           |           /
                  +----------+-----------+----------+
                             |
                        config.load()
                             |
                    Config (data, secrets)
                             |
          +------------------+------------------+
          |                  |                  |
    schema.validate()   discover()        checks/actions
          |                  |                  |
     doctor findings    Proposal[]         read-only or
                             |             journalled mutation
                    operator confirms              |
                             |                  rollback.Entry
                        config.save_section        |
                             |             rollback journal
                             v                  |
                    network.yaml <---------- evidence.Record
```

The evidence trail is written by every command, including the read-only
ones. A check that passes produces a record; a check that was never run
produces nothing, and the difference is visible.

---

## Design decisions and their reasons

**Configuration is plain YAML, not a database.** A configuration directory
that can be copied, diffed and committed is worth more than one that can be
queried. The toolkit reads a handful of small files.

**Unknown keys are preserved.** The configuration is loaded into plain dicts
rather than typed models, so a key this build does not understand survives a
round trip. A newer Daedalia can add a key without an older one eating it.

**Sections own files.** `checks.yaml` holds checks and nothing else. The
alternative — one file per concern decided by convention — is a convention
that breaks the first time someone adds a section.

**Discovery proposes; it never decides.** Auto-detection is a convenience.
The operator is the authority, and the proposal carries the evidence needed
to make that call.

**A mutation that cannot be undone is not performed.** Not "performed with a
warning" — refused. The tool's promise is that everything it changes can be
changed back, and a command action with no inverse breaks that promise.

**Failures are messages, not tracebacks.** Every command returns an exit code
and prints something the operator can act on.

**Idempotence everywhere.** Running a command twice leaves the same state.
Discovery reports "0 changed" on the second run; `run` records a second
rollback entry only when it actually changed something; `log` and `status`
never write.

---

## Deliberate omissions

**No async.** The checks are network probes with timeouts. Threads would add
complexity for no gain at this scale, and asyncio would be a dependency the
locked-down-host rule forbids.

**No plugin system.** A registry of functions is enough for four check types
and two action types. A plugin loader would need a trust model.

**No automatic retry inside a check.** A retry loop hides the fault the check
exists to find. Retry belongs in the operator's schedule, not in the probe.

**No remote execution.** Daedalia runs where it is installed. Remote
mutation is a different tool with a different risk profile.

**No `~/.config` daemon behaviour.** Nothing runs in the background. Every
action is something a person asked for.
