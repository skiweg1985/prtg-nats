# Site check

Run one Script v2 sensor per location. The same 23 channels on each probe
let you compare a slow application with the network and the probe itself.

## Set up

1. In the web platform open **Sensors**, select `site-check` and open
   **Settings** to configure `default`. Enter two internal IP addresses with TCP
   ports, an internal DNS name and a small HTTPS page without a login. Check
   the public references and save. You can leave the probe selection empty.
2. Deploy to one or more probes. The rollout sends `default` even on the
   first installation. After enrollment the site check is preselected when
   this variant exists. On older probes refresh the return channel after
   upgrading the helper to version 31 to enable diagnostic logs.
3. Download `prtg.sitecheck.status.ovl` from the rollout dialog. Put it in
   `lookups/custom` under the PRTG installation on each core and reload
   lookups in **Administrative Tools** before adding the sensor.
4. Choose `site-check.py` in a Script v2 sensor, leave parameters empty and
   set the scanning interval to 60 seconds. To use another variant, pass
   `--profile branch` after deploying that variant to the probe.

## Read the result

| Channels | Measurements |
| --- | --- |
| 10-13 | LAN status, gateway ping, loss, local DNS TCP connection |
| 14-17 | Corporate status, primary ping, loss and TCP connection |
| 18-21 | Internet status, primary ping, loss and TCP connection |
| 22-24 | DNS status and two system resolver times |
| 25-28 | Internal and public HTTPS status and time to first byte |
| 29-32 | Probe status, temperature, one-minute load and available RAM |

The probe sends five pings per target. The two remote areas each use a
second IP for confirmation. Both targets affect status, but only the primary
feeds the graphs. The sensor checks TCP port 53 only for an IPv4 resolver
directly on the default gateway's LAN. It skips loopback stubs. A numerical
value of `-1` means no sample. Exclude it from averages.

Both TCP connections in one remote area failing turns that area red even
when ping replies. Both DNS names failing turns DNS red. Partial failures,
slow responses, LAN and HTTPS problems warn. HTTPS checks trust, hostname
and the expected status (200 by default) without following redirects.
Current firmware power or throttling flags, when readable, and temperatures
of 80 C or more warn. The sensor logs individual readings and errors through
the return channel. It needs `getent` and `curl`; rollout installs missing
curl and supplies an independent instance of the link-quality ICMP helper.

## Tune warning limits

The profile sets deadlines of 2 seconds per ping or TCP connection, 3 for
DNS and 8 for HTTPS. Warning limits apply at or above the configured value.

| Metric | LAN | Internal | Internet |
| --- | ---: | ---: | ---: |
| Ping (ms) | 20 | 100 | 150 |
| TCP (ms) | 100 | 300 | 500 |
| Loss (%) | 40 | 40 | 40 |
| DNS (ms) | n/a | 500 | 500 |
| HTTPS (ms) | n/a | 2000 | 2000 |

Reopen **Settings** to change the targets or limits. Saving sends the
profile to the selected probes. The next scan reads the updated file.
To override just one PRTG
object, pass `--warn INTERNAL_TCP=400 --warn INTERNET_HTTPS=2500`. Use the
profile field name without `WARN_`. Zero disables a performance limit.
Availability checks still apply.
