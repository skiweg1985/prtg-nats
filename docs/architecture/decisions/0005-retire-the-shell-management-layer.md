---
title: Retire the shell management layer
role: developer
updated: 2026-12-15
status: accepted
---

# 5. Retire the shell management layer

## Context

The platform started as roughly 13,000 lines of bash. The web platform
reimplemented the probe-facing half natively by speaking the helper protocol
(ADR 0001); the server-facing half - certificates, NATS accounts, backups,
verification - still ran as shell scripts, called by the web platform through
a subprocess adapter.

That left every server-side operation implemented twice conceptually: once as
the script, once as the adapter that wraps, times out, parses and redacts it.
And it left the platform depending on tools inside its container - openssl,
docker-cli, a throwaway nats-box container for every bcrypt hash - that
existed only to run those scripts.

## Decision

The server-side operations are native Python, and the scripts are gone:

| Retired | Replaced by |
| --- | --- |
| `init-runtime.sh` | `ProvisioningService.initialise_runtime` (`cryptography`) |
| `renew-server-certificate.sh` | `Pki.issue_server_certificate` |
| `manage-users.sh` | `NatsRuntime` (`bcrypt`, same file formats) |
| `rotate-password.sh` | the rotation job: server side plus probe reconfigure |
| `verify.sh`, `smoke-test.sh` | `StackVerification`, ending in a real NATS login |
| `backup-jetstream.sh` | volume streaming over the Docker API |
| `verify-persistence.sh` | covered by verification and the backup checksum |
| `tui.sh` | the web interface |

The remaining shell is exactly what has a reason to be shell:

- `prtg-nats` - bootstrap (`.env` dialog, compose lifecycle) and the
  interactive SSH rollout (`install-mpp`, `probe`, `sensor`, `iperf-server`);
- `install-mpp.sh` and `prtg-nats-probe-helper` - they run **on the probe**;
- `libexec/common.sh` and `mpp-config.sh` - the shared library those need.

Recovery keeps a command line: `python -m app.ops` drives the same services,
and `prtg-nats init|user|verify|renew-certificate|backup` delegate to it. One
implementation, two entry points - the "CLI as a thin client" end state the
project brief asked for.

## Consequences

**Good.** One implementation of every server-side rule. The refusals the shell
made - never overwrite runtime state, never delete the last account, never
delete an account a probe depends on - are now functions with unit tests
instead of script behaviour nobody dared touch.

**Good.** No subprocess adapter, no docker-cli in the API container, no
nats-box container per password hash. `bcrypt` and `cryptography` produce the
same artefacts, byte-compatible, and the tests assert exactly that.

**Good.** `compose.yaml` mounts `runtime/conf/` and `runtime/certs/` as
directories. The stack can start before initialisation - the NATS container
simply retries until the setup job writes the configuration - which is what
makes first-run setup from the browser possible. A config reload is a SIGHUP
again instead of the inode dance the file mount forced.

**Cost.** A breaking change for existing installations: the server
configuration moves to `runtime/conf/nats-server.conf`. `prtg-nats setup` and
`start` migrate the file automatically; the note is in the operations guide.

**Cost.** The end-to-end test installs the Python backend in its admin
container, because `init` and `user rotate` now live there. That is also a
feature: the E2E now exercises the exact code the web platform runs.

**Cost.** The recovery CLI duplicates one small sequence - the probe
configuration transaction in `app.ops` mirrors the rotation job's - because a
job handler needs its job context and a CLI has none. Twenty lines, marked as
such in both places.

## Addendum 2026-12-15: the host CLI after the transition

This addendum supersedes the host CLI part of the "remaining shell" list and
the recovery paragraph in [Decision](#decision). It describes the target, not
the commands available today. Operators use the web interface for routine
administration and the versioned API (`/api/v1`) for automation.

The host still needs a way to bring the platform up and recover it when the
web interface and API are unreachable. The target `prtg-nats` commands are:

- First setup: `setup`, `setup-code`.
- Compose stack: `start`, `stop`, `restart`, `status`, `logs`, `update`.
- Emergencies: `renew-certificate` when a broken proxy certificate blocks
  access, `reset-admin-password` to regain access and `restore` to recover
  from a backup.
- Command reference: `help`.

`renew-certificate` changes scope with this. Today it renews the NATS server
certificate; that renewal is a routine task and moves to the interface and
API, which already offer it. The emergency the command keeps is the one the
browser cannot fix: an interface (proxy) certificate that is expired or
broken, so the interface itself is unreachable. The API already issues a
missing interface certificate on its own at startup; the command covers the
certificate that exists but no longer works.

Backups are taken from the interface or the API. `restore` stays on the host
because it is needed exactly when the platform holding the backups is gone.

`app.ops` will expose only bootstrap and emergency operations. The runtime
volume remains the source of truth under
[ADR 0002](0002-runtime-stays-the-source-of-truth.md). File formats stay the
same.

The host CLI will no longer open interactive SSH sessions as an administrator
to roll out probes or measurement endpoints. The platform continues to speak
the restricted SSH management protocol directly to the helpers, as described
in [ADR 0001](0001-speak-the-probe-protocol-directly.md). The scripts that
run on the remote machines stay. They include:

- Probes: `install-mpp.sh`, `libexec/mpp-config.sh`, `libexec/enroll-probe.sh`,
  `libexec/prtg-nats-probe-helper` and `bootstrap/probe-bootstrap.sh.template`,
  which the enrollment invitation runs.
- Measurement endpoints: `libexec/iperf-enroll.sh`,
  `libexec/prtg-nats-iperf-helper` and
  `bootstrap/iperf-bootstrap.sh.template`.
- Sensors: everything under `sensors/`, including the endpoint setup of the
  iPerf throughput sensor.

`libexec/mpp-config.sh` is also sourced on the server, so it stays a shared
library rather than a probe-only file.

### Transition

Before removing any commands, inventory older installations and verify that
the platform can handle each of these cases:

- NATS accounts defined only in `nats-server.conf`, with no `auth-users/`.
- iperf endpoint records missing `IPERF_MANAGED` or `IPERF_SSH_PORT`.
- A missing management SSH key pair.

The commands that retire are `init`, `config`, `verify`, `user`, `backup`,
`mpp-info`, `install-mpp`, `probe`, `sensor`, `iperf-server`, `overlay`,
`ssh-key`, `ca-info`, `ca-show` and `ca-path`, and later `self` and
`completion`. `setup` already initialises a missing runtime, so `init` has no
separate role left.

The end-to-end rollout test will enroll a probe by invitation and manage it
through the API so it exercises the same path as operators. For one release,
each retired command will print where to perform the operation instead and
exit with status 2.

`self` and `completion` will retire last. `prtg-nats self install` wrote
`source` lines into shell profiles, so `completions/prtg-nats.bash` will
remain as a no-op during the transition to avoid errors at shell startup.
