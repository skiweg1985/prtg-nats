#!/usr/bin/env bash

# Exercise the dispatcher without a Docker daemon, site settings or a venv.
# Leave a plausible legacy database in the checkout to catch unsafe fallbacks.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
fixture="$(mktemp -d)"
trap 'rm -rf -- "${fixture}"' EXIT
mkdir -p "${fixture}"/{bin,libexec,runtime}
cp prtg-nats "${fixture}/"
cp libexec/{ops,runtime-dir}.sh "${fixture}/libexec/"
cd "${fixture}"
printf 'stale\n' > runtime/web.db
export PATH="${fixture}/bin:${PATH}"
unset PRTG_NATS_RUNTIME_DIR PRTG_NATS_RUNTIME_VOLUME
unset STATE MISSING DRIVER EXPECTED_VOLUME MOUNTED_VOLUME MOUNTED_PATH
unset OPS_STATUS LOCAL_BACKEND API_RUNTIME
export CONTAINER_ID IMAGE_ID
CONTAINER_ID="$(printf '%064d' 1)"
IMAGE_ID="sha256:$(printf '%064d' 2)"
export TARGET=/srv/prtg-nats/runtime
export SUDO_USER=operator
export MOUNTPOINT='/daemon only/volumes/runtime/_data'

cat > bin/docker <<'STUB'
#!/usr/bin/env bash
set -Eeuo pipefail
case "$1 $2" in
  'volume inspect')
    [[ "${!#}" == "${EXPECTED_VOLUME:-prtg-nats-runtime}" && "$4" == *'.Mountpoint'* ]] || exit 90
    [[ "${MISSING:-}" != volume ]] || exit 1
    printf '%s:%s\n' "${DRIVER:-local}" "${MOUNTPOINT}"
    ;;
  'container inspect')
    [[ "${!#}" == prtg-nats-web-api && "$4" == *'.Image'* && "$4" == *'.Mounts'* ]] || exit 91
    [[ "${MISSING:-}" != container ]] || exit 1
    printf '%s %s %s web-api %s %s %s\n' \
      "${CONTAINER_ID}" "${IMAGE_ID}" "${STATE:-exited}" "${API_RUNTIME:-true}" \
      "${MOUNTED_VOLUME:-prtg-nats-runtime}" "${MOUNTED_PATH:-${MOUNTPOINT}}"
    ;;
  'run '*|'exec '*)
    printf '%s\n' "$@" >> calls
    printf 'operation output\n'
    exit "${OPS_STATUS:-0}"
    ;;
  *) printf 'unexpected docker %s\n' "$*" >> calls; exit 92 ;;
esac
STUB
cat > bin/python3 <<'STUB'
#!/usr/bin/env bash
set -Eeuo pipefail
if [[ "$1" == -c ]]; then
  [[ -n "${PRTG_NATS_RUNTIME_DIR:-}" ]] || echo 'unexpected host probe' >> calls
  [[ "${LOCAL_BACKEND:-}" == yes ]]
else
  [[ -z "${prtg_nats_web_database_url:-}" ]] || exit 98
  printf 'local\n%s\n%s\n' "${PRTG_NATS_WEB_RUNTIME_DIR}" "${PRTG_NATS_WEB_DATABASE_URL}" >> calls
  printf '%s\n' "$@" >> calls
fi
STUB
chmod +x bin/{docker,python3}

recover() {
  local expected="$1" status=0
  shift
  : > calls
  ./prtg-nats reset-admin-password "$@" > stdout 2> stderr || status=$?
  if [[ "${status}" != "${expected}" || -e .env ]]; then
    printf 'Expected status %s without .env; got %s.\n' "${expected}" "${status}" >&2
    cat stderr calls >&2
    exit 1
  fi
}

# Compare one argument per line. This catches word splitting and any extra
# access such as --volumes-from, the Docker socket or a checkout bind mount.
recover 0 'Web Admin'
diff -u <(printf '%s\n' run --rm --pull=never --network none --log-driver none \
  --no-healthcheck --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp \
  --env PRTG_RECOVERY_MODE=offline --env SUDO_USER=operator \
  --mount "type=bind,src=${MOUNTPOINT},dst=${TARGET},bind-recursive=disabled" \
  --env "PRTG_NATS_WEB_RUNTIME_DIR=${TARGET}" --env PRTG_NATS_WEB_DATABASE_URL= \
  --entrypoint python "${IMAGE_ID}" -m app.ops reset-admin-password 'Web Admin') calls
grep -qx 'operation output' stdout
printf '  ok    stopped API: installed image, runtime only, no site settings or host backend\n'

STATE=running OPS_STATUS=2 recover 2
diff -u <(printf '%s\n' exec --env PRTG_RECOVERY_MODE=online --env SUDO_USER=operator \
  "${CONTAINER_ID}" python -m app.ops reset-admin-password) calls
printf '  ok    running API: verified container, list without username, exit status preserved\n'

EXPECTED_VOLUME=restored MOUNTED_VOLUME=restored PRTG_NATS_RUNTIME_VOLUME=restored \
  OPS_STATUS=17 recover 17 admin
[[ "$(grep -cxE 'run|exec' calls)" == 1 ]]
printf '  ok    matching volume override: failure propagated without a second attempt\n'

refuse() {
  recover 1 admin
  [[ ! -s calls && ! -s stdout && -s stderr ]] || { cat calls stderr >&2; exit 1; }
  printf '  ok    refused %s before running any backend\n' "$1"
}

MISSING=volume refuse 'missing volume despite stale checkout'
MISSING=container refuse 'missing API container'
IMAGE_ID=web-api:latest refuse 'mutable image tag'
DRIVER=other refuse 'volume requiring driver options'
MOUNTED_PATH=/somewhere/else refuse 'wrong mountpoint'
API_RUNTIME=false refuse 'custom runtime location'
API_RUNTIME='true custom-db' refuse 'custom database location'
STATE=running MOUNTED_VOLUME=foreign refuse 'running API with another volume'
STATE=running PRTG_NATS_RUNTIME_VOLUME=restored EXPECTED_VOLUME=restored \
  refuse 'volume override that does not match the API'

mkdir 'explicit runtime'
STATE=running PRTG_NATS_RUNTIME_DIR="${fixture}/explicit runtime" \
  refuse 'explicit directory without a local backend'
STATE=running PRTG_NATS_RUNTIME_DIR="${fixture}/explicit runtime" LOCAL_BACKEND=yes \
  PRTG_NATS_WEB_DATABASE_URL=unexpected prtg_nats_web_database_url=other recover 0 admin
diff -u <(printf '%s\n' local "${fixture}/explicit runtime" '' -m app.ops reset-admin-password admin) calls
printf '  ok    explicit directory: local backend only, even when the API is running\n'
