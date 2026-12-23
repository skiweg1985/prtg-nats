# Palo Alto firewall

Reads one value group per sensor from the XML API of a Palo Alto firewall:

| `--check` | Channels |
| --- | --- |
| `dhcp` | remaining, total and allocated addresses in the pool of one interface |
| `routes` | active and total routes, and totals for IPv4, IPv6, static, BGP and connected, summed over all virtual routers |
| `user-ids` | IP addresses that User-ID has a user for |

## Set up

1. Create an administrator on the firewall whose role only allows
   **Operational Requests** in the XML API, and generate an API key for it.
2. In the web platform open **Sensors**, select `palo-firewall` and create
   the variant `default`. Enter the firewalls exactly as their device address
   in PRTG, and the API key.
3. A firewall usually has a self-signed certificate. Enter its SHA-256
   fingerprint then:

   ```bash
   openssl s_client -connect fw-01.example.com:443 </dev/null 2>/dev/null |
     openssl x509 -noout -fingerprint -sha256
   ```

   Several fingerprints are separated by commas. After a certificate was
   replaced, add the new one, otherwise the sensor reports `tls-failed`.
4. Deploy the sensor and add a Script v2 sensor per check in PRTG:

   ```text
   --host %host --check dhcp --interface ethernet1/2.10
   --host %host --check routes
   --host %host --check user-ids
   ```

The sensor sets no limits. Add them to the channels in PRTG, such as an error
below 1 and a warning below 5 for **Remaining IPs**.

## Where the key goes

The key stays in a file only root can read. A separate service on the probe
reads it, sends one of three fixed `show` commands and returns numbers. The
sensor script and PRTG never see the key. The service sends it only to the
firewalls listed in the profile, and only after checking their certificate.

## When it fails

A run without a reading turns the sensor red instead of reporting zeros.

| Code | Meaning |
| --- | --- |
| `profile-missing` | the profile is not on this probe or lacks `HOSTS` or `API_KEY` |
| `host-not-allowed` | the address in PRTG is not listed in the profile |
| `tls-failed` | the certificate is not trusted or does not match the fingerprint |
| `auth-failed` | the key is invalid or may not run the command |
| `no-dhcp-server` | the interface has no DHCP server |
| `connect-failed`, `timeout` | the management interface is not reachable |
| `unexpected-answer` | the firewall answered in a form the sensor does not know |
| `helper-busy` | more than four queries ran at once for several seconds |

The service handles four queries at a time, further ones wait a few seconds.
With many sensors on one probe, spread them over longer scanning intervals.
The `user-ids` check transfers all mappings to read their number.
