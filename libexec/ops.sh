#!/usr/bin/env bash
#
# Reaching the Python operations module.
#
# Its own file because both the entry point and the subcommand groups under
# libexec/ delegate to it, and a second copy of "how do we run app.ops here"
# is how the two would end up disagreeing about which runtime they act on.
#
# Sourcing this needs PROJECT_DIR and LIBEXEC_DIR to be set.

API_CONTAINER="prtg-nats-web-api"

api_container_running() {
  [[ "$(
    docker inspect --format '{{.State.Running}}' "${API_CONTAINER}" 2>/dev/null ||
      true
  )" == "true" ]]
}

# --- Recovery commands delegate to the Python operations module -------------
#
# One implementation for certificates, accounts and verification: the same
# services the web platform runs.
#
# The API container is the first choice, because it is the one place the
# backend is guaranteed to be installed and already mounts the runtime volume.
# Nothing has to be installed on the host for "setup" to work - and it has to
# work there, because the interface that would otherwise finish the setup sits
# behind a proxy that cannot start until the runtime exists.
#
# A local interpreter is the fallback for a checkout that has the backend in a
# venv, which is what the end-to-end test uses.
ops_python() {
  local candidate=""

  for candidate in \
    "${PROJECT_DIR}/web/backend/.venv/bin/python" \
    python3; do
    # Importing app.ops proves nothing: its heavy imports are deferred into
    # the subcommands, so an interpreter without the dependencies passes and
    # then fails inside the command with a bare "No module named httpx".
    # Importing what a subcommand actually reaches for is the honest check.
    if PRTG_NATS_WEB_PROJECT_DIR="${PROJECT_DIR}" \
      PYTHONPATH="${PROJECT_DIR}/web/backend" \
      "${candidate}" -c 'import app.ops, app.infrastructure.docker' \
      >/dev/null 2>&1; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done
  return 1
}

# A stopped container still identifies both the installed build and its data.
# Read them together and pin exec to the ID: an update can reuse the name. Only
# report the presence of a database override, never its connection string.
admin_reset_in_docker() {
  local format info container image state runtime mountpoint
  local target=/srv/prtg-nats/runtime
  # shellcheck source=libexec/runtime-dir.sh
  source "${LIBEXEC_DIR}/runtime-dir.sh"
  mountpoint="${RUNTIME_LOCAL_MOUNTPOINT}"
  if [[ "${mountpoint}" != /* || "${mountpoint}" == *[,\"]* ]]; then
    printf 'ERROR: Cannot find a plain local runtime volume. Check docker volume inspect %s.\n' \
      "${RUNTIME_VOLUME}" >&2
    return 1
  fi

  # A separate database mount or a volume subpath would make the root of the
  # same volume a different installation. Accept only the standard API layout.
  # shellcheck disable=SC2016  # variables belong to the Go template
  format='{{.Id}} {{.Image}} {{.State.Status}}
    {{- $target := "/srv/prtg-nats/runtime"}}
    {{- if eq (index .Config.Labels "com.docker.compose.project") "prtg-nats"}}
      {{- if eq (index .Config.Labels "com.docker.compose.service") "web-api"}} web-api{{end}}
    {{- end}}
    {{- range .Config.Env}}
      {{- $key := lower (index (split . "=") 0)}}
      {{- if eq $key "prtg_nats_web_runtime_dir"}} {{eq . (print "PRTG_NATS_WEB_RUNTIME_DIR=" $target)}}{{end}}
      {{- if and (eq $key "prtg_nats_web_database_url") (ne . "PRTG_NATS_WEB_DATABASE_URL=")}} custom-db{{end}}
    {{- end}}
    {{- range (index .HostConfig "Mounts")}}
      {{- if eq .Target $target}}
        {{- with (index . "VolumeOptions")}}{{if index . "Subpath"}} subpath{{end}}{{end}}
      {{- end}}
    {{- end}}
    {{- range .Mounts}}
      {{- if and (eq .Destination $target) (eq .Type "volume") .RW}}
        {{- printf " %s %s" .Name .Source}}
      {{- else if ne .Destination "/var/run/docker.sock"}} unexpected-mount
      {{- end}}
    {{- end}}'
  if ! info="$(docker container inspect --format "${format}" "${API_CONTAINER}")"; then
    printf 'ERROR: Cannot identify the installed API image. Check docker ps -a.\n' >&2
    return 1
  fi
  read -r container image state runtime <<< "${info}"
  if [[ ! "${container}" =~ ^[a-f0-9]{64}$ || ! "${image}" =~ ^sha256:[a-f0-9]{64}$ ||
        "${info}" == *$'\n'* ||
        "${runtime}" != "web-api true ${RUNTIME_VOLUME} ${mountpoint}" ]]; then
    printf 'ERROR: Cannot verify that %s uses web.db on the %s volume.\n' \
      "${API_CONTAINER}" "${RUNTIME_VOLUME}" >&2
    return 1
  fi

  case "${state}" in
    running)
      docker exec --env PRTG_RECOVERY_MODE=online --env "SUDO_USER=${SUDO_USER:-}" \
        "${container}" python -m app.ops "$@"
      ;;
    exited|created)
      # Unlike a named volume, --mount type=bind fails if the source disappears
      # after inspection. Never inherit the API's socket or log the password.
      docker run --rm --pull=never --network none --log-driver none --no-healthcheck \
        --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp \
        --env PRTG_RECOVERY_MODE=offline --env "SUDO_USER=${SUDO_USER:-}" \
        --mount "type=bind,src=${mountpoint},dst=${target},bind-recursive=disabled" \
        --env "PRTG_NATS_WEB_RUNTIME_DIR=${target}" --env PRTG_NATS_WEB_DATABASE_URL= \
        --entrypoint python "${image}" -m app.ops "$@"
      ;;
    *)
      printf 'ERROR: %s is %s. Wait for it to run or stop before recovery.\n' \
        "${API_CONTAINER}" "${state}" >&2
      return 1
      ;;
  esac
}

run_ops() {
  local interpreter=""

  if [[ "${1:-}" == reset-admin-password ]]; then
    if [[ -z "${PRTG_NATS_RUNTIME_DIR:-}" ]]; then
      admin_reset_in_docker "$@"
      return
    fi
  elif api_container_running; then
    docker exec "${API_CONTAINER}" python -m app.ops "$@"
    return
  fi

  interpreter="$(ops_python)" ||
    {
      if [[ "${1:-}" == reset-admin-password ]]; then
        printf 'ERROR: PRTG_NATS_RUNTIME_DIR requires a local backend for reset-admin-password.\n' >&2
        return 1
      fi
      printf 'The management API is not running and this machine has no backend.\n' >&2
      printf 'These commands run in the API container. On a new installation\n' >&2
      printf 'run sudo ./prtg-nats setup; on an existing one start it with:\n' >&2
      printf '  sudo ./prtg-nats start\n' >&2
      printf 'For a checkout without the stack, install the backend once:\n' >&2
      printf '  python3 -m venv web/backend/.venv\n' >&2
      printf '  web/backend/.venv/bin/pip install --require-hashes -r web/backend/requirements.lock\n' >&2
      printf '  web/backend/.venv/bin/pip install --no-deps -e web/backend\n' >&2
      return 1
    }
  # The runtime path has to travel along. Without it the backend falls back to
  # PROJECT_DIR/runtime and writes the CA, the credentials and the database
  # beside the checkout, while this script keeps reading the volume - two
  # installations, one of which nothing serves. The API container carries the
  # same value in its image; here it is whatever runtime-dir.sh resolved.
  # shellcheck source=libexec/runtime-dir.sh
  source "${LIBEXEC_DIR}/runtime-dir.sh"
  case "${1:-}" in
    reset-admin-password | restore) require_installation_runtime_dir || return 1 ;;
  esac
  if [[ "${1:-}" == reset-admin-password ]]; then
    # Settings treats environment keys case-insensitively. A second spelling
    # of the database URL or runtime directory must not redirect the reset.
    env -i PATH="${PATH}" HOME="${HOME:-/}" SUDO_USER="${SUDO_USER:-}" \
      PRTG_RECOVERY_MODE=local PRTG_NATS_WEB_DATABASE_URL= \
      PRTG_NATS_WEB_PROJECT_DIR="${PROJECT_DIR}" PRTG_NATS_WEB_RUNTIME_DIR="${RUNTIME_DIR}" \
      PYTHONPATH="${PROJECT_DIR}/web/backend" "${interpreter}" -m app.ops "$@"
    return
  fi
  PRTG_NATS_WEB_PROJECT_DIR="${PROJECT_DIR}" \
    PRTG_NATS_WEB_RUNTIME_DIR="${RUNTIME_DIR}" \
    PYTHONPATH="${PROJECT_DIR}/web/backend" \
    "${interpreter}" -m app.ops "$@"
}
