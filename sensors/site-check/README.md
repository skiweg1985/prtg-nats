# Site check

Run one Script v2 sensor per location. The same 23 channels on each probe
let you compare a slow application with the network and the probe itself.

## Set up

1. In the web platform open **Sensors**, select `site-check` and open
   **Settings** to configure `default`. Under **Targets**, enter two internal
   IP addresses with TCP ports, an internal DNS name and a small HTTP or
   HTTPS page without a login. Check the public targets. Review timeouts and warning
   thresholds under **Limits**. To save only on the server, leave the
   selection under **Probes** empty. Click **Save** from any tab.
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
| 10-13 | LAN status, gateway ping, loss, LAN TCP connection |
| 14-17 | Corporate status, primary ping, loss and TCP connection |
| 18-21 | Internet status, primary ping, loss and TCP connection |
| 22-24 | DNS status and two system resolver times |
| 25-28 | Internal and public HTTPS status and time to first byte |
| 29-32 | Probe status, temperature, one-minute load and available RAM |

The probe sends five pings per target. The two remote areas each use a
second IP for confirmation. Both targets affect status, but only the primary
feeds the graphs. A numerical value of `-1` means no sample. Exclude it from
averages.

Both TCP connections in one remote area failing turns that area red even
when ping replies. Both DNS names failing turns DNS red. Partial failures,
slow responses, LAN and HTTPS problems warn. By default HTTPS checks the
certificate, hostname and expected status (200) without following redirects.
Current firmware power or throttling flags, when readable, and temperatures
of 80 C or more warn. The sensor logs individual readings and errors through
the return channel. It needs `getent` and `curl`; rollout installs missing
curl and supplies an independent instance of the link-quality ICMP helper.

## Choose the LAN TCP target

Deploy sensor version 5 to the probes after updating the platform. The
sensor connects to the probe's IPv4 default gateway on TCP port 443 even
for existing profiles. It measures the TCP connection time without a TLS
handshake or HTTP request. LAN ping always checks the gateway.

Under **Settings**, open **Targets** and find **Local network** to choose
another port or the IPv4 address of a known local service. To test the local
DNS server, select **Local DNS server** and port 53. This mode only considers
directly connected IPv4 resolvers on the gateway interface and ignores
loopback addresses.

If the probe cannot find an automatic target, **Skip** keeps the ping
result and logs the reason. Choose **Warn** to flag the missing target
in PRTG. The log shows the
address and port when a connection was attempted. Channel 13 reports
`-1` for both skipped and failed attempts.

### Sites without a local service

Many gateways offer no TCP service. **TCP service** decides what that means.
For the gateway it is **Optional**, for other targets **Required**.

| Reply to the TCP connection | Optional | Required |
| --- | --- | --- |
| Accepted | OK, time in ms | OK, time in ms |
| Refused | OK, time in ms | Warning, `-1` |
| None, gateway answers ping | OK, `-1` | Warning, `-1` |
| None, gateway does not answer ping | Warning, `-1` | Warning, `-1` |

A refusal is a reply over TCP, so its time is a real measurement. The sensor
log names refusals and missing replies even when the status stays OK. One
profile therefore fits all sites.

### Override the target for one sensor

Pass `--lan-tcp 192.0.2.10:443` in PRTG to check a known local service while
everything else still comes from the profile. The sensor page builds the
line under **Parameters**. The value needs an IPv4 address and a port. The
service is required unless the profile sets **TCP service** to optional.

If the sensor sits on a local device in PRTG, such as the site's switch,
`--lan-tcp %host:443` inserts the address of that device, and the same line
works at every site. The device must be entered in PRTG with its IPv4
address. A DNS name is rejected.

## Check an internal page over HTTP

With sensor version 4 or later, the internal URL can start with `http://`.
Deploy this version to the probes before you save such a URL. Older versions
reject it and report a configuration error. The internet URL always needs
`https://`.

Channels 25 and 26 keep their HTTPS names so that existing PRTG objects and
their history stay intact. `HTTPS_TIMEOUT` and `WARN_INTERNAL_HTTPS` also
apply to HTTP. Messages and the sensor log say **Internal HTTP**.

HTTP has no certificate, so the settings hide the certificate exception and
saving removes it. The check does not follow redirects: if the server
redirects to HTTPS, enter the `https://` URL instead.

## Diagnose HTTPS failures

The PRTG message and sensor log identify the affected target. For a
certificate error, check the probe clock, the hostname in the URL and the
certificate chain served to the probe. For an unexpected HTTP response,
compare the reported status with the expected one.

To test a service before the probe trusts its CA, use sensor version 2
or later.
Open **Settings** for the variant. Under **Targets**, select **Ignore the
internal target's certificate** or **Ignore the internet target's
certificate** and save to the selected probes. No change to PRTG parameters
or lookups is needed.

Use the exception temporarily. The probe can accept a reply from the wrong
server. It still checks HTTPS, the expected status and the response time.
The PRTG message and sensor log name each target with verification disabled.
Once the probe trusts the certificate, clear the checkbox and save again.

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
