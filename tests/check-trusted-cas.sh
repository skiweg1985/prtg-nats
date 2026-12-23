#!/usr/bin/env bash

# Runs the trusted-ca-apply request of the probe helper against the real
# certificate store of every distribution family a probe can have.
#
# The store tools differ in what they clean up, what they report and which
# files they write, so a stand-in would only prove that the stand-in works.
# Each distribution gets one throwaway container; the certificates are made
# inside it and disappear with it.
#
# Prerequisites: Docker, and network access to the package mirrors.

set -Eeuo pipefail

IMAGES=(debian:12 debian:13 rockylinux:9)

if [[ "${1:-}" != "--inside" ]]; then
  PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
  command -v docker >/dev/null 2>&1 || {
    printf 'Docker is required for this test\n' >&2
    exit 1
  }
  for image in "${IMAGES[@]}"; do
    printf '\n=== %s ===\n' "${image}"
    docker run --rm --volume "${PROJECT_DIR}:/repository:ro" "${image}" \
      bash /repository/tests/check-trusted-cas.sh --inside
  done
  exit 0
fi

# ---------------------------------------------------------------------------
# Inside the container
# ---------------------------------------------------------------------------

HELPER="/repository/libexec/prtg-nats-probe-helper"
WORK="$(mktemp -d)"
PREFIX="prtg-nats-trusted-ca-"
STATE="/var/lib/prtg-nats-probe-state"

if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null
  apt-get install -y -qq --no-install-recommends ca-certificates openssl \
    >/dev/null 2>&1
  STORE_DIR="/usr/local/share/ca-certificates"
  BUNDLE="/etc/ssl/certs/ca-certificates.crt"
  TOOL="update-ca-certificates"
else
  dnf install -y -q ca-certificates openssl >/dev/null 2>&1
  STORE_DIR="/etc/pki/ca-trust/source/anchors"
  BUNDLE="/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"
  TOOL="update-ca-trust"
fi
REAL_TOOL="$(command -v "${TOOL}")"
SHIM="/usr/local/sbin/${TOOL}"

cd "${WORK}"

# --- Certificates ----------------------------------------------------------

make_key() {
  openssl ecparam -name prime256v1 -genkey -noout -out "$1.key"
}

# make_ca NAME ISSUER DAYS BASIC_CONSTRAINTS
make_ca() {
  local name="$1" issuer="$2" days="$3" constraints="$4"

  make_key "${name}"
  openssl req -new -key "${name}.key" -subj "/O=Example/CN=${name}" \
    -out "${name}.csr"
  printf 'basicConstraints=critical,%s\n' "${constraints}" > "${name}.ext"
  if [[ "${issuer}" == "${name}" ]]; then
    openssl x509 -req -in "${name}.csr" -signkey "${name}.key" \
      -days "${days}" -extfile "${name}.ext" -out "${name}.pem" 2>/dev/null
  else
    openssl x509 -req -in "${name}.csr" -CA "${issuer}.pem" \
      -CAkey "${issuer}.key" -CAcreateserial -days "${days}" \
      -extfile "${name}.ext" -out "${name}.pem" 2>/dev/null
  fi
}

make_ca root root 100 CA:TRUE
make_ca intermediate root 90 CA:TRUE,pathlen:0
make_ca leaf intermediate 30 CA:FALSE
make_ca manual manual 100 CA:TRUE
make_ca CA:TRUE-by-name CA:TRUE-by-name 100 CA:FALSE
for number in $(seq 1 33); do
  make_ca "bulk-${number}" "bulk-${number}" 100 CA:TRUE
done
# Newer releases of openssl refuse a negative lifetime, so the expired one
# gets its dates from "openssl ca".
make_ca expired expired 1 CA:TRUE
mkdir issued
: > index.txt
printf '[ca]\ndefault_ca=expired\n[expired]\ndatabase=index.txt\nnew_certs_dir=issued\nrand_serial=yes\ndefault_md=sha256\npolicy=any\n[any]\norganizationName=optional\ncommonName=supplied\n' \
  > ca.conf
openssl ca -batch -notext -config ca.conf -selfsign -keyfile expired.key \
  -in expired.csr -extfile expired.ext -startdate 20200101000000Z \
  -enddate 20210101000000Z -out expired.pem 2>/dev/null
printf -- '-----BEGIN CERTIFICATE-----\nbm90IGEgY2VydGlmaWNhdGU=\n-----END CERTIFICATE-----\n' \
  > broken.pem

make_key signing
mkdir -p /etc/prtg-nats
openssl ec -in signing.key -pubout -out /etc/prtg-nats/helper-signing.pub \
  2>/dev/null
make_key foreign

fingerprint() {
  openssl x509 -in "$1.pem" -outform DER | sha256sum | awk '{print $1}'
}

# --- Requests --------------------------------------------------------------

# payload NAME... - the signed set, the way the platform renders it.
payload() {
  local name=""

  printf 'PRTG-NATS-TRUSTED-CAS-V1\ncount=%s\n' "$#"
  for name in "$@"; do
    openssl x509 -in "${name}.pem" -outform PEM 2>/dev/null || cat "${name}.pem"
  done
}

# request KEY - signs and sends what is on stdin.
request() {
  local signature=""

  cat > request.payload
  signature="$(openssl dgst -sha256 -sign "$1.key" request.payload |
    openssl base64 -A)"
  { printf 'trusted-ca-apply\t%s\n' "${signature}"; cat request.payload; } |
    bash "${HELPER}"
}

apply() {
  payload "$@" | request signing
}

failures=0

check() {
  if [[ "$2" == "$3" ]]; then
    printf '  ok    %s\n' "$1"
  else
    printf '  FAIL  %s\n        expected: %s\n        actual:   %s\n' \
      "$1" "$3" "$2"
    failures=$((failures + 1))
  fi
}

# refuse DESCRIPTION PATTERN COMMAND... - it has to fail, say why and leave
# the host as it was.
refuse() {
  local description="$1" pattern="$2" before="" status=0

  shift 2
  before="$(snapshot)"
  "$@" > refuse.out 2>&1 || status="$?"
  if [[ "${status}" -ne 0 ]] && grep -q -- "${pattern}" refuse.out &&
    [[ "$(snapshot)" == "${before}" ]]; then
    printf '  ok    %s\n' "${description}"
  else
    printf '  FAIL  %s (status %s)\n' "${description}" "${status}"
    sed 's/^/        /' refuse.out
    failures=$((failures + 1))
  fi
}

# Everything a request may change: the store's directory, the bundle, the
# links beside it and what the helper keeps between requests.
snapshot() {
  sha256sum "${STORE_DIR}"/* "${BUNDLE}" 2>/dev/null || true
  find /etc/ssl/certs/ -maxdepth 1 -type l -printf '%f %l\n' | sort
  find "${STATE}" -name 'trusted-cas.*' ! -name '*.lock' ! -name '*.log'
}

own_files() {
  find "${STORE_DIR}" -name "${PREFIX}*" -printf '%f\n' | sort | paste -sd' ' -
}

reported() {
  printf 'probe-info\n' | bash "${HELPER}" 2>/dev/null | sed -n 's/^trusted_cas=//p'
}

trusts() {
  if openssl verify "$1.pem" >/dev/null 2>&1; then
    printf 'trusted'
  else
    printf 'untrusted'
  fi
}

# Replaces the store tool for the next requests; the body runs in its place.
shim() {
  printf '#!/usr/bin/env bash\n%s\n' "$1" > "${SHIM}"
  chmod 0755 "${SHIM}"
}

unshim() {
  rm -f -- "${SHIM:?}"
}

root="$(fingerprint root)"
intermediate="$(fingerprint intermediate)"

# --- Installing ------------------------------------------------------------

cp manual.pem "${STORE_DIR}/manual.crt"
"${TOOL}" >/dev/null 2>&1
manual_before="$(sha256sum "${STORE_DIR}/manual.crt")"
pristine="$(sha256sum "${BUNDLE}")"

check "a host without trusted CAs reports none" "$(reported)" "none"
check "an empty set changes nothing" "$(apply)" \
  $'OK trusted-cas-applied state=unchanged count=0\nstill_trusted=none'
check "the leaf is not trusted yet" "$(trusts leaf)" "untrusted"
check "root and intermediate are installed" "$(apply root intermediate)" \
  $'OK trusted-cas-applied state=applied count=2\nstill_trusted=none'
check "the leaf is trusted without its intermediate being sent" \
  "$(trusts leaf)" "trusted"
check "probe-info reports both" \
  "$(reported | tr ',' '\n' | sort | paste -sd, -)" \
  "$(printf '%s\n' "${root}" "${intermediate}" | sort | paste -sd, -)"
check "the installed file is readable for everybody" \
  "$(stat -c '%a %U' "${STORE_DIR}/${PREFIX}${root}.crt")" "644 root"
check "the bundle is readable for everybody" \
  "$(su nobody -s /bin/sh -c "head -c 1 '${BUNDLE}' >/dev/null && echo yes")" \
  "yes"

shim 'exit 1'
check "the same set again does not run the store tool" \
  "$(apply intermediate root)" \
  $'OK trusted-cas-applied state=unchanged count=2\nstill_trusted=none'
unshim

rm -- "${STORE_DIR:?}/${PREFIX:?}${root:?}.crt"
check "a file somebody deleted comes back" \
  "$(apply root intermediate | head -n 1)" \
  "OK trusted-cas-applied state=applied count=2"

# --- Refusals --------------------------------------------------------------

refuse "a broken certificate" "not a valid certificate" apply root broken
refuse "an expired CA" "has expired: .*expired" apply root expired
refuse "a server certificate" "not a certificate authority: .*leaf" apply leaf
refuse "a subject that merely says CA:TRUE" "not a certificate authority" \
  apply CA:TRUE-by-name
refuse "the same CA twice" "transferred twice" apply root root

with_private_key() { { payload root; cat root.key; } | request signing; }
refuse "a private key behind the certificates" "invalid structure" \
  with_private_key
check "no private key is left behind" \
  "$(grep -rl 'PRIVATE KEY' "${STATE}" "${STORE_DIR}" || true)" ""

with_text() { { payload root; printf 'note\n'; } | request signing; }
refuse "text beside the certificates" "invalid structure" with_text
one_missing() {
  payload root intermediate | sed 's/count=2/count=3/' | request signing
}
refuse "fewer certificates than announced" "invalid structure" one_missing

many=()
for number in $(seq 1 33); do many+=("bulk-${number}"); done
refuse "more certificates than allowed" "invalid structure" apply "${many[@]}"

foreign_signature() { payload root | request foreign; }
refuse "a set signed with another key" "signature does not match" \
  foreign_signature
cut_off() {
  local signature=""

  payload root intermediate > full.payload
  signature="$(openssl dgst -sha256 -sign signing.key full.payload |
    openssl base64 -A)"
  { printf 'trusted-ca-apply\t%s\n' "${signature}"; head -n 5 full.payload; } |
    bash "${HELPER}"
}
refuse "a payload that was cut off" "signature does not match" cut_off
unsigned() { printf 'trusted-ca-apply\n' | bash "${HELPER}"; }
refuse "a request without a signature" "requires one signature" unsigned

# --- A store that cannot be updated -----------------------------------------

shim "if [[ ! -e ${WORK}/failed ]]; then
  touch ${WORK}/failed
  echo 'E: no space left'
  exit 1
fi
exec ${REAL_TOOL} \"\$@\""
refuse "a failing store tool restores the previous set" \
  "could not be updated: E: no space left" apply manual
check "and says so" \
  "$(grep -c 'previous trusted CAs were restored' refuse.out)" "1"

shim 'exit 0'
refuse "a store tool that does nothing is noticed" \
  "did not take over every trusted CA" apply root intermediate bulk-1

shim "echo 'E: still broken'; exit 1"
status=0
apply root > broken.out 2>&1 || status="$?"
check "a broken store tool fails the request" "${status}" "1"
check "a restore that fails too is reported" \
  "$(grep -c 'files are back, but the certificate store could not be updated: E: still broken' broken.out)" \
  "1"
check "the previous files are back all the same" \
  "$(own_files | wc -w | tr -d ' ')" "2"
unshim
check "the next request finishes the job" \
  "$(apply root intermediate | head -n 1)" \
  "OK trusted-cas-applied state=applied count=2"
check "and leaves nothing pending" \
  "$(find "${STATE}" -name 'trusted-cas.active' -o -name 'trusted-cas.staging')" \
  ""

# Killed outright, so no trap runs: the snapshot is all the next one has.
shim "touch ${WORK}/entered; sleep 5"
payload bulk-1 > killed.payload
signature="$(openssl dgst -sha256 -sign signing.key killed.payload |
  openssl base64 -A)"
{ printf 'trusted-ca-apply\t%s\n' "${signature}"; cat killed.payload; } \
  > killed.request
bash "${HELPER}" < killed.request >/dev/null 2>&1 &
victim=$!
until [[ -e "${WORK}/entered" ]]; do sleep 0.1; done
kill -KILL "${victim}"
wait "${victim}" 2>/dev/null || true
unshim
apply root broken >/dev/null 2>&1 || true
check "a refused request keeps the snapshot of a killed one" \
  "$(find "${STATE}/trusted-cas.active" -name '*.crt' | wc -l | tr -d ' ')" "2"
shim "if [[ ! -e ${WORK}/failed-again ]]; then
  touch ${WORK}/failed-again
  exit 1
fi
exec ${REAL_TOOL} \"\$@\""
apply bulk-2 >/dev/null 2>&1 || true
unshim
check "a failure after a killed request goes back to before both" \
  "$(own_files)" \
  "$(printf "${PREFIX}%s.crt\n" "${root}" "${intermediate}" | sort |
    paste -sd' ' -)"

# --- Removing --------------------------------------------------------------

check "one CA is removed" "$(apply root)" \
  $'OK trusted-cas-applied state=applied count=1\nstill_trusted=none'
check "the leaf is no longer trusted" "$(trusts leaf)" "untrusted"

cp root.pem "${STORE_DIR}/copy-by-hand.crt"
check "a CA the operator installed as well is named" "$(apply)" \
  $'OK trusted-cas-applied state=applied count=0\nstill_trusted='"${root}"
check "and stays trusted" "$(trusts root)" "trusted"
if [[ "${TOOL}" == "update-ca-certificates" ]]; then
  check "for programs that look it up by hash, too" \
    "$(openssl verify -no-CAfile -CApath /etc/ssl/certs root.pem 2>/dev/null)" \
    "root.pem: OK"
fi
rm -- "${STORE_DIR:?}/copy-by-hand.crt"
"${TOOL}" >/dev/null 2>&1

check "nothing of this platform is left" "$(own_files)" ""
check "no link points to a removed CA" \
  "$(find /etc/ssl/certs/ -maxdepth 1 -name "${PREFIX}*")" ""
check "the bundle is what it was before" "$(sha256sum "${BUNDLE}")" \
  "${pristine}"
check "the operator's own CA was never touched" \
  "$(sha256sum "${STORE_DIR}/manual.crt")" "${manual_before}"
check "an empty set again changes nothing" "$(apply | head -n 1)" \
  "OK trusted-cas-applied state=unchanged count=0"

# --- A full set, and a host without a store ---------------------------------

unset 'many[32]'
check "the largest set is accepted" "$(apply "${many[@]}" | head -n 1)" \
  "OK trusted-cas-applied state=applied count=32"
check "and reported in full" "$(reported | tr ',' '\n' | wc -l | tr -d ' ')" \
  "32"
apply >/dev/null

mv -- "${REAL_TOOL}" "${REAL_TOOL}.away"
hash -r
refuse "a host without a certificate store" "install the ca-certificates package" \
  apply root

printf '\n'
if [[ "${failures}" -gt 0 ]]; then
  printf '%s check(s) failed\n' "${failures}" >&2
  exit 1
fi
printf 'All checks passed\n'
