---
title: Command reference
role: operator
updated: 2026-12-15
---

# Command reference

This page describes the commands available today. See the
[ADR 0005 addendum](../architecture/decisions/0005-retire-the-shell-management-layer.md#addendum-2026-12-15-the-host-cli-after-the-transition)
for the planned scope of the host CLI. For routine administration, use
[the web interface](../web/install.md) or the [versioned API](api.md).

The current CLI covers three tasks:

1. **Bootstrap** - the things that must work before the platform runs:
   site settings, starting the stack.
2. **Interactive SSH rollout** - the terminal prompts for a bootstrap
   password and asks you to confirm the host key.
3. **Recovery** - a thin wrapper over the same Python services the web
   platform runs, for when the platform itself is what broke.

```bash
./prtg-nats help          # the full list, from the tool itself
```

The values these commands read and write are in
[the configuration reference](configuration.md).

## Bootstrap

| Command | What it does |
| --- | --- |
| `setup` | collect site settings, initialise the runtime and start the stack |
| `setup-code` | issue a new one-time code for creating the first web administrator |
| `config` / `config --edit` | show or rewrite the site settings in `.env` |
| `status` | container state and certificate validity |
| `logs` | follow the NATS log |
| `start` / `stop` / `restart` | stack lifecycle |
| `update` | pull images and force-recreate the stack; the API migrates its database when it comes back |

For a first installation, run `sudo ./prtg-nats setup`. If `.env` is missing
or incomplete, it opens the same dialog as `config --edit`. It starts the
management API alone to initialise the volume, then starts the full stack and
waits for NATS to become healthy. A complete runtime is reused. A partial
runtime stops setup so you can restore the missing files.

In a terminal, `setup` offers to install the command and tab completion.
**Next steps** then shows the web URL, the setup code if needed, the CA
fingerprint (SHA-256 of the DER certificate), the four configured firewall
ports and the [PRTG core guide](../getting-started/connect-prtg-core.md).

The web interface asks for the setup code printed by `setup` when creating
the first administrator. Without it, whoever reached the page first on a
fresh installation would own it. The code is valid for 24 hours and for one
account; `setup-code` issues a new one at any time and voids the previous one.
Only its hash is kept, in the runtime's `private/` directory, and it is gone
once the administrator exists. `setup` then omits the code.

`build` and `up` stamp the commit of this checkout into the images they build,
and `git describe --tags` alongside it, which is what lets the interface say
which version is running. Until the repository carries tags there is nothing
to describe, and the commit stands in - a version number nobody assigned would
be worse than an honest hash. A checkout with
uncommitted changes is stamped as such rather than as the commit it started
from - an image built from edited files matches no commit, and naming one
would make the update page state something untrue.

The same update is a button in the interface under *Updates*, as a job with a
log and an audit trail; see
[ADR 0007](../architecture/decisions/0007-update-the-stack-from-the-interface.md).

## Probe rollout

For new deployments, [enroll the probe by invitation](../getting-started/add-your-first-probe.md).

| Command | What it does |
| --- | --- |
| `install-mpp [ADMIN@HOST] [--nats-user USER]` | install or reconfigure a probe over SSH |
| `probe enroll [USER] ADMIN@HOST [--reenroll]` | enroll a probe, or renew the enrollment |
| `probe list/show/status/configure/install-ca/adopt/unenroll` | manage enrolled probes; `list` and `show` name every management route in the order it is tried, and show the name the probe announced at enrollment - PRTG may call it something else, the probe id identifies it |
| `probe helper-update USER\|--all` | renew the management helper on the probe; a probe without a return channel certificate gets one, one with a certificate gets its service rewritten |
| `probe mpp-upgrade USER\|--all [--finish-pending]` | upgrade the probe package to what the Paessler repository offers; renews an older helper first, restarts the probe service; `--finish-pending` first completes an interrupted system update |
| `probe mpp-migrate USER [--check\|--finish-pending]` | move a probe from `prtgmpprobe` 3.x to 4.x and keep its probe id; prints the access token for PRTG; `--check` only lets the probe connect to the PRTG core once and changes nothing |
| `probe return-channel USER [--if-missing]` | issue the probe's return channel certificate and install its service; `--if-missing` keeps a certificate the probe already has |
| `sensor list/show/deploy/prepare/status/recover/remove/reserve/release/profile` | manage sensors from the shell |
| `iperf-server install/list/show/deploy/revoke/forget` | measurement endpoints |
| `overlay status/enable/disable/add/remove/mode/show` | the WireGuard overlay |
| `mpp-info [USER]` | the values of the generated configuration |
| `ssh-key info/show` | the management public key |
| `ca-info` / `ca-show` / `ca-path` | the public CA |

Sensor deployments and probe maintenance are also - and preferably - done in
the web interface, where they run as jobs with a live log and an audit trail.

An interrupted sensor job can leave its exact transaction active on the
probe. Use only the recovery command copied from that job; the transaction is
mandatory so an old command cannot roll back a newer deployment:

```bash
sudo ./prtg-nats sensor recover NAME USER --transaction TRANSACTION
```

The probe takes the sensor lock and restores only when `TRANSACTION` is still
the active transaction of `NAME`. No active transaction is an idempotent
success; a different active transaction is refused without changing it. If
the helper answers `already-committed`, the command keeps the committed sensor
and records the central assignment that the interrupted deployment did not
reach. The operational procedure is in
[Deploy sensors](../guides/deploy-sensors.md#recover-an-interrupted-transaction).

### The return channel

Probes deliver their sensor logs over a channel of their own, authenticated
with a client certificate from the probe CA - see
[ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md).
`install-mpp` issues the certificate right after it installs the CA, and
`probe helper-update` catches up every probe enrolled before the channel
existed. Both run the same step the web platform's enrollment and helper
update jobs run, through `python -m app.ops return-channel`.

```bash
sudo ./prtg-nats probe return-channel mpp-berlin-01
```

Without `--if-missing` the probe always gets a new certificate, which is how
to replace one by hand. A failure leaves the rollout alone and says so: the
probe still measures and reports to PRTG, only its sensor logs wait. The
platform's repair job, **Set up again** on the probe page, does the same
from the interface.

### The overlay

The tunnel between this host and the probes, off until it is enabled. The same
thing is **Infrastructure → Overlay** in the interface, and both write the same
runtime settings - this is the recovery path, not the only one.

```bash
sudo ./prtg-nats overlay enable nats.example.com
sudo ./prtg-nats overlay add mpp-berlin-01
sudo ./prtg-nats overlay status
```

The argument to `enable` is the address probes dial. It refuses one that is
`NATS_HOST_IP`: the tunnel would have to carry its own endpoint, and a probe
switching over would lose both paths at once. `--port`, `--subnet` and
`--default-mode` change the rest.

`mode USER off|auto|on` changes when that probe's NATS traffic takes the
tunnel, at any time and without re-enrolling anything:

| Mode | Tunnel | NATS traffic |
| --- | --- | --- |
| `off` | not built | always direct |
| `auto` | up | through the tunnel only while the direct path is down |
| `on` | up | always through the tunnel |

A switch to `off` deliberately goes over the probe's ordinary address, since
the request takes down the tunnel that would otherwise carry it. A probe that
does not answer there is refused rather than left unreachable; `--force`
overrides that for an operator who means it.

`disable` stops the hub and leaves every peer as it is - re-enabling does not
mean visiting each probe again. Probes left in mode `on` reach NATS only
through a tunnel that is no longer there, so put them back to `auto` first.
While the overlay is off, `mode` accepts only `off`.

Both need the `overlay.enable` permission, which only the administrator role
carries: they create and remove a container with network-admin rights in this
host's network namespace.

### The bootstrap login

`probe enroll` and the first `install-mpp` on a host log in as the
administrative account named in `ADMIN@HOST`, once, to install the restricted
key everything afterwards runs over. That login needs the password of the
account or an SSH key for it, and it opens a single session both commands
share - so the password is asked for once, not once per file copied. Without
either, the enrollment stops before it starts:

```text
ERROR: Could not open a bootstrap session as admin@probe-01.example.com; it
needs the password of that account or an SSH key for it
```

### Naming the NATS account

The account is named where it is new, and looked up where it is not: an
enrolled host has it in its inventory, and the host is part of `ADMIN@HOST`
anyway.

```bash
sudo ./prtg-nats probe enroll mpp-probe-01 admin@probe-01.example.com
sudo ./prtg-nats probe enroll admin@probe-01.example.com --reenroll
```

The second call reports which account it resolved to before it does anything
with it. Two probes enrolled at one host are a rollout that went wrong; the
command says so and asks for the account rather than picking one. The same
applies to `install-mpp --nats-user`, with one exception: reconfiguring over
the restricted key passes no `ADMIN@HOST`, so there is no host to look the
account up by and the option stays required.

### Renewing the probe helper

A probe answers `Unsupported management request` to anything its helper
predates. `probe helper-update` sends the helper this checkout ships, signed
with `runtime/private/helper-signing-key.pem`; the probe verifies it against
the public key it was given during enrollment and refuses anything else - see
[ADR 0006](../architecture/decisions/0006-signed-helper-updates.md).

```bash
sudo ./prtg-nats probe helper-update --all
```

`probe show USER` reports what a probe carries, and under `Answered on` which
route the answer came over: `tunnel` for the overlay address, `site` for any
other - the words the API uses. A probe linked to its PRTG object in the web
interface shows the `PRTG object id`; the shell does not ask PRTG for the name.
Two answers mean the same command does not help yet:

| What the probe says | What it needs |
| --- | --- |
| a `helper_version` older than this checkout | this command, or "Update helper" in the interface |
| no `helper_version` at all | one bootstrap run: `probe enroll ADMIN@HOST --reenroll`, or a fresh invitation from the interface |

The second case is every probe enrolled before signed updates existed: it
carries no key to check a signature against, and the only path that installs
one is the bootstrap.

### Upgrading the probe software

The enrollment installs whatever version the Paessler repository offers at
that moment, and never touches the package again. A probe set up later
therefore runs a newer `prtgmpprobe` than the ones before it. `probe
mpp-upgrade` brings a probe up to the repository's current version:

```bash
sudo ./prtg-nats probe mpp-upgrade --all
```

Only the Paessler source is refreshed and only this package is upgraded; the
configuration the platform wrote stays in place. The probe service restarts,
so measuring pauses for about a minute, and `--all` goes through the probes one
after another. A probe already on the newest version reports `state=current`.
Check that the new version fits the PRTG core before upgrading a fleet - which
is why this is a command and not an unattended upgrade.

A probe whose last system update stopped halfway refuses the upgrade: apt
installs nothing until the half-installed packages are configured. Add
`--finish-pending` and the probe runs `dpkg --configure -a` and `apt-get -f
install` first, then upgrades. That configures every pending package on the
host, not only the probe software, so it is never the default.

The upgrade stays within the major version the probe has. `prtgmpprobe` 4.x
no longer speaks NATS and needs a configuration of its own, so a 3.x probe
reaches it only through `probe mpp-migrate`:

```bash
sudo ./prtg-nats probe mpp-migrate mpp-probe-01 --check
sudo ./prtg-nats probe mpp-migrate mpp-probe-01
```

The probe dials `PRTG_CORE_IP` where it is set, otherwise the host of the PRTG
core URL under *Settings > PRTG core*, and checks the core's certificate
against the CA bundle stored there - or against its system store when there is
none. With `--check` it provisions a throwaway copy with the 4.x tool and
connects once, over QUIC and then TCP, and changes nothing. Without it, the
same check runs first; then the probe installs 4.x, provisions it with
`probe-admin-tool provision --migrate-from`, which keeps the probe id, and
starts the service. A failure after the package changed puts the 3.x release
back. The command prints the access token, which has to be entered in PRTG
under *Setup > System Administration > Probes > Multi-Platform Probes > Access
Tokens* before the probe connects again.

### Retiring a probe

`probe unenroll USER` removes the management access and the inventory. The
probe keeps running and stays connected to NATS; three options clear what is
otherwise left on the host.

A probe on the overlay also loses its peer: the hub is re-rendered without the
entry, so the tunnel stops carrying anything and the route to the NATS address
goes with it. `--remove-access` additionally takes the tunnel configuration
off the probe itself, which is tidiness - the peer removal is what revokes the
access.

The three options:

| Option | What it adds |
| --- | --- |
| `--remove-access` | revoke the restricted key on the probe |
| `--remove-sensors` | remove every sensor the inventory or the probe knows of |
| `--uninstall-mpp` | remove `prtgmpprobe`, its configuration with the NATS CA, and the Paessler package source |

The first two need the management channel, so they run before it is revoked,
and a failure stops the unenrollment rather than stranding a host nobody can
reach any more. The NATS account goes with the probe - it was created by the
enrolment, so the retirement takes it back. The one exception is the last
remaining account: NATS needs at least one, so it is kept and said so rather
than failing a retirement that has already revoked the probe's access.

```bash
sudo ./prtg-nats probe unenroll mpp-berlin-01 --remove-sensors --uninstall-mpp --remove-access
```

## Recovery

These delegate to `python -m app.ops`, which drives the same services the web
platform uses. They exist for the situations the interface cannot cover -
setting a machine up and recovery when the platform itself is what broke.
Automation belongs to the API, and these are not a second implementation.

Except for `restore`, these commands normally run in the `prtg-nats-web-api`
container. If it is stopped, [web administrator recovery](#web-administrator-recovery)
uses its image. [Restore](#restore-a-runtime-export) requires a stopped API
and runs in a one-off container. The remaining commands fall back to a local
virtual environment, which is also what the end-to-end test uses.

| Command | What it does |
| --- | --- |
| `init` | initialise `runtime/`: CA, server certificate, management key, shared account |
| `reset-admin-password [USER]` | recover a web administrator account; omit `USER` to list administrators and their status |
| `user add/list/show/rotate/delete` | NATS accounts |
| `verify [--offline]` | the stack checks, ending in an authenticated NATS login |
| `renew-certificate` | renew the server certificate and restart NATS |
| `backup` | consistent JetStream backup with checksum |
| `restore ARCHIVE` | restore a runtime export with the API stopped |
| `return-channel USER [--if-missing]` | issue a probe's return channel certificate; what `probe return-channel` calls |

For the local fallback, install the backend once:

```bash
python3 -m venv web/backend/.venv
web/backend/.venv/bin/pip install --require-hashes -r web/backend/requirements.lock
web/backend/.venv/bin/pip install --no-deps -e web/backend
```

### Web administrator recovery

If a restore is pending, let it finish before resetting a password. The
restore replaces the web database, including any password you just set.

`reset-admin-password` without a username lists each administrator's active
and locked status, prints usage and exits with status 2. With a username, it
reactivates the account, clears failed sign-ins and any lock, and ends all its
sessions. The terminal shows the password only once. The audit log records
the recovery path and the user reported by sudo, if available, without the
password. You must change it when you sign in.

If no active administrator remains, the command can create one under a new
username. A temporarily locked account still counts as active. The command
never promotes an existing non-administrator. If it refuses a username, it
lists the administrator usernames. See
[Locked out of the web interface](../guides/troubleshooting.md#locked-out-of-the-web-interface).

Docker recovery requires the standard Compose installation with its API
container and a local runtime volume without driver options.
Offline recovery needs Docker Engine and CLI 25 or later for a non-recursive
bind mount. If the container is stopped, the command runs its image once with
only the runtime mounted, no network and no Docker socket. It needs no `.env`,
Compose or Python on the host. If `docker compose down` removed the container,
the command cannot identify the installed image and stops.

The command checks that the API uses `web.db` on `prtg-nats-runtime` or the
volume named by `PRTG_NATS_RUNTIME_VOLUME`. It refuses a mismatch even if the
API is running. To work on a directory instead, set `PRTG_NATS_RUNTIME_DIR`.
This explicitly selects the local backend and the database in that directory;
the path may have a different meaning on the Docker host.

### Restore a runtime export

Use **Infrastructure → Maintenance** while the API is running. If it will
not start, leave the NATS container in place and run:

```bash
sudo ./prtg-nats restore /path/to/ARCHIVE.tar.gz
sudo ./prtg-nats start
```

`restore` requires the original `.env` and the existing `prtg-nats-runtime`
volume. It refuses a running API or a different runtime path or volume. It
runs `python -m app.ops restore` in a one-off `web-api` container with the
runtime volume and Docker socket. It mounts the archive and any accompanying
`ARCHIVE.tar.gz.sha256` read-only.
Check the target and preview, then type the archive name without its path.
The command takes a safety export before replacing the runtime. If the CA,
its key or the NATS configuration is missing, check the volume mount. See
[Restore](../guides/operations.md#restore) for the recovery procedure.

## Shell integration

| Command | What it does |
| --- | --- |
| `self install [SHELL]` | link `prtg-nats` into `/usr/local/bin` and set up completion |
| `self uninstall` | remove both again |
| `completion [bash\|zsh]` | print the completion script to standard output |

`setup` offers the installation at the end on its own. Restrict it to one half
with `--link-only` or `--completion-only`; if one half fails, the other is
still set up and the failure is reported at the end.

A link that already points at **another checkout of this project** is named
as such and left alone; `--relink` points it here instead. A file that belongs
to somebody else is never touched either way. The distinction matters because
the link decides which checkout every later command serves — and an update
that rebuilds a tree nobody meant reports success while changing nothing that
runs.

Every command that acts on the stack — `setup`, `init`, `start`, `stop`,
`restart`, `update`, `status` — names its working directory first:

```text
Working in /opt/prtg-nats
```

That line is there on every run, not only where two checkouts exist. Whoever
calls `prtg-nats` from the PATH is working wherever the link points, which may
have been decided weeks ago.

Completion covers commands, subcommands and options - and the created NATS
accounts and enrolled probes, read from `runtime/credentials/` and
`runtime/probes/`. Both directories belong to root with mode `0700`, so without
root privileges the commands still complete but the names stay empty.

What gets linked and sourced is always the repository, never a copy, so a
`git pull` takes effect without re-running the setup. Under `sudo` the command
deliberately targets the startup file of the **calling** user, not root's. The
full behaviour, including where the completion is written on which
distribution, is in
[Operations](../guides/operations.md#set-up-the-command-line).

## Retired

`tui` and `rotate-password` moved into the web interface entirely;
`test-persistence` was retired without replacement (the container health
check proves JetStream is serving, and `verify` covers the authenticated
login); `configure` became `config --edit`. Their grace-period stubs are
gone - an unknown command now prints the usage.

**Migration note for existing installations:** `runtime/` moved out of the
checkout and into the `prtg-nats-runtime` volume. Every command reads the
volume now; a `runtime/` directory left beside the repository is no longer the
installation, and `status` and `setup` say so when they find one. It still
holds the old CA key, so put it somewhere safe or remove it - do not leave it
lying next to the checkout.

To work on a runtime somewhere else - the end-to-end test does, from inside a
container where the host's mountpoint does not exist - set
`PRTG_NATS_RUNTIME_DIR` to the path, or `PRTG_NATS_RUNTIME_VOLUME` to a
different volume name.

## What not to run

```bash
docker compose down --volumes
```

That deletes the JetStream data.
