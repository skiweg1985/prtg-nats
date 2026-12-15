---
title: Connect probes over the overlay
role: operator
updated: 2026-12-15
---

# Connect probes over the overlay

The overlay is a WireGuard tunnel between this host and the probes. It is
optional, off by default, and it exists for two problems that are the same
problem seen from either end.

**A probe loses NATS when its site does.** `NATS_FQDN` is often an address
that branch offices reach through a site-to-site tunnel. When that tunnel is
down the probe is offline, even though the LTE modem next to it still has
perfectly good internet.

**The platform cannot reach a probe behind NAT.** The management channel runs
from here *to* the probe. A probe without a port forward is manageable only
for as long as somebody keeps one alive.

With the overlay, the probe dials out and holds the tunnel open. It gets an
address this platform can always reach, and a path to NATS that does not
depend on its site's WAN.

`prtgmpprobe` 4.x no longer speaks NATS - it dials the PRTG core's probe
adapter on port `23563`, QUIC over UDP or TLS over TCP. The overlay carries
that as well: the probe keeps dialling the core's real address, so the
adapter certificate still matches, and only routes it through the tunnel.
The hub lets it through to `PRTG_CORE_IP` and masquerades it, so the core
answers this host and needs no route back into the overlay. Every probe on
the tunnel then reaches the core from this host's address; PRTG tells them
apart by their own keys, not by the address.

## Before you start

- A UDP port reachable from the probes - `51820` unless you change it. This
  is the only port the overlay needs open.
- An address the probes can dial that is *not* the internal NATS address.
  On a site whose NATS address is internal, this is the public one.
- An administrator account. Turning the overlay on creates a container with
  network-admin rights on this host, so it needs the same kind of account a
  stack update does.
- WireGuard in the host kernel, and `wireguard-tools` available to the
  probes. Debian and Ubuntu carry it in the main archive. On RHEL 9 it comes
  from EPEL, and a probe without it is refused with that sentence rather than
  having a repository added behind your back.
- For `prtgmpprobe` 4.x: `PRTG_CORE_IP` in `.env`, IP forwarding on this host
  (Docker switches it on), and port `23563` over UDP and TCP from this host
  to the core. Only the adapter port is forwarded; anything else a probe
  sends to the core keeps its ordinary route.

## 1. Turn it on

**Infrastructure → Overlay → Turn the overlay on**, and give it the address
probes will dial. That generates the hub key, renders its configuration and
starts the hub. Nothing runs for the overlay before this - the container with
network privileges is created when you ask for it and not a moment earlier,
which is also why the button needs an administrator.

It refuses an endpoint that is `NATS_HOST_IP`: the tunnel would have to carry
its own endpoint, and a probe switching over would lose both paths at once.

The platform keeps the hub on the current image by itself. A stack update
rebuilds the overlay image, and within a minute the hub is replaced with one
from the new build. The tunnels drop for up to about a minute, until each
probe's keepalive finds the new hub and handshakes again; a probe in `on`
loses NATS for that time. The same check starts a hub that died.

Changing the address range - allowed only while no probe holds an address
from it - replaces the hub straight away. The running hub takes a new port or
a new peer without a restart, but not a new address of its own.

The same thing from the command line, for automation and recovery:

```bash
sudo ./prtg-nats overlay enable nats.example.com
sudo ./prtg-nats overlay status
```

## 2. Put a probe on it

```bash
sudo ./prtg-nats overlay add mpp-berlin-01
```

The probe generates its own key and reports back the public half - the
private one never leaves it. Its ordinary address stays exactly as it was,
and the management key gains the hub's address instead of losing the old one.
A probe whose tunnel breaks is reachable the way it always was.

In the interface the same thing is **Infrastructure → Overlay → Add to the overlay**,
for one probe or for a whole site at once. A single probe can also be put on
the overlay from the Overlay row on its own page.

Probes enrolled from now on join during enrolment: the invitation carries the
hub key and an address reserved for that probe, and the bootstrap brings the
tunnel up before it reports in. That is the only order that works for a probe
behind NAT - it reports in once and is never reachable the other way.

A site with no site-to-site tunnel at all needs one step more, because the
probe cannot reach this platform to fetch the script in the first place. See
[A site with no way in](#a-site-with-no-way-in) below.

## 3. Choose what the tunnel carries

Each probe has a mode, changeable at any time and without re-enrolling
anything:

| Mode | Tunnel | Probe traffic | Use it when |
| --- | --- | --- | --- |
| `off` | not built | always direct | the probe should not be on the overlay |
| `auto` | up | only while the direct path is down | the usual case |
| `on` | up | always | you want one predictable, encrypted path |

```bash
sudo ./prtg-nats overlay mode mpp-berlin-01 on
```

In the interface, **Change mode** sits in the overlay area for a selection of
probes and in the Overlay row of each probe's own page. Both start the same
job behind the same confirmation, so a switch to `off` that would cut the
probe's only working route is refused from either place. While the overlay is
turned off, `auto` and `on` are refused as well: there is no hub for the
tunnel to reach, and `on` would take NATS away from the probe. `off` is always
accepted.

Probe traffic is what the installed `prtgmpprobe` dials: NATS for 3.x, the
core's probe adapter for 4.x. Both are routed together, so a probe moved from
3.x to 4.x keeps its mode.

`auto` is the default and the one worth understanding. The probe keeps
measuring the direct path every minute, on the interface that path actually
uses, without disturbing whatever traffic is flowing. Three failures in a row
move probe traffic onto the tunnel; three successes move it back. It will not
move onto a tunnel that has no recent handshake - trading one broken path for
another achieves nothing.

What it measures follows the probe. A 3.x probe opens a TCP connection to
NATS. A 4.x probe asks the core's adapter over QUIC, or opens a TCP
connection where it is configured for TCP - an open TCP port says nothing
about UDP, and sites exist where a firewall passes one and drops the other.
A 4.x probe that moves between the tunnel and the direct path keeps its
connection to the core as long as both work: QUIC follows the new address
without a reconnect.

`on` never falls back. A tunnel that stops handshaking in that mode is
reported as a problem rather than worked around, because `on` that quietly
fell back would be `auto` under a different name. It also takes the
management channel with it: the probe answers the platform through the
tunnel, so a dead tunnel in `on` leaves the probe unreachable from here as
well. Keep `on` for probes that have no direct path at all.

### A site that switches uplinks

WireGuard sends from one source port to one endpoint, which a NAT gateway
treats as a single flow, and the keepalive refreshes that flow's entry every
25 seconds so it never expires. When a site falls over from DSL to LTE, or
back, the entry can stay bound to the line that is gone. Every handshake then
leaves through it, while everything else on the site opens new flows and
works.

The probe handles this itself. When a tunnel that had a handshake has gone
without one for more than three minutes, the watcher moves it to a new source
port, which is a new flow and a new NAT entry; the interface and its routes
stay up. The probe's journal records each move under the tag
`prtg-nats-overlay`. A tunnel that never had a handshake is left alone.

### A tunnel that is gone, or a hub that moved

wg-quick looks the hub's name up once, when it brings the interface up, and
does not try again. A probe that boots while its site has no DNS - often the
very outage the overlay is there for - ends up without the interface at all.
In `auto` and `on` the watcher starts a missing interface again by itself, at
most every five minutes, so a start that keeps failing does not run every
minute.

A hub reached by name can also move to another address, for example a
dynamic DNS entry after the platform's line reconnected. Once a tunnel has
gone more than three minutes without a handshake, the watcher looks the name
up again along with the new source port, and points the tunnel at the new
address if the answer changed. This also covers a tunnel that never had a
handshake. A hub configured by address has nothing to look up.

Both are recorded in the journal under `prtg-nats-overlay`, like the source
port moves. They need probe helper version 21: the platform offers the
update, and a sensor rollout brings a probe up to it first.

The probe runs only one overlay change at a time. If the watcher is running,
a request to reconfigure or remove the tunnel waits for it. If the timer or
wg-quick's `PostUp` starts the watcher during a change, that run skips the
check. The process bringing the interface up applies the routing rules itself.

## 4. Read what it is doing

**Infrastructure → Overlay** lists every peer with two separate answers: the
mode it was given, and the path it is on right now. The path is what the probe
reported the last time the platform asked it, which happens at least every
five minutes while it is reachable. The time beside it is that last answer,
renewed on every answer even when the path stayed the same - a probe that
stopped answering keeps its last path, and the time is how you tell.

The row worth noticing is a probe in `auto` that reports `tunnel`. It is
working - and it means that probe's ordinary route is down and the overlay is
the only reason you are still getting measurements. Nothing else in the
interface would have told you.

For one probe, the **Connection** card at the top of its page asks it live
when the page opens: the path from the probe through the hub to NATS or the
PRTG core, the round trip over the path in use, whether the direct path
answered at the watcher's last check, and PRTG's own status for the probe
where it is linked. "Measure again" asks once more. The same answer renews
the path on the overlay page.

`Handshake stale` means the tunnel worked and has had no handshake for more
than three minutes. The hub reports the same thing on its own, without asking
the probe, and the dashboard shows it as an alert: critical for a probe in
`on`, which has lost NATS with it, and a warning for one in `auto`, which has
fallen back to the direct path. A hub that was just started or replaced has
not heard from any probe yet, so it cannot tell a dead tunnel from one that
has not dialled in. An alert that was up before stays up until that tunnel
handshakes again; a probe without an alert gets none for the wait.

```bash
sudo ./prtg-nats overlay show mpp-berlin-01
```

## A site with no way in

An outpost with no site-to-site tunnel cannot enrol the ordinary way. The
interface answers on `NATS_HOST_IP`, so the probe would need the very path it
does not have before it could fetch anything - the overlay would fix that, and
the overlay is what it cannot reach.

For that case, tick **This probe cannot reach the platform directly** when
creating the invitation. You then get three commands instead of one, to run in
order on a console of the probe - Raspberry Pi Connect, SSH from inside that
site, a keyboard in front of it:

1. **Provide WireGuard** - installs `wireguard-tools`
2. **Build the tunnel to the platform** - brings `prtgnats0` up. This is the
   one that carries the probe's private key; treat it like a password
3. **Start the enrolment** - the ordinary one-liner, which now has a path

The order is the whole point: the one-liner downloads a script, and that
download is the first request. A script cannot be fetched over a tunnel it has
not built yet, so the tunnel comes first and by hand.

After the second command, `sudo wg show` should report a time under
`latest handshake`. If it does not, the endpoint is not reachable over UDP and
the third command would fail with a timeout that says nothing.

What changes, and it is worth knowing before you tick it: the platform
generates the probe's WireGuard key instead of the probe generating its own,
and **the script carries the private half**. It has to - a probe that cannot
reach the platform cannot report a key it made. That turns the script into a
credential. Hand it over the way you would hand over a password, not in a
ticket or a chat.

Such a probe is always mode `on`, not the site default. `auto` measures the
direct path once a minute to decide whether to fall back, and here there is no
direct path to measure - it would also leave NATS off the tunnel for the first
two minutes, which is exactly when the probe is reporting in.

Such a probe is addressed by IP throughout - `BASE_URL`, the package
installer and its own NATS configuration. Its site has no name server that
knows this platform, so `NATS_FQDN` would be a dead end even with the tunnel
up. The server certificate names `NATS_HOST_IP` as well, so nothing is
verified less strictly; it is only less readable in a config file.

The probe needs to reach two things for this to work:

- the overlay endpoint over UDP - the public address, not the NATS one
- its distribution's own mirrors, for `wireguard-tools` and for the
  `prtgmpprobe` package. Neither comes from this platform.

And one thing has to be true on this side: **the NATS server certificate has
to carry `NATS_HOST_IP` as a SAN.** The probe is configured with the address,
so a certificate that only names the FQDN is refused - `tls: bad certificate`
in the NATS log, while tunnel and enrolment both look perfectly healthy. An
installation whose certificate predates this is fixed with
`./prtg-nats renew-certificate`.

The reservation lives as long as the invitation. Revoke it, or let it expire,
and the key stops working - within about a minute of the expiry, since every
inventory pass removes the keys of invitations that ran out. A command that
was never used does not leave a way onto the overlay behind. Reissue it and
you get a new key; the old script is then worth nothing.

Once the probe has reported in, the invitation is spent, but the key and the
address stay reserved until the enrolment job has taken the peer over - even
when the job waits in the queue past the invitation's expiry. If that job
fails or is cancelled, the next inventory pass removes the key; issue a new
invitation for the probe. The same holds for the address of an ordinary
invitation on an installation with an overlay: no other invitation gets it
while the enrolment job is still pending.

Everything after that is the same as any other probe: the peer becomes an
ordinary one the moment the probe reports in, and `overlay show` treats it
like the rest.

## Taking a probe back off

```bash
sudo ./prtg-nats overlay mode mpp-berlin-01 off   # keep the address
sudo ./prtg-nats overlay remove mpp-berlin-01     # give it back
```

Both go over the probe's ordinary address on purpose: the request takes down
the tunnel that would otherwise carry it. A probe that does not answer there
is refused rather than left unreachable. `--force` lets you send the request
through the tunnel itself. If the tunnel closes before the reply arrives,
the platform keeps the last confirmed settings. Check the probe directly
before repeating the command: the tunnel may already be down.

Removing a probe from the overlay also removes its routing rules for the NATS
address and the core, whatever mode it was in. Before helper version 21, a
probe in `on` kept that rule until its next reboot, and was put on the tunnel
right away when it joined the overlay again. From version 21 on, the next
`overlay mode` or `overlay add` for that probe clears such a leftover.

**Retiring a probe takes its peer too.** `./prtg-nats probe unenroll` and
**Retire** in the interface remove the inventory entry, and the hub is
re-rendered without it - so a retired probe loses its way onto the overlay
and its route to the NATS address at the same moment. The probe keeps running
and keeps its own configuration; it simply has no path any more. That is the
point: retiring a host has to take its access, not only our ability to manage
it.

**Turn off** on the same page - or `./prtg-nats overlay disable` - stops the
hub without touching a single peer. Re-enabling does not mean visiting every
probe again. Put any probe in mode `on` back to `auto` first, though, or it
will be looking for a tunnel that is no longer there. The confirmation in the
interface names those probes, and the ones that are on the tunnel right now
because their ordinary route is down - they lose this host with the hub.

## What to keep

`runtime/overlay/hub-key` is the only part of this that cannot be
regenerated. The peer list is rendered from the probe inventory, so it always
comes back; the hub key does not. A runtime restored without it means putting
every probe on the overlay again.

## Related pages

- [Configuration reference](../reference/configuration.md#overlay-network)
- [CLI reference](../reference/cli.md#the-overlay)
- [Troubleshooting](troubleshooting.md)
- [ADR 0009](../architecture/decisions/0009-a-wireguard-overlay-to-the-probes.md)
- [ADR 0010](../architecture/decisions/0010-enrolling-a-probe-over-the-tunnel.md)
