#!/usr/bin/env bash
#
# Brings the hub interface up and keeps it in step with the rendered peer
# list. Two things it deliberately does not do:
#
#   - restart on a change. Adding one probe would drop every tunnel that is
#     already up, so a new peer arrives through "wg syncconf" instead.
#   - fail when there is no configuration yet. The profile can be active
#     before "prtg-nats overlay enable" has generated the key, and a
#     crash-looping container is a worse answer than a waiting one.
#
# The interface lives in the host's network namespace, which is the whole
# point - the API opens its SSH connections from there. It also means the
# interface outlives this container unless it is taken down on the way out,
# hence the trap.
#
# It also forwards prtgmpprobe 4.x traffic to the PRTG core. A 3.x probe
# speaks to the NATS server on this host, which the tunnel reaches by itself;
# a 4.x probe dials the core's probe adapter, which lives elsewhere. The probe
# keeps dialling the core's real address - so the adapter certificate still
# matches - and only routes it through the tunnel. Here it is let through and
# masqueraded, so the core answers this host and needs no route back into the
# overlay. Every probe on the tunnel then reaches the core from this host's
# address; QUIC and the probe's own key tell them apart, not the address.

set -Eeuo pipefail

# Built by compose and started by the platform, so the build's own throwaway
# run has nothing to do - the same shape the updater image has.
if [[ "${1:-}" == "noop" ]]; then
  exit 0
fi

INTERFACE="${OVERLAY_INTERFACE:-prtgnats0}"
CONFIG="/etc/wireguard/${INTERFACE}.conf"
# Written by the platform from PRTG_CORE_IP; absent where none is configured.
FORWARD="/etc/wireguard/core-forward"
POLL_SECONDS="${OVERLAY_POLL_SECONDS:-5}"
# Every rule this container adds carries it, which is how it finds them again
# - after a restart, or when the core moves - without touching anybody else's.
RULE_COMMENT="prtg-nats-overlay"
# Set by choose_iptables. The rules have to go into the backend Docker uses:
# an ACCEPT in nf_tables does not stop a DROP in Docker's legacy chains, and
# the packet would be dropped while this log claimed it was forwarded.
IPTABLES="iptables"
IPTABLES_SAVE="iptables-save"

say() { printf '%s overlay: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

# The backend whose FORWARD chain Docker filters in: wherever DOCKER-USER
# exists. A host without Docker has neither, and nf_tables is the default.
choose_iptables() {
  if ! iptables -S DOCKER-USER >/dev/null 2>&1 &&
    iptables-legacy -S DOCKER-USER >/dev/null 2>&1; then
    IPTABLES="iptables-legacy"
    IPTABLES_SAVE="iptables-legacy-save"
  fi
}

# The rules that let tunnel traffic through to the core, as iptables argument
# lists, one per line. Docker sets the FORWARD policy to DROP and leaves
# DOCKER-USER for rules of this kind; a host without Docker gets them in
# FORWARD itself.
forward_rules() {
  local core="$1" port="$2" subnet="$3" chain="FORWARD"

  "${IPTABLES}" -S DOCKER-USER >/dev/null 2>&1 && chain="DOCKER-USER"
  printf 'filter %s -i %s -d %s -p udp --dport %s\n' \
    "${chain}" "${INTERFACE}" "${core}" "${port}"
  printf 'filter %s -i %s -d %s -p tcp --dport %s\n' \
    "${chain}" "${INTERFACE}" "${core}" "${port}"
  printf 'filter %s -o %s -s %s -m conntrack --ctstate ESTABLISHED,RELATED\n' \
    "${chain}" "${INTERFACE}" "${core}"
  printf 'nat POSTROUTING -s %s -d %s\n' "${subnet}" "${core}"
}

# Every rule of ours, whatever it was written for. Read back from
# iptables-save rather than remembered: a container that was killed never got
# to remove what it had added.
remove_forwarding() {
  local table="" line=""
  local -a words=()

  for table in filter nat; do
    while IFS= read -r line; do
      read -r -a words <<< "${line/#-A /}"
      "${IPTABLES}" -t "${table}" -D "${words[@]}" 2>/dev/null || true
    done < <("${IPTABLES_SAVE}" -t "${table}" 2>/dev/null |
      grep -F -- "--comment ${RULE_COMMENT}" | tr -d '"')
  done
}

# Checked on every pass, not only when the file changes: Docker recreates its
# chains when its daemon restarts, and a rule lost that way would otherwise
# stay lost until the next change to the core address.
ensure_forwarding() {
  local core="" port="" routes="" subnet="" rule="" table="" target=""
  local -a words=()

  [[ -f "${FORWARD}" ]] || return 0
  core="$(sed -n 's/^CORE_HOST_IP=//p' "${FORWARD}" | head -n 1)"
  port="$(sed -n 's/^CORE_PORT=//p' "${FORWARD}" | head -n 1)"
  [[ "${core}" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ && "${port}" =~ ^[0-9]{1,5}$ ]] ||
    return 0
  # Read whole, then cut: a pipe into a reader that stops early fails under
  # pipefail, and a failure here would end this loop and every tunnel with it.
  routes="$(ip -4 route show dev "${INTERFACE}" proto kernel 2>/dev/null)" ||
    routes=""
  subnet="${routes%%$'\n'*}"
  subnet="${subnet%% *}"
  [[ -n "${subnet}" ]] || return 0
  while IFS= read -r rule; do
    read -r -a words <<< "${rule}"
    table="${words[0]}"
    words=("${words[@]:1}")
    target="ACCEPT"
    [[ "${table}" == "filter" ]] || target="MASQUERADE"
    "${IPTABLES}" -t "${table}" -C "${words[@]}" -m comment \
      --comment "${RULE_COMMENT}" -j "${target}" 2>/dev/null && continue
    "${IPTABLES}" -t "${table}" -I "${words[0]}" 1 "${words[@]:1}" -m comment \
      --comment "${RULE_COMMENT}" -j "${target}" ||
      say "could not add the forwarding rule: ${rule}"
  done < <(forward_rules "${core}" "${port}" "${subnet}")
}

forward_fingerprint() {
  [[ -f "${FORWARD}" ]] || return 0
  sha256sum "${FORWARD}" | awk '{ print $1 }'
}

shut_down() {
  trap - EXIT INT TERM
  remove_forwarding
  if ip link show "${INTERFACE}" >/dev/null 2>&1; then
    say "taking ${INTERFACE} down"
    wg-quick down "${INTERFACE}" || true
  fi
  exit 0
}
trap shut_down EXIT INT TERM

config_fingerprint() {
  [[ -f "${CONFIG}" ]] || return 0
  sha256sum "${CONFIG}" | awk '{ print $1 }'
}

if ! ip link add name "prtg-nats-probe" type wireguard 2>/dev/null; then
  say "the host kernel does not provide WireGuard."
  say "Install the module (Debian and Ubuntu: wireguard, RHEL 9: kmod-wireguard)"
  say "or run a kernel from 5.6 onwards, then start the stack again."
  exit 1
fi
ip link delete "prtg-nats-probe" 2>/dev/null || true

while [[ ! -f "${CONFIG}" ]]; do
  say "waiting for ${CONFIG} - run \"prtg-nats overlay enable\""
  sleep "${POLL_SECONDS}"
done

say "bringing ${INTERFACE} up"
wg-quick up "${INTERFACE}"
fingerprint="$(config_fingerprint)"
say "up with $(wg show "${INTERFACE}" peers | grep -c . || true) peers"

# Whatever an earlier container left, then what the file asks for now.
choose_iptables
remove_forwarding
ensure_forwarding
forwarding="$(forward_fingerprint)"
if [[ -n "${forwarding}" ]]; then
  say "forwarding $(sed -n 's/^CORE_HOST_IP=//p' "${FORWARD}"):$(sed -n 's/^CORE_PORT=//p' "${FORWARD}") from the tunnel"
fi
if [[ "$(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null)" != "1" ]]; then
  say "net.ipv4.ip_forward is off on this host; probes cannot reach the core"
  say "through the tunnel until it is switched on"
fi

while sleep "${POLL_SECONDS}"; do
  if [[ "$(forward_fingerprint)" != "${forwarding}" ]]; then
    say "core address changed, replacing the forwarding rules"
    remove_forwarding
    forwarding="$(forward_fingerprint)"
  fi
  ensure_forwarding
  current="$(config_fingerprint)"
  [[ "${current}" != "${fingerprint}" ]] || continue
  # An empty fingerprint means the file is gone; that is an operator removing
  # the installation, not a peer change, and taking the interface down here
  # would race the removal. Waiting is the safe reading.
  [[ -n "${current}" ]] || continue
  say "peer list changed, syncing without touching existing handshakes"
  if wg syncconf "${INTERFACE}" <(wg-quick strip "${INTERFACE}"); then
    fingerprint="${current}"
  else
    say "syncconf refused the new configuration; keeping the running one"
  fi
done
