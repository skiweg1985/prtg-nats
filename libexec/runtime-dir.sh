#!/usr/bin/env bash
#
# Every path below is read by the scripts that source this file, never here,
# so the unused-variable warning would fire on all of them.
# shellcheck disable=SC2034

# Where the installation keeps its state, and every path derived from it.
#
# Separate from common.sh because the commands that only need a path -
# ca-path, ca-show, status - must keep working on a machine that has no .env
# yet. Sourcing common.sh would make them require site settings they never
# read.
#
# The installation lives in the prtg-nats-runtime volume, not beside this
# checkout: see the header of compose.yaml. The directory the containers
# mount is the volume's mountpoint, so that is what this tooling works on. A
# host path next to the repository would be a second, empty installation that
# nothing serves.
#
# Reading the path from Docker rather than hard-coding /var/lib/docker keeps
# this correct under a relocated data-root. It is a root-only path either way,
# which is what these scripts already require.

RUNTIME_DIR_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_DIR_PROJECT_DIR="$(cd -- "${RUNTIME_DIR_SCRIPT_DIR}/.." && pwd)"
RUNTIME_VOLUME="${PRTG_NATS_RUNTIME_VOLUME:-prtg-nats-runtime}"

# Keep the daemon path separate from the path usable by this shell. A nested
# client may not see the mountpoint. Only a plain local volume can be bound
# directly while stopped: with driver options it might be an unmounted share.
resolve_runtime_dir() {
  local volume_info=""

  RUNTIME_LOCAL_MOUNTPOINT=""
  if [[ -n "${PRTG_NATS_RUNTIME_DIR:-}" ]]; then
    RUNTIME_DIR="${PRTG_NATS_RUNTIME_DIR}"
    return 0
  fi
  volume_info="$(docker volume inspect --format \
    '{{if and (eq .Driver "local") (not .Options)}}local{{else}}other{{end}}:{{.Mountpoint}}' \
    -- "${RUNTIME_VOLUME}" 2>/dev/null)" || volume_info=""
  if [[ "${volume_info}" == local:* ]]; then
    RUNTIME_LOCAL_MOUNTPOINT="${volume_info#*:}"
  fi
  if [[ -d "${volume_info#*:}" ]]; then
    RUNTIME_DIR="${volume_info#*:}"
  else
    # Before the first "compose up" the volume does not exist. Keep help and
    # "config" usable on a machine that has not been set up yet.
    RUNTIME_DIR="${RUNTIME_DIR_PROJECT_DIR}/runtime"
  fi
}

resolve_runtime_dir

# The fallback above suits help and "config", never a command that changes the
# installation's accounts or replaces its state: acting on a stale checkout
# directory would report success on an installation nothing serves. Those
# commands call this and stop instead.
require_installation_runtime_dir() {
  [[ -n "${PRTG_NATS_RUNTIME_DIR:-}" ]] && return 0
  [[ "${RUNTIME_DIR}" != "${RUNTIME_DIR_PROJECT_DIR}/runtime" ]] && return 0
  printf 'ERROR: the %s volume was not found.\n' "${RUNTIME_VOLUME}" >&2
  printf 'Refusing to act on %s instead.\n' "${RUNTIME_DIR}" >&2
  printf 'Check "docker volume ls", or set PRTG_NATS_RUNTIME_DIR.\n' >&2
  return 1
}
CERT_DIR="${RUNTIME_DIR}/certs"
PRIVATE_DIR="${RUNTIME_DIR}/private"
CREDENTIAL_DIR="${RUNTIME_DIR}/credentials"
ARCHIVE_DIR="${RUNTIME_DIR}/archive"
PUBLIC_DIR="${RUNTIME_DIR}/public"
AUTH_USER_DIR="${RUNTIME_DIR}/auth-users"
PROBE_DIR="${RUNTIME_DIR}/probes"
IPERF_DIR="${RUNTIME_DIR}/iperf"
# What probes report over their return channel: <probe>/<sensor>/<day>.jsonl,
# written by the management API and removed after the retention (ADR 0013).
SENSOR_LOG_DIR="${RUNTIME_DIR}/sensor-logs"
SSH_PRIVATE_DIR="${PRIVATE_DIR}/ssh"
SSH_KEY_PATH="${SSH_PRIVATE_DIR}/prtg-nats-mpp-admin"
SSH_KNOWN_HOSTS="${SSH_PRIVATE_DIR}/known_hosts"
# Signs the probe helper before it travels over the management channel. Its
# own key rather than the CA: the CA has to stay rotatable without every probe
# losing the ability to accept an update.
HELPER_SIGNING_KEY_PATH="${PRIVATE_DIR}/helper-signing-key.pem"
HELPER_SIGNING_PUBLIC_PATH="${PRIVATE_DIR}/helper-signing.pub"
# Signs the client certificates probes report back with (ADR 0013). A CA of
# its own, so a certificate for the return channel is never one NATS accepts.
# The proxy verifies against the public copy in web-certs/, the only part of
# the runtime it mounts.
WEB_CERT_DIR="${RUNTIME_DIR}/web-certs"
PROBE_CA_DIR="${PRIVATE_DIR}/probe-ca"
PROBE_CA_KEY_PATH="${PROBE_CA_DIR}/ca-key.pem"
PROBE_CA_CERT_PATH="${PROBE_CA_DIR}/ca.pem"
PROBE_CA_PUBLIC_PATH="${WEB_CERT_DIR}/probe-ca.pem"

# The overlay hub keeps its key and its rendered configuration here, and not
# in private/ - the hub runs in a container of its own, and that container has
# no business being able to read the CA key. The same reason web-certs/ is not
# certs/.
OVERLAY_DIR="${RUNTIME_DIR}/overlay"
OVERLAY_INTERFACE="prtgnats0"
OVERLAY_HUB_KEY_PATH="${OVERLAY_DIR}/hub-key"
OVERLAY_HUB_PUBLIC_PATH="${OVERLAY_DIR}/hub.pub"
OVERLAY_CONFIG_PATH="${OVERLAY_DIR}/${OVERLAY_INTERFACE}.conf"

# State left behind by an installation from before the volume. Worth saying
# once: the keys are still there, they are simply not the installation any
# more, and a CA key nobody accounts for is its own problem.
warn_about_legacy_runtime() {
  local legacy="${RUNTIME_DIR_PROJECT_DIR}/runtime"

  [[ "${RUNTIME_DIR}" != "${legacy}" ]] || return 0
  [[ -f "${legacy}/certs/ca.pem" ]] || return 0
  printf 'Note: %s holds state from before the runtime moved into the\n' \
    "${legacy}" >&2
  printf '%s volume. It is no longer read. Keep it somewhere safe or\n' \
    "${RUNTIME_VOLUME}" >&2
  printf 'remove it - it still contains the old CA key.\n' >&2
}
