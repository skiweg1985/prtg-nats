---
title: Deploy sensors
role: deployer
updated: 2026-12-23
---

# Manage sensor scripts centrally

PRTG Multi-Platform Probes run their own monitoring scripts through the
**Script v2 sensor**. This repository manages those scripts centrally and
rolls them out over the same restricted channel that already distributes the
MPP configuration.

A script is therefore not maintained on the probe: it is versioned here in
the repository and pushed to any number of probes with one command - from the
sensors page of the web interface, or from the shell.

## Commands

| Task | Command |
| --- | --- |
| show available sensors | `./prtg-nats sensor list` |
| details of one sensor | `./prtg-nats sensor show NAME` |
| deploy to one probe | `./prtg-nats sensor deploy NAME USER` |
| deploy to every probe | `./prtg-nats sensor deploy NAME --all` |
| show the sequence only | `./prtg-nats sensor deploy NAME USER --dry-run` |
| prepare a probe for sensors | `./prtg-nats sensor prepare USER` |
| prepare every probe | `./prtg-nats sensor prepare --all` |
| state of one probe | `./prtg-nats sensor status USER` |
| state of the whole fleet | `./prtg-nats sensor status --all` |
| recover an interrupted transaction | `./prtg-nats sensor recover NAME USER --transaction TRANSACTION` |
| reserve a test interface | `./prtg-nats sensor reserve NAME USER IFACE` - or the sensor tab of the probe in the web interface |
| release a reservation | `./prtg-nats sensor release NAME USER IFACE` |
| deploy a credential profile | `./prtg-nats sensor profile NAME USER PROFILE --from-file FILE` |
| remove a profile | `./prtg-nats sensor profile NAME USER PROFILE --remove` |
| remove a sensor | `./prtg-nats sensor remove NAME USER` |

A sensor that needs a wireless interface does not measure until one is
reserved for it on the probe - the rollout is green regardless, and only PRTG
would show the refusal. The platform now says it first: the probe's sensor tab
warns while the reservation is missing, the rollout dialog announces the step,
and the configuration tab reports it as a deviation. Once the rollout is done,
its job page names the probes that still lack the reservation or a measurement
endpoint and links straight to that spot on their sensor tab. It judges the
reservation only by what the probe reported after the job, and names a probe
it could not read, or that has not reported within a minute and a half, as
unchecked rather than as done.

Sensors that measure against a self-operated endpoint additionally need
`./prtg-nats iperf-server` - see
[measurement endpoints](#measurement-endpoints).

## How a rollout runs

Deployment is transactional and follows the same steps as rolling out the MPP
configuration:

1. The platform reads the probe state and renews an outdated helper before it
   stages anything else. The probe verifies that update against the signing
   key it received during bootstrap.
2. Every file of the sensor is transferred individually and staged on the
   probe. The helper there checks each text file itself - shebang, Python
   syntax, size and freedom from control characters. A sensor-owned executable
   is selected and verified as described under
   [iperf3 tool selection](#iperf3-tool-selection).
3. `sensor-activate` saves the previous sensor and tool state, installs the
   new files with the right permissions and switches the selected tool through
   its `current` link.
4. The **self-test** runs: the probe calls the freshly installed script with
   `--self-check` - as the service user, through `systemd-run`, with the same
   hardening `prtg.mpprobe.service` uses. Only if that produces valid
   Script v2 JSON with `"status": "ok"` does the activation count as
   successful. The hardening values are read from the running unit, so the
   reproduction stays faithful even if Paessler changes them later.
5. If verification or the self-test fails, the helper restores both the
   previous sensor and the previous `current` tool target. No half-matched
   sensor and executable are left on the probe.

### Recover an interrupted transaction

A worker restart or a lost SSH answer can leave an activated transaction
waiting for its final commit or rollback. The active marker deliberately
blocks another deployment of the same sensor: starting over must not overwrite
the snapshot needed to restore the earlier state.

Open the failed deployment or reconciliation job and choose **Recover
deployment** beside the affected probe. The recovery job checks only that
sensor and transaction. If the probe already confirmed a rollback, you can
retry the deployment directly. Also retry if the worker stopped before it
could record the failure.
The probe reports the blocking transaction if one is still active.

From the shell, use the transaction id from the failure, for example:

```bash
sudo ./prtg-nats sensor recover internet-speed mpp-probe-01 \
  --transaction 01JEXAMPLETRANSACTION
```

The transaction argument is required. Under the sensor lock, the probe checks
that this exact transaction is still active. It then restores the previous
sensor files and managed-tool link and removes the transaction. If the commit
had already succeeded and only its answer was lost, recovery keeps the new
installation and completes the central assignment instead. The recovery job
checks that the sensor is still installed before recording the assignment,
so opening an old job cannot undo a later removal. Recovery does not send
iperf credentials or variants. Check these separately after a first deployment.
A different active transaction is refused without touching it.

If the probe reports no active transaction, the assignment stays as it is. After
a rollback or when nothing was active, fix the original error and choose
**Retry failed probes** on the deployment job. If the recovery outcome is
unknown, check the management connection and choose **Run again** on the
recovery job instead. If another transaction is active, check the latest
deployment job for that probe. Do not delete files below
`/var/lib/prtg-nats-probe-state` by hand: doing so discards the snapshot
that makes the rollback safe.

Once the job is green, the job page says what remains: the sensor object in
PRTG. Its page in the interface names the script as PRTG's Script v2 dropdown
shows it and carries the sensor's own README.

That also proves the permission chain, not just the file: a script that
cannot reach its privileged helper through `sudo` does not get through.

A rollout that fails earlier - a connection lost between two files, a probe
that stops answering while staging - is rolled back too, and that rollback
restores only what activation actually replaced. A sensor that was already
running is therefore still running afterwards, with the sensor and tool
versions it had before anyone touched it. Helper versions below 3 removed the
sensor instead, so a failed update took the working sensor with it; the
automatic helper update prevents such a helper from entering a new rollout.

When the job ends it asks every probe it worked on how it looks now, so the
sensor it just installed is not compared against a reading from before the
rollout. Without that the probe would report the new sensor as missing, and
show as degraded, until its cached state expired - see
[Jobs and deployments](../web/jobs.md#the-state-after-a-job).

## What is created on the probe

| File | Owner | Mode |
| --- | --- | --- |
| `/opt/paessler/share/scripts/NAME.py` | `root:SERVICE-USER` | `0750` |
| `/usr/local/sbin/prtg-sensor-NAME` | `root:root` | `0755` |
| `/etc/systemd/system/prtg-sensor-NAME.socket` | `root:root` | `0644` |
| `/etc/systemd/system/prtg-sensor-NAME@.service` | `root:root` | `0644` |
| `/run/prtg-sensor-NAME.sock` | `root:SERVICE-USER` | `0660` |
| `/etc/prtg-nats/sensors/NAME/version` | `root:root` | `0644` |
| `/etc/prtg-nats/sensors/NAME/shebang`, with dependencies only | `root:root` | `0644` |
| `/etc/prtg-nats/sensors/NAME/profiles/*.env` | `root:root` | `0600` |
| `/etc/prtg-nats/sensors/NAME/files/VARIANT/*` | `root:root` | `0600` |
| `/etc/NetworkManager/conf.d/99-prtg-sensor-interfaces.conf` | `root:root` | `0644` |

The service user is determined on the probe (`paessler_mpprobe` on MPP 3.10),
not dictated by the server.

Sensor files and configuration travel as text. When the platform selects a
managed tool, the only binary sensor payload is the signed, single-file iperf3
ELF described below; it is neither an archive nor an installer. The systemd
units are generated by the helper on the probe itself, from the validated
sensor name. A faulty or malicious caller cannot smuggle in its own unit or
its own target path that way.

## How a sensor gets root privileges

**Not through sudo.** `prtg.mpprobe.service` runs with `NoNewPrivileges=yes`,
and the kernel then ignores the setuid bit of `sudo` entirely. The vendor
means it exactly that way - the comment in the unit names precisely the case
of adding the service user to the sudoers file.

Instead, every sensor that ships a `privileged/` program gets its own small
service:

- a socket unit listens on `/run/prtg-sensor-NAME.sock`, accessible only to
  root and the group of the MPP service user;
- `Accept=yes` starts one instance of the template unit per connection and
  attaches the connection directly to its stdin and stdout.

For the privileged program nothing changes: it stays an ordinary filter
program that reads JSON and writes JSON, and can still be run by hand as root
for testing. The sensor script in turn only opens an `AF_UNIX` socket - the
one address family besides IP and netlink that the MPP unit's
`RestrictAddressFamilies` allows.

**A helper that schedules its own work gets the other shape.** It is asked
with `--unit-mode` before a unit is written, and an answer of `daemon`
produces `Accept=no` and a service that keeps running and takes the
listening socket over itself. `wlan-auth` needs that because a probe has one
radio and several sensors may watch it, and only the helper sees all of them
([ADR 0011](../architecture/decisions/0011-the-helper-schedules-the-radio.md)).
Such a service carries no `RuntimeMaxSec` - the emergency brake of the other
shape would kill it mid-schedule - and in exchange it carries `LimitCORE=0`,
because what it keeps between measurements includes credentials.

The program is asked rather than the catalogue metadata telling the rollout:
the program is the only thing that knows, and a field in the manifest would
be a second truth about the same file.

The detour has a second benefit: as its own service, the privileged program
is not subject to the seccomp rules of the MPP unit. A DHCP request needs
`AF_PACKET`, and the MPP unit does not allow that.

`./prtg-nats sensor status USER` shows this state as `helper=listening`.

## Writing to the sensor log

All sensors hand each completed attempt to the return channel service
on the probe, including manual tests and failures
([ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md)).
The sensor never talks to the platform itself: the service buffers the
record on disk and delivers it over mutual TLS, also after an outage.

Update the probe helper to version 31 or later and refresh the return
channel before deploying the new sensor versions. Check that the channel is
active on the probe page. Redeploy `link-quality` 2, `internet-speed` 3,
`iperf-throughput` 3, `aruba-uplink` 5 and `wlan-auth` 24 or newer. An old
script does not start logging just because the helper changed. Records of
`palo-firewall`, `synology-health` and `smtp-check` need helper version 32. If the MPP
account changes, refresh the channel again to pick up the new UID and group.

The helper installs `/usr/local/lib/prtg-nats/sensor_log.py` as root. The
service listens on `/run/prtg-nats-return-channel.sock` with mode `0660`,
owned by root and the MPP user's primary group. It checks the kernel's peer
UID as well. Only root and the MPP service user may submit records. The
latter may submit only the sensor names whose records come from the script. The
WLAN daemon still writes its own records. Keys and buffer stay root-only.
The scripts time out locally and never wait for the hub. A failed local
handoff can cost the record, but does not change the result PRTG receives.

Connect with `AF_UNIX`/`SOCK_STREAM` and write one record per line as a JSON
object. The service answers every line with one line:

```json
{"ok": true, "id": "3f0c3d1e-58a4-4c39-9a3b-7e0f2b6f4d10"}
{"ok": false, "error": "sensor must match ^[a-z0-9][a-z0-9_-]{0,63}$"}
```

An `ok` answer means the record is on disk; it is never lost after that,
unless the buffer overflows. Several lines may go over one connection.

| Field | Required | Content |
| --- | --- | --- |
| `sensor` | yes | the sensor's name, `^[a-z0-9][a-z0-9_-]{0,63}$` |
| `result` | yes | `ok` or `error`; `gap` is reserved for the service |
| `id` | no | a UUID; assigned by the service when it is missing |
| `time` | no | ISO 8601 with time zone; the time of arrival when missing |
| `job` | no | a label for the sensor's job, at most 64 characters; never derived from a credential |
| `code` | no | a machine-readable result code, at most 128 characters |
| `summary` | no | one line for lists, cut at 2000 characters |
| `body` | no | a JSON object with whatever the sensor wants to show |

A record may be at most 64 KB as one line. Anything beyond these fields is
dropped, a `probe` field in particular: which probe sent a record is what its
certificate says. Keep the body free of keys the platform masks in its logs,
such as `password`, `secret` or `token`.

### Measurement body, version 1

For a new sensor, add its name to the service's MPP allow-list and use the
installed client's `report` at the measurement boundary, once per attempt.
Skip self-checks, cached reads and lock contention before a test starts.
Keep the same UUID and UTC completion time across delivery attempts. The
service owns retries. A successful measurement of a bad line is still `ok`:
for example, 100% measured packet loss is a reading. If the attempt itself
failed, send `error`, a stable `code`, the failed stage and any readings
already obtained. Do not copy PRTG's placeholder zeros or stale results.

Example body for a run that measured download before the upload failed:

```json
{
  "schema_version": 1,
  "target": "endpoint.example:5201 TCP download/upload",
  "duration_ms": 7130,
  "failure_stage": "upload",
  "endpoint": "endpoint.example:5201",
  "protocol": "tcp",
  "directions": ["download", "upload"],
  "channels": [
    {"name": "throughput", "value": 29990.0, "unit": "kbit/s", "target": "download"}
  ],
  "diagnostics": ["download: iperf3 exit 0", "upload: iperf3 exit 1"]
}
```

Keep field names fixed. `schema_version` and `duration_ms` are integers.
`target` is a readable label, `failure_stage` a string present on errors.
Each item of `channels` has a stable name, a numeric value and a unit. The
optional channel target identifies a direction, link or uplink. `bool` is
1 for yes, 0 for no. Omit missing readings. Index the array as nested objects
if the destination needs to match a value to its name and target. Use the
envelope's `id` for deduplication and `probe`, `sensor`, `job` for comparisons.

`diagnostics` holds short text excerpts. Select fields before formatting,
strip credentials from text and identifiers **before** hashing, shortening
or buffering, and never include whole command lines, URLs, sessions or
gateway replies. Diagnostic text gives way first at the size limit.

| Sensor | Additional context |
| --- | --- |
| `link-quality` | `targets` identifies each configured host, scope, protocol (`mode`), port and outcome code. Reachability, loss, latency and jitter use the target name. |
| `internet-speed` | `server` and `server_id` identify the selected server. Automatic selection keeps one job across changes of server. |
| `iperf-throughput` | `endpoint`, `protocol`, `directions` and `hold_seconds` describe the test. `fallback_age_seconds` is present when PRTG got an older value after a busy endpoint. |
| `aruba-uplink` | `gateway`, `primary` and `backup` identify the paths. Uplink states are individual readings; path quality and LTE figures use the uplink kind. |
| `palo-firewall` | `firewall`, `check` and `interface` name the query. All numbers of the check are readings. |
| `synology-health` | `nas`, `check` and `name` name the component. States are the raw SNMP values; `memory_free` covers memory and swap without cache, `memory_unused` only memory without cache, `memory_available` memory including cache. |
| `smtp-check` | `endpoint` and `security` describe the connection, `response_time` covers everything up to the greeting over TLS. |
| `wlan-auth` | `ssid`, `profile`, stage timings, radio details and cleaned transcripts remain available alongside the common fields. Older records have no `schema_version`. |

A sensor that needs the record ID - to put it into its PRTG message, for
example - either takes it from the answer or sets `id` itself before it
sends, which also works when the service is briefly unreachable.

When the buffer reaches its limit (20 MB by default, see
[the configuration reference](../reference/configuration.md#return-channel-on-the-probe))
the oldest records are dropped first. The service then delivers a record of
its own with `sensor` `return-channel`, `result` `gap`, `code` `buffer_full`
and `dropped`, `from` and `until` in the body. A record the platform refuses
outright is accounted for the same way with `code` `refused`.

The service is written by the probe helper during enrolment and every helper
update and removed on unenroll. `probe-info` reports it as
`channel_service=active`, `inactive` or `absent`.

## Prerequisite: a current probe helper

The sensor commands are executed on the probe by
`/usr/local/sbin/prtg-nats-probe-helper`. Probes enrolled before sensor
management existed do not know them yet and answer with
`Unsupported management request`.

Every sensor rollout renews an outdated helper first. The helper is sent over
the restricted channel, against a signature the probe checks before replacing
anything - the management key opens the channel, but it does not by itself
authorise replacement of the helper
([ADR 0006](../architecture/decisions/0006-signed-helper-updates.md)). To run
that step on its own before a maintenance window:

```bash
./prtg-nats probe helper-update USER
```

The interface does the same thing with "Update helper" on the probe page. A
rollout does not continue with tool or sensor staging if the helper update
fails.

A probe that reports no `helper_version` at all was enrolled before signed
updates existed. It carries no key to check a signature against, so it needs
the bootstrap path exactly once - and from then on the command above works:

```bash
./prtg-nats probe enroll ADMIN@HOST --reenroll
```

The NATS account comes from the inventory of the enrolled host; the bootstrap
login on `ADMIN@HOST` asks for the password of that account once - see
[the command reference](../reference/cli.md).

`./prtg-nats sensor status USER` shows where a probe stands.

## Where a new sensor version comes from

The catalogue and its sensor-tool artifacts ship inside the API image, so a
sensor version that was added to the repository reaches an installation when
the stack is updated - from *Updates* in the interface, or with
`./prtg-nats update` on the host. The transfer is signed with the installation's
existing helper-signing key.

Nothing else is needed after that. The probes are compared against the
catalogue on the next pass, the ones behind report `outdated`, and the fix is
the deployment that was already there. The same holds for the probe helper: a
new `HELPER_VERSION` shows up as `probe.helper_outdated` with `helper-update`
as its remedy.

## Layout of a sensor in the repository

```text
sensors/NAME/
  manifest.env                 # name, version, description, file list
  script/NAME.py               # Script v2 sensor, runs as the service user
  privileged/prtg-sensor-NAME  # optional helper with root privileges
  requirements.txt             # optional, creates a venv on the probe
  README.md                    # parameters and PRTG setup
```

The manifest names the files:

```ini
SENSOR_NAME=example
SENSOR_VERSION=1
SENSOR_DESCRIPTION=Short description for the catalogue
SENSOR_SCRIPT=script/example.py
SENSOR_PRIVILEGED=privileged/prtg-sensor-example
SENSOR_REQUIREMENTS=
```

`SENSOR_VERSION` goes up with every change to a file the manifest names —
the privileged helper included. It is what the platform compares against
the version a probe reports. Both a script fix and a helper fix are one
step up; the number is an identity, not a semantic version.

Beyond the version, a probe reports the digest of its sensor script and of
its privileged helper, and the platform compares both against the
catalogue. A file that differs while the version matches is reported as
drifted — somebody edited it on the probe, or a deployment stopped
halfway. The helper digest needs helper version 6; an older probe omits it,
and an absent digest is never a deviation.

A sensor that needs a program from the system can get it during the rollout:
`sensor_system_package` in `libexec/prtg-nats-probe-helper` maps the sensor
name to the program and the packages that can provide it. `iperf-throughput`
uses a narrower contract: a release-owned artifact where one exists, or an
already installed `/usr/bin/iperf3` on another identified userspace platform.
The helper does not run a package manager for that fallback and never accepts
a program found through `PATH`.

The self-check decides whether that succeeded. It runs as the last step of
a deployment, and a sensor whose privileged helper reports a missing tool
there fails the deployment and restores the previous state. That is the
last moment a gap can be reported to whoever is deploying; after it, the
same gap only shows up as a sensor error on the first scan.

## iperf3 tool selection

`iperf-throughput` prefers iperf3 3.21 supplied by this release. The platform
selects that exact managed artifact for the supported userspace ABIs below.
Another identified userspace platform may instead use a controlled system
fallback: its literal `/usr/bin/iperf3`, version 3.18 or newer, with
`authentication` listed by `iperf3 --version`. The minimum matches the package
shipped by the current Raspberry Pi OS release when this contract was set.

The fallback does not mean "any installed iperf3". The helper never searches
`PATH`, never accepts another path and never installs or updates a package. If
`/usr/bin/iperf3` is absent, older than 3.18 or lacks authentication support,
the rollout stays drifted and tells the operator to install or update the
operating-system package manually.

The platform selects one artifact from the probe's **userspace ABI**, not
from the kernel architecture alone:

| Platform | Userspace executable |
| --- | --- |
| `linux-amd64-glibc` | 64-bit x86 ELF using glibc |
| `linux-arm64-glibc` | 64-bit AArch64 ELF using glibc |
| `linux-armhf-glibc` | 32-bit ARMv7-or-newer EABI ELF using glibc |

That distinction matters on Raspberry Pi systems: a 32-bit `armhf` userspace
can run under a kernel that reports `aarch64`. Selecting from `uname -m` would
send the 64-bit executable to that probe. The helper reports and validates the
userspace platform instead; operators do not choose it in the rollout dialog.

Each managed platform artifact is one ELF file with an expected SHA-256
digest. The platform puts it and its immutable metadata into one signed
transfer envelope. The probe verifies the signature with the same public key
that protects helper updates, then checks the digest, selected platform and
reported iperf3 version. A signature, digest or version failure never falls
back to the system tool.

An identified platform without an exact artifact, including
`linux-armhf-v6-glibc`, takes the system path instead. An unidentifiable
platform fails before the active sensor is changed. The operator does not
choose either source in the rollout dialog.
[ADR 0008](../architecture/decisions/0008-ship-signed-sensor-tools-by-userspace-platform.md)
records this boundary.

Accepted versions are stored side by side. For example, an ARM64 probe uses:

```text
/opt/prtg-nats/tools/iperf3/
|-- 3.21/
|   `-- linux-arm64-glibc/
|       `-- iperf3
`-- current -> 3.21/linux-arm64-glibc
```

The sensor always invokes
`/opt/prtg-nats/tools/iperf3/current/iperf3`. For a managed artifact,
`current` points to the versioned platform directory. For a system fallback,
it points to `/usr/bin`, so the same invocation resolves to
`/usr/bin/iperf3`. Activation changes `current` with an atomic rename and
commits that change together with the sensor files. A failed self-test
restores the earlier link and sensor version as one rollback transaction. No
system package operation is part of that transaction.

The probe status and the probe's sensor tab show source (`managed` or
`system`), absolute path, active version, platform, SHA-256 digest and
compatibility. Managed tools are compared against their exact release version
and digest. System tools are compared against the 3.18 minimum and
authentication feature. A green deployment therefore confirms which
executable will run without presenting the two trust models as equivalent.

## Rules for a sensor script

`./tests/check-static.sh` enforces these; without them a sensor does not pass
CI:

- Python 3 with `#!/usr/bin/env python3` as the first line.
- **Always exit code 0.** PRTG discards the output of a script that ends any
  other way - even when the JSON would be correct. Failures are reported via
  `"status": "error"`, not via the exit code.
- Parameters arrive **on stdin** as a single string and are split with
  `shlex.split()` and `argparse`. The bundled examples under
  `/opt/paessler/share/doc/examples/scripts/python` on every probe show the
  pattern.
- `--self-check` is mandatory: with it the sensor verifies only its own
  ability to run and returns valid Script v2 JSON. Deployment depends on it.
  It arrives **without any other parameter** - the deployment runs it before
  anyone has entered a gateway, a target or a password in PRTG, so a sensor
  that insists on its parameters here rolls back every one of its own
  rollouts. Parameters that do come along are checked; missing ones are not
  a failure at this point.
- A caught exception is never copied into the sensor message - it can contain
  credentials.

### Lookup channels

A yes/no channel gets its text from a lookup - **and its state along with
it**. `prtg.standardlookups.yesno.stateyesok` maps `1` to *Yes (OK)* and `2`
to *No (Error)*; it does not know a `0`, so PRTG shows "undefined lookup
value" and downgrades that to a warning instead of an error. A channel that
is meant to explain rather than complain therefore needs a lookup without an
error state - otherwise the sensor turns red although nothing is broken.

Which ones exist and what they trigger is described in
[PRTG lookups](../reference/lookups.md); the files themselves live under
[lookups/](../lookups/) as reference material. This repository does not deploy
custom lookups.

If a sensor needs elevated privileges, they belong in a separate program
under `privileged/`. It reads its task as JSON from stdin and writes the
result as JSON to stdout - nothing more; systemd takes care of the socket.
The sensor script itself stays unprivileged and sends the task over the
socket, so no credentials appear in the process list.

## Dependencies from PyPI

If a sensor ships a `requirements.txt`, deployment creates a dedicated
environment on the probe under `/var/lib/prtg-nats-sensors/venv/NAME` and
points the installed script's shebang at it. This is necessary because Debian
no longer allows system-wide `pip` installs since PEP 668.

That rewrite means the installed file is not byte-identical with the one in
the catalogue, and the deviation check compares exactly those bytes. The
helper therefore records the line the catalogue shipped under
`/etc/prtg-nats/sensors/NAME/shebang` and puts it back before it reports the
checksum; every other byte, and a shebang the helper did not write itself,
stays visible as a deviation. A probe still running helper version 1 reports
such a sensor as "Modified" for good, which
[the troubleshooting page](troubleshooting.md#a-sensor-reports-as-modified-right-after-deployment)
covers.

The probe needs two things for it:

- **`python3-venv`.** Debian splits `ensurepip` into its own package; without
  it `python3 -m venv` fails. The probe takes care of that itself: if the
  package is missing, the helper installs it during deployment. The package
  name is fixed inside the helper - the management channel cannot be used to
  pull in arbitrary packages.
- **Access to a package index.** In isolated networks, point `/etc/pip.conf`
  on the probe at the internal mirror - the repository does not dictate an
  index.

To run that step up front and check it in isolation, instead of discovering
it inside a running deployment transaction:

```bash
./prtg-nats sensor prepare mpp-probe-01
```

The command installs the missing prerequisites and reports which Python the
probe brings. With `--all` it runs across the whole fleet; individual
failures are counted and named at the end.

Both require a probe helper that knows this version of sensor management.
Older probes answer with `Unsupported management request` and need
`probe helper-update` first (see above).

Sensors that get by with the standard library need no `requirements.txt` and
run on the system Python.

## What a sensor needs to work

A sensor takes what it needs from four places, and each one has a reason:

| Kind | Where the value ends up | Example |
| --- | --- | --- |
| `parameters` | the PRTG parameter line | `--primary wired` |
| `settings` | `KEY=VALUE` in a profile on the probe | `SSID=Corporate` |
| `credentials` | the same file, but never read back | `PASSWORD=…` |
| `files` | a file of its own on the probe; its **path** becomes a profile key | `radius-ca.pem` |

Each sensor declares all four in `parameters.json` beside its manifest. The
web interface renders that declaration twice: as a **parameter reference** on
the sensor's page - what each option means, whether it is required, what it
accepts - and as the form for a variant.

A parameter can also come from PRTG itself rather than from the server.
`aruba-uplink` takes host and credentials that way, as
`%host` and `%scriptplaceholder1`, and the reference then shows the
placeholder instead of asking for a value.

`tests/sensor-checks.py` compares the declaration against the script's own
argparse - names, types, defaults, choices and help texts - so the reference
cannot quietly drift from the sensor it describes.

The interface labels each field with a human name in the chosen language -
"Server domain" rather than `DOMAIN_SUFFIX_MATCH` - and keeps the technical
name small beside it. Those names and the translated help live in the
locale files, not in `parameters.json`; a new parameter needs an entry there,
see [Languages and translation](../web/i18n.md#sensor-fields).

## Variants

A **variant** is settings, credentials and files for one purpose: one SSID,
one site, one measurement endpoint. On the probe it is the profile that has
always existed; in PRTG it is one more sensor object carrying a single
parameter, `--profile standort-nord`. Several variants live side by side on
the same probe, which is how one probe monitors two networks.

Two ways to get one there, and they write the same files.

**From the web interface.** On the sensor's page, *Variants* offers a form for
whatever the sensor declares, including an upload for certificates and keys,
and a choice of the probes it belongs on. A credential is written straight to
the runtime directory and never returned afterwards - the field stays empty on
the next edit, and leaving it empty keeps the stored value.

Uploading files needs a probe helper of version 4 or newer; settings and
credentials work with every version. An older probe answers `Unsupported
management request` and needs `probe helper-update` first.

**Fields that only apply sometimes.** A setting, credential or file may name
`groups`, and a choice setting whose options are those names is the switch
that decides which of them the form shows. `wlan-auth` works that way: its
`AUTH` chooses between `psk`, `peap` and `eap-tls`, and the certificate
fields appear only for `eap-tls`. A field may name several groups, because
one key can serve more than one method - the user name goes to the RADIUS
server under PEAP and under EAP-TLS alike. `required` then means "required
while one of its groups is chosen". A single group may be written as
`group` instead of a list of one.

A key that belongs to several methods and names only one of them is a form
that hides a field the sensor insists on, and the sensor refuses the run
with `bad-request` on the probe rather than in the browser. That was the
shape of the EAP-TLS variant that could not be built at all until the user
name was declared for both methods.

**What goes into a file slot is checked here.** A slot declared as a
certificate takes a certificate and nothing else, and the refusal names what
the file turned out to be - a revocation list, a request, a key. A
certificate is stored as PEM whatever it arrived as, because a Windows CA
hands out DER and `wpa_supplicant` reads PEM. A key slot may name the
certificate it belongs to with `pairs_with`, and the credential that opens it
with `passphrase_from`; the two are then compared, on the upload and again
when the values are written, because the interface sends the files first and
the passphrase after them. Both mistakes behind this were made in one
afternoon, and both surfaced minutes later on a probe as a verdict on the
network: *RADIUS certificate rejected* for a revocation list, *credentials
rejected by RADIUS* for a key from another pair.

A field may also name `required_unless`, the key whose being switched on
lifts the requirement from it. `wlan-auth` uses it for the CA certificate:
it verifies the RADIUS server, and `NO_VERIFY_SERVER` is the decision not
to verify. Without that pair the form demanded a file for a check the
variant had just turned off. A key of type `boolean` is such a switch; it
reaches the probe as a line of text and counts as on for `true`, `1`, `yes`
and `on`.

**From the command line**, unchanged:

```bash
./prtg-nats sensor profile wlan-auth mpp-probe-01 office --from-file profile.env
```

The first call takes the file into the central store and deploys it; later
calls without `--from-file` distribute the stored state again. Both ways use
`runtime/sensor-profiles/NAME/PROFILE.env` - in the same protected,
git-ignored area as the NATS passwords - so a variant filled in from the
browser is one the command line can deploy again.

Whoever deploys the sensor deploys the variants assigned to that probe with
it. Files travel first and the profile after them: the profile carries their
paths, and a sensor checks that a path it is handed exists.

### Why a profile rather than a parameter

1. **As sensor parameters in PRTG.** Simple, but PRTG stores the parameters
   in the core and shows them in the sensor settings.
2. **As a profile on the probe.** PRTG only sees the profile name; the
   password lives in a `0600` file that only the privileged helper reads. The
   service user the sensor runs as cannot get at it.

The second way is the recommended one. The exception is a value PRTG
substitutes itself - a placeholder never reaches the sensor settings either,
and it saves carrying the same account per site.

Certificates and keys land under
`/etc/prtg-nats/sensors/NAME/files/VARIANT/` with the same owner and mode
rules as the profile: `root:root 0600` where the sensor has a privileged
helper to read them, `root:SERVICE-USER 0640` where the script has to read
them itself. The path is built on the probe from validated tokens, never
taken from the request.

## Measurement endpoints

A sensor can measure against a **self-operated far end** instead of a third
party service - `iperf-throughput` does that against an iperf3 measurement
endpoint. Such a far end is more than a credential profile: it is a machine
that wants setting up, and both sides have to know the same secret.

An authenticated foreign endpoint must run iperf3 3.17 or newer and support
the RSA-OAEP authentication used by both managed and compatible system
clients. Releases before 3.17 use incompatible legacy padding. Do not make
them appear compatible with `--use-pkcs1-padding`; upgrade the endpoint and
run the preflight in
[the foreign-endpoint guide](foreign-iperf-endpoint.md#preflight-the-iperf3-version)
instead.

There are several ways to set one up and they all write the same files, so
whichever was used, the result is the same endpoint:

| Way | When |
| --- | --- |
| the interface signs in once over SSH | the usual case, and the only one that works when the endpoint cannot reach this installation |
| the endpoint fetches an invitation | when it *can* reach it - then no administrator password passes through the platform |
| [registering it](foreign-iperf-endpoint.md) | a host somebody else operates, where nothing may be installed |
| `./prtg-nats iperf-server install` | from the command line, unchanged |

When the interface signs in over SSH it also checks which userspace platform
the endpoint runs. If the release carries an iperf3 build for it -
`linux-amd64-glibc`, `linux-arm64-glibc` or `linux-armhf-glibc`, the same
builds the probes get - that build goes along. The endpoint checks its
SHA-256 and version, installs it under `/opt/prtg-nats/endpoint/iperf3/`, and
the service runs it instead of the distribution's package. That is what makes
an Ubuntu 24.04 host usable, whose package is iperf3 3.16. The package stays
installed for its service unit and its `iperf3` group. On any other platform
the endpoint keeps its own iperf3, and the setup stops if that one is older
than 3.17. The job log says which of the two happened. The invitation and the
command line do not ship the build yet.

The first three are in
[Setting up an iperf measurement endpoint](../reference/api.md#setting-up-an-iperf-measurement-endpoint);
what to ask for when nothing may be installed on the far side is in
[An iperf endpoint somebody else operates](foreign-iperf-endpoint.md).
From the command line it works like `install-mpp`: one SSH sign-in, and the
machine is operational.

```bash
sudo ./prtg-nats iperf-server install root@iperf.example.com
sudo ./prtg-nats sensor deploy iperf-throughput --all
```

**The password is created on the NATS server and sent to the endpoint**, not
the other way round. The endpoint stores only a SHA-256 of the credentials -
a password created there could not be read back after the run and would have
to be copied off the screen. Created centrally, it lives under
`runtime/iperf/NAME.env`, in the same protected area as the NATS passwords.

| Task | Command |
| --- | --- |
| set up an endpoint | `./prtg-nats iperf-server install ADMIN@HOST` |
| show configured endpoints | `./prtg-nats iperf-server list` |
| values of one endpoint | `./prtg-nats iperf-server show NAME` |
| deploy credentials | `./prtg-nats iperf-server deploy NAME USER\|--all` |
| revoke credentials | `./prtg-nats iperf-server revoke NAME USER\|--all` |
| change the password | `./prtg-nats iperf-server install ADMIN@HOST --name NAME --rotate` |
| forget an endpoint | `./prtg-nats iperf-server forget NAME` |

`deploy` and `revoke` are also in the interface, on the endpoint's own page:
the row in *Infrastructure → iperf* leads there, and *Assign probes* takes
probes in or out. Until that existed, widening what a probe held meant rolling
the whole sensor out again and narrowing it meant a terminal - which made
`revoke` the one operation the interface could not perform. The probe's
sensor tab runs the same two operations from the other side: *Assign endpoint*
hands that one probe an endpoint it does not hold yet, and the row menu takes
one away again. Both need `sensor.deploy`, and both start the same job as the
endpoint's page.

That page states, per probe, whether a PRTG object needs `--profile` at all -
the answer belongs to the pair, not to the endpoint. It also names the probes
that hold the credentials without having the sensor installed, and the
assignment dialog warns before handing a probe its second endpoint, because
that is the moment `default` disappears.

**The credentials reach the probe as a profile**, over the path from the
previous section. The profile is named after the endpoint; as long as a probe
holds only one, also `default`, so the sensor works there without `--profile`.

`default` is an alias, and it is kept in step rather than written once. A
second endpoint on that probe removes it, because from then on it stands for
nothing in particular; a password rotation renews it along with the profile it
mirrors; revoking or removing the endpoint takes it away. Which probe holds
what decides, not what the installation knows: a probe with one endpoint keeps
its `default` while another one measures against three.

That matters because `default` is the profile a PRTG sensor object uses when
nobody entered `--profile`. An alias left standing after the endpoint behind it
changed produces a sensor that keeps measuring - against the wrong far end, or
against one that no longer answers - instead of reporting that something is
missing.

**Whoever deploys the sensor deploys the credentials with it.** A sensor
without them would only report `credentials-unreadable`; `sensor deploy`
therefore takes care of the step itself. Which sensors are affected is stated
by the `SENSOR_IPERF` field in their manifest.

**A rollout deploys the endpoints a probe is assigned**, which is what
`iperf-server deploy` and `revoke` maintain. The first rollout of the sensor to
a probe is the exception: it has no assignment yet, so it is given every
registered endpoint - otherwise deploying the sensor would leave a probe unable
to measure. Every rollout after that respects the assignment, and an endpoint
revoked from a probe stays revoked instead of returning with the next
deployment.

**What access stays behind depends on which way it was set up.** An endpoint
installed with `iperf-server install` keeps none: every intervention signs in
anew over SSH as an administrator, the password change included. An endpoint
set up from the web interface keeps the same kind of restricted access a probe
has - an SSH forced command, bound to a source network, that answers four
requests and nothing else: ask about itself, set itself up, remove the
endpoint, remove the access. That is what makes rotating the password and
taking the endpoint off again a button instead of a walk to a console.

The administrator credentials the push way asks for exist for that one
connection. They are not stored, not logged and not written into the job, which
is a database row - they are handed to the worker separately and taken once.
After the run the platform holds its own restricted key and nothing else, which
is the point of installing one.

`IPERF_SSH_SOURCE_CIDR` decides which network that access is accepted from, and
it has no default -
[Management channel](../reference/configuration.md#management-channel) explains
why an endpoint cannot inherit the probes' answer.

For an endpoint this server cannot reach over SSH,
[the sensor README](../../sensors/iperf-throughput/README.md#set-up-the-endpoint-by-hand)
describes the same path by hand.

## Removing

```bash
./prtg-nats sensor remove NAME USER
```

Removes script, helper, systemd units, configuration including profiles, and
the virtual environment. Reserved test interfaces are handed back to
NetworkManager.

Taking a whole probe out of service clears all of its sensors in one go -
see [Retire a probe](operations.md#retire-a-probe).

To take back a single reservation - say, the wrong interface was picked -
this is enough:

```bash
./prtg-nats sensor release NAME USER IFACE
```

The interface returns to NetworkManager's management immediately; sensor,
profiles and remaining reservations stay untouched.

## Available sensors

| Sensor | Purpose | Details |
| --- | --- | --- |
| `wlan-auth` | check Wi-Fi sign-in (WPA2-PSK, PEAP, EAP-TLS) | [README](../../sensors/wlan-auth/README.md) |
| `internet-speed` | measure the throughput of the uplink (download, upload, latency) | [README](../../sensors/internet-speed/README.md) |
| `link-quality` | reachability and quality of the uplink (loss, latency, jitter) | [README](../../sensors/link-quality/README.md) |
| `site-check` | LAN, corporate and internet connectivity, DNS, HTTPS and probe health | [README](../../sensors/site-check/README.md) |
| `iperf-throughput` | the uplink against a self-operated iperf3 endpoint (throughput, loss, jitter, latency) | [README](../../sensors/iperf-throughput/README.md) |
| `aruba-uplink` | which uplink of an Aruba gateway carries the site (one or two uplinks, path quality, LTE signal) | [README](../../sensors/aruba-uplink/README.md) |
| `palo-firewall` | DHCP pools, routes and User-ID mappings of a Palo Alto firewall | [README](../../sensors/palo-firewall/README.md) |
| `synology-health` | system, disk and volume state of a Synology NAS over SNMP | [README](../../sensors/synology-health/README.md) |
| `smtp-check` | response time and certificate of an SMTP server, without sending mail | [README](../../sensors/smtp-check/README.md) |

`internet-speed` and `link-quality` answer two different questions about the
same line: one asks how much it carries, the other how cleanly it carries.
A line with full throughput and 3 % packet loss passes every throughput test
and makes telephony unusable.

`iperf-throughput` measures the same line once more, but against
[your own endpoint](#measurement-endpoints) instead of the internet: not
"does the provider deliver the contracted line" but "can the site do its
work".

`aruba-uplink` answers a question none of the others can: those three
describe how well a line carries, it says *which* line that is. Where a
gateway fails over to LTE quietly, the other sensors keep reporting green -
the line does carry - and only this one notices that the site has been on
mobile data for a fortnight. It needs an Aruba gateway and a read-only
account on it, and it produces no traffic of its own: every value comes
from the device.
