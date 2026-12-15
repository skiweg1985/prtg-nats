# Changes in prtg-nats

How versions are numbered and released is described in
[docs/releases.md](docs/releases.md).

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
