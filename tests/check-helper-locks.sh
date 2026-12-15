#!/usr/bin/env bash

# One process per request, as on the SSH channel. Keep the real dispatch,
# file operations and flock, but run them against a disposable probe.
set -Eeuo pipefail

probe="$(mktemp -d)"
trap 'rm -rf -- "${probe}"' EXIT
export probe
export PATH="${probe}/bin:${PATH}"
mkdir -p "${probe}"/{bin,etc/paessler/mpprobe,etc/systemd/system,usr/local/sbin}
sed -e "s|/etc/|${probe}/etc/|g" -e "s|/var/lib/|${probe}/var/lib/|g" \
  -e "s|/usr/local/sbin/|${probe}/usr/local/sbin/|g" \
  libexec/prtg-nats-probe-helper > "${probe}/helper"
config="${probe}/etc/paessler/mpprobe/config.yaml"
watch="${probe}/usr/local/sbin/prtg-nats-overlay-watch"
state="${probe}/var/lib/prtg-nats-probe-state"
mkfifo "${probe}/entered" "${probe}/resume"
# Signal actual contention, not just that the competing process was started.
export real_flock
real_flock="$(command -v flock)"
cat > "${probe}/bin/flock" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == -x && -f "${probe}/pause" ]] && ! "${real_flock}" -n "${!#}"; then
  echo waiting > "${probe}/entered"
fi
exec "${real_flock}" "$@"
EOF
chmod +x "${probe}/bin/flock"
cat > "${probe}/bin/systemctl" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == restart ]]; then
  if [[ -f "${probe}/pause" ]]; then
    echo ready > "${probe}/entered"
    read -r _ < "${probe}/resume"
  fi
  if [[ -f "${probe}/fail" ]]; then
    rm "${probe}/fail"
    exit 1
  fi
  # A separate systemd unit does not inherit the helper's lock descriptor.
  if [[ "$2" == wg-quick@* ]]; then
    "${probe}/usr/local/sbin/prtg-nats-overlay-watch" 8>&- || exit 1
  fi
fi
[[ "$1" != is-active || ! -f "${probe}/inactive" ]]
EOF
chmod +x "${probe}/bin/systemctl"

request() {
  printf '%b\n' "$1" | bash "${probe}/helper" >/dev/null
}

reject() {
  if request "$1" 2> "${probe}/error"; then
    printf 'Unexpected success: %s\n' "${1%%\\t*}" >&2
    exit 1
  fi
  grep -q '^ERROR:' "${probe}/error"
}

payload='id: 1
access_key: example
name: original
nats:
  url: tls://example.test
  authentication:
    user: original
    password: example
  server_ca: /ca'
rotate="stage\tsecond\trotated\n$(printf '%064d' 0)"
printf '%s\n' "${payload}" > "${config}"
reject 'write-config\tfirst\ninvalid'
request "write-config\tfirst\n${payload//original/first}"
reject "${rotate}"
reject 'commit\tfirst'
touch "${probe}/pause"
request 'activate\tfirst' &
activation=$!
read -r _ < "${probe}/entered"
grep -q 'user: first' "${config}"
reject "${rotate}" &
contender=$!
read -r signal < "${probe}/entered"
[[ "${signal}" == waiting ]]
rm "${probe}/pause"
echo go > "${probe}/resume"
wait "${activation}"
wait "${contender}"
reject "${rotate}"
for verb in activate commit rollback; do reject "${verb}\tsecond"; done
request 'rollback\tfirst'
grep -q 'user: original' "${config}"
request "${rotate}"
reject "write-config\tthird\n${payload}"
request 'activate\tsecond'
request 'commit\tsecond'
request 'commit\tsecond'
reject 'commit\tfirst'
reject 'rollback\tfirst'
reject 'rollback\tsecond'
[[ "$(printf 'rollback\tsecond\trecover\n' | bash "${probe}/helper")" == 'OK committed second' ]]
grep -q 'user: rotated' "${config}"

# A failed restore must still own its snapshot. A retry can finish it.
request "write-config\tthird\n${payload}"
request 'activate\tthird'
touch "${probe}/inactive"
reject 'rollback\tthird'
reject 'commit\tthird'
reject "${rotate}"
rm "${probe}/inactive"
request 'rollback\tthird'
grep -q 'user: rotated' "${config}"

# The next request waits for the automatic restore. A late rollback from
# the failed caller cannot take the newly staged transaction away from it.
request "write-config\tfailing\n${payload}"
touch "${probe}/pause" "${probe}/fail"
reject 'activate\tfailing' &
activation=$!
read -r _ < "${probe}/entered"
request "${rotate}" &
contender=$!
read -r signal < "${probe}/entered"
[[ "${signal}" == waiting ]]
rm "${probe}/pause"
echo go > "${probe}/resume"
wait "${activation}"
wait "${contender}"
reject 'rollback\tfailing'
request 'rollback\tsecond'
grep -q 'user: rotated' "${config}"

rm "${config}"
request "write-config\tinitial\n${payload}"
touch "${probe}/fail"
reject 'activate\tinitial'
request 'rollback\tinitial'
[[ "$(printf 'rollback\tsecond\trecover\n' | bash "${probe}/helper")" == 'OK no-active second' ]]
[[ ! -e "${config}" ]]
request "write-config\tretry\n${payload}"
request 'rollback\tretry'
[[ ! -e "${config}" ]]

printf '  ok    configuration transactions across helper requests\n'

# The timer and PostUp must not enter a change already in progress. The
# helper itself still has to apply the route before answering the caller.
ln -s /bin/true "${probe}/bin/wg-quick"
cat > "${probe}/bin/wg" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  genkey | pubkey) echo example ;;
  show) printf 'example\t%s\n' "$(date +%s)" ;;
esac
EOF
cat > "${probe}/bin/ip" <<'EOF'
#!/usr/bin/env bash
case "$1 $2" in
  'rule del') exit 1 ;;
  'rule add')
    if [[ -f "${probe}/pause" ]]; then
      echo ready > "${probe}/entered"
      read -r _ < "${probe}/resume"
    fi
    echo added >> "${probe}/rules" ;;
esac
EOF
chmod +x "${probe}/bin/"{wg,ip}
overlay="overlay-configure\ton\nHUB_PUBLIC_KEY=$(printf '%043d' 0)=
ENDPOINT=192.0.2.1:51820
ADDRESS=192.0.2.2
SUBNET=192.0.2.0/24
NATS_HOST_IP=198.51.100.1
NATS_PORT=23561"
touch "${probe}/pause"
request "${overlay}" &
configure=$!
read -r _ < "${probe}/entered"
"${watch}"
[[ ! -e "${state}/overlay-state" && ! -e "${probe}/rules" ]]
request overlay-remove &
removal=$!
read -r signal < "${probe}/entered"
[[ "${signal}" == waiting && -e "${watch}" ]]
rm "${probe}/pause"
echo go > "${probe}/resume"
wait "${configure}"
wait "${removal}"
[[ "$(<"${probe}/rules")" == added && ! -e "${watch}" ]]
[[ ! -e "${state}/overlay-state" ]]
touch "${probe}/fail"
reject "${overlay}"
touch "${probe}/pause"
"${watch}" &
timer=$!
read -r _ < "${probe}/entered"
"${watch}"
request overlay-remove &
removal=$!
read -r signal < "${probe}/entered"
[[ "${signal}" == waiting && -e "${watch}" ]]
rm "${probe}/pause"
echo go > "${probe}/resume"
wait "${timer}"
wait "${removal}"
[[ "$(wc -l < "${probe}/rules")" == 2 && ! -e "${state}/overlay-state" ]]
request "${overlay}"
grep -q '^ROUTE_ACTIVE=true' "${state}/overlay-state"
request overlay-remove
printf '  ok    overlay changes, timer, PostUp and restart failure\n'
