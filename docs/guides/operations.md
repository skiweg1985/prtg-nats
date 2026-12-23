---
title: Operations and maintenance
role: operator
updated: 2026-12-23
---

# Operations and maintenance

Every regular task runs through `./prtg-nats` or the web interface.

## The web interface instead of memory

On a new host, [install the server](../getting-started/install-the-server.md)
once:

```bash
sudo ./prtg-nats setup
```

Open the URL under **Next steps** and create the first administrator with
the setup code. Use [the web interface](../web/install.md) for day-to-day
administration: deploying sensors, rotating accounts, renewing certificates
and following jobs. See the [command reference](../reference/cli.md) for
the shell commands.

### Taking over a shell installation

Start the web API with the existing runtime volume. If the shell never
created the management SSH key, the API creates an OpenSSH Ed25519 pair
under `private/ssh/`. It keeps existing keys and host pins. If only half
the pair exists, restore the other half from backup before enrollment.

With a single NATS account and no `auth-users/` entries, the API recovers
the bcrypt hash from `conf/nats-server.conf` at startup or before the first
account change. The PRTG core keeps its password. If you see
`nats.registry_conflict`, compare the accounts in that file with
`credentials/` and `auth-users/`. Restore inconsistent files from the same
backup. A custom permissions block cannot be converted automatically. Keep
only account files in `credentials/*.env`. Each `auth-users/USER.auth` must
contain one line: username, one tab and the bcrypt hash, without extra spaces.

Each account change takes a snapshot under `archive/` first. If adding a
probe on an older version removed the core login, look for the matching
`archive/*-user-add-*/nats-server.conf`. Stop account changes and back up the
current runtime before repairing it. Check the original core username and
hash against the saved `credentials/prtg-nats.env`. Restore that account in
both `conf/nats-server.conf` and `auth-users/USER.auth` (mode `0600`), keeping
the newer probe accounts. Do not copy the whole old configuration over them.
Restart NATS and verify the core and probe connections. If the original
credentials cannot be verified, restore a consistent backup instead.

The API rolls back an interrupted account write at startup or before the
next account change. Leave `.nats-account-pending` in place for this check.

For an iperf endpoint marked **Management unknown**, open **Adopt endpoint**.
Choose **Mark as external** to manage the host yourself. If the host already
has management access, check the SSH port and choose **Verify and adopt**.
Otherwise choose **Set up management access**, confirm
the SSH host keys and sign in once. The platform checks the measurement
user, port and public key before it enables password changes. All three
options keep the measurement password, public key and assigned probes.
If the endpoint has no saved public key (`.pem`), the platform cannot verify
the host. Restore the matching public key or manage the endpoint externally.

## Set up the command line

`setup` offers this at the end on its own; it can be added or repeated at any
time with one command:

```bash
sudo ./prtg-nats self install
```

That sets up two things:

- calling `prtg-nats` from any directory, through a link in `/usr/local/bin`;
- completion of commands, subcommands and options - and above all of the
  created NATS accounts and enrolled probes, so names no longer have to be
  typed out.

Remove both together:

```bash
sudo ./prtg-nats self uninstall
```

For one half only, append `--link-only` or `--completion-only`. If one half
fails - say, because `/usr/local/bin` already holds a file of that name - the
other is still set up and the failure is reported at the end.

Where it writes: the link to `/usr/local/bin/prtg-nats`, never overwriting or
removing a file that is already there. The bash completion to
`/etc/bash_completion.d/prtg-nats` if that directory exists - Debian stopped
creating it with Bookworm, RHEL still has it. Otherwise, and for zsh, into the
user's shell startup file, as a block between two markers. A second run
replaces that block instead of appending it again, and `uninstall` takes it
out and cleans up both locations.

Under `sudo` the command deliberately targets the startup file of the
**calling** user, not root's - otherwise the setup would land where nobody
types. If the shell cannot be determined, it is asked for explicitly:

```bash
sudo ./prtg-nats self install zsh
```

What gets linked and sourced is always the repository, never a copy: a
`git pull` takes effect without re-running the setup. To manage the completion
yourself, `./prtg-nats completion` prints it to standard output.

Then open a new shell:

```text
sudo ./prtg-nats probe status <TAB>
--all         mpp-probe-01  pi-amsti
```

The completion reads the names from `runtime/credentials/` and
`runtime/probes/`. Both directories belong to root with mode `0700` - without
root privileges the commands still complete, but the names stay empty.

## Status, logs and restart

```bash
cd /opt/prtg-nats
sudo ./prtg-nats status
sudo ./prtg-nats verify
sudo ./prtg-nats logs
```

Restart the containers in a controlled way:

```bash
sudo ./prtg-nats restart
```

Stop only, and start again later:

```bash
sudo ./prtg-nats stop
sudo ./prtg-nats start
```

Pull images, rebuild the local services on fresh base images and recreate the
whole stack:

```bash
sudo ./prtg-nats update
```

The command validates the Compose configuration first, then runs `pull`,
`build --pull` and `up -d --force-recreate --remove-orphans`. After that it
waits for both health checks and verifies TLS, sign-in and reachability. The
persistent JetStream volume is not deleted.

The build is what carries a change to the web platform into the running
stack: those images come from this checkout rather than from a registry, so
recreating the containers without building leaves the old code in place.

Never use `docker compose down --volumes`. That deletes the persistent
JetStream volume.

`./prtg-nats verify --offline` includes the Compose configuration check. To
see it with variables substituted, call Compose directly - there is no
dedicated command for it any more, because it added nothing:

```bash
docker compose --project-directory /opt/prtg-nats config
```

## Firewall after an update

An update that brings a new listener needs a firewall rule before the feature
behind it works. The return channel is one: probes connect to the platform on
`8443/tcp` (`PROBE_CHANNEL_PORT`) to hand over sensor logs and renew their
channel certificate. Allow it from every probe network to `NATS_HOST_IP`. The
port only completes a TLS handshake with a probe's client certificate and
serves nothing of the interface. The full list of ports is in
[Installing the web platform](../web/install.md#network-access).

Probes enrolled before the return channel existed have no client certificate
yet. They get one with their next helper update - in the interface, or for
the whole fleet with `sudo ./prtg-nats probe helper-update --all`.

From helper version 13 on, each probe sends a heartbeat over the channel at
least every five minutes, and the platform marks a probe silent after 15
minutes without one (`PRTG_NATS_WEB_PROBE_CHANNEL_SILENCE_MINUTES`). Until
the port is open, every such probe raises the warning and gets a repair job
every six hours, so open the port before rolling out the helper update. A
changed buffer size (`PRTG_NATS_WEB_PROBE_CHANNEL_BUFFER_MB`) or interface
address reaches a probe with its next helper update or repair.

The probe page offers "Set up again" on the return channel row only when
there is something to repair: the channel is silent, its certificate has
expired, or it reported a gap within the last day.

## Monitoring the stack

Container health checks, the PRTG sensors that watch NATS and JetStream, the
fleet check and the log paths are collected in [Monitoring](monitoring.md).

## Backup

Open **Infrastructure → Maintenance** as an administrator. Choose **Export
runtime** to back up the installation or **Back up JetStream** to save the
message store. Wait for the job to finish, then return to **Existing
archives** and download the file. Keep the archive and its SHA-256 checksum
in protected storage off the server. Save the site settings in `.env`
separately.

### JetStream backup

```bash
sudo ./prtg-nats backup
```

The command briefly stops a running NATS, archives the volume consistently,
creates a SHA-256 checksum and starts the container again. Copy archive and
checksum from `backups/` into protected backup storage afterwards.

For new JetStream backups and all runtime exports, the `.sha256` file covers
the compressed archive as downloaded. Older JetStream backups instead hashed
the uncompressed tar stream. For those, compare the output of
`gzip -dc ARCHIVE.tar.gz | sha256sum` with the stored digest. Neither kind of
JetStream backup can be used as a runtime export.

### Runtime export

The JetStream backup covers message data. It does not cover the part that
cannot be rebuilt: the CA and its key, the certificates, the NATS accounts,
the probe inventory, the management SSH key, the passwords of the iperf3
measurement endpoints and the platform database. That is the runtime export,
and it matters more than the JetStream backup - an endpoint stores only the
SHA-256 of its credentials, so if `runtime/iperf/` is lost the only way back
is a new password on every endpoint and every probe that uses it.

The job writes `prtg-nats-runtime-<timestamp>.tar.gz` and its checksum into
`backups/` in the `prtg-nats-runtime` volume. The
[API](../reference/api.md) offers the same job at `POST /api/v1/system/export`.
`GET /api/v1/system/backups` lists each archive with its full checksum and
download link. The download contains the archive alone.

New exports include a consistent SQLite snapshot and a `prtg-nats-export.json`
manifest beside `runtime/`. It records the format, build, database revision,
UTC time, probe and account counts, web user count and CA fingerprint. The
archive excludes `backups/`, `archive/` and temporary restore files.

The download needs `system.restart`, not `system.read`: the archive contains
the CA key and every NATS password, so fetching one is disclosure and is
audited as such.

## Restore

Use a trusted **runtime export**. A JetStream backup contains message data
and cannot restore the installation. Verify the SHA-256 checksum against
the copy you kept with the export. For a stored export or a console restore,
the preview checks `ARCHIVE.tar.gz.sha256` automatically if present. Both
web restore paths require a valid web database with an active administrator.

### From Maintenance

1. Open **Infrastructure → Maintenance** as an administrator. Under
   **Restore the runtime**, select a saved export or upload the file. Choose
   **Preview archive** and check its date, version, counts and CA fingerprint.
   If the CA changes, every probe, the PRTG core and your browser must trust
   the CA from the export.
2. Wait for all other jobs to finish. Choose **Restore** and type the exact
   archive name to confirm. This replaces keys, accounts, the probe inventory
   and the web database. A preview expires after an hour, another preview or
   an API restart.
3. The interface disconnects. The API takes a safety export, stops NATS and
   the proxy, replaces the runtime, migrates SQLite and starts the services.
   It keeps `backups/` and `archive/`. If activation fails, the API puts the
   previous files back. The job and audit log record the result.
4. Everyone is signed out. Sign in with an account from the export and check
   **Jobs**, NATS health and probe connections. Archived sessions and queued
   jobs do not resume. If the sign-in screen does not return, check the
   browser's certificate trust and run `sudo ./prtg-nats logs`.

The [restore API](../reference/api.md#restore-a-runtime-export) also accepts
exports made before the manifest was introduced. Allow room in the runtime
volume for the staged files, the live installation and the safety export.

### On a rebuilt server

Run `sudo ./prtg-nats setup` with the original site settings. Open the web
interface and choose **Restore from backup** instead of creating an
administrator. Enter the setup code printed on the host and upload an export
with an active administrator. Check the preview and confirm as above. The CA
from the archive replaces the temporary CA on the new server. After restart,
sign in with an account from that archive.

### If the interface will not start

Stop the API, leaving the NATS container in place. Run the
[recovery command](../reference/cli.md#restore-a-runtime-export) from the
installation directory. Check the target and preview, then type the archive
name without its path. Start the stack after the restore succeeds:

```bash
sudo docker compose stop web-api
sudo ./prtg-nats restore /path/to/ARCHIVE.tar.gz
sudo ./prtg-nats start
```

The command refuses a running API. It uses a one-off API container and takes
the same safety export and performs the same rollback as the interface.
Only this offline path can recover a legacy export that has neither a
manifest nor a web database. Run `sudo ./prtg-nats setup-code` after
starting the stack and create the first administrator in the interface.
Archived setup codes are never reactivated.

### Last resort: a new volume

As a last resort, with the stack down, extract a verified export into a new
volume. Keep the original until the restored installation has been tested:

```bash
docker compose down
docker volume create prtg-nats-runtime-restored
docker run --rm -v prtg-nats-runtime-restored:/target -v "$PWD:/source:ro" \
  busybox:1.37.0-musl sh -c 'tar -xzf /source/ARCHIVE.tar.gz -C /tmp && cp -a /tmp/runtime/. /target/'
```

Set the runtime volume name in `compose.yaml` to the new volume and bring the
stack up. This manual procedure bypasses validation and automatic rollback.

The former `test-persistence` command was retired without replacement: the
container health check already proves JetStream is serving, and the backup
verifies the stored data. `verify` covers the authenticated connection.

## The overlay hub key

`runtime/overlay/hub-key` is the one part of the overlay that cannot be
regenerated. The peer list is rendered from the probe inventory and always
comes back; the key does not, and a runtime restored without it means putting
every probe on the overlay again. It lives in the runtime volume, so a runtime
export carries it - see [Runtime export](#runtime-export) above.

Setting it up and moving probes between the tunnel and the direct path is in
[Connect probes over the overlay](overlay-network.md).

## Renew the server certificate

Check at least monthly:

```bash
sudo ./prtg-nats status
```

Renew and activate immediately - on the certificates page of the web
interface, or from the shell:

```bash
sudo ./prtg-nats renew-certificate
```

The new server certificate is signed by the same CA, so neither the core nor
the MPPs need a new CA. The previous pair is archived under `runtime/archive/`.

`./prtg-nats verify` also checks that the HTTP endpoint serves exactly the
active runtime CA. A deliberate CA change requires updating the PRTG core and
every MPP in the same maintenance operation.

CA information, and the plain PEM for a manual copy/paste rollout:

```bash
sudo ./prtg-nats ca-info
sudo ./prtg-nats ca-show
```

## Rotate the password of a single MPP

The prerequisite is the probe's one-time enrollment:

```bash
sudo ./prtg-nats probe enroll \
  mpp-probe-01 \
  root@probe-01.example.com
```

Then rotate server and probe together - with **Change password** next to the
NATS account on the probe's page in the web interface, or from the shell:

```bash
sudo ./prtg-nats user rotate mpp-probe-01
```

Update the probe helper to version 26 or newer before rotating credentials.
The rotation stages the new configuration on the probe before changing its
NATS account. It reloads NATS and restarts `prtg.mpprobe.service`. If activation
or verification fails, the platform restores the previous password once the
probe confirms the rollback. If a reply is lost, retry **Apply configuration**
to [resolve the pending transaction](../web/jobs.md) before rotating again.

Only when a probe is deliberately not enrolled:

```bash
sudo ./prtg-nats user rotate mpp-probe-01 --server-only
```

That disconnects the probe immediately. The new password it prints has to be
entered on the MPP by hand.

Show enrolled probes and their state:

```bash
sudo ./prtg-nats probe list
sudo ./prtg-nats probe status mpp-probe-01
```

Show the probe identity including the PRTG access key, plus the state the
probe reports about itself:

```bash
sudo ./prtg-nats probe show mpp-probe-01
```

The web interface shows the same key on the probe's **Overview** tab behind a
**Reveal** button, for the case where the key has to go into PRTG and nobody
has a shell on the NATS host. The dialog asks once more before it shows the
value: unlike the command above, that disclosure is recorded in the audit
trail. A NATS password is shown the same way.

## State of the whole fleet

```bash
sudo ./prtg-nats probe status --all
```

The columns come straight from the probes: `SERVICE` and `PACKAGE` from their
self-report, `CA` compares the fingerprint installed there with the active
runtime CA, `NATS` checks the actual sign-in against the NATS monitoring. The
output, the exit code and the JSON form are described in
[Monitoring](monitoring.md#the-fleet).

## One action across several probes

The probe list in the web interface takes a selection, and every action a
single probe's page offers can be applied to it: refresh, run a check, install
the NATS CA, renew the helper, apply the configuration, fix deviations. The filters
above the table build the selection that is usually wanted - one chip per
status, counted over the whole fleet, plus the probes whose helper is behind
and the ones that drifted from their desired state. The list opens with the
worst status first.

A filter does not change what an action runs on. Probes that were selected and
then filtered out of sight stay selected, and the bar above the table says how
many of them are hidden; clear the selection there to start over.

It runs as one job that takes one lock per probe, so it queues behind whatever
else is already working on one of them instead of racing it. A probe that does
not answer is recorded as failed and the job carries on with the rest; the job
log names every probe and what came of it.

An action is only offered when the selection can use it. Renewing the helper on
a probe that reports no helper version at all cannot work - it was enrolled
before updates were signed and carries no key to verify one against - so it is
left out of the selection and the confirmation says how many were.

## Upgrade the probe software

The enrollment installs the `prtgmpprobe` version the Paessler repository
offers on that day and leaves it there, so probes set up at different times
run different versions. Where another probe of the same platform reports a
newer version than the one a probe carries, the probe list and the probe's page show it
beside the version, as "3.11.0-1 available".

**An upgrade stays within the major version.** Version 4 no longer speaks
NATS: it connects to the PRTG core directly, reads a configuration of its own
and does not start while one still carries NATS settings, so a plain upgrade
to it would leave the probe without a working configuration. The probe helper
keeps an APT pin in `/etc/apt/preferences.d/prtg-nats-mpprobe` that makes the
newest release of the installed major version the candidate, writes it again
on every request, and the upgrade refuses a new major version even where the
pin was removed. A plain `apt upgrade` on the probe respects the pin as well.
A 3.x probe reaches 4.x through the move described below.

"Upgrade probe software" sits in a probe's menu and, for a selection, in the
bar above the probe list. It always asks first, because the probe service
restarts and measuring pauses for about a minute. The job renews an older
helper, refreshes only the Paessler source, upgrades only this package and
checks afterwards that the service runs again; a service that was stopped
stays stopped. A selection is upgraded one
probe after another. From the shell:

```bash
sudo ./prtg-nats probe mpp-upgrade mpp-probe-01
```

A probe whose last system update stopped halfway fails with "An earlier system
update on this probe did not finish", because apt installs nothing until that
is done. Start the upgrade again and tick "Finish the interrupted system update
first": the probe completes the pending packages, checks that none are left
and then upgrades. It configures every half-installed system package on the
probe, not only the probe software, which is why the option starts off.

The fleet comparison makes up for package caches that are days old: a probe
whose cache has not seen the release yet still shows it once another probe
has. Check that the new version fits the PRTG core before upgrading many
probes.

## Move a probe to prtgmpprobe 4.x

PRTG drops NATS with its release 128, so every probe has to run
`prtgmpprobe` 4.x by then. "Move to probe software 4.x" sits in a 3.x probe's
menu and, for a selection, under the further actions above the probe list.
While any probe still runs 3.x, the probe list says how many and narrows the
list to them on request, so they can be selected together. Nothing moves on
its own. A new probe can start on 4.x directly - see
[Add your first probe](../getting-started/add-your-first-probe.md#prtgmpprobe-3x-or-4x).

The move needs to know where the core is: `PRTG_CORE_IP` where it is set,
because the overlay routes exactly that address, otherwise the host of the
PRTG core URL under *Settings > PRTG core*. The core's certificate is checked
against the CA bundle stored there, or against the probe's system store when
there is none. The adapter certificate names hosts, so a probe that dials the
address is told the host of the core URL as the name to verify.

Start with the option "Only check the connection to the PRTG core", which is
ticked when the dialog opens. Each probe provisions a throwaway copy with the
4.x tool and tries QUIC, then TCP. The job reports the route to the adapter
on port 23563 for the protocol that worked. With the overlay set to `on`,
the check uses only the tunnel. In `auto`, it tries the current route first.

Helper 29 can also check an older tunnel configured for NATS alone. Set
`PRTG_CORE_IP` to the IPv4 address the hub forwards to. The job updates an
older helper first. The connection check adds missing routes temporarily,
without restarting WireGuard. It leaves the installed probe software, the
stored tunnel settings and existing rules in place. The move saves the core
route after a successful check, before installing 4.x. In `auto`, if the
direct connection works while the tunnel interface is down, the route is
saved for the next time the interface starts. If the stored core
address differs, check the address on the server and reapply the probe's
overlay mode first.

The move itself runs the same check first and stops there if the core cannot
be reached. Then it installs the newest 4.x from the Paessler repository,
provisions it with `probe-admin-tool provision --migrate-from`, which keeps
the probe id so PRTG keeps the probe, its sensors and their history, and
starts the service. When the install or the provisioning fails, the probe
goes back to the 3.x release it had; `config.yaml` is never touched on the
way. What the failed provisioning wrote, the new identity key included, is
moved to `/var/lib/prtg-nats-probe-state/mpp4-failed/` instead of being
deleted. The pin follows to 4.x, so later upgrades stay on it.

If the way back fails too, or 4.x was installed by hand, the probe is left
with 4.x but no 4.x configuration, and `config.yaml` is still there. Start
the move again: it finishes such a probe with the probe id from
`config.yaml`, and keeps the installed 4.x if that is the release it checked.
A new 4.x enrolment refuses that host, since it would give it a new id.

The job log ends with an access token. Enter it in PRTG under *Setup > System
Administration > Probes > Multi-Platform Probes > Access Tokens*; until then
the core turns the probe away and it keeps retrying, which the job reports
as a warning rather than a failure. The probe page keeps the token under
**Identity** with a copy button, read from the probe on every state check,
so it is still there after the job and follows a key rotation on the probe.
It needs probe helper 27 or later. The service card on the probe page shows
the state under "PRTG sign-in". With API access, **PRTG status** under
**Identity** shows the connection as the PRTG core reports it. Without API
access, the platform records registration when the probe signs in.

4.x runs on Debian 12 or later, Ubuntu 24.04 or later and RHEL 10. On older
systems the probe stays on 3.x. A 4.x probe no longer takes the NATS
configuration, so "Apply configuration" refuses on it. From the shell:

```bash
sudo ./prtg-nats probe mpp-migrate mpp-probe-01 --check
sudo ./prtg-nats probe mpp-migrate mpp-probe-01
```

## Roll out the MPP configuration centrally

The probes' runtime configuration is generated from
`config/mpprobe-config.yaml.template`. After a change to the template or after
a CA change, it is rolled out again over the restricted management channel -
from a probe's page in the web interface, or from the shell:

```bash
sudo ./prtg-nats probe configure mpp-probe-01
```

The platform stages the configuration on the probe and restarts the service.
For enrollment, configuration and password changes, the platform gives each
configuration a unique NATS client name. It waits up to 30 seconds for NATS
to show an open connection with that name, the probe's account and at least
one subscription. A running service or an old connection under the same
account cannot confirm the change. The shell's `user rotate` command runs
the same check for enrolled probes.

If the check fails, the platform requests a rollback. If the probe does not
confirm the rollback, check the job log and
[resolve the pending transaction](../web/jobs.md#locks). The platform keeps
the management access from enrollment so you can retry the configuration.

This applies to prtgmpprobe 3.x. Version 4.x connects directly to the PRTG
core and does not accept a NATS configuration.

Probe id and access key stay unchanged, so no second probe appears in PRTG.

Renew only the public CA, without touching the configuration:

```bash
sudo ./prtg-nats probe install-ca mpp-probe-01
```

Reconfigure an already installed probe, without bootstrap access:

```bash
sudo ./prtg-nats install-mpp --nats-user mpp-probe-01
```

This is the one call where `--nats-user` stays required: without `ADMIN@HOST`
there is no host whose inventory could name the account. Given a target, the
option can be left out for a host that is already enrolled.

## Trust an internal CA on probes

A sensor that checks TLS, for example PRTG's own certificate sensor, uses the
certificate store of the probe's host. Certificates of an internal PKI count
as untrusted there until the host knows the CA.

1. Under **Infrastructure → Certificates**, add the root CA under **Trusted
   CAs**. Add the intermediate CA as well if servers do not send it. This step
   needs the administrator role.
2. Select the CAs, choose the probes and deploy.

To have a CA on every probe you enroll from now on, choose **Assign to new
probes automatically** in its menu. Probes that are enrolled already do not
change.

The job reports a result per probe. A probe that did not answer keeps the
assignment: once it is back, its page shows the CA as missing, and deploying
again or fixing the deviations installs it. Taking a CA off a probe works
the same way, and removing it from the installation is possible once no probe
is assigned to it.

On the host, the helper writes `prtg-nats-trusted-ca-SHA256.crt` and runs the
tool of the distribution:

| System | Directory | Tool |
| --- | --- | --- |
| Debian, Ubuntu | `/usr/local/share/ca-certificates/` | `update-ca-certificates --fresh` |
| RHEL and relatives | `/etc/pki/ca-trust/source/anchors/` | `update-ca-trust extract` |

Certificates placed there by hand stay as they are. If a removed CA is also
installed that way, the host keeps trusting it and the job log says so.

A program that reads the store only at its own start needs a restart to notice
the change. The platform does not restart the probe service for this.

This is not `probe install-ca`, which renews the CA that NATS uses.

## Retire a probe

Unenrolling ends the management relationship: the restricted key and the
inventory entry go, the probe itself keeps running and stays connected to
NATS. That default is deliberate - a host may leave this platform's care and
go on reporting to PRTG.

To clear what the platform put on the host as well, say so. In the web
interface the three checkboxes sit in the unenroll dialog on the probe's page;
in the shell they are options:

```bash
sudo ./prtg-nats probe unenroll mpp-probe-01 --remove-sensors --uninstall-mpp --remove-access
```

| Option | What it clears |
| --- | --- |
| `--remove-sensors` | scripts, wrappers, systemd units, sudo rules, configuration with credentials, virtual environments, interface reservations |
| `--uninstall-mpp` | the `prtgmpprobe` package, `/etc/paessler/mpprobe` with the NATS CA, the Paessler package source |
| `--remove-access` | the restricted key and the sudo rule of the management account |

The order matters and is not up to the caller: sensors and the probe software
are only reachable over the management channel, so they are cleared before it
is revoked. If either fails, the unenrollment stops with the access still in
place - a host that could not be cleaned up has to stay reachable, or nobody
gets back to it without a fresh enrollment.

Sensors are removed from both lists, the inventory's and the probe's own. The
two disagree after an interrupted rollout, and that is precisely when a sensor
would otherwise be left behind.

`--uninstall-mpp` decides how that host comes back. Only the bootstrap script
installs the package, so a plain re-enrollment from the interface finds no
`prtg.mpprobe.service` to start and stops with `probe.package_missing`. Take
the host on again with a fresh invitation and its one-liner, which installs
the package before the platform configures anything. Where the package is
already in place, the bootstrap keeps it.

[Trusted CAs](#trust-an-internal-ca-on-probes) stay on the host in every case,
because other programs may rely on them by now. Take them off before
unenrolling, or remove them on the host afterwards:

```bash
sudo rm /usr/local/share/ca-certificates/prtg-nats-trusted-ca-*.crt
sudo update-ca-certificates --fresh
```

On RHEL and relatives, use the directory and the tool from the table above.

The NATS account outlives all of this on purpose. Delete it separately once
the inventory is gone:

```bash
sudo ./prtg-nats user delete mpp-probe-01 --yes
```

In the web interface the same decision is the third checkbox, and it is
refused for the last remaining account.

## Rotate the shared core/legacy-probe password

The protected account `prtg-nats` remains for the core and any legacy probes.
Its rotation still has to be coordinated in a maintenance window, because the
new password takes effect on the server immediately - every client that still
uses the old one is disconnected until it is updated:

```bash
sudo ./prtg-nats user rotate prtg-nats --server-only
```

All individual MPP accounts are untouched. Then, inside the window:

1. Enter the new password on the PRTG core.
2. Enter the new password on every remaining legacy probe.
3. Restart the core and those probes.
4. Check `sudo ./prtg-nats verify` and the PRTG sensors.

The previous state is archived for a controlled rollback under
`runtime/archive/`.

## Updating the repository

**From the interface.** *Updates* shows which commit is installed, what the
update channel offers, and what lies between the two. The channel decides which
versions come: *Stable* takes releases only, *Preview* test versions and
releases, *Development* every merged state of `dev`. Changing it installs
nothing; a channel whose newest version is older than the installed one offers
no update until it has caught up. The button asks once more, with the number of
changes and the release notes of every version between the installed one and
the offered one, and then does what the commands below do, in that order, as a
job with a log and an audit trail. The release notes are the `CHANGELOG.md`
sections of those versions; an update to commits that no release names yet
shows none. Afterwards the version card keeps the release notes of the
installed version, collapsed under the version details. The interface is
unavailable for a few minutes while the containers are replaced; the page says
so and comes back on its own.

The first build of the reverse proxy takes extra time while the Go compiler
downloads and builds Caddy. Allow the Docker builder to reach the
[Go module services](../getting-started/install-the-server.md#1-prerequisites)
over HTTPS. The running proxy stays up during the build.

Two things it refuses, both on purpose. A checkout with uncommitted changes -
an update would have to move over somebody's work. And any other job queued or
running - a rollout interrupted by the restart comes back looking like a
failure with no way to tell where it stopped.

An installation that has just been updated *to* the version introducing this
has no updater image yet, so that one update is still the command line. The
page says as much.

The same page also resolves the state a `git pull` on the host leaves behind -
the code is there, the images are not built from it. *Rebuild now* installs
what the checkout already holds, without fetching or moving anything.

**From the command line**, unchanged, and still the answer when the interface
is what is broken:

```bash
cd /opt/prtg-nats
sudo ./prtg-nats backup
git status --short
git pull --ff-only
sudo ./prtg-nats update
```

### When an update does not come back

Everything up to the build can be undone by putting the checkout back, and the
updater does that itself when a build fails - nothing has been replaced at
that point, and the running stack is untouched.

Once the containers have been recreated, the database has been migrated, and
moving the checkout back does **not** undo that. An older image against a
newer schema does not start at all: Alembic cannot find the revision the
database names, and the container restarts in a loop. Going back means
restoring the runtime archive the update took as its first step, from
`runtime/archive/`, and only then moving the checkout.

The same holds for the NATS server between release lines. An update that
moves NATS to a newer line - 2.10 to 2.15, for example - lets it write its
JetStream store in that line's format, and going back to the older image is
not tested. Keep a [JetStream backup](#jetstream-backup) from before the
update rather than starting an older NATS against a newer store. Restoring
a runtime export does not roll back the JetStream volume.

```bash
docker compose logs web-api
```

Changes to the rollout scripts or to `config/mpprobe-config.yaml.template`
should be tested before they reach real probes:

```bash
./tests/check-static.sh
./tests/e2e-mpp.sh
```

The second test rolls out a complete probe in throwaway containers and covers
exactly the failures that only show up against the real package - file
permissions for the service user, say, or a package that still counts as
installed after `apt-get remove`. It also runs the API and the proxy beside
NATS and sends a sensor log record through the return channel, so the channel
service's sandbox is checked under a real systemd and the delivery through the
client certificate check on the proxy is exercised end to end.

For `prtgmpprobe` 4.x it checks that 4.x is not recommended while the core's
adapter does not answer, and - with the core address taken out of `.env` for
those two checks - that the wizard and the API refuse 4.x without a core.
With `PRTG_E2E_CORE_ADDRESS` set to a core with a probe adapter that the probe
container reaches - and `PRTG_E2E_CORE_SERVER_NAME` and
`PRTG_E2E_CORE_CA_FILE` where its certificate needs them - it also replaces
the 3.x package with a 4.x probe provisioned against that core.

An image update is its own reviewed change. Do not bump version and digest in
`compose.yaml` to `latest` unchecked.

## Classifying failures

Symptoms, causes and measures are collected in
[Troubleshooting](troubleshooting.md); the log paths of NATS, the probes and
the PRTG core are in [Monitoring](monitoring.md#logs).

## Rollback

1. Save the logs of NATS, the MPP and `probeadapter`.
2. Restore the backed-up MPP configuration and restart
   `prtg.mpprobe.service`.
3. Restore the PRTG configuration or NATS manager snapshot only in an
   approved maintenance window.
4. Stop the Docker NATS, but keep `runtime/` and `prtg-nats-data` for
   analysis.
