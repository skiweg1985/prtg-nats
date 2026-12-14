# Changes in prtg-nats

How versions are numbered and released is described in
[docs/releases.md](docs/releases.md).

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
