# Configuration reference

Daedalia keeps every environment-specific value in YAML under the
configuration directory (`~/.config/daedalia` by default, or
`$DAEDALIA_CONFIG_DIR`, or `--config-dir`).

```
<config-dir>/
  network.yaml     version, sites, dialers, resolvers, logging
  checks.yaml      checks
  actions.yaml     actions
  secrets.yaml     credentials (never committed)
  logs/            evidence trail, one JSON-lines file per day
  backups/         rollback journal and backup payloads
```

Each file owns a set of top-level sections. Daedalia knows which file owns
which section and writes a section back to its own file, so a check never
ends up in `network.yaml` and the directory keeps its meaning.

| File | Sections |
|---|---|
| `network.yaml` | `version`, `sites`, `dialers`, `resolvers`, `logging` |
| `checks.yaml` | `checks` |
| `actions.yaml` | `actions` |
| `secrets.yaml` | *(secrets; read only)* |

---

## `network.yaml`

### `version`

```yaml
version: 1
```

The schema version. Daedalia refuses to load a configuration whose version is
newer than the one it understands, rather than silently reinterpreting it.

### `sites`

A *site* is a machine you talk to. Name it for what it is, not for what its
address happens to be: the address is a property of the site, the name is what
your runbooks talk about.

```yaml
sites:
  gateway:
    role: gateway
    address: 192.0.2.1
    ports:
      dns: 53
      api: 9090
    notes: "main gateway"
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `role` | string | no | Free-form role, e.g. `gateway`, `server`, `workstation` |
| `address` | string | no (warn) | The address of the site. Discovery can fill it in |
| `ports` | mapping | no | Named port numbers, e.g. `{dns: 53}` |
| `notes` | string | no | Anything the operator wants to remember |

Port numbers must be integers between 1 and 65535.

### `dialers`

A *dialer* is an egress endpoint: where traffic goes on its way out.

```yaml
dialers:
  seoul:
    address: 198.51.100.7
    port: 11080
    egress_country: KR
    notes: "residential egress"
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `address` | string | yes | The egress endpoint address |
| `port` | integer | no | The egress port |
| `egress_country` | string | no | Which country the traffic leaves from |
| `notes` | string | no | Free-form notes |

### `resolvers`

DNS servers this host uses. Written by discovery.

```yaml
resolvers:
  resolver:
    address: 192.0.2.53
```

### `logging`

```yaml
logging:
  directory: /var/log/daedalia
```

Defaults to `<config-dir>/logs`. The log directory lives *inside* the
configuration directory by default on purpose: a configuration directory is
then self-contained, and two configurations on one machine never share a
trail.

---

## Check types

Checks live in `checks.yaml` and are always read-only.

```yaml
checks:
  gateway-api:
    type: http
    url: "http://gateway:9090/version"
    description: "gateway control API answers"
```

| Key | Type | Meaning |
|---|---|---|
| `type` | string | Which kind of check this is. Required |
| `description` | string | What the check asks, in words |
| `timeout` | number | Seconds to wait, when the type supports one |
| `site` | string | Name of a site this check refers to |
| `dialer` | string | Name of a dialer this check refers to |

### `tcp`

Opens a TCP connection and reports whether it succeeded.

```yaml
checks:
  gateway-dns-port:
    type: tcp
    address: 192.0.2.1
    port: 53
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `address` | string | yes | Host to connect to |
| `port` | integer | yes | Port to connect to |

### `dns`

Resolves a name, optionally through a specific server.

```yaml
checks:
  gateway-resolves:
    type: dns
    name: api.example.com
    server: 192.0.2.1
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `name` | string | yes | The name to resolve |
| `server` | string | no | The resolver to ask. Without it the system resolver is used |

When `server` is given it may be a `${secret:...}` reference.

### `http`

Performs a GET request and reports the status code.

```yaml
checks:
  gateway-api:
    type: http
    url: "http://gateway:9090/version"
    expect_status: 200
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | string | yes | The URL to fetch |
| `expect_status` | integer | no | Fail unless this status comes back |

Without `expect_status` the check expects a **2xx** status. A 3xx, 4xx or
5xx is a failure: an operator asking "does this answer?" wants to hear that
the service is broken, not that it answered with an error. An explicit
`expect_status` overrides the default, and that override may legitimately be
a non-2xx code.

### `tls`

Completes a TLS handshake and verifies the certificate chain.

```yaml
checks:
  gateway-tls:
    type: tls
    host: api.example.com
    port: 443
    server_hostname: api.example.com
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `host` | string | yes | Host to connect to |
| `port` | integer | no | Port; defaults to 443 |
| `server_hostname` | string | no | Name to verify the certificate against |

---

## Action types

Actions live in `actions.yaml` and change something. They refuse to run
without `--yes`, and every one of them records a rollback entry before it
executes.

`init` and a confirmed `discover` are journalled too: they are configuration
writes, and the original bytes of every file they create or change are
stored. A rollback on a freshly initialised configuration root removes
`network.yaml` again.

```yaml
actions:
  restart-dialer:
    type: command
    argv: ["/usr/bin/systemctl", "restart", "dialer"]
    summary: "restart the dialer service"
    description: "restart the egress dialer"
```

| Key | Type | Meaning |
|---|---|---|
| `type` | string | Which kind of action this is. Required |
| `summary` | string | One line describing the change |
| `description` | string | Longer description |
| `timeout` | number | Seconds before the command is killed |

### `command`

Runs an external command.

```yaml
actions:
  restart-dialer:
    type: command
    argv: ["/usr/bin/systemctl", "restart", "dialer"]
    backup_file: /etc/dialer/config.toml
    undo_argv: ["/usr/bin/systemctl", "stop", "dialer"]
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `argv` | list of strings | yes | The command and its arguments |
| `backup_file` | string | no | A file to copy aside before the command runs |
| `undo_argv` | list of strings | no | The inverse command, run by `daedalia rollback` |

An action must be reversible. It is reversible when it declares either
`backup_file` (the file is copied aside first and restored on rollback) or
`undo_argv` (the inverse command is re-run). A command action that declares
neither is refused: a change nobody can undo is not something this tool will
perform.

### `copy`

Copies a file over another one.

```yaml
actions:
  publish-config:
    type: copy
    src: /etc/dialer/config.toml
    dst: /etc/dialer/config.toml.live
```

| Key | Type | Required | Meaning |
|---|---|---|---|
| `src` | string | yes | File to copy from |
| `dst` | string | yes | File to copy to |

Rollback restores `dst` from the backup taken before the copy, or removes it
when it did not exist before.

---

## Secrets

Credentials never go in `network.yaml`, `checks.yaml` or `actions.yaml`.
They live in `secrets.yaml`, which is gitignored.

```yaml
# secrets.yaml
api_key: "..."
gateway_token: "..."
```

A check or action refers to a secret by *reference*, never by value:

```yaml
checks:
  gateway-api:
    type: http
    url: "http://gateway:9090/version"
    headers:
      Authorization: "Bearer ${secret:api_key}"

actions:
  rotate-token:
    type: command
    argv: ["/usr/bin/set-token", "${secret:gateway_token}"]
```

Two reference forms are understood:

| Form | Resolves to |
|---|---|
| `${secret:key}` | The value at `key` in `secrets.yaml`. A dotted key (`${secret:a.b}`) addresses a nested value |
| `${env:NAME}` | The value of the environment variable `NAME` |

References are resolved anywhere in a check or action, including inside
nested lists and mappings.

A reference that cannot be resolved is an error, not an empty string.
Silently substituting a blank credential would turn a configuration mistake
into a mysterious runtime failure far away from its cause.

`daedalia doctor` reports any credential-shaped value that lives outside
`secrets.yaml`. It is a heuristic, based on the key name, so a value called
`token` in `network.yaml` is reported even if it is harmless.

---

## Configuration directory layout

| Path | Written by | Purpose |
|---|---|---|
| `network.yaml` | `init`, `discover` | Sites, dialers, resolvers, logging |
| `checks.yaml` | hand | Checks |
| `actions.yaml` | hand | Actions |
| `secrets.yaml` | hand | Credentials |
| `logs/*.jsonl` | every command | Evidence trail |
| `backups/journal/*.jsonl` | `run` | Rollback journal |
| `backups/files/*.bak` | `run` | Backup payloads |

Nothing outside this directory is written unless a configuration entry
explicitly names a path.

---

## Validation

`daedalia doctor` validates the configuration against the schema. Each
finding names the file, the key path, what was expected and what was found:

```
  [FAIL] checks.yaml: checks.gateway-api.site: expected a site that exists
         (known: gateway, workstation), found 'nas'
```

The same validation is available programmatically through
`daedalia.schema.validate`, which returns a `ValidationResult` holding a list
of `Finding` objects.
