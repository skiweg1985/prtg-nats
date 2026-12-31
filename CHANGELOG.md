# Changes in prtg-nats

How versions are numbered and released is described in
[docs/releases.md](docs/releases.md).

## 0.2.0-dev.14 - test version (2026-12-31)

This test version on `dev` installs your own CAs on the hosts of the probes
and adds three sensors. After updating the platform, renew the helper on the
probes to version 33. Trusted CAs and the logs of the new sensors need it.

**Probes can trust your internal CA.** Until now, a sensor that checks TLS
reported certificates of an internal PKI as untrusted until somebody
installed the CA by hand on every probe. Under **Infrastructure** →
**Certificates**, the new section **Trusted CAs** stores root and
intermediate CAs and deploys them to the probes you select. With **Assign to
new probes automatically**, every probe you enroll later gets the CA as well.
The probe page shows whether a CA is present, missing or expired. Only
administrators can add or remove a CA. Debian, Ubuntu, RHEL and relatives are
supported. Unenrolling a probe leaves the CAs on its host.

**Three new Script v2 sensors are available.** They replace sensors that need
PowerShell or a Windows probe:

- `palo-firewall` reads the DHCP pool of an interface, the routing table size
  and the User-ID mappings of a Palo Alto firewall. It needs an API key,
  which only root on the probe can read.
- `synology-health` reads the state of the system, disks and volumes of a
  Synology NAS over SNMP v2c.
- `smtp-check` measures the response time of an SMTP server with STARTTLS or
  TLS and checks its certificate. It sends no mail.

If you already deployed `palo-firewall` or `synology-health` version 1 from
`dev`, deploy version 2. The route totals for IPv4 and IPv6 were always 0
before. **Memory Free** of the NAS now covers memory and swap without cache,
like PRTG's own Synology sensor. The previous value moves to the new channel
**Memory Available**.

The interface now says **NATS CA** where it means the CA of this platform, so
it cannot be confused with a trusted CA. Updates of `jsdom`, `js-yaml` and
`ws` clear four advisories. They are only used in development.

No database migration is required. To roll back, take the trusted CAs off the
probes and remove the three new sensors first. Then restore the platform at
`v0.2.0-dev.13`.

## 0.2.0-dev.13 - test version (2026-12-18)

This test version on `dev` lets one site check profile fit sites whose
gateway offers no TCP service. After updating the platform, deploy
`site-check` version 5 to the probes.

**The LAN check no longer warns just because a service is missing.** A
refused connection to the default gateway now counts as an answer and shows
its time. If the gateway stays silent on TCP but answers ping, the status
stays OK, **LAN TCP** shows `-1` and the sensor log gives the reason.
Existing profiles that use the gateway change to this rating without an
edit. To keep the previous warning, set **TCP service** to **Required**
under **Settings** → **Targets** → **Local network**. The local DNS server
and custom addresses still require a working service by default.

**One PRTG sensor can use its own LAN target.** The new parameter
`--lan-tcp 192.0.2.10:443` replaces the target from the profile. The
parameter form on the sensor page builds the line. On a local device in
PRTG, `--lan-tcp %host:443` is meant to insert the device's address, which
has to be an IPv4 address. This has not been tried in PRTG yet.

**The internal page can use plain HTTP.** The internal URL now accepts
`http://` as well as `https://`. Deploy the sensor before you save such a
URL, because versions before 4 reject it. For an HTTP URL the certificate
exception is hidden and removed on saving. The internet URL still requires
HTTPS.

All 23 PRTG channels and the lookup file stay unchanged.

The update also brings security fixes for `vite`, which is used to build the
interface, and for `busybox` in the reverse proxy image. The NATS image still
contains the affected `busybox` (CVE-2026-124747), because no fixed image
exists yet. The flaw is in FTP downloads, which that container never makes.

No database migration is required. To roll back, change an internal
`http://` URL back to `https://` and remove `--lan-tcp` from the PRTG
sensors. Then restore the platform at `v0.2.0-dev.12` and redeploy
`site-check` version 3.

## 0.2.0-dev.12 - test version (2026-12-16)

This test version on `dev` fixes enrollment on hosts without an MPP package.
The platform now installs and configures MPP 4.x before setting up the
return channel, which needs the service account created by the package.
If enrollment failed with "Could not determine an unprivileged MPP service
user", retry the failed job after updating. You do not need a new invitation.

No database migration is required. To roll back, restore the platform at
`v0.2.0-dev.11`.

## 0.2.0-dev.11 - test version (2026-12-16)

This test version on `dev` changes the default LAN TCP check. After updating
the platform, deploy `site-check` version 3 to the probes. Existing profiles
then check the IPv4 default gateway on TCP port 443. LAN ping continues to
use the gateway. All 23 PRTG channels and the lookup file stay unchanged.

If the gateway does not accept connections on port 443, the LAN status
warns. Under **Settings** → **Targets** → **Local network**, choose another
port, enter a custom IPv4 address or select **Local DNS server** on port
53 to keep the previous behavior. You can also choose whether to skip or
warn when an automatic target is missing. The sensor log identifies the
endpoint or explains why the check was skipped.

No database migration is required. To roll back, restore the platform at
`v0.2.0-dev.10` and redeploy `site-check` version 2.

## 0.2.0-dev.10 - test version (2026-12-16)

This test version on `dev` splits the site check settings into **Targets**,
**Limits** and **Probes**. You can compare warning thresholds for LAN,
the internal network and the internet side by side. Long addresses wrap
on small screens, and certificate warnings appear beside the affected
target. Save and Cancel stay visible as you scroll.

The dialog shows how many probes will receive the settings. You can search
long probe lists without losing your selection. If a required field is
empty, click the message at the bottom to jump to it.

Existing profiles, PRTG parameters and lookups stay unchanged. No database
migration or sensor redeployment is required when updating from
`v0.2.0-dev.9`. To roll back, restore that version of the platform.

## 0.2.0-dev.9 - test version (2026-12-16)

This test version on `dev` makes site check failures easier to diagnose.
PRTG and the sensor log explain certificate problems, connection failures
and timeouts. Unexpected HTTP responses show both the actual and expected
status. The log also explains a skipped LAN TCP test.

After updating the platform, deploy `site-check` version 2 to the probes.
The existing 23 channels, lookup file and PRTG parameters stay the same.
Under **Settings**, each variant can temporarily skip certificate and
hostname verification for either HTTPS target. Both checks default to on.
An exception can let a reply from the wrong server count as a success.
PRTG and the log identify the target with verification disabled.

No database migration is required. To roll back, clear the exceptions,
restore `v0.2.0-dev.8` and redeploy the previous sensor.

## 0.2.0-dev.8 - test version (2026-12-16)

This test version on `dev` adds `site-check`. A single Script v2 sensor now
compares local, corporate and internet connectivity with DNS, HTTPS and
probe health across 23 channels. Create the `default` variant once and
leave the PRTG parameters empty. The rollout dialog supplies the lookup
file to install on the PRTG core. Select a 60-second scanning interval.

The stack moves to NATS 2.15.4, refreshes the API's Debian security updates
and builds Caddy 2.11.9 with updated Go dependencies. The first proxy build
takes longer and needs outbound HTTPS to `proxy.golang.org`,
`sum.golang.org` and `storage.googleapis.com`. The update replaces the
proxy, so the interface may briefly disconnect.

Rollout upgrades the probe helper to version 31. Refresh the return channel
on existing probes to receive the new sensor's logs. No database migration
is required. To roll back, remove the new sensor and restore the previous
tag.

## 0.2.0-dev.7 - test version (2026-12-16)

This test version on `dev` brings all five sensors into the sensor log and
adds an interactive 3D view of the fleet to the Probes page.

- Open a run and click its target to compare earlier attempts on the same
  probe. The log shows readings with units, diagnostic excerpts and, when a
  test fails, the failed stage and any readings already collected. A measured
  outage such as 100% packet loss is still a completed test.
- The probe buffers records while the hub is offline. Replaying a batch
  after a lost acknowledgement does not duplicate runs. Older Wi-Fi records
  remain readable.
- The 3D view shows the connections reported by the probes. Use it to
  explore the fleet alongside the existing list.

Update the probe helper to version 30, refresh the return channel and
redeploy the sensors to start collecting the new records. There is no
database migration from `v0.2.0-dev.6`.

## 0.2.0-dev.6 - test version (2026-12-15)

This test version on `dev` fixes the move to `prtgmpprobe` 4.x for probes
whose tunnel was set up for NATS alone.

- Helper 29 adds the missing route to the PRTG core without restarting the
  tunnel. The connection check restores the previous routes when it ends.
  The migration saves the route for future connections.
- The job log reports the route used by the successful QUIC or TCP check.
  A connection that already used the tunnel used to be labelled direct.
- A tunnel-only probe needs the core's IPv4 address in `PRTG_CORE_IP`.
  The wizard now explains this before you create a 4.x invitation. The
  migration job checks the setting before it updates the helper.

There is no database migration from `v0.2.0-dev.5`. Updating the platform
or the helper does not move a probe to 4.x.

## 0.2.0-dev.5 - test version (2026-12-15)

This test version on `dev` lets you install `prtgmpprobe` 4.x directly on a
new probe. Existing 3.x probes stay on 3.x until you choose to migrate them.

- The enrollment wizard checks the PRTG probe adapter before suggesting 4.x.
  The new probe needs a supported OS and a route to the adapter, directly or
  through the overlay. Helper 28 provisions it without a NATS account. Use
  the 3.x filter in the probe list to plan migrations.
- For 3.x, the platform verifies that the new configuration has connected to
  NATS before committing it. An old connection no longer counts as success.
- The dashboard guides you through setup until the first probe connects to
  PRTG. You can reopen the checklist from the guide.
- After a sensor rollout, the job links to any remaining setup steps. You
  can assign or remove measurement endpoints on the probe and update outdated
  helpers from the rollout dialog.
- Cancelling a job as a worker starts it no longer overwrites the running
  job's status. The result reflects whether the worker actually stopped.
- Probe deviations show actual and expected values separately. Informational
  hints no longer inflate the count of problems on the probe page.

There is no database migration from `v0.2.0-dev.4`.

## 0.2.0-dev.4 - test version (2026-12-15)

This test version on `dev` lets you choose which versions an installation
takes. Until now every installation followed the tip of its branch; now the
*Updates* page offers an update channel: *Stable* takes releases only,
*Preview* test versions and releases, *Development* every merged state of
`dev`.

- An installation that never chose a channel keeps its behaviour: a checkout
  on `main` becomes *Stable*, any other *Development*. Changing the channel
  installs nothing by itself. A channel whose newest version is older than
  the installed one offers no update until it has caught up, so switching
  never downgrades. `PRTG_NATS_WEB_UPDATE_BRANCH` no longer has an effect;
  if it is still set, the API logs a warning.
- The *Updates* page keeps the release notes of the installed version under
  the version details, so they remain readable after the update.
- A probe on `prtgmpprobe` 4.x shows its PRTG access token on its page, with
  a copy button. Before, the token only appeared in the log of the migration
  job. The probe needs helper 27 for it.
- A 4.x probe is no longer marked degraded because it has no NATS
  connection; it does not use NATS. Its session with the PRTG core decides
  instead, and the NATS connection reads "Not used".

The update adds a database migration for the update channel. To return to
`v0.2.0-dev.3`, restore the runtime archive taken before the update first.

## 0.2.0-dev.3 - test version (2026-12-15)

This test version on `dev` shows release notes before an update. The
confirmation dialog on the *Updates* page lists the changelog sections
between the installed version and the new one, so you can read what changes
before the stack is replaced.

- The update check fetches the new state into a separate Git reference. The
  checkout, its branch and the working tree stay unchanged until you start
  the update.
- The list of changes and their count now appear after the first check, not
  only after an earlier update brought the commits in.
- An update to commits that no release names yet shows no release notes,
  only the commits.

The first update to this version still runs the previous updater, so its
dialog shows no release notes yet; the next check brings them. The update
adds a database migration for the stored changelog. To return to
`v0.2.0-dev.2`, restore the runtime archive taken before the update first.

## 0.2.0-dev.2 - test version (2026-12-15)

This test version on `dev` distinguishes successful local enrollment from a
confirmed connection to the PRTG core.

- With API access configured, the dashboard, probe list and probe page use
  the last status reported by PRTG. If the core stops responding, the status
  is marked stale. Manual confirmation is available only without API access.
- The enrollment wizard, job result and probe page show the same next steps
  for approval and matching a probe in PRTG. Revealing a 3.x access key still
  requires permission and leaves an audit record. A 4.x probe uses a token.
- Two simultaneous attempts to redeem the same probe or iperf invitation now
  start only one job. Its reserved overlay address stays in use until the job
  finishes.
- A slow probe refresh no longer holds the SQLite write lock while waiting
  for SSH, so other requests can read job status and save probe observations.
- Restore checks older backups against their own database revision. Backups
  made before the PRTG status migration no longer fail for missing columns.

The update adds a database migration for PRTG status. To return to
`v0.2.0-dev.1`, restore the runtime archive taken before the update first.

## 0.2.0-dev.1 - test version (2026-12-15)

This test version on `dev` adds a migration path from prtgmpprobe 3.x to 4.x.
Existing probes stay on their installed major version until you choose to
migrate them. Version 4 connects directly to the PRTG core, including over
the overlay, and the probe page shows the current connection and service.

- First setup and invitations now show where to start and which CA fingerprint
  to verify. Adopting a shell installation preserves existing NATS accounts
  and measurement endpoints.
- Failed jobs show the cause and next step for each probe. You can recover an
  interrupted sensor deployment from the job page. Applying a configuration
  asks for confirmation before restarting the probe service.
- The overlay page follows jobs and marks stale path readings. A lost SSH
  reply no longer causes the same command to run over a second route.
- Updates started from the web interface now record the Git version in the
  image so the Updates page can show which version is running.
- Update enrolled probes to signed helper 26 before rotating credentials.
  Sensor deployments from the shell update older helpers first. The helper
  serialises configuration changes. The platform checks the NATS connection
  before committing and can recover a lost commit reply.
- Administrators can restore a runtime export during setup or maintenance
  and reset administrator access from the host if the API is unavailable.

## 0.1.0 - pilot release (2026-12-14)

The first release of prtg-nats. Until now every installation followed the
head of `dev`, and nothing named a state that had been tested as a whole;
from this version on, `main` holds released states and the *Updates* page
shows the version number instead of a bare commit.

- A Docker stack with NATS and JetStream for PRTG multi-platform probes,
  set up and repaired with `prtg-nats`, with certificates, accounts and the
  probe inventory in the runtime volume.
- A web platform to enroll, approve and maintain probes: invitations,
  the restricted SSH helper, helper and package updates, the return channel
  and the WireGuard overlay for probes behind NAT.
- Sensors rolled out from the interface - `aruba-uplink`, `internet-speed`,
  `iperf-throughput`, `link-quality` and `wlan-auth` - with measurement
  endpoints, sensor logs and a run viewer.
- Updates of the stack from the interface, with jobs, logs and an audit trail.
- Probes stay on `prtgmpprobe` 3.x: version 4 no longer uses NATS, and its
  support is still open.
