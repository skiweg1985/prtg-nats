---
title: Add your first probe
role: deployer
updated: 2026-12-16
---

# Add your first probe

Use the web platform to enroll a native PRTG Multi-Platform Probe on Ubuntu,
Debian, Raspberry Pi OS, or RHEL 9. The probe enrolls itself through a
single-use invitation; the platform does not need its administrator password.

## Before you start

The target host needs:

- a user that can run `sudo`;
- outbound access to the web interface over HTTPS and to the public CA endpoint
  over HTTP;
- outbound TLS access to the configured NATS endpoint, or for
  `prtgmpprobe` 4.x UDP or TCP `23563` to the PRTG core;
- outbound access to TCP `8443` (`PROBE_CHANNEL_PORT`) on the platform host
  for sensor logs, heartbeats and channel certificate renewal;
- access to `packages.paessler.com` when the `prtgmpprobe` package is not
  already installed.

If the return channel is blocked, the platform marks the probe as silent
after 15 minutes by default, even if NATS is reachable.

After the host reports in, the NATS server must be able to reach its management
address over TCP `22`. If the callback crosses NAT, enter that reachable
address explicitly instead of letting the platform use the callback source
address.

The installer detects Debian- and RHEL-family systems and uses their native
package manager and architecture. Before extending a rollout to another
distribution or release, check the currently supported targets in the
[Paessler MPP manual](https://manuals.paessler.com/multiplatformprobemanual.pdf).

## 1. Create an invitation

1. Sign in to the web interface.
2. Open **Probes** and choose **Add probe**.
3. Enter a name such as `mpp-berlin-01`. The probe appears under it here and
   in PRTG, and its NATS account gets the same name.
4. Choose **Create the command**.

**More options** holds what rarely needs changing: a different name for PRTG,
how long the command stays valid, and whether the `prtgmpprobe` package is
installed - leave that on unless another process already manages the package.
The address is not asked for. The platform takes the one the host reports
from, and a probe on the overlay keeps it current on its own - see
[ADR 0011](../architecture/decisions/0011-a-probe-is-reached-by-identity-not-by-address.md).

Creating the invitation does not contact the host and does not create the NATS
account. An unused invitation therefore leaves no account or inventory behind.

### prtgmpprobe 3.x or 4.x

**Probe software** chooses the generation the probe starts on. 4.x connects
to the PRTG core's probe adapter directly, over UDP `23563` or TCP `23563` as
a fallback, and needs no NATS. It runs on Debian 12 or later and Ubuntu 24.04
or later, and needs PRTG 26.3.125 or later and the PRTG core under
*Settings > PRTG core*.

The wizard checks the adapter from this platform the way a probe would, and
preselects 4.x only when that check succeeds and the overlay carries the core,
so every probe has a way there. Otherwise 3.x stays preselected and the
wizard says what 4.x is missing; you can still choose it. Without a PRTG core
4.x cannot be chosen.

With the overlay set to `on`, the probe must reach the adapter through the
tunnel. Set `PRTG_CORE_IP` on the server so the hub can forward that traffic.
The probe will not fall back to a direct connection in this mode. Choosing
to enroll through the tunnel forces `on` even if the site defaults to `auto`.

For 4.x the command registers the Paessler repository but installs no
package, and no NATS account is created. The enrollment job checks the way
from the probe to the core with a throwaway copy, installs exactly the 4.x
release it checked and provisions it. It then sets up the return channel
using the service account the package created. If an earlier job failed at
this step because the account was missing, retry that job after updating
the platform. You do not need a new invitation.

A host that already runs a 3.x probe is refused: enroll it with 3.x and
move it, which keeps its probe id. 3.x probes keep working unchanged next
to 4.x probes.

The next page shows the command, the CA fingerprint, and the remaining
lifetime. Compare the fingerprint with the CA under **Certificates**, or on
the server with `sudo ./prtg-nats ca-info`, which prints the same value in
upper case with colons. The checksum inside the command covers the downloaded
file, so it differs from the certificate fingerprint.

Treat the command as a secret: until it is used or expires, anyone
who has it can enroll a host under that NATS account. Cancel the invitation if
it was copied to the wrong place.

## 2. Run the command on the probe

Copy the generated command and run it on the target host as a user who can use
`sudo`. Use the command exactly as shown; it contains a short-lived token and
is different for every invitation.

The command:

1. downloads the public CA over HTTP;
2. checks the file's SHA-256 checksum before using the CA for HTTPS;
3. downloads only the fixed bootstrap assets allowed for probe enrollment;
4. installs the restricted `prtg-nats-admin` management access;
5. installs the signed Paessler package when requested;
6. reports the host key, package result, and management address back to the
   platform.

The invitation is spent when the host reports back. The platform then pins the
host key, creates the NATS account, writes the probe inventory, installs the CA
and configuration, starts `prtg.mpprobe.service`, and waits for the NATS
connection. The page follows that job and shows the complete log.

Enrollment is transactional. A failed configuration or service check restores
the previous probe state. If the host has already reported in, retry a
temporary job failure from the job page. Create a new invitation only when the
host must run the bootstrap command again.

Open invitations are listed on the wizard page itself, with their remaining
validity, and can be revoked or reissued there. The command is only ever shown
at creation; reissuing withdraws the old invitation and mints a fresh command
with the same values. The validity is selectable when the invitation is
created - up to a day, for a colleague travelling to the site.

## 3. Add the access key in PRTG

The enrollment job sets up the local probe. Check **PRTG status** in the
wizard, on the job page or on the probe's **Overview** tab. If the probe is
not listed yet, the wizard and job page update when it appears. The status
needs permission to read probes; without it, both pages say so. If the list
cannot be loaded, they show the error with **Retry**. For **Pending
approval**, go straight to step 4.

For a new 3.x probe, choose **Reveal** next to **PRTG access key** and
confirm **Show the access key**. This requires permission to read credentials
and records the disclosure in the audit trail. A 4.x probe uses a PRTG
access token instead: the wizard shows it under **PRTG access token** once
the probe reports it. Enter it in PRTG under
*Setup > System Administration > Probes > Multi-Platform Probes > Access
Tokens*, then continue with step 4.

In PRTG, open:

`Setup > System Administration > Probes > Probe Connection Settings`

Add the complete access key as a new line in **Access Keys** and save. Do not
replace existing keys and do not put the key in this repository, screenshots,
or tickets.

![PRTG access keys for a new MPP](../images/prtg-probe-access-key-settings.png)

The screenshot uses a masked example. The real value remains unique to the
probe and does not change when the display name changes later.

## 4. Approve and test the probe

When the connection request appears in PRTG:

1. Check the probe name and expected host.
2. Select **Approve**.
3. Do not select **Approve and auto-discover**.
4. Create one test device and one supported sensor manually.
5. Confirm current readings and the connection health sensor.

If the probe was denied earlier, remove its GID from **Deny GIDs** in the probe
connection settings and restart `prtg.mpprobe.service` on the host.

With [PRTG API access](../reference/configuration.md#prtg-core), check
**PRTG status** under **Identity**. After approval, look for **Connected**.
The platform links a probe automatically when its enrollment name matches
one unlinked probe here and one available object in PRTG. If you see
**Multiple matches** or **Not found**, use **Link** to choose the right
probe. If the previous object has disappeared, choose **More actions** >
**Change link** instead. **Open** takes you to the linked object in PRTG.

Without API access, choose **Mark as registered** after approval in the
wizard, on the job page or on the probe page. This records your confirmation.
A `prtgmpprobe` 4.x probe reports its own sign-in, so the platform records
its registration automatically. **Deploy a sensor** opens the probe's
**Sensors** tab.

## Completion check

- [ ] the probe has a dedicated NATS account and PRTG access key
- [ ] the enrollment job finished successfully
- [ ] the probe page shows current service, CA, helper, and NATS state
- [ ] the access key is an additional line in PRTG
- [ ] the connection request was approved without auto-discovery
- [ ] a test sensor returns current readings
- [ ] the probe address is included in the intended firewall rules

## Alternative: enroll from the NATS host

Use the shell path when inbound bootstrap SSH is available or the web platform
is unavailable. It opens one administrator SSH session for the first install,
then switches to the same restricted management channel used by the web
platform:

```bash
cd /opt/prtg-nats
sudo ./prtg-nats install-mpp admin@probe-01.example.com \
  --nats-user mpp-probe-01
```

Preview the sequence without changing the target:

```bash
./prtg-nats install-mpp admin@probe-01.example.com \
  --nats-user mpp-probe-01 \
  --dry-run
```

Later runs need no administrator target once the probe is enrolled:

```bash
sudo ./prtg-nats install-mpp --nats-user mpp-probe-01
```

The exact flags, rollback behavior, and manual enrollment commands are in the
[CLI reference](../reference/cli.md#probe-rollout). If the supported
installer cannot run, follow
[Install a probe by hand](../guides/manual-probe-install.md).

## If enrollment fails

Start with the endpoint test on the probe. It follows the same DNS, TCP, NATS
greeting, and TLS path as `prtgmpprobe` without changing the host:

```bash
sudo ./install-mpp.sh --nats-host nats.example.com --check-only
```

Use the enrollment job log for package, management-channel, configuration, and
service failures. The symptom-based next actions are in
[Troubleshooting](../guides/troubleshooting.md).
