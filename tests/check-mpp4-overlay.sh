#!/usr/bin/env bash
# Exercise the shipped connection check with a simulated kernel and one peer.
set -Eeuo pipefail

cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf -- "${tmp}"' EXIT
helper=libexec/prtg-nats-probe-helper
# shellcheck disable=SC1090
source <(sed -n '/^# The core.s adapter rules/,/^# What a failed provisioning/p
  /^check_mpp4_connection()/,/^}/p
  /^try_mpp4_protocols()/,/^}/p
  /^overlay_config_value()/,/^}/p
  /^overlay_mode()/,/^}/p
  /^replace_file()/,/^}/p
  /^make_mpp4_work()/,/^}/p' "${helper}")

export OVERLAY_INTERFACE=prtgnats0 MPP4_ROUTE_CORE=overlay
OVERLAY_CONFIG_ENV="${tmp}/overlay.env"
OVERLAY_CONFIG="${tmp}/wg.conf"
export STATE_DIR="${tmp}"
core=192.0.2.20
base='10.83.0.0/16,192.0.2.10/32'
die() { echo "$*" >&2; exit 1; }
overlay_handshake_age() { echo 2; }
wait_for_overlay_handshake() { :; }
wg() {
  case "$*" in
    'show prtgnats0 allowed-ips')
      [[ ! -e "${tmp}/down" ]] || return 1
      printf 'hub\t%s\n' "$(tr ',' ' ' <"${tmp}/allowed")" ;;
    'set prtgnats0 peer hub allowed-ips '*) printf %s "$6" >"${tmp}/allowed" ;;
    *) return 1 ;;
  esac
}
ip() {
  [[ "$1" != -4 ]] || shift
  local args="$*" proto=tcp
  [[ "${args}" != *'ipproto udp '* ]] || proto=udp
  case "${args}" in
    'link show prtgnats0') [[ ! -e "${tmp}/down" ]] ;;
    'route get 192.0.2.20 ipproto '*\ dport\ 23563)
      if [[ -f "${tmp}/${proto}" && -f "${tmp}/route" ]]; then
        echo '192.0.2.20 dev prtgnats0 table prtgnats src 10.83.1.1'
      else
        echo '192.0.2.20 via 192.0.2.1 dev eth0'
      fi ;;
    'route show '* )
      if [[ -f "${tmp}/conflict" ]]; then echo '192.0.2.20 dev eth0 scope link'
      elif [[ -f "${tmp}/route" ]]; then echo '192.0.2.20 dev prtgnats0 scope link'; fi ;;
    'route add 192.0.2.20/32 dev prtgnats0 table prtgnats') touch "${tmp}/route" ;;
    'route del 192.0.2.20/32 dev prtgnats0 table prtgnats') rm "${tmp}/route" ;;
    'rule add to 192.0.2.20 ipproto '*\ dport\ 23563\ lookup\ prtgnats\ priority\ 100)
      [[ ! -e "${tmp}/${proto}" ]] || die 'duplicate rule'
      touch "${tmp}/${proto}" ;;
    'rule del to 192.0.2.20 ipproto '*\ dport\ 23563\ lookup\ prtgnats\ priority\ 100)
      rm "${tmp}/${proto}" ;;
    'rule show')
      for proto in udp tcp; do
        if [[ -f "${tmp}/${proto}" ]]; then
          printf '100:\tfrom all to 192.0.2.20 ipproto %s dport 23563 lookup prtgnats\n' "${proto}"
        fi
      done ;;
    *) return 1 ;;
  esac
}
fake_tool() {
  local proto=udp
  [[ "$*" == *'--protocol quic '* ]] || proto=tcp
  if [[ -f "${tmp}/${proto}" && -f "${tmp}/route" ]] && grep -qF '192.0.2.20/32' "${tmp}/allowed"; then
    [[ "${target}" == "${proto}" ]]
  else
    [[ "${target}" == direct ]]
  fi
}
fixture() {
  rm -f "${tmp}/"{udp,tcp,route}
  printf 'MODE=%s\nTABLE=prtgnats\nPRIORITY=100\n' "$1" >"${OVERLAY_CONFIG_ENV}"
  printf '[Peer]\nPublicKey = hub\nAllowedIPs = %s\n' "${base}" >"${OVERLAY_CONFIG}"
  printf %s "${base}" >"${tmp}/allowed"
}
run() (
  local target="$1" mode="$2"
  export MPP4_TOOL=fake_tool
  make_mpp4_work migrate
  check_mpp4_connection "${MPP4_WORK}" "${core}" false --address "${core}"
  echo "${MPP4_VIA} ${MPP4_PROTOCOL}"
  if [[ "${mode}" == apply ]]; then
    persist_core_overlay
    # shellcheck disable=SC2034  # the helper's EXIT trap reads this array
    MPP4_ADDED_RULES=()
  fi
)
fixture on
printf 'CORE_HOST_IP=%s\nCORE_PORT=23563\n' "${core}" >>"${OVERLAY_CONFIG_ENV}"
printf '%s,%s/32' "${base}" "${core}" >"${tmp}/allowed"
touch "${tmp}/"{udp,tcp,route}
[[ "$(run udp check)" == 'tunnel quic' ]] || die 'an existing tunnel was reported as direct'
[[ -f "${tmp}/udp" && -f "${tmp}/tcp" && -f "${tmp}/route" ]] || die 'existing route removed'
sed 's/^MODE=on$/MODE=auto/' "${OVERLAY_CONFIG_ENV}" >"${tmp}/auto"
mv "${tmp}/auto" "${OVERLAY_CONFIG_ENV}"
[[ "$(run udp check)" == 'tunnel quic' ]] || die 'auto first attempt ignored the active tunnel'
[[ -f "${tmp}/udp" && -f "${tmp}/tcp" && -f "${tmp}/route" ]] || die 'auto removed existing rules'
fixture on
[[ "$(run tcp check)" == 'tunnel tcp' ]] || die 'legacy tunnel-only check failed'
[[ ! -e "${tmp}/udp" && ! -e "${tmp}/tcp" && ! -e "${tmp}/route" && "$(cat "${tmp}/allowed")" == "${base}" ]] || die 'temporary state leaked'
if grep -q 'CORE_HOST_IP\|192.0.2.20' "${OVERLAY_CONFIG_ENV}" "${OVERLAY_CONFIG}"; then die 'check edited files'; fi
if run direct check >/dev/null 2>&1; then die 'forced tunnel silently used direct path'; fi
fixture auto
[[ "$(run direct check)" == 'direct quic' ]] || die 'lost the direct path'
touch "${tmp}/down"
[[ "$(run direct check)" == 'direct quic' ]] || die 'a missing interface broke the direct path'
if grep -q CORE_HOST_IP "${OVERLAY_CONFIG_ENV}"; then die 'offline check edited files'; fi
[[ "$(run direct apply)" == 'direct quic' ]] || die 'offline migration failed'
grep -qFx "CORE_HOST_IP=${core}" "${OVERLAY_CONFIG_ENV}" || die 'offline migration lost the fallback'
grep -qF "${core}/32" "${OVERLAY_CONFIG}" || die 'offline peer not updated'
[[ ! -e "${tmp}/route" && "$(cat "${tmp}/allowed")" == "${base}" ]] || die 'offline migration changed live routes'
rm "${tmp}/down"
fixture auto
touch "${tmp}/conflict"
[[ "$(run direct apply)" == 'direct quic' ]] || die 'a conflicting tunnel route broke the direct path'
[[ "$(cat "${tmp}/allowed")" == "${base}" ]] || die 'incomplete repair changed the peer'
if grep -q CORE_HOST_IP "${OVERLAY_CONFIG_ENV}"; then die 'incomplete repair persisted'; fi
rm "${tmp}/conflict"
touch "${tmp}/tcp"
[[ "$(run udp check)" == 'tunnel quic' ]] || die 'automatic fallback failed'
[[ ! -e "${tmp}/udp" && -e "${tmp}/tcp" ]] || die 'incorrect rule cleanup'
fixture off
if run udp check >/dev/null 2>&1; then die 'disabled tunnel used'; fi
fixture on
if MPP4_ROUTE_CORE='' run udp check >/dev/null 2>&1; then die 'unconfigured address added'; fi
if run unreachable check >/dev/null 2>&1; then die 'failed check claimed success'; fi
[[ ! -e "${tmp}/udp" && ! -e "${tmp}/tcp" && ! -e "${tmp}/route" && "$(cat "${tmp}/allowed")" == "${base}" ]] || die 'failed check leaked routes'
fixture on
[[ "$(run udp apply)" == 'tunnel quic' ]] || die 'legacy migration failed'
grep -qFx "CORE_HOST_IP=${core}" "${OVERLAY_CONFIG_ENV}"
grep -qFx 'CORE_PORT=23563' "${OVERLAY_CONFIG_ENV}"
grep -qF "${core}/32" "${OVERLAY_CONFIG}"
[[ -f "${tmp}/udp" && -f "${tmp}/tcp" && -f "${tmp}/route" ]] || die 'migration lost the route'
echo 'MPP 4.x overlay paths OK'
