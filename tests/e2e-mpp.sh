#!/usr/bin/env bash

# End-to-end test of the MPP rollout against a real prtgmpprobe package.
#
# Builds two throwaway containers: a "probe" with systemd and SSH, plus an
# "admin" host that runs ./prtg-nats. In between runs this repository's
# real NATS stack. What is checked is the complete sequence: enrollment,
# package installation from the Paessler repository, rollout of the
# generated configuration, service start, NATS connection, a repeat run
# without bootstrap, the return channel that carries sensor logs back to the
# platform, and the password rotation. For prtgmpprobe 4.x it checks what
# holds without an answering PRTG core - the refusals - and, where
# PRTG_E2E_CORE_ADDRESS names a core with a probe adapter, provisions the
# probe on 4.x.
#
# Prerequisites: Docker with the ability to start privileged containers
# (systemd), plus network access to packages.paessler.com and a wildcard
# DNS service. If anything is missing, the script aborts early with a
# clear reason.

set -Eeuo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
TEST_DIR="${PROJECT_DIR}/tests/e2e"
WORK_DIR=""
NETWORK_NAME="prtg-e2e-net"
PROBE_CONTAINER="prtg-e2e-probe"
ADMIN_CONTAINER="prtg-e2e-admin"
PROXY_CONTAINER="prtg-e2e-proxy"
PROBE_HOSTNAME="probe-e2e"
NATS_USER="mpp-probe-e2e"
# Wildcard DNS: resolves to the NATS container over the alias on the
# Docker network, but to 127.0.0.1 on the host network stack. Both are
# needed because test_nats_credentials starts the client with
# --network host.
NATS_FQDN="127-0-0-1.sslip.io"
KEEP_ENVIRONMENT="${PRTG_E2E_KEEP:-false}"
# The stack as it is deployed, plus what this test has to change about it -
# see tests/e2e/compose.e2e.yaml. Relative, because every compose call runs in
# the admin container with the repository copy as its working directory.
COMPOSE_FILES=(-f compose.yaml -f tests/e2e/compose.e2e.yaml)
# Where the admin container sees the installation. The runtime moved into the
# prtg-nats-runtime volume, so the inventory and the credentials this test
# reads are here and not under the repository copy - checking a path beside
# the checkout would only ever find the empty directory nobody writes to.
RUNTIME_MOUNT="/srv/prtg-nats/runtime"

passed=0
failed=0

log() {
  printf '\n=== %s ===\n' "$*"
}

check() {
  local description="$1"
  local actual="$2"
  local expected="$3"

  if [[ "${actual}" == "${expected}" ]]; then
    printf '  ok    %s\n' "${description}"
    passed=$((passed + 1))
  else
    printf '  FAIL  %s\n' "${description}" >&2
    printf '        expected: %s\n' "${expected}" >&2
    printf '        received: %s\n' "${actual}" >&2
    failed=$((failed + 1))
  fi
}

check_contains() {
  local description="$1"
  local haystack="$2"
  local needle="$3"

  if [[ "${haystack}" == *"${needle}"* ]]; then
    printf '  ok    %s\n' "${description}"
    passed=$((passed + 1))
  else
    printf '  FAIL  %s (missing: %s)\n' "${description}" "${needle}" >&2
    failed=$((failed + 1))
  fi
}

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

skip() {
  printf '\nSKIPPED: %s\n' "$*" >&2
  exit "${PRTG_E2E_SKIP_CODE:-1}"
}

# The named volumes from compose.yaml. Listed here rather than removed with
# "compose down --volumes" because they have to go after the containers, not
# with them.
remove_stack_volumes() {
  docker volume rm \
    prtg-nats-runtime \
    prtg-nats-data \
    prtg-nats-web-static \
    prtg-nats-caddy-data \
    prtg-nats-caddy-config \
    >/dev/null 2>&1 || true
}

cleanup() {
  local exit_code="$?"

  if [[ "${KEEP_ENVIRONMENT}" == "true" ]]; then
    printf '\nThe test environment stays up (PRTG_E2E_KEEP=true).\n'
    return "${exit_code}"
  fi
  printf '\nCleaning up the test environment...\n'
  if [[ -n "${WORK_DIR}" ]]; then
    docker exec "${ADMIN_CONTAINER}" \
      docker compose --project-directory "${WORK_DIR}" \
      "${COMPOSE_FILES[@]}" down \
      >/dev/null 2>&1 || true
  fi
  # The proxy first: it lives in the admin container's network namespace.
  docker rm -f "${PROXY_CONTAINER}" >/dev/null 2>&1 || true
  docker rm -f "${PROBE_CONTAINER}" "${ADMIN_CONTAINER}" >/dev/null 2>&1 || true
  # By name and after the containers: the admin container mounts the runtime
  # volume, so nothing could remove it while that container still existed. The
  # next run needs an empty installation - "init" refuses to overwrite one.
  remove_stack_volumes
  docker network rm "${NETWORK_NAME}" >/dev/null 2>&1 || true
  # The working directory lives on the Docker host and is not
  # necessarily visible from here; it is therefore removed through a
  # helper container.
  if [[ "${WORK_DIR}" == /tmp/prtg-e2e.* ]]; then
    docker run --rm -v /tmp:/hosttmp debian:12 \
      rm -rf -- "/hosttmp/${WORK_DIR#/tmp/}" >/dev/null 2>&1 || true
  fi
  return "${exit_code}"
}

log "Prerequisites"
command -v docker >/dev/null 2>&1 || skip "Docker is not available"
docker info >/dev/null 2>&1 || skip "the Docker daemon is not reachable"
docker run --rm --privileged debian:12 true >/dev/null 2>&1 ||
  skip "privileged containers are not allowed; systemd cannot be started"
docker run --rm --network host debian:12 getent hosts "${NATS_FQDN}" \
  >/dev/null 2>&1 ||
  skip "${NATS_FQDN} does not resolve; wildcard DNS is required"
docker run --rm debian:12 bash -c \
  'command -v curl >/dev/null || exit 0' >/dev/null 2>&1 || true
printf '  Docker, privileged containers and DNS are ready.\n'

host_architecture="$(docker version --format '{{.Server.Arch}}')"
case "${host_architecture}" in
  amd64) compose_architecture="x86_64" ;;
  arm64) compose_architecture="aarch64" ;;
  *) skip "unsupported architecture for this test: ${host_architecture}" ;;
esac
printf '  Architecture: %s\n' "${host_architecture}"

trap cleanup EXIT

log "Building images"
docker build -q -t prtg-e2e-probe -f "${TEST_DIR}/Dockerfile.probe" \
  "${TEST_DIR}" >/dev/null
docker build -q -t prtg-e2e-admin \
  --build-arg "COMPOSE_ARCH=${compose_architecture}" \
  -f "${TEST_DIR}/Dockerfile.admin" "${TEST_DIR}" >/dev/null ||
  die "The admin image could not be built (network access to github.com?)"
printf '  Images are ready.\n'

log "Creating the repository copy"
# Compose resolves the project directory and every relative bind mount in it
# on the Docker host, not in the caller. If this script itself runs in a
# container - in Gitea Actions, say - a directory created here would be
# invisible to the host and the admin container would get an empty one. The
# working directory is therefore created and filled directly on the host
# through helper containers. That works in both cases.
WORK_DIR="/tmp/prtg-e2e.$(
  head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n'
)"
docker run --rm -v /tmp:/hosttmp debian:12 \
  mkdir -p "/hosttmp/${WORK_DIR#/tmp/}"
# Local build artefacts must not travel along: a macOS .venv, say,
# would poison the backend installation in the Linux admin container. So
# would the "._" metadata files macOS tar adds for extended attributes: next
# to a migration they are one more "revision" to Alembic, which fails the
# API's start on their binary content.
COPYFILE_DISABLE=1 tar -C "${PROJECT_DIR}" --exclude=.git --exclude=runtime \
  --exclude='._*' \
  --exclude='*/.venv' --exclude='*/node_modules' --exclude='*/dist' \
  --exclude='*/__pycache__' --exclude='*/.pytest_cache' \
  --exclude='*/.mypy_cache' --exclude='*/.ruff_cache' -cf - . |
  docker run -i --rm -v "${WORK_DIR}:/dst" debian:12 tar -C /dst -xf -
docker run --rm -v "${WORK_DIR}:/dst" debian:12 test -x /dst/prtg-nats ||
  die "The repository copy on the Docker host is incomplete"
printf '  %s (on the Docker host)\n' "${WORK_DIR}"

log "Starting containers"
docker network rm "${NETWORK_NAME}" >/dev/null 2>&1 || true
docker network create "${NETWORK_NAME}" >/dev/null
# A leftover installation from an aborted run would make "init" refuse to
# overwrite it, and the test would fail on state that is not its own.
remove_stack_volumes
docker run -d --name "${PROBE_CONTAINER}" --hostname "${PROBE_HOSTNAME}" \
  --network "${NETWORK_NAME}" --network-alias "${PROBE_HOSTNAME}" \
  --privileged --cgroupns=host \
  -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
  prtg-e2e-probe >/dev/null
# The runtime volume is mounted, not just reachable over the socket: the
# installation lives in it, and prtg-nats writes the CA, the credentials and
# the server configuration there for the NATS container to read. Pointing
# PRTG_NATS_RUNTIME_DIR at the mount is what a nested environment needs - the
# host mountpoint the tooling would otherwise look up does not exist in here.
docker run -d --name "${ADMIN_CONTAINER}" --hostname prtg-e2e-admin \
  --network "${NETWORK_NAME}" \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "${WORK_DIR}:${WORK_DIR}" -w "${WORK_DIR}" \
  -v "prtg-nats-runtime:${RUNTIME_MOUNT}" \
  -e "PRTG_NATS_RUNTIME_DIR=${RUNTIME_MOUNT}" \
  prtg-e2e-admin >/dev/null

for _ in $(seq 1 30); do
  [[ "$(
    docker exec "${PROBE_CONTAINER}" systemctl is-system-running 2>/dev/null ||
      true
  )" =~ ^(running|degraded)$ ]] && break
  sleep 2
done
check "systemd runs on the probe" \
  "$(docker exec "${PROBE_CONTAINER}" systemctl is-active ssh 2>&1)" "active"

log "Preparing the SSH bootstrap"
docker exec "${ADMIN_CONTAINER}" bash -c '
  mkdir -p /root/.ssh && chmod 700 /root/.ssh
  ssh-keygen -q -t ed25519 -N "" -f /root/.ssh/id_ed25519
'
bootstrap_key="$(docker exec "${ADMIN_CONTAINER}" cat /root/.ssh/id_ed25519.pub)"
docker exec "${PROBE_CONTAINER}" bash -c "
  mkdir -p /root/.ssh && chmod 700 /root/.ssh
  printf '%s\n' '${bootstrap_key}' > /root/.ssh/authorized_keys
  chmod 600 /root/.ssh/authorized_keys
"
printf '  Bootstrap key deposited.\n'

log "Setting up the NATS server"
admin_address="$(
  docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' \
    "${ADMIN_CONTAINER}"
)"

# Fixed ports collide on shared machines, on a CI runner say ("port is
# already allocated"). The ports are therefore found at run time. Side
# effect: the test runs on a port other than 23561 and thereby also
# proves that NATS_PORT really takes effect everywhere.
find_free_port() {
  local candidate=""

  for _ in $(seq 1 40); do
    candidate=$(( 20000 + (RANDOM % 20000) ))
    if ! docker run --rm --network host debian:12 \
      timeout 1 bash -c "</dev/tcp/127.0.0.1/${candidate}" >/dev/null 2>&1; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done
  return 1
}

nats_port="$(find_free_port)" || die "No free port found for NATS"
ca_port="$(find_free_port)" || die "No free port found for the CA endpoint"
[[ "${nats_port}" != "${ca_port}" ]] ||
  die "The port search returned the same port twice"
printf '  NATS port %s, CA port %s\n' "${nats_port}" "${ca_port}"

# WEB_FQDN is the admin container's name: the probe reaches the proxy there
# over the test network, while NATS_FQDN resolves to the NATS container.
docker exec "${ADMIN_CONTAINER}" bash -c "cat > ${WORK_DIR}/.env <<EOF
NATS_FQDN=${NATS_FQDN}
WEB_FQDN=${ADMIN_CONTAINER}
NATS_PORT=${nats_port}
NATS_HOST_IP=127.0.0.1
CA_HTTP_PORT=${ca_port}
PRTG_CORE_IP=127.0.0.1
MPP_SSH_SOURCE_CIDR=${admin_address}/32
EOF
chmod 600 ${WORK_DIR}/.env"
# The recovery commands (init, user rotate) run the same Python services the
# web platform uses; install the backend once in the admin container, from the
# lock, so this test runs the versions the image ships.
docker exec "${ADMIN_CONTAINER}" bash -c "
  python3 -m venv ${WORK_DIR}/web/backend/.venv &&
  ${WORK_DIR}/web/backend/.venv/bin/pip install --quiet --require-hashes \
    -r ${WORK_DIR}/web/backend/requirements.lock &&
  ${WORK_DIR}/web/backend/.venv/bin/pip install --quiet --no-deps ${WORK_DIR}/web/backend
" || die "The backend installation in the admin container failed"
docker exec "${ADMIN_CONTAINER}" ./prtg-nats init >/dev/null
# Only NATS from compose: the API and the proxy share the host network
# namespace there, which this nested test environment does not have. They are
# started below in the admin container's namespace instead, and the rollout
# copies the CA over the bootstrap session anyway.
docker exec "${ADMIN_CONTAINER}" \
  docker compose --project-directory "${WORK_DIR}" \
  "${COMPOSE_FILES[@]}" up -d nats \
  >/dev/null
for _ in $(seq 1 30); do
  [[ "$(
    docker inspect -f '{{.State.Health.Status}}' prtg-nats 2>/dev/null || true
  )" == "healthy" ]] && break
  sleep 2
done
check "NATS is healthy" \
  "$(docker inspect -f '{{.State.Health.Status}}' prtg-nats 2>/dev/null)" \
  "healthy"
docker network connect --alias "${NATS_FQDN}" "${NETWORK_NAME}" prtg-nats
# The monitoring listens on the Docker host; in production prtg-nats
# runs there as well. For the test the port is forwarded.
docker exec -d "${ADMIN_CONTAINER}" \
  socat TCP-LISTEN:8222,fork,reuseaddr "TCP:${NATS_FQDN}:8222"
sleep 3

log "Starting the platform API and the proxy"
# The return channel needs both: the probe delivers over mutual TLS to the
# proxy, which checks the client certificate and hands the identity on to the
# API. This is the smallest faithful arrangement of what compose runs:
#
# - The API is this checkout's backend from the venv installed above, on
#   127.0.0.1:8100 in the admin container, against the same runtime volume -
#   the code the web-api image carries, without building that image.
# - The proxy is the real Caddy image with the real web/Caddyfile, started in
#   the admin container's network namespace. In production both share the
#   host's; here they share the admin container's, so 127.0.0.1:8100 is the
#   API for Caddy exactly as it is there, and WEB_BIND_IP is the address the
#   probe reaches over the test network.
# - The interface itself is not built: the proxy serves the API and the probe
#   channel, which is all this test talks to.
docker exec -d "${ADMIN_CONTAINER}" bash -c "
  cd ${WORK_DIR}/web/backend &&
  PRTG_NATS_WEB_PROJECT_DIR=${WORK_DIR} \
  PRTG_NATS_WEB_RUNTIME_DIR=${RUNTIME_MOUNT} \
  PRTG_NATS_WEB_NATS_MONITORING_URL=http://127.0.0.1:8222 \
  exec ${WORK_DIR}/web/backend/.venv/bin/uvicorn app.main:app \
    --host 127.0.0.1 --port 8100 --workers 1 > /tmp/web-api.log 2>&1
"
api_health=""
for _ in $(seq 1 30); do
  api_health="$(
    docker exec "${ADMIN_CONTAINER}" \
      curl --silent --output /dev/null --write-out '%{http_code}' \
      http://127.0.0.1:8100/health 2>/dev/null || true
  )"
  [[ "${api_health}" == "200" ]] && break
  sleep 2
done
if [[ "${api_health}" != "200" ]]; then
  docker exec "${ADMIN_CONTAINER}" tail -40 /tmp/web-api.log >&2 || true
  die "The platform API did not start"
fi
check "the platform API answers" "${api_health}" "200"
# After the API, which creates the probe CA the channel trusts. The image is
# the one compose.yaml pins, so this test covers the proxy that ships.
proxy_image="$(awk '$1 == "image:" && $2 ~ /^caddy:/ { print $2 }' \
  "${PROJECT_DIR}/compose.yaml")"
[[ -n "${proxy_image}" ]] || die "compose.yaml names no caddy image"
docker run -d --name "${PROXY_CONTAINER}" \
  --network "container:${ADMIN_CONTAINER}" \
  -v "${WORK_DIR}/web/Caddyfile:/etc/caddy/Caddyfile:ro" \
  --mount "type=volume,src=prtg-nats-runtime,dst=/etc/caddy/certs,readonly,volume-subpath=web-certs" \
  -e "WEB_FQDN=${ADMIN_CONTAINER}" \
  -e "WEB_BIND_IP=${admin_address}" \
  -e "WEB_HTTPS_PORT=443" \
  -e "PROBE_CHANNEL_PORT=8443" \
  -e "CA_HTTP_PORT=${ca_port}" \
  "${proxy_image}" >/dev/null ||
  die "The proxy could not be started"
# Everything below that talks to the platform goes through the proxy over
# TLS, verified against the installation's CA, as a browser would.
docker exec "${ADMIN_CONTAINER}" touch /tmp/e2e-session
platform_curl() {
  docker exec "${ADMIN_CONTAINER}" \
    curl --silent --show-error --cacert "${RUNTIME_MOUNT}/certs/ca.pem" \
    --cookie /tmp/e2e-session --cookie-jar /tmp/e2e-session "$@"
}
proxy_health=""
for _ in $(seq 1 30); do
  proxy_health="$(
    platform_curl --output /dev/null --write-out '%{http_code}' \
      "https://${ADMIN_CONTAINER}/health" 2>/dev/null || true
  )"
  [[ "${proxy_health}" == "200" ]] && break
  sleep 2
done
if [[ "${proxy_health}" != "200" ]]; then
  docker logs --tail 40 "${PROXY_CONTAINER}" >&2 || true
  die "The proxy did not come up"
fi
check "the proxy serves the API over TLS" "${proxy_health}" "200"
# The probe channel admits nobody without a probe certificate: the handshake
# fails before a request exists, so there is no HTTP status at all.
check "the probe channel refuses a client without a certificate" \
  "$(docker exec "${PROBE_CONTAINER}" \
    curl --silent --insecure --output /dev/null --write-out '%{http_code}' \
    "https://${ADMIN_CONTAINER}:8443/probe/v1/records" 2>/dev/null || true)" \
  "000"
# A throwaway administrator for the read API and the repair job. The value
# is made here and never leaves the test containers.
admin_password="$(openssl rand -hex 16)"
# The first administrator needs the code the host prints, as on a real
# installation; without it the setup has to be refused.
check "setup without the host's code is refused" \
  "$(platform_curl --output /dev/null --write-out '%{http_code}' \
    --header 'Content-Type: application/json' \
    --data "{\"username\": \"e2e-admin\", \"password\": \"${admin_password}\", \"setup_code\": \"WRONG\"}" \
    "https://${ADMIN_CONTAINER}/api/v1/auth/setup" 2>/dev/null || true)" \
  "403"
setup_code="$(docker exec "${ADMIN_CONTAINER}" ./prtg-nats setup-code |
  sed -n 's/^  Setup code: //p')"
check "the host prints a setup code" "$([[ -n "${setup_code}" ]] && echo yes)" "yes"
setup_answer="$(
  platform_curl --write-out '\n%{http_code}' \
    --header 'Content-Type: application/json' \
    --data "{\"username\": \"e2e-admin\", \"password\": \"${admin_password}\", \"setup_code\": \"${setup_code}\"}" \
    "https://${ADMIN_CONTAINER}/api/v1/auth/setup" 2>&1 || true
)"
check "an administrator is set up" "${setup_answer##*$'\n'}" "201"
[[ "${setup_answer##*$'\n'}" == "201" ]] ||
  printf '        answer: %s\n' "${setup_answer}" >&2
check "the session is signed in" \
  "$(platform_curl "https://${ADMIN_CONTAINER}/api/v1/auth/state" |
    docker exec -i "${ADMIN_CONTAINER}" python3 -c '
import json, sys
print(json.load(sys.stdin)["authenticated"])
' 2>&1)" "True"

log "First run: enrollment, package, configuration"
docker exec "${ADMIN_CONTAINER}" \
  expect ./tests/e2e/install.exp "${NATS_USER}" "root@${PROBE_HOSTNAME}" \
  > /tmp/first-run.log 2>&1 ||
  {
    tail -40 /tmp/first-run.log >&2
    die "The first run failed"
  }
first_run="$(cat /tmp/first-run.log)"
check_contains "enrollment performed" "${first_run}" \
  "Enrolled ${NATS_USER}"
check_contains "package installed" "${first_run}" "Setting up prtgmpprobe"
check_contains "configuration rolled out" "${first_run}" \
  "Configuration applied"
check_contains "access key printed" "${first_run}" "Probe Access Key"
check_contains "return channel installed" "${first_run}" \
  "probe.return_channel_installed probe=${NATS_USER}"
check "no terminal warning" \
  "$(grep -c 'Pseudo-terminal' /tmp/first-run.log || true)" "0"

log "State on the probe"
check "the service is active" \
  "$(docker exec "${PROBE_CONTAINER}" \
    systemctl is-active prtg.mpprobe.service 2>&1)" "active"
# The service runs as its own user and has to be able to read the
# configuration; 0600 root:root would make it fail.
config_group="$(
  docker exec "${PROBE_CONTAINER}" \
    stat -c '%G' /etc/paessler/mpprobe/config.yaml 2>&1
)"
service_group="$(
  docker exec "${PROBE_CONTAINER}" \
    awk -F= '/^Group=/ { print $2 }' /lib/systemd/system/prtg.mpprobe.service
)"
check "the configuration belongs to the service group" \
  "${config_group}" "${service_group}"
check "the configuration is readable for the group" \
  "$(docker exec "${PROBE_CONTAINER}" \
    stat -c '%a' /etc/paessler/mpprobe/config.yaml 2>&1)" "640"
check "the configuration is not world-readable" \
  "$(docker exec "${PROBE_CONTAINER}" bash -c \
    'stat -c "%a" /etc/paessler/mpprobe/config.yaml | cut -c3')" "0"

log "NATS connection"
connection_user=""
for _ in $(seq 1 30); do
  connection_user="$(
    docker exec "${ADMIN_CONTAINER}" bash -c '
      curl --fail --silent "http://127.0.0.1:8222/connz?auth=1&state=open" |
        python3 -c "
import sys, json
data = json.load(sys.stdin)
for connection in data[\"connections\"]:
    print(connection.get(\"authorized_user\", \"\"))
"' 2>/dev/null | grep -F "${NATS_USER}" || true
  )"
  [[ -n "${connection_user}" ]] && break
  sleep 2
done
check "the probe is signed in to NATS" "${connection_user}" "${NATS_USER}"

log "Probe identity"
first_key="$(
  docker exec "${ADMIN_CONTAINER}" bash -c \
    "grep '^ACCESS_KEY=' ${RUNTIME_MOUNT}/probes/${NATS_USER}.env | cut -d= -f2-"
)"
first_id="$(
  docker exec "${ADMIN_CONTAINER}" bash -c \
    "grep '^PROBE_ID=' ${RUNTIME_MOUNT}/probes/${NATS_USER}.env | cut -d= -f2-"
)"
[[ -n "${first_key}" ]] || die "No access key in the inventory"
printf '  Access Key: %s\n' "${first_key}"

log "Second run without a bootstrap target"
second_run="$(
  docker exec "${ADMIN_CONTAINER}" \
    ./prtg-nats install-mpp --nats-user "${NATS_USER}" 2>&1
)"
check_contains "key access is checked first" "${second_run}" \
  "Checking the restricted management access"
check_contains "no bootstrap needed" "${second_run}" \
  "no bootstrap login is required"
check_contains "configuration rolled out again" "${second_run}" \
  "Configuration applied"
check "access key unchanged" \
  "$(docker exec "${ADMIN_CONTAINER}" bash -c \
    "grep '^ACCESS_KEY=' ${RUNTIME_MOUNT}/probes/${NATS_USER}.env | cut -d= -f2-")" \
  "${first_key}"
check "probe id unchanged" \
  "$(docker exec "${ADMIN_CONTAINER}" bash -c \
    "grep '^PROBE_ID=' ${RUNTIME_MOUNT}/probes/${NATS_USER}.env | cut -d= -f2-")" \
  "${first_id}"

log "Helper update"
# The one request that replaces the helper while it is running. A sandbox
# cannot show whether that works: the rename, the signature check against the
# key the enrolment installed, and the probe still answering afterwards all
# need a real probe with a real sshd in front of it.
check "the signing key reached the probe" \
  "$(docker exec "${PROBE_CONTAINER}" \
    test -f /etc/prtg-nats/helper-signing.pub && printf 'yes')" "yes"
helper_before="$(
  docker exec "${PROBE_CONTAINER}" \
    sha256sum /usr/local/sbin/prtg-nats-probe-helper | cut -d' ' -f1
)"
# Changed on the probe, so the update has something to overwrite and the
# checksum afterwards proves it did.
docker exec "${PROBE_CONTAINER}" \
  bash -c "printf '\n# scribble\n' >> /usr/local/sbin/prtg-nats-probe-helper"
check "the probe now carries a different helper" \
  "$(docker exec "${PROBE_CONTAINER}" \
    sha256sum /usr/local/sbin/prtg-nats-probe-helper |
    cut -d' ' -f1 | grep -c "${helper_before}")" "0"

update_output="$(
  docker exec "${ADMIN_CONTAINER}" \
    ./prtg-nats probe helper-update "${NATS_USER}" 2>&1
)"
check_contains "the update was accepted" "${update_output}" "OK helper-updated"
# The probe has its certificate from the enrollment; the update keeps it and
# only rewrites the service, as the helper update job does.
check_contains "the update keeps the return channel certificate" \
  "${update_output}" "probe.return_channel_present probe=${NATS_USER}"
check "the helper is back to the one the platform ships" \
  "$(docker exec "${PROBE_CONTAINER}" \
    sha256sum /usr/local/sbin/prtg-nats-probe-helper | cut -d' ' -f1)" \
  "${helper_before}"
check "the probe still answers over the channel" \
  "$(docker exec "${ADMIN_CONTAINER}" bash -c \
    "./prtg-nats probe show ${NATS_USER} | grep -c '^  helper_version='")" "1"

# The signature is what makes this safe, so a forged one has to bounce.
forged_output="$(
  docker exec "${ADMIN_CONTAINER}" bash -c "
    openssl ecparam -name prime256v1 -genkey -noout -out /tmp/forged.pem
    signature=\$(
      openssl dgst -sha256 -sign /tmp/forged.pem \
        libexec/prtg-nats-probe-helper | openssl base64 -A
    )
    {
      printf 'helper-update\t%s\n' \"\${signature}\"
      cat libexec/prtg-nats-probe-helper
    } | ssh -T -i ${RUNTIME_MOUNT}/private/ssh/prtg-nats-mpp-admin \
      -o BatchMode=yes -o StrictHostKeyChecking=yes \
      -o UserKnownHostsFile=${RUNTIME_MOUNT}/private/ssh/known_hosts \
      prtg-nats-admin@${PROBE_HOSTNAME} 2>&1 || true
  "
)"
check_contains "a foreign signature is refused" "${forged_output}" \
  "does not match this probe's signing key"
check "the refused update left the helper alone" \
  "$(docker exec "${PROBE_CONTAINER}" \
    sha256sum /usr/local/sbin/prtg-nats-probe-helper | cut -d' ' -f1)" \
  "${helper_before}"

log "Return channel"
# The first look at the channel under a real systemd: the unit's sandboxing
# (ProtectSystem=strict, PrivateDevices and the rest) is only accepted or
# refused by a service manager that actually builds the namespaces.
RETURN_CHANNEL_DIR="/etc/prtg-nats/return-channel"
RETURN_CHANNEL_UNIT="prtg-nats-return-channel"
check "the probe holds its channel certificate" \
  "$(docker exec "${PROBE_CONTAINER}" \
    test -s "${RETURN_CHANNEL_DIR}/cert.pem" && printf 'yes')" "yes"
check "the certificate names the probe" \
  "$(docker exec "${PROBE_CONTAINER}" \
    openssl x509 -in "${RETURN_CHANNEL_DIR}/cert.pem" -noout -subject \
    -nameopt RFC2253 2>&1)" "subject=CN=${NATS_USER}"
check "the key stays root-only" \
  "$(docker exec "${PROBE_CONTAINER}" \
    stat -c '%a %U' "${RETURN_CHANNEL_DIR}/key.pem" 2>&1)" "600 root"
check "the channel points at the proxy" \
  "$(docker exec "${PROBE_CONTAINER}" \
    grep '^PLATFORM_URL=' "${RETURN_CHANNEL_DIR}/channel.env" 2>&1)" \
  "PLATFORM_URL=https://${ADMIN_CONTAINER}:8443"
check "the channel knows the interface address for links to a run" \
  "$(docker exec "${PROBE_CONTAINER}" \
    grep '^WEB_URL=' "${RETURN_CHANNEL_DIR}/channel.env" 2>&1)" \
  "WEB_URL=https://${ADMIN_CONTAINER}"
check "and the buffer size the platform sets" \
  "$(docker exec "${PROBE_CONTAINER}" \
    grep '^BUFFER_LIMIT_BYTES=' "${RETURN_CHANNEL_DIR}/channel.env" 2>&1)" \
  "BUFFER_LIMIT_BYTES=20971520"

channel_state() {
  docker exec "${PROBE_CONTAINER}" \
    systemctl is-active "${RETURN_CHANNEL_UNIT}.service" 2>/dev/null || true
}
wait_for_channel() {
  for _ in $(seq 1 15); do
    [[ "$(channel_state)" == "active" ]] && return 0
    sleep 2
  done
  return 1
}
wait_for_channel || true
if [[ "$(channel_state)" != "active" ]]; then
  docker exec "${PROBE_CONTAINER}" \
    journalctl -u "${RETURN_CHANNEL_UNIT}.service" --no-pager -n 30 >&2 || true
fi
check "the channel service runs under its sandbox" "$(channel_state)" "active"
check "the local socket is open" \
  "$(docker exec "${PROBE_CONTAINER}" \
    systemctl is-active "${RETURN_CHANNEL_UNIT}.socket" 2>&1)" "active"
check "the sandbox is the one the helper wrote" \
  "$(docker exec "${PROBE_CONTAINER}" \
    systemctl show -p NoNewPrivileges -p ProtectSystem -p PrivateDevices \
    --value "${RETURN_CHANNEL_UNIT}.service" 2>&1 | paste -sd, -)" \
  "yes,strict,yes"

# There is no radio in the container, so the run itself cannot happen. What
# can is everything after it: the wlan-auth daemon's own code builds the
# record for a failed sign-in, redacts it and hands it to the socket, exactly
# as report_run() does after a real measurement. The password below is a test
# value; it must not survive into the stored record.
docker cp "${PROJECT_DIR}/sensors/wlan-auth/privileged/prtg-sensor-wlan-auth" \
  "${PROBE_CONTAINER}:/root/prtg-sensor-wlan-auth" >/dev/null
feed_failed_run() {
  docker exec -i "${PROBE_CONTAINER}" python3 - <<'PYEOF'
import importlib.machinery
import importlib.util

loader = importlib.machinery.SourceFileLoader(
    "wlan_auth_daemon", "/root/prtg-sensor-wlan-auth")
spec = importlib.util.spec_from_loader(loader.name, loader)
daemon = importlib.util.module_from_spec(spec)
loader.exec_module(daemon)

job = {
    "interface": "wlan0",
    "ssid": "e2e-network",
    "auth": "peap",
    "identity": "e2e-user",
    "password": "e2e-not-a-secret-7f3a",
    "stage": "auth",
}
log = daemon.RunLog()
log.event("e2e: association skipped, no radio in this container")
log.supplicant([(log.started, "CTRL-EVENT-EAP-FAILURE EAP authentication failed"),
                (log.started, "identity=e2e-user password=e2e-not-a-secret-7f3a")])
result = {
    "result": "failed",
    "code": "auth-failed-eap",
    "message": "802.1X authentication rejected for e2e-user",
    "timings": {"assoc_ms": 12, "auth_ms": 840, "total_ms": 860},
    "details": {"ssid": "e2e-network", "mac": "02:00:00:00:00:01"},
}
daemon.report_run(job, result, log)
# The ID, then the full link the sensor script would put in its message;
# nothing at all when the service did not take the record.
print(" ".join(part for part in (result.get("record_id"),
                                 result.get("record_link")) if part))
PYEOF
}
# Polls the read API, through the proxy, until the record is there.
record_via_api() {
  local record_id="$1"

  for _ in $(seq 1 30); do
    if platform_curl --fail \
      "https://${ADMIN_CONTAINER}/api/v1/sensor-logs/${record_id}" \
      2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  return 1
}
json_field() {
  docker exec -i "${ADMIN_CONTAINER}" python3 -c '
import json, sys
value = json.load(sys.stdin)
for key in sys.argv[1].split("."):
    value = value[int(key)] if isinstance(value, list) else value.get(key)
print(value if value is not None else "")
' "$1" 2>/dev/null || true
}

probe_id="$(
  platform_curl "https://${ADMIN_CONTAINER}/api/v1/probes" |
    docker exec -i "${ADMIN_CONTAINER}" python3 -c '
import json, sys
for probe in json.load(sys.stdin):
    if probe["nats_username"] == sys.argv[1]:
        print(probe["id"])
' "${NATS_USER}" 2>/dev/null || true
)"
[[ -n "${probe_id}" ]] || die "The platform does not list ${NATS_USER}"
# The service sends a heartbeat as soon as it starts, so the platform sees
# the channel before any sensor has written a record.
heartbeat=""
for _ in $(seq 1 30); do
  heartbeat="$(
    platform_curl "https://${ADMIN_CONTAINER}/api/v1/probes/${probe_id}" |
      json_field return_channel.last_contact_at
  )"
  [[ -n "${heartbeat}" ]] && break
  sleep 2
done
check "the heartbeat reaches the platform before any record" \
  "$([[ -n "${heartbeat}" ]] && printf 'yes')" "yes"

first_answer="$(feed_failed_run)"
first_record="${first_answer%% *}"
check "the service took the record" \
  "$([[ "${first_record}" =~ ^[0-9a-f-]{36}$ ]] && printf 'yes')" "yes"
check "the run carries the full link to its record" \
  "${first_answer#* }" "https://${ADMIN_CONTAINER}/sensor-logs/${first_record}"
first_detail="$(record_via_api "${first_record}" || true)"
check "the record arrived through the read API" \
  "$(printf '%s' "${first_detail}" | json_field id)" "${first_record}"
check "the platform took the probe from the certificate" \
  "$(printf '%s' "${first_detail}" | json_field probe)" "${NATS_USER}"
check "the record is a failed run" \
  "$(printf '%s' "${first_detail}" | json_field result)" "error"
check "the record carries the network" \
  "$(printf '%s' "${first_detail}" | json_field body.ssid)" "e2e-network"
check "the list shows the record" \
  "$(platform_curl \
    "https://${ADMIN_CONTAINER}/api/v1/sensor-logs?probe=${NATS_USER}&sensor=wlan-auth" |
    json_field items.0.id)" "${first_record}"
stored="$(
  docker exec "${ADMIN_CONTAINER}" bash -c \
    "cat ${RUNTIME_MOUNT}/sensor-logs/${NATS_USER}/wlan-auth/*.jsonl 2>/dev/null"
)"
check_contains "the record is stored under runtime/sensor-logs" \
  "${stored}" "${first_record}"
check "the password did not reach the platform" \
  "$(printf '%s' "${stored}" | grep -c 'e2e-not-a-secret-7f3a' || true)" "0"

# No measurement helper is deployed yet. Its failed invocation must reach
# the same authenticated channel from the unprivileged MPP account.
docker cp "${PROJECT_DIR}/sensors/link-quality/script/link-quality.py" \
  "${PROBE_CONTAINER}:/tmp/link-quality.py" >/dev/null
service_user="$(docker exec "${PROBE_CONTAINER}" \
  systemctl show prtg.mpprobe.service -p User --value)"
check "the sensor runs without root" \
  "$(docker exec -u "${service_user}" "${PROBE_CONTAINER}" id -u | grep -vc '^0$')" "1"
printf '%s\n' '--target 192.0.2.1' | docker exec -i -u "${service_user}" \
  "${PROBE_CONTAINER}" python3 /tmp/link-quality.py >/dev/null
for _ in $(seq 1 30); do
  link_run="$(platform_curl \
    "https://${ADMIN_CONTAINER}/api/v1/sensor-logs?probe=${NATS_USER}&sensor=link-quality" |
    json_field items.0.id)"
  [[ -n "${link_run}" ]] && break
  sleep 1
done
check "the MPP user's failed run reached the hub" \
  "$(record_via_api "${link_run}" | json_field body.failure_stage)" "helper"

# Broken on the probe the way an operator or a reinstall might leave it: the
# service and its socket stopped, the certificate gone. The repair job decides
# from what the probe reports, issues a new certificate and restarts both.
docker exec "${PROBE_CONTAINER}" bash -c "
  systemctl stop ${RETURN_CHANNEL_UNIT}.socket ${RETURN_CHANNEL_UNIT}.service
  rm -f ${RETURN_CHANNEL_DIR}/cert.pem
"
check "a broken channel takes no records" "$(feed_failed_run)" ""
repair_job="$(
  platform_curl --request POST \
    "https://${ADMIN_CONTAINER}/api/v1/probes/${probe_id}/return-channel/repair" |
    json_field job_id
)"
[[ -n "${repair_job}" ]] || die "The repair job was not accepted"
repair_status=""
for _ in $(seq 1 60); do
  repair_status="$(
    platform_curl "https://${ADMIN_CONTAINER}/api/v1/jobs/${repair_job}" |
      json_field status
  )"
  [[ "${repair_status}" =~ ^(queued|running)$ ]] || break
  sleep 2
done
check "the repair job succeeded" "${repair_status}" "successful"
check "the repair issued a new certificate" \
  "$(docker exec "${PROBE_CONTAINER}" \
    test -s "${RETURN_CHANNEL_DIR}/cert.pem" && printf 'yes')" "yes"
wait_for_channel || true
check "the repaired service runs" "$(channel_state)" "active"
second_answer="$(feed_failed_run)"
second_record="${second_answer%% *}"
check "the repaired channel takes records again" \
  "$([[ "${second_record}" =~ ^[0-9a-f-]{36}$ ]] && printf 'yes')" "yes"
check "and delivers them" \
  "$(record_via_api "${second_record}" | json_field id)" "${second_record}"

log "Fleet overview"
# The overview reports findings through the exit code. Under "set -e" a
# plain assignment would end the test right here, hence if/else.
if overview_output="$(
  docker exec "${ADMIN_CONTAINER}" ./prtg-nats probe status --all 2>&1
)"; then
  overview_status=0
else
  overview_status="$?"
fi
printf '%s\n' "${overview_output}" | sed 's/^/  /'
check "the overview reports no findings" "${overview_status}" "0"
check_contains "the probe is in the overview" "${overview_output}" \
  "${NATS_USER}"
check_contains "the service is reported active" "${overview_output}" "active"
check_contains "the CA matches the runtime CA" "${overview_output}" "ok"
check_contains "the NATS connection is detected" "${overview_output}" "connected"

overview_json="$(
  docker exec "${ADMIN_CONTAINER}" \
    ./prtg-nats probe status --all --format json 2>/dev/null
)"
check "the JSON is valid and reports no problems" \
  "$(printf '%s' "${overview_json}" |
    docker exec -i "${ADMIN_CONTAINER}" python3 -c '
import sys, json
data = json.load(sys.stdin)
print(data["problems"], len(data["probes"]))
' 2>/dev/null)" "0 1"

# An unreachable probe must not block the overview; it has to appear
# as a finding.
docker stop "${PROBE_CONTAINER}" >/dev/null
if offline_output="$(
  docker exec "${ADMIN_CONTAINER}" ./prtg-nats probe status --all 2>&1
)"; then
  offline_status=0
else
  offline_status="$?"
fi
check "a powered-off probe reports a finding" "${offline_status}" "1"
check_contains "the powered-off probe is named" "${offline_output}" \
  "unreachable"
docker start "${PROBE_CONTAINER}" >/dev/null
for _ in $(seq 1 30); do
  docker exec "${PROBE_CONTAINER}" \
    systemctl is-active prtg.mpprobe.service >/dev/null 2>&1 && break
  sleep 2
done
# Enabled, not only started: a probe that reboots keeps delivering.
wait_for_channel || true
check "the return channel is back after the restart" "$(channel_state)" "active"

log "Password rotation"
# A failed rotation should appear as FAIL with its output, not abort
# the script through set -e and swallow the error message.
if rotation_output="$(
  docker exec "${ADMIN_CONTAINER}" \
    ./prtg-nats user rotate "${NATS_USER}" 2>&1
)"; then
  :
else
  printf '  Rotation output:\n%s\n' "${rotation_output}" >&2
fi
check_contains "rotation completed" "${rotation_output}" "OK committed"
reconnected=""
for _ in $(seq 1 30); do
  reconnected="$(
    docker exec "${ADMIN_CONTAINER}" bash -c '
      curl --fail --silent "http://127.0.0.1:8222/connz?auth=1&state=open" |
        python3 -c "
import sys, json
data = json.load(sys.stdin)
for connection in data[\"connections\"]:
    print(connection.get(\"authorized_user\", \"\"))
"' 2>/dev/null | grep -F "${NATS_USER}" || true
  )"
  [[ -n "${reconnected}" ]] && break
  sleep 2
done
check "the probe reconnected after the rotation" "${reconnected}" "${NATS_USER}"

log "prtgmpprobe 4.x for a new probe"
# One request line to the probe helper over the restricted management access,
# the way the platform sends it. The second argument is the input that
# follows the line: the CA a 4.x probe trusts, or the word system.
helper_request() {
  docker exec -i "${ADMIN_CONTAINER}" \
    ssh -T -i "${RUNTIME_MOUNT}/private/ssh/prtg-nats-mpp-admin" \
    -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile="${RUNTIME_MOUNT}/private/ssh/known_hosts" \
    "prtg-nats-admin@${PROBE_HOSTNAME}" 2>&1 \
    < <(printf '%s\n' "$1"; printf '%s\n' "$2") || true
}

mpp4_readiness() {
  platform_curl "https://${ADMIN_CONTAINER}/api/v1/probes/enrollment/mpp4" |
    docker exec -i "${ADMIN_CONTAINER}" python3 -c '
import json, sys
answer = json.load(sys.stdin)
print(answer["adapter"], answer["recommended_major"])
' 2>&1
}

# This environment names a core: setup insists on PRTG_CORE_IP, and the .env
# above sets 127.0.0.1, where no probe adapter listens. A core address alone
# is not enough to offer 4.x as the default - the adapter has to answer.
check "4.x is not the default while the core's adapter does not answer" \
  "$(mpp4_readiness)" "unreachable 3"

# Without a PRTG core there is nothing a 4.x probe could dial: the wizard
# says so, and the API refuses the invitation instead of handing out a
# command that fails on the probe. The API reads the site settings from .env
# on every request, so the core is taken away for these two checks only and
# put back before anything else runs.
docker exec "${ADMIN_CONTAINER}" bash -c "
  cp -p ${WORK_DIR}/.env ${WORK_DIR}/.env.with-core &&
  sed -i '/^PRTG_CORE_IP=/d' ${WORK_DIR}/.env
" || die "The PRTG core address could not be taken out of .env"
check "the wizard learns that 4.x needs a PRTG core" \
  "$(mpp4_readiness)" "not_configured 3"
check "a 4.x invitation without a PRTG core is refused" \
  "$(platform_curl --output /dev/null --write-out '%{http_code}' \
    --header 'Content-Type: application/json' \
    --data '{"nats_username": "mpp-e2e-four", "mpp_major": 4}' \
    "https://${ADMIN_CONTAINER}/api/v1/probes/enrollment/tokens" 2>/dev/null || true)" \
  "409"
docker exec "${ADMIN_CONTAINER}" \
  mv "${WORK_DIR}/.env.with-core" "${WORK_DIR}/.env" ||
  die "The PRTG core address could not be put back into .env"
check "the core is back for what follows" \
  "$(mpp4_readiness)" "unreachable 3"

# A host that already runs a 3.x probe is never provisioned afresh: PRTG would
# get a second probe and the first would be orphaned with its history.
check_contains "the helper refuses to provision 4.x over a 3.x probe" \
  "$(helper_request "$(printf 'mpp-provision\t192.0.2.20\t-\te2e-four\tcheck')" system)" \
  "already runs prtgmpprobe"
check_contains "a fourth argument is refused for every other request" \
  "$(helper_request "$(printf 'status\ta\tb\tc\td')" "")" \
  "takes at most three arguments"

# The rest needs a PRTG core with a probe adapter (PRTG 26.3.125 or later)
# that this probe container reaches on UDP or TCP 23563. None is part of the
# test environment, so it runs only where one is named:
#
#   PRTG_E2E_CORE_ADDRESS      address the probe dials
#   PRTG_E2E_CORE_SERVER_NAME  name in the adapter certificate (optional)
#   PRTG_E2E_CORE_CA_FILE      CA of that certificate (optional; else system)
#
# It replaces the 3.x package on the probe with a 4.x one, as an enrolment for
# 4.x would install it; the retirement below then removes that.
if [[ -n "${PRTG_E2E_CORE_ADDRESS:-}" ]]; then
  core_trust="system"
  if [[ -n "${PRTG_E2E_CORE_CA_FILE:-}" ]]; then
    core_trust="$(cat "${PRTG_E2E_CORE_CA_FILE}")"
  fi
  core_request="$(printf 'mpp-provision\t%s\t%s\te2e-four' \
    "${PRTG_E2E_CORE_ADDRESS}" "${PRTG_E2E_CORE_SERVER_NAME:--}")"
  docker exec "${PROBE_CONTAINER}" bash -c '
    systemctl stop prtg.mpprobe.service || true
    DEBIAN_FRONTEND=noninteractive apt-get purge -y prtgmpprobe >/dev/null
    rm -rf /etc/paessler/mpprobe
  ' >/dev/null 2>&1 || die "The 3.x package could not be removed"

  provision_check="$(helper_request "${core_request}"$'\tcheck' "${core_trust}")"
  check_contains "the throwaway check reaches the core" \
    "${provision_check}" "OK mpp-provision-checked"
  check "and installs nothing" \
    "$(docker exec "${PROBE_CONTAINER}" \
      dpkg-query -W -f '${db:Status-Status}' prtgmpprobe 2>/dev/null || true)" \
    ""

  provision_output="$(helper_request "${core_request}" "${core_trust}")"
  check_contains "the probe is provisioned on 4.x" \
    "${provision_output}" "OK mpp-provisioned"
  check "it hands back an access token for PRTG" \
    "$(grep -cE '^access_token=[0-9a-f-]{36}:' <<<"${provision_output}")" "1"
  check "the 4.x package is installed" \
    "$(docker exec "${PROBE_CONTAINER}" \
      dpkg-query -W -f '${Version}' prtgmpprobe 2>/dev/null | cut -c1)" "4"
  check "the 4.x configuration is in place" \
    "$(docker exec "${PROBE_CONTAINER}" \
      test -s /etc/paessler/mpprobe/prtg-probe.toml && printf 'yes')" "yes"
  check "the service is active" \
    "$(docker exec "${PROBE_CONTAINER}" \
      systemctl is-active prtg.mpprobe.service 2>&1)" "active"
  check_contains "a repeated request reports the probe as it is" \
    "$(helper_request "${core_request}" "${core_trust}")" \
    "state=current"
else
  printf '  skipped (no PRTG core: set PRTG_E2E_CORE_ADDRESS to provision 4.x)\n'
fi

# Deliberately last: this takes the probe apart, so nothing can run after it.
# It is also the only place the uninstall meets a real package manager - a
# mocked apt would test the mock, not the removal.
log "Retirement"
retirement_output="$(
  docker exec "${ADMIN_CONTAINER}" \
    ./prtg-nats probe unenroll "${NATS_USER}" \
    --remove-sensors --uninstall-mpp --remove-access 2>&1
)" || printf '  Retirement output:\n%s\n' "${retirement_output}" >&2
check_contains "the retirement completed" \
  "${retirement_output}" "Removed probe enrollment"
check "the package is gone" \
  "$(
    docker exec "${PROBE_CONTAINER}" \
      dpkg-query -W -f '${db:Status-Status}' prtgmpprobe 2>/dev/null || true
  )" \
  ""
check "the configuration and the CA are gone" \
  "$(
    docker exec "${PROBE_CONTAINER}" \
      bash -c 'test -e /etc/paessler/mpprobe && echo present || echo absent'
  )" \
  "absent"
check "the package source is gone" \
  "$(
    docker exec "${PROBE_CONTAINER}" \
      bash -c 'test -e /etc/apt/sources.list.d/paessler.sources &&
        echo present || echo absent'
  )" \
  "absent"
check "the management access is gone" \
  "$(
    docker exec "${PROBE_CONTAINER}" \
      bash -c 'test -e /etc/sudoers.d/prtg-nats-admin && echo present || echo absent'
  )" \
  "absent"
check "the return channel is gone" \
  "$(
    docker exec "${PROBE_CONTAINER}" bash -c "
      if test -e ${RETURN_CHANNEL_DIR} ||
        systemctl cat ${RETURN_CHANNEL_UNIT}.service >/dev/null 2>&1; then
        echo present
      else
        echo absent
      fi"
  )" \
  "absent"
check "the inventory entry is gone" \
  "$(
    docker exec "${ADMIN_CONTAINER}" \
      bash -c "test -e ${RUNTIME_MOUNT}/probes/${NATS_USER}.env && echo present || echo absent"
  )" \
  "absent"
# The account goes with the probe, as on the platform: the enrollment created
# it, and the shared account init made keeps NATS from being left without
# one. This used to read "survives" - the deletion never ran from the shell,
# because manage-probes.sh could not reach app.ops outside the API container.
check_contains "the retirement says the account went" \
  "${retirement_output}" "Removed the NATS account ${NATS_USER}"
check "the NATS account is gone" \
  "$(
    docker exec "${ADMIN_CONTAINER}" \
      bash -c "test -e ${RUNTIME_MOUNT}/credentials/${NATS_USER}.env && echo present || echo absent"
  )" \
  "absent"

log "Result"
printf '  passed: %s\n' "${passed}"
printf '  failed: %s\n' "${failed}"
[[ "${failed}" -eq 0 ]]
