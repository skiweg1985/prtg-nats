---
title: Configuration reference
role: operator
updated: 2026-12-23
---

# Configuration reference

Every setting of the stack, in one place. Two files carry configuration, and
they are read by different things:

| File | Read by | Written by |
| --- | --- | --- |
| `.env` | Compose, the shell tooling, the web platform | `./prtg-nats setup` or `./prtg-nats config --edit` |
| `runtime/conf/nats-server.conf` | the NATS container | generated, never edited by hand |

Run `sudo ./prtg-nats setup` on a new host, even if you prepared `.env` by
hand. Compose checks for `conf/nats-server.conf`, `certs/ca.pem`,
`certs/server.pem` and `certs/server-key.pem` in the runtime volume. If any
file is missing or empty, it stops before starting NATS, the management API
or the proxy. `setup` starts the API separately to create these files.

To change existing settings, use the same dialog. It validates each entry
and copies the previous file to `.env.bak-<timestamp>` beside it:

```bash
sudo ./prtg-nats config --edit
```

Show the effective values, and whether each one comes from `.env` or from a
default:

```bash
./prtg-nats config
```

Editing `.env` by hand is supported for automation; the template with the
same options is [.env.example](../../.env.example). `.env` is written with
mode `600` and is never committed.

## Site settings

These have no default because no default could be right. `setup` refuses to
finish without them.

| Name | Description | Type | Default | Required | Example |
| --- | --- | --- | --- | --- | --- |
| `NATS_FQDN` | Name of the NATS server. Has to resolve in DNS; it becomes the SAN of the server certificate, and the PRTG core and every probe connect through it | hostname | – | yes | `nats.example.com` |
| `NATS_HOST_IP` | Host address the containers publish their ports on | IPv4 address | – | yes | `192.0.2.10` |
| `PRTG_CORE_IP` | Address of the PRTG core. The overlay routes `prtgmpprobe` 4.x traffic to it, and it is used for firewall rules and documentation | IPv4 address | – | yes | `192.0.2.20` |

`NATS_FQDN` and `NATS_PORT` are the single source for the NATS endpoint. They
apply at once to the server configuration, the Docker port binding, the check
commands, every generated probe configuration and the bootstrap script an
invitation hands out - changing them is one operation, and it belongs in a
maintenance window. The details are under
[Changing a setting safely](#changing-a-setting-safely).

An invitation is refused while `NATS_FQDN` is unset. The bootstrap passes the
endpoint to `install-mpp.sh`, which has no default for it and would otherwise
ask at a prompt that a script running from a pipe cannot answer.

> [!NOTE]
> A generated probe configuration always receives `NATS_FQDN`, never
> `NATS_HOST_IP` - a name survives a move to another host, an address does
> not. The server certificate carries both, so a probe that cannot resolve
> the name has a way in: point it at the address and the TLS check still
> passes. An installation from before this change needs
> `sudo ./prtg-nats renew-certificate` once for the address to appear.

## Ports and certificate

| Name | Description | Type | Default | Required | Example |
| --- | --- | --- | --- | --- | --- |
| `NATS_PORT` | TLS client port used by the PRTG core and every probe | port | `23561` | no | `23561` |
| `CA_HTTP_PORT` | Port the public CA is served on over HTTP | port | `80` | no | `8080` |
| `CA_ORGANIZATION` | Organisation in the subject of the generated CA. Affects a new CA only - changing it later does not reissue anything | string | `PRTG NATS` | no | `Example Ltd` |

If port `80` cannot be used operationally, set `CA_HTTP_PORT` and install new
probes with `--ca-url http://FQDN:PORT/nats-ca.pem`. The NATS TLS port is
unaffected.

## Overlay network

The optional WireGuard tunnel between this host and the probes. It is not
configured here: its settings live in the runtime and are set from
**Infrastructure → Overlay** or with `./prtg-nats overlay enable`. That is on
purpose - `.env` sits beside the checkout on the host, which the API container
does not have, so anything kept there is something an administrator would have
to reach a shell for.

| Setting | Description | Default |
| --- | --- | --- |
| endpoint | The address probes dial to reach the hub, and the UDP port | – / `51820` |
| subnet | The overlay's own address range. The hub takes the first address, probes the rest | `10.83.0.0/16` |
| default mode | What a newly enrolled probe starts with | `auto` |

The endpoint has to be reachable exactly when `NATS_FQDN` is not: on a site
whose NATS address is internal, this is the public one. Setting it to
`NATS_HOST_IP` is refused - the tunnel would have to carry its own endpoint,
and a probe switching over would lose both paths at once.

The three modes decide when a probe's NATS traffic uses the tunnel. `off`
builds none. `auto` keeps the tunnel up and routes NATS through it only while
the direct path is down. `on` always routes it through, and a tunnel that
stops handshaking in that mode is reported rather than worked around - `on`
that quietly fell back would be `auto` under another name. The management
channel uses the overlay address in `auto` and `on`, falling back to the
probe's ordinary address.

The address range cannot be changed while probes hold addresses from it; take
them off the overlay first. Anything narrower than `/30` or wider than `/8` is
refused. A change replaces the running hub: it applies a new port and new
peers in place, but its own address only when the interface is created again.

Turning the overlay on needs the `overlay.enable` permission, which only the
administrator role carries. It creates a container with network-admin rights
in this host's network namespace - the same decision `system.update` guards.
Moving a probe between the tunnel and the direct path is `overlay.manage`, and
an operator has it.

### Files under `runtime/overlay/`

Its own directory rather than `runtime/private/`, because the hub container
mounts it and has no business being able to read the CA key next door.

| File | What it is |
| --- | --- |
| `settings` | whether the overlay is on, and what it is |
| `hub-key` | the hub's private key, and the one thing here that cannot be regenerated |
| `hub.pub` | its public half, which every probe is configured with |
| `prtgnats0.conf` | the rendered interface and one peer block per probe |
| `core-forward` | `PRTG_CORE_IP` and the probe adapter port, which the hub lets through to the core |

`prtgnats0.conf` and `core-forward` are generated from the probe inventory and
`.env`, so they can always be rebuilt. `hub-key` cannot: a runtime restored
without it means every probe has to be put on the overlay again.

## PRTG core

Set up the optional read-only API under **Settings → PRTG core**. With a
core URL and token, the platform reads probe names and connection states from
PRTG. Without them, it uses the enrollment name and the registration recorded
here. The connection settings live in the runtime, outside `.env`.

| Setting | Description | Default |
| --- | --- | --- |
| core URL | The PRTG API v2 address, `https://` only, e.g. `https://prtg.example.test:1616`. A trailing `/api/v2` is removed | – |
| web URL (`web_url`) | HTTP or HTTPS base address of the classic PRTG interface for links to `probe.htm`, e.g. `https://ui.example.test:8443`. Clear it to use the default | `https://` and the core host, without its API port or path |
| API token | An API key created in PRTG; read access is enough. Sent as `Authorization: Bearer` | – |
| CA bundle | PEM certificates that issued the core's certificate, for a core with an internal CA | system trust store |

The token is a secret: it is stored with mode 0600, never returned by the API,
never logged and never part of a job event or an audit record. An empty token
field keeps the stored one; removing it is a separate action. A save is
checked as a whole before anything is written: a refused URL or CA bundle
leaves the stored settings as they were. Changing the settings needs
`system.settings`.

The platform sends the token only to the API and always verifies its TLS
certificate. If an internal CA issued the certificate, supply that CA in the
bundle. Use the host name on the certificate in the core URL. An IP address
will fail verification if the certificate lists only a host name.

**How probes are linked.** PRTG does not expose the probe GUID. Every minute
by default, the platform reads the list of PRTG probes, following all pages.
It links probes automatically when an enrollment name matches exactly one
unlinked probe here and one available object in PRTG. If several match on
either side, choose the object on the probe page. You can also enter the
object id, the number after `id=` in the PRTG address.

The link lives in the probe inventory as `PRTG_OBJECT_ID`. It survives a
rename in PRTG. If the object disappears, the platform keeps the link until
you change or remove it. When you remove a link, the platform skips that
object for this probe on subsequent checks until you select it again.
Choosing a different object preserves earlier decisions.

Object ids are specific to a core. Changing the host or port of the configured
core removes all links, records each removal in the audit and clears all
declined ids. The next sync matches probes by name on the new core. Changing
only the API token, CA bundle or web URL preserves links and declined ids.
Clearing the API address pauses the checks. Restoring the same host and port
keeps the links and declined ids, even after a restart.

If the core stops answering or rejects the token, the last observation stays
visible with its original timestamp. After three sync intervals it counts as
stale. A failed read never switches the display to manual registration.

### Files under `runtime/private/prtg/`

| File | What it is |
| --- | --- |
| `settings` | the API address (`CORE_URL`), optional web address (`WEB_URL`) and previous core (`LINKS_CORE`) while the API address is empty |
| `api-token` | the API token, mode 0600 |
| `ca-bundle.pem` | the CA bundle, when one was given |

## Management channel

| Name | Description | Type | Default | Required | Example |
| --- | --- | --- | --- | --- | --- |
| `MPP_SSH_SOURCE_CIDR` | Source range the restricted management key is accepted from, written into the `from="…"` restriction on every probe | CIDR | `NATS_HOST_IP/32` | no | `192.0.2.0/24` |
| `IPERF_SSH_SOURCE_CIDR` | The same for iperf measurement endpoints. Several ranges are allowed, separated by commas | CIDR list | none | no | `203.0.113.7/32,192.0.2.0/24` |

The default is the tightest one that works: the key is valid from the NATS
host and nowhere else. Widen it only when the outgoing address is not stable -
a NAT gateway, or a second management host - and then to the smallest range
that covers it. A change takes effect on a probe with its next configuration
rollout.

`IPERF_SSH_SOURCE_CIDR` has no such default on purpose. A probe sees this
installation under its internal address, which is what `NATS_HOST_IP` holds. A
measurement endpoint often stands on a public network and sees it under the
address this site leaves with, and nothing here can derive that one. Left
unset, every endpoint invitation has to name its own range; setting it here
pre-fills the field for endpoints that share one.

A range that names the wrong network is the one mistake this platform cannot
repair by itself: the management key is written on the endpoint, the channel
never opens, and correcting it means editing
`/var/lib/prtg-nats-iperf/.ssh/authorized_keys` on that host. The enrolment
prints the rule it wrote for exactly that reason, and the first successful
contact logs the address the endpoint actually saw - so the next invitation can
be filled in with a measured value instead of a guess.

Endpoints reached both internally and from the outside take both ranges at
once, which is what the comma is for.

## Web platform

| Name | Description | Type | Default | Required | Example |
| --- | --- | --- | --- | --- | --- |
| `WEB_HTTPS_PORT` | Host port of the web interface; TLS terminates in the reverse proxy. Also part of the interface address probes put into the links to a sensor log run | port | `443` | no | `9443` |
| `PROBE_CHANNEL_PORT` | Host port where probes report back over the return channel; requires a client certificate from the probe CA | port | `8443` | no | `8444` |
| `WEB_FQDN` | Name the certificate of the web interface is issued for | hostname | value of `NATS_FQDN` | no | `admin.example.com` |

The default for `WEB_FQDN` is right for a single-server installation. Set it
only when the interface is reached under a different name than the NATS
endpoint.

`WEB_HTTPS_PORT` defaults to `443` because a port above 1024 is filtered in
enough client networks to make it a poor default - and a browser that reaches
`CA_HTTP_PORT` over plain HTTP is redirected to whatever this port is, so
moving it stays invisible to whoever only types the host name.

`PROBE_CHANNEL_PORT` is the return channel's listener on the same reverse
proxy ([ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md)).
It serves the interface certificate, but the TLS handshake completes only with
a client certificate signed by the probe CA, and only the `/probe/v1` routes
answer there. A browser has no such certificate, which is why the port cannot
be shared with the interface: the API refuses to start when
`PROBE_CHANNEL_PORT` equals `WEB_HTTPS_PORT`. Probes have to reach this port
on the platform host - see the firewall requirements in
[Installing the web platform](../web/install.md).

## Where the shell tooling looks for the runtime

The installation lives in the `prtg-nats-runtime` volume. `prtg-nats` and the
scripts under `libexec/` read the volume's mountpoint from Docker, so neither
of these is normally set. They are environment variables, not `.env` keys: they
change where a single command looks, which is not a property of the
installation.

| Name | Description | Type | Default | Required | Example |
| --- | --- | --- | --- | --- | --- |
| `PRTG_NATS_RUNTIME_DIR` | Use this directory as the runtime instead of looking the volume up | path | the volume's mountpoint | no | `/srv/prtg-nats/runtime` |
| `PRTG_NATS_RUNTIME_VOLUME` | Look up a different volume | string | `prtg-nats-runtime` | no | `prtg-nats-runtime-restored` |

`PRTG_NATS_RUNTIME_DIR` is what a nested environment needs: the end-to-end test
drives `prtg-nats` from inside a container that talks to the host's Docker
socket, where the host's mountpoint does not resolve. It also serves a restore,
together with `PRTG_NATS_RUNTIME_VOLUME` - see
[Operations](../guides/operations.md#restore).

When the volume does not exist yet, the tooling falls back to `runtime/` beside
the checkout, so the help and `config` still work on a machine that has not
been set up. [Web administrator recovery](cli.md#web-administrator-recovery)
never uses that fallback.

### Keys under `runtime/private/`

Nothing here is configured; the files are listed because a backup that misses
one of them is a backup that cannot manage the fleet afterwards.

| File | What it is |
| --- | --- |
| `ca-key.pem` | the CA that signs the NATS server and client certificates |
| `ssh/prtg-nats-mpp-admin` | the management key that opens the probe channel |
| `ssh/known_hosts` | the pinned host keys of every enrolled probe, filed under the address it was enrolled at and under `prtg-nats-probe-USER`, which is what management calls verify against ([ADR 0011](../architecture/decisions/0011-a-probe-is-reached-by-identity-not-by-address.md)) |
| `helper-signing-key.pem` | signs the probe helper before it is sent over the channel |
| `helper-signing.pub` | the public half, installed on a probe during enrollment |
| `probe-ca/ca-key.pem` | the probe client CA that signs the certificates probes report back with, separate from the NATS CA ([ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md)) |
| `probe-ca/ca.pem` | its certificate; the proxy reads a copy as `web-certs/probe-ca.pem` |
| `prtg/` | the PRTG core URL, API token and CA bundle - see [PRTG core](#prtg-core) |

The signing pair is created on first use, so an installation from before it
existed grows one the moment a helper update or an enrollment needs it. Losing
it means the probes reject every further helper update until they are enrolled
again - see
[ADR 0006](../architecture/decisions/0006-signed-helper-updates.md).

The probe client CA is created the same way: at startup, or by the first
enrollment that needs it. A probe certificate is valid for 90 days and names
the probe's NATS username, never its address. Losing the CA means every probe
needs a new certificate, which a repair or a fresh enrollment issues over the
management channel.

### Trusted CAs

| Path under `runtime/` | What it is |
| --- | --- |
| `trusted-cas/SHA256.pem` | an outside CA that can be assigned to probes, one certificate per file, named after its fingerprint |
| `trusted-cas/SHA256.new-probes` | empty; marks the CA as assigned to every newly enrolled probe |
| `probes/USER.trusted-cas` | the fingerprints assigned to that probe, one per line; missing when there are none |

Both are written by the web interface, contain no secrets and are part of a
runtime export.

## Backend settings

The management API reads its own settings from the environment, prefixed with
`PRTG_NATS_WEB_`, and falls back to `.env`. Every one has a default that works;
the container image sets what it needs. They are listed here because they are
what a support case asks about, not because they normally need changing.

<details>
<summary>All <code>PRTG_NATS_WEB_*</code> settings</summary>

### Identity and paths

| Name | Description | Type | Default | Required |
| --- | --- | --- | --- | --- |
| `PRTG_NATS_WEB_ENVIRONMENT` | `production` or `development`. Production refuses the development sign-in | string | `production` | no |
| `PRTG_NATS_WEB_DEBUG` | Verbose error output | bool | `false` | no |
| `PRTG_NATS_WEB_PROJECT_DIR` | One tree holding both roots below. Setting this alone configures a whole installation, which is what local development and the tests want | path | `/opt/prtg-nats-server` | no |
| `PRTG_NATS_WEB_ASSET_DIR` | Files that ship with the release: templates, sensors, on-target scripts. Read-only, replaced wholesale by a new image | path | `PROJECT_DIR` | no |
| `PRTG_NATS_WEB_RUNTIME_DIR` | State this installation owns: keys, credentials, inventory, database. The only part worth backing up | path | `PROJECT_DIR/runtime` | no |
| `PRTG_NATS_WEB_DATABASE_URL` | Override for the database. Empty means `runtime/web.db` | string | derived | no |
| `PRTG_NATS_WEB_RESTORE_MAX_UPLOAD_BYTES` | Maximum restore upload including multipart framing (1 GiB) | bytes | `1073741824` | no |
| `PRTG_NATS_WEB_RESTORE_MAX_UNCOMPRESSED_BYTES` | Maximum size of all files in a runtime export (4 GiB), including the manifest | bytes | `4294967296` | no |
| `PRTG_NATS_WEB_RESTORE_MAX_MEMBERS` | Maximum number of tar entries, including directories | int | `50000` | no |

Two roots, because they have different lifetimes. The container image carries
the assets at `/opt/prtg-nats` and mounts the runtime volume at
`/srv/prtg-nats/runtime`; `compose.yaml` sets both. They fall together under
`PROJECT_DIR` when neither is set, which is the shape a checkout has.

Paths below the runtime root - certificates, credentials, the probe inventory,
the management key - are **not** configurable. They are derived exactly the way
`libexec/common.sh` derives them, because a second, silently diverging truth is
worse than an inflexible one.

### HTTP and sessions

| Name | Description | Type | Default | Required |
| --- | --- | --- | --- | --- |
| `PRTG_NATS_WEB_HOST` | Bind address. Loopback, because Caddy is the only thing that opens a port | string | `127.0.0.1` | no |
| `PRTG_NATS_WEB_PORT` | Bind port | port | `8100` | no |
| `PRTG_NATS_WEB_CORS_ORIGINS` | Additional allowed origins | list | empty | no |
| `PRTG_NATS_WEB_SESSION_COOKIE_NAME` | Name of the session cookie | string | `prtg_nats_session` | no |
| `PRTG_NATS_WEB_SESSION_COOKIE_SECURE` | Send the cookie over HTTPS only. Off for plain-HTTP development | bool | `true` | no |
| `PRTG_NATS_WEB_SESSION_LIFETIME_HOURS` | Absolute session lifetime | int | `12` | no |
| `PRTG_NATS_WEB_SESSION_IDLE_TIMEOUT_MINUTES` | Idle timeout | int | `60` | no |

### Sign-in throttling

| Name | Description | Type | Default | Required |
| --- | --- | --- | --- | --- |
| `PRTG_NATS_WEB_LOGIN_MAX_ATTEMPTS` | Failed attempts before the lockout starts | int | `5` | no |
| `PRTG_NATS_WEB_LOGIN_LOCKOUT_BASE_SECONDS` | First lockout, doubled on each further failure | int | `5` | no |
| `PRTG_NATS_WEB_LOGIN_LOCKOUT_MAX_SECONDS` | Ceiling for the lockout | int | `900` | no |

### Adapters and background work

| Name | Description | Type | Default | Required |
| --- | --- | --- | --- | --- |
| `PRTG_NATS_WEB_NATS_MONITORING_URL` | Where the NATS monitoring endpoint is read from | URL | `http://127.0.0.1:8222` | no |
| `PRTG_NATS_WEB_DOCKER_SOCKET` | Docker socket for the lifecycle actions. Without it, restart and backup disappear from the interface and everything else keeps working | path | `/var/run/docker.sock` | no |
| `PRTG_NATS_WEB_SSH_CONNECT_TIMEOUT_SECONDS` | Timeout for reaching a probe | int | `10` | no |
| `PRTG_NATS_WEB_SSH_COMMAND_TIMEOUT_SECONDS` | Timeout for one management request | int | `120` | no |
| `PRTG_NATS_WEB_JOB_WORKER_COUNT` | Concurrent job workers | int | `4` | no |
| `PRTG_NATS_WEB_INVENTORY_SYNC_INTERVAL_SECONDS` | How often `runtime/` is re-read | int | `60` | no |
| `PRTG_NATS_WEB_PRTG_STATUS_INTERVAL_SECONDS` | Seconds between reads of the PRTG probe list when the API is configured. At least `1` | int | `60` | no |
| `PRTG_NATS_WEB_OBSERVED_STATE_STALE_AFTER_SECONDS` | Age at which a probe's reported state counts as stale. Only the ceiling for a probe nothing has touched - a job refreshes the probes it worked on when it ends | int | `300` | no |
| `PRTG_NATS_WEB_CERTIFICATE_EXPIRY_WARNING_DAYS` | Lead time for the certificate warning | int | `30` | no |
| `PRTG_NATS_WEB_SENSOR_LOG_RETENTION_DAYS` | How many days of [sensor logs](#sensor-logs) are kept. At least `1` | int | `14` | no |
| `PRTG_NATS_WEB_PROBE_CHANNEL_SILENCE_MINUTES` | How long a probe's return channel may stay quiet before it counts as silent, raises a warning and gets a repair job. Keep it well above the probe's 5-minute heartbeat. See [sensor logs](#sensor-logs). At least `1` | int | `15` | no |
| `PRTG_NATS_WEB_PROBE_CHANNEL_BUFFER_MB` | How much the return channel on each probe buffers while the platform is out of reach; beyond it the oldest records are dropped and reported as a gap. Reaches a probe with its next channel install, helper update or repair. `1` to `1024` | int | `20` | no |
| `PRTG_NATS_WEB_UPDATE_CHECK_INTERVAL_SECONDS` | How often to ask the repository whether the update channel has something new. `0` turns the check off. The channel itself is chosen on the *Updates* page; `PRTG_NATS_WEB_UPDATE_BRANCH`, which pinned a branch before, is no longer read and logs a warning when set | int | `3600` | no |
| `PRTG_NATS_WEB_GIT_COMMIT` | Which commit this image was built from. Set by the build, not by hand - an image with an empty value reports its version as unknown | string | – | no |
| `PRTG_NATS_WEB_GIT_REF` | The branch that build came from, same source | string | – | no |
| `PRTG_NATS_WEB_GIT_VERSION` | What `git describe --tags` called that build, e.g. `v0.2.0` or `v0.2.0-3-gabc123`. Empty until the repository has tags, and the commit is shown instead | string | – | no |

Updating this installation from the interface needs a route to the repository.
The updater uses a deploy key at `runtime/private/ssh/git-deploy` if one is
there, with the host key pinned in `runtime/private/ssh/git_known_hosts` - the
same strictness the probe channel uses. Without the pinned file the connection
still works and says on every fetch that it is unauthenticated; without the
key at all, a public repository over HTTPS is unaffected and a private one
reports itself unreachable rather than silently up to date. See
[the API reference](api.md#system) and
[ADR 0007](../architecture/decisions/0007-update-the-stack-from-the-interface.md).

### Sensor logs

What probes report over their return channel is stored in
`runtime/sensor-logs/`, one JSON Lines file per probe, sensor and day:

```text
runtime/sensor-logs/PROBE/SENSOR/YYYY-MM-DD.jsonl
```

The day is the UTC day of the record's time. Each line is one record with the
envelope `id`, `probe`, `sensor`, `job`, `time`, `result`, `code`, `summary`
and the sensor-specific `body`. The files are output, not state: nothing else
refers to them, and deleting one loses only what it holds.

Once a day, and once at startup, the API keeps the day files of the last
`PRTG_NATS_WEB_SENSOR_LOG_RETENTION_DAYS` days, today included, and deletes
the older ones, judged by the date in the file name: with `14`, today and
the 13 days before it. The shell tooling knows the directory as
`SENSOR_LOG_DIR`.

Each delivery also counts as contact, and the service on the probe sends an
empty batch as a heartbeat at least every five minutes
(`HEARTBEAT_SECONDS` in [channel.env](#return-channel-on-the-probe)), so a
working channel is never quiet for long, whether or not a sensor writes to
the log. A probe that stays quiet for longer than
`PRTG_NATS_WEB_PROBE_CHANNEL_SILENCE_MINUTES` - counted from its last
delivery, or from when its certificate was issued if it never delivered -
is marked silent, and the platform repairs its channel over the management
access. The default of 15 minutes is three missed heartbeats, so one late
request raises no alarm; a value at or below the heartbeat interval marks
healthy probes silent between two heartbeats. Probes on a helper older than
version 13 send no heartbeat and do not report when their certificate was
issued; they only count as silent once they delivered and then stopped. See
[the API reference](api.md#sensor-logs) and
[ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md).

### Development only

| Name | Description | Type | Default | Required |
| --- | --- | --- | --- | --- |
| `PRTG_NATS_WEB_DEV_AUTH_ENABLED` | Skip sign-in and act as an administrator | bool | `false` | no |

> [!WARNING]
> `PRTG_NATS_WEB_DEV_AUTH_ENABLED` disables authentication entirely. The
> application refuses to start when it is combined with
> `PRTG_NATS_WEB_ENVIRONMENT=production`, and the interface carries a permanent
> banner while it is on.

</details>

## Probe configuration

The runtime configuration of a probe is not configured here. It is rendered
from [config/mpprobe-config.yaml.template](../../config/mpprobe-config.yaml.template)
and rolled out over the management channel. Only these values are substituted;
everything else - scheduler, logging, publisher, observability port `23562` -
is a fixed, versioned default.

| Placeholder | Source |
| --- | --- |
| `PROBE_ID` | inventory, else the existing probe configuration, else a new UUID |
| `ACCESS_KEY` | inventory, else the existing configuration, else `label-UUID`, the label taken from the host part of the probe name |
| `PROBE_NAME` | inventory, else `multi-platform-probe@hostname` |
| `NATS_HOST`, `NATS_PORT` | `.env`, or `--nats-host`/`--nats-port` |
| `NATS_USER`, `NATS_PASSWORD` | `runtime/credentials/USER.env` |
| `SERVER_CA` | `/etc/paessler/mpprobe/certs/nats-docker-ca.pem` |
| `CLIENT_NAME` | `prtgmpprobe-` followed by the transaction id for [platform rollouts](../guides/operations.md#roll-out-the-mpp-configuration-centrally); `install-mpp.sh` defaults to `prtgmpprobe`, overridable with `--client-name` |

To change a fixed default, edit the template and roll it out again:

```bash
sudo ./prtg-nats probe configure mpp-probe-01
```

Preview the rendered result without changing any system:

```bash
./install-mpp.sh --render-config \
  --nats-host nats.example.com \
  --nats-user mpp-probe-01 \
  --probe-host probe-01.example.com \
  --nats-password-file runtime/credentials/mpp-probe-01.env
```

### Return channel on the probe

The return channel service reads
`/etc/prtg-nats/return-channel/channel.env` on the probe when it starts. The
helper writes `PLATFORM_URL`, `WEB_URL` and `BUFFER_LIMIT_BYTES` whenever the
platform installs the channel or refreshes its service - during enrolment,
helper updates and repairs - so change those through the platform's
settings. `SERVER_CA` and `HEARTBEAT_SECONDS` are set by hand on the probe
and survive both. Restart `prtg-nats-return-channel.service` after a change.

| Name | Description | Type | Default | Required |
| --- | --- | --- | --- | --- |
| `PLATFORM_URL` | Where records are delivered, `https://HOST:PROBE_CHANNEL_PORT` | URL | written by the helper | yes |
| `WEB_URL` | The interface address, `https://WEB_FQDN` plus `:WEB_HTTPS_PORT` when that is not `443`. The `wlan-auth` sensor builds the link to a run in its PRTG message from it; without it the message carries the path only | URL | written by the helper | no |
| `BUFFER_LIMIT_BYTES` | Hard limit of the buffer under `/var/lib/prtg-nats-return-channel/`; the oldest records are dropped first, values below 262144 are raised to it | bytes | `PRTG_NATS_WEB_PROBE_CHANNEL_BUFFER_MB`, written by the helper | no |
| `HEARTBEAT_SECONDS` | How often an empty batch goes out when there is nothing else to deliver; values below 30 are raised to it. Keep the platform's silence threshold at a multiple of it | seconds | `300` | no |
| `SERVER_CA` | CA the platform's certificate is checked against | path | `/etc/paessler/mpprobe/certs/nats-docker-ca.pem` | no |

The default CA is the stack CA the probe already trusts for NATS; it issued
the web certificate the channel port answers with. What sensors send to the
service is described in
[Deploy sensors](../guides/deploy-sensors.md#writing-to-the-sensor-log).

### Site check LAN TCP target

In **Sensors**, open **site-check**, then **Settings** and **Targets**.
Under **Local network**, configure the TCP check independently of the
gateway ping. Deploy sensor version 3 or later to apply these settings,
version 5 or later for `LAN_TCP_SERVICE`.
Existing profiles use the gateway on port 443 without a profile edit.

| Key | Values | Default |
| --- | --- | --- |
| `LAN_TCP_TARGET` | `gateway`, `dns` (directly connected IPv4 resolver) or `custom` | `gateway` |
| `LAN_TCP_PORT` | 1 to 65535 | 443, or 53 for `dns` |
| `LAN_TCP_IP` | IPv4 address without a port, required for `custom` | None |
| `LAN_TCP_SERVICE` | `optional` (a refusal counts as an answer, and a gateway ping reply is enough) or `required` | `optional` for `gateway`, otherwise `required` |
| `LAN_TCP_MISSING` | `skip` or `warn` when no automatic target is available | `skip` |

With `required`, a failed connection always warns. With `optional`, it warns
only if the gateway does not answer ping either. The sensor parameter
`--lan-tcp IPV4:PORT` replaces target, address and port for one PRTG sensor.
The check measures only TCP connection time. The HTTPS settings below have no effect on LAN TCP.

### Site check HTTP and HTTPS targets

In **Sensors**, open **site-check** and edit the variant under **Settings**.
On the **Targets** tab, each HTTPS target has its own certificate setting.
The [site check](../../sensors/site-check/README.md) verifies both servers by
default. Version 2 of the sensor supports these optional variant settings.

`INTERNAL_URL` accepts `http://` and `https://` from sensor version 4.
Deploy that version before saving an HTTP URL. `INTERNET_URL` requires
`https://`. Saving an internal HTTP URL removes `INTERNAL_SKIP_TLS_VERIFY`,
because there is no certificate to check.

| Key | Applies to | Default |
| --- | --- | --- |
| `INTERNAL_SKIP_TLS_VERIFY` | Internal HTTPS target | `false` |
| `INTERNET_SKIP_TLS_VERIFY` | Internet HTTPS target | `false` |

A value of `true` skips certificate and hostname verification for that
target on every probe using the variant. Use this only for temporary tests.
The probe can accept a response from the wrong server. Clear the checkbox
or send `false` to restore verification. Omitting the setting also enables
verification. These switches leave NATS and the return channel unchanged.

## Changing a setting safely

1. Back up first - `sudo ./prtg-nats backup`, and copy `runtime/` away.
2. Change the value with `sudo ./prtg-nats config --edit`.
3. Recreate the stack: `sudo ./prtg-nats update`.
4. For anything that reaches a probe - the endpoint, the management source
   range - roll the configuration out per probe:
   `sudo ./prtg-nats probe configure USER`.
5. Check with `sudo ./prtg-nats verify` and
   `sudo ./prtg-nats probe status --all`.

An endpoint change also has to be made on the PRTG core, in the same
maintenance window.

## Related pages

- [Install the server](../getting-started/install-the-server.md) - where these
  values are asked for the first time.
- [Command reference](cli.md) - the commands that read and apply them.
- [Operations and maintenance](../guides/operations.md) - rotation, backup,
  updates.
- [Security model](../security/model.md) - what the values expose, and to whom.
