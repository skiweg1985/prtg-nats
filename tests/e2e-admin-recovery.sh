#!/usr/bin/env bash
# Pass the API image built from this checkout. Only the test container sees
# the API listener; no host ports, site settings or Docker socket are needed.
set -Eeuo pipefail
PROJECT_DIR="$(cd -- "$(dirname -- "$0")/.." && pwd)"
LIBEXEC_DIR="${PROJECT_DIR}/libexec"
# shellcheck source=libexec/ops.sh
source "${LIBEXEC_DIR}/ops.sh"
image="${1:?Usage: tests/e2e-admin-recovery.sh API_IMAGE}"
unset PRTG_NATS_RUNTIME_DIR
API_CONTAINER="prtg-nats-recovery-test-$$-${RANDOM}"
PRTG_NATS_RUNTIME_VOLUME="${API_CONTAINER}-runtime"
docker volume create "${PRTG_NATS_RUNTIME_VOLUME}" >/dev/null
cleanup() {
  if [[ -n "${id:-}" ]]; then docker rm -f "${id}" >/dev/null; fi
  docker volume rm "${PRTG_NATS_RUNTIME_VOLUME}" >/dev/null
}
trap cleanup EXIT
id="$(docker run -d --name "${API_CONTAINER}" --network none --pull=never \
  --label com.docker.compose.project=prtg-nats --label com.docker.compose.service=web-api \
  --mount "type=volume,source=${PRTG_NATS_RUNTIME_VOLUME},target=/srv/prtg-nats/runtime" \
  -e PRTG_NATS_WEB_SESSION_COOKIE_SECURE=false "${image}")"

wait_api() {
  docker exec "${id}" python -c '
import time, urllib.request
for _ in range(60):
    try:
        urllib.request.urlopen("http://127.0.0.1:8100/health", timeout=1).close()
        break
    except OSError:
        time.sleep(0.5)
else:
    raise SystemExit("API did not start")'
}

wait_api
for mode in online offline; do
  if [[ "${mode}" == offline ]]; then docker stop "${id}" >/dev/null; fi
  result="$(run_ops reset-admin-password admin)"
  if [[ "${mode}" == offline ]]; then
    docker start "${id}" >/dev/null
    wait_api
  fi
  # Carry the generated password on stdin. The first login leaves its cookie
  # in this disposable container for the second reset to invalidate.
  printf '%s\n' "${result}" | docker exec -i "${id}" python -c '
import httpx, json, pathlib, re, secrets, sys
password, = re.findall(r"One-time password: (\S+)", sys.stdin.read())
cookie = pathlib.Path("/tmp/previous-session.json")
with httpx.Client(base_url="http://127.0.0.1:8100/api/v1/") as client:
    if cookie.exists():
        client.cookies.update(json.loads(cookie.read_text()))
        assert not client.get("auth/state").json()["authenticated"]
        client.cookies.clear()
    reply = client.post("auth/login", json={"username":"admin", "password":password})
    assert reply.raise_for_status().json()["principal"]["must_change_password"], "password change not enforced"
    assert client.get("auth/state").json()["authenticated"]
    client.post("auth/change-password", json={
        "current_password": password, "new_password": secrets.token_urlsafe(24)
    }).raise_for_status()
    state = client.get("auth/state").raise_for_status().json()
    assert state["authenticated"] and not state["principal"]["must_change_password"]
    cookie.write_text(json.dumps(dict(client.cookies)))'
  printf '  ok    %s administrator recovery\n' "${mode}"
done
