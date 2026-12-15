#!/usr/bin/env bash
# Prove a built add-on image actually works, on the architecture it was built
# for. Run by CI after `docker build`; usable locally with Docker.
#
#   scripts/addon_smoke.sh IMAGE PLATFORM
#   scripts/addon_smoke.sh the-cookie-jar-addon:ci-aarch64 linux/arm64
#
# Three layers, cheapest first:
#
#   1. Static: labels, architecture, version, tools the launcher needs, and the
#      shipped package being byte-identical to bridge/biscuit_bridge.
#   2. Unit: the bridge test suite on the image's own interpreter and installed
#      dependencies (CI's test job runs an older Python on glibc; the image is a
#      newer Python on musl).
#   3. Integration: start the image the way the Supervisor does (s6 as PID 1,
#      options in /data/options.json, certificates under /ssl) against a real
#      Mosquitto broker running this repository's reference configuration and
#      ACL, with mutual TLS, on a network laid out like the Supervisor's.
#      Assert the node comes online, announces itself, serves the UI to the
#      ingress gateway address and to nobody else, keeps its secrets out of the
#      log, survives a restart with the same hash key, and goes offline cleanly
#      on stop.
#
# Needs: docker, openssl, jq, python3 with PyYAML.
set -euo pipefail

image="${1:?usage: $0 IMAGE PLATFORM}"
platform="${2:?usage: $0 IMAGE PLATFORM}"

# The broker under test. Pinned by tag and digest; bump by hand (Dependabot does
# not read image references in shell scripts). Pulled from the ECR mirror of the
# Docker official image, which is not subject to Docker Hub's anonymous limits.
broker_image="public.ecr.aws/docker/library/eclipse-mosquitto:2.0.23@sha256:6a332cc7a8dbe011cbc076180cbb76b37c6f0f55809682ea08e7980ef0112ad9"

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
version="$(sed -n 's/^version:[[:space:]]*"\([^"]*\)".*/\1/p' "${repo}/addon/config.yaml")"
node="node-01"
# Emulated architectures start an interpreter far more slowly.
wait_s="${ADDON_SMOKE_WAIT:-240}"

id="cj-smoke-$$"
net="${id}-net"
broker="${id}-broker"
app="${id}-app"
ingress="${id}-ingress"
# The Supervisor's internal network: ingress requests always come from its
# gateway address, and apps get theirs from the upper half of the subnet.
hassio_subnet="172.30.32.0/23"
hassio_gateway="172.30.32.1"
hassio_app_range="172.30.33.0/24"
ingress_ip="172.30.32.2"
work="$(mktemp -d)"

pass() { echo "ok    $*"; }
fail() {
  echo "FAIL  $*" >&2
  exit 1
}

cleanup() {
  status=$?
  if [ "${status}" -ne 0 ]; then
    echo "---- add-on log ----" >&2
    docker logs "${app}" >&2 2>&1 || true
    echo "---- broker log ----" >&2
    docker logs "${broker}" >&2 2>&1 || true
  fi
  docker rm -f "${app}" "${broker}" "${ingress}" >/dev/null 2>&1 || true
  docker network rm "${net}" >/dev/null 2>&1 || true
  rm -rf "${work}" 2>/dev/null || true
  exit "${status}"
}
trap cleanup EXIT

[ -n "${version}" ] || fail "no version in addon/config.yaml"
python3 -c 'import yaml' 2>/dev/null || fail "python3 with PyYAML is required"

in_image() { docker run --rm --platform "${platform}" --entrypoint "$1" "${image}" "${@:2}"; }
label() { docker image inspect -f "{{ index .Config.Labels \"$1\" }}" "${image}"; }

# ---------------------------------------------------------------------------
echo "== 1. static checks (${image}, ${platform})"
# ---------------------------------------------------------------------------
[ "$(docker image inspect -f '{{.Os}}/{{.Architecture}}' "${image}")" = "${platform}" ] ||
  fail "image is not ${platform}"
pass "architecture is ${platform}"

[ "$(label io.hass.version)" = "${version}" ] || fail "io.hass.version is not ${version}"
[ "$(label io.hass.type)" = "app" ] || fail "io.hass.type is not app"
[ "$(label io.hass.arch)" = "aarch64|amd64" ] || fail "io.hass.arch is not aarch64|amd64"
pass "Supervisor labels (version ${version})"

[ "$(in_image python3 -m biscuit_bridge --version)" = "${version}" ] ||
  fail "biscuit_bridge --version is not ${version}"
pass "bridge reports version ${version}"

in_image python3 -c \
  'import aiohttp, bleak, paho.mqtt.client, serial; import biscuit_bridge.runner, biscuit_bridge.webui, biscuit_bridge.webui_app'
pass "runtime dependencies and the bridge import"

# shellcheck disable=SC2016 # expanded by the shell inside the image
in_image sh -c 'for t in bash jq od head curl; do command -v "$t" >/dev/null || { echo "missing $t" >&2; exit 1; }; done
  test -x /run.sh && test -x /usr/bin/with-contenv && test -x /usr/bin/bashio && test -x /init'
pass "launcher prerequisites (s6 init, with-contenv, bashio, jq)"

# What the Dockerfile removes must not come back with a base bump.
# shellcheck disable=SC2016 # expanded by the shell inside the image
leftovers="$(in_image sh -c 'for t in tempio pip pip3; do command -v "$t"; done
  if python3 -c "import pip" 2>/dev/null; then echo "the pip module"; fi')"
[ -z "${leftovers}" ] || fail "removed tooling is present in the image: ${leftovers}"
pass "no tempio and no pip in the runtime filesystem"

manifest="find biscuit_bridge -type f ! -name '*.py[cod]' | LC_ALL=C sort | xargs sha256sum"
shipped="$(in_image sh -c "cd /app && ${manifest}")"
source_tree="$(cd "${repo}/bridge" && sh -c "${manifest}")"
if [ -z "${shipped}" ] || [ "${shipped}" != "${source_tree}" ]; then
  fail "the shipped package differs from bridge/biscuit_bridge"
fi
pass "shipped package is byte-identical to bridge/biscuit_bridge ($(wc -l <<<"${shipped}") files)"

# ---------------------------------------------------------------------------
echo "== 2. bridge unit tests on the image's interpreter"
# ---------------------------------------------------------------------------
test_deps="$(sed -n -E 's/^((pytest|PyYAML|hypothesis)==[^[:space:]]+).*/\1/p' "${repo}/requirements-dev.txt" | tr '\n' ' ')"
[ "$(wc -w <<<"${test_deps}")" -eq 3 ] || fail "expected pytest, PyYAML and hypothesis pins in requirements-dev.txt"
# The repository is mounted read-only. The image ships without pip, so this
# throwaway container bootstraps it from the standard library's bundled copy;
# neither it nor the test tools reach the image. CI=true selects
# Hypothesis's CI profile (no per-example deadline, no on-disk database), which
# an emulated CPU and a read-only tree both need.
docker run --rm --platform "${platform}" -v "${repo}:/src:ro" -w /src \
  -e PYTHONDONTWRITEBYTECODE=1 -e CI=true --entrypoint sh "${image}" -c "
    python3 --version &&
    python3 -m ensurepip --default-pip >/dev/null &&
    python3 -m pip install --quiet --no-cache-dir --break-system-packages --root-user-action=ignore --disable-pip-version-check ${test_deps} &&
    python3 -m pytest -p no:cacheprovider -o addopts= -q bridge/tests"
pass "unit tests"

# ---------------------------------------------------------------------------
echo "== 3. integration: real start against a mutual-TLS broker"
# ---------------------------------------------------------------------------
certs="${work}/broker/certs"
mkdir -p "${certs}" "${work}/data" "${work}/ssl"

# A throwaway fleet PKI, valid for two days. RFC 5280 extensions are set
# explicitly: Python 3.13 verifies with X509_STRICT and rejects a CA without
# keyUsage. Same recipe as homeassistant/mosquitto/README.md.
openssl genrsa -out "${certs}/ca.key" 2048 2>/dev/null
openssl req -x509 -new -nodes -key "${certs}/ca.key" -sha256 -days 2 \
  -subj "/CN=smoke-test-fleet-ca" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" -out "${certs}/ca.crt"
leaf() { # NAME EXTENDED_KEY_USAGE [SUBJECT_ALT_NAME]
  openssl genrsa -out "${certs}/$1.key" 2048 2>/dev/null
  openssl req -new -key "${certs}/$1.key" -subj "/CN=$1" -out "${certs}/$1.csr"
  {
    echo "basicConstraints=critical,CA:FALSE"
    echo "keyUsage=critical,digitalSignature,keyEncipherment"
    echo "extendedKeyUsage=$2"
    echo "subjectKeyIdentifier=hash"
    echo "authorityKeyIdentifier=keyid"
    if [ -n "${3:-}" ]; then echo "subjectAltName=$3"; fi
  } >"${certs}/$1.ext"
  openssl x509 -req -in "${certs}/$1.csr" -CA "${certs}/ca.crt" -CAkey "${certs}/ca.key" \
    -CAcreateserial -days 2 -sha256 -extfile "${certs}/$1.ext" -out "${certs}/$1.crt" 2>/dev/null
}
leaf server serverAuth "DNS:core-mosquitto,DNS:localhost"
leaf "biscuit-${node}" clientAuth
leaf homeassistant clientAuth
rm -f "${certs}/ca.key" "${certs}"/*.csr "${certs}"/*.ext "${certs}/ca.srl"

# The reference broker configuration and ACL, unmodified.
cp "${repo}/homeassistant/mosquitto/mosquitto.conf" "${repo}/homeassistant/mosquitto/acl.conf" \
  "${work}/broker/"
node_pw="$(openssl rand -hex 16)"
ha_pw="$(openssl rand -hex 16)"
docker run --rm --user "$(id -u):$(id -g)" -v "${work}/broker:/mosquitto/config" \
  --entrypoint sh "${broker_image}" -c "
    mosquitto_passwd -b -c /mosquitto/config/passwd biscuit-${node} ${node_pw} &&
    mosquitto_passwd -b /mosquitto/config/passwd homeassistant ${ha_pw}"
# Test material on a single-use runner: readable by the broker's unprivileged
# user through a read-only mount. Mosquitto 2.0 warns about the mode; a later
# major will need these owned by uid 1883 instead.
chmod -R a+rX "${work}/broker"

# Containers get addresses from the app range, so nothing but the stand-in
# below can hold the ingress gateway's address.
docker network create --subnet "${hassio_subnet}" --gateway "${hassio_gateway}" \
  --ip-range "${hassio_app_range}" "${net}" >/dev/null ||
  fail "cannot create a network on ${hassio_subnet} (is it in use on this host?)"
docker run -d --name "${broker}" --network "${net}" --network-alias core-mosquitto \
  -v "${work}/broker:/mosquitto/config:ro" "${broker_image}" >/dev/null

as_ha() { # mosquitto client run inside the broker container as the HA account
  docker exec "${broker}" "$1" -h localhost -p 8883 \
    --cafile /mosquitto/config/certs/ca.crt \
    --cert /mosquitto/config/certs/homeassistant.crt \
    --key /mosquitto/config/certs/homeassistant.key \
    -u homeassistant -P "${ha_pw}" "${@:2}"
}
wait_for() { # DESCRIPTION COMMAND...
  local deadline=$((SECONDS + wait_s))
  until "${@:2}"; do
    [ "${SECONDS}" -lt "${deadline}" ] || fail "timed out after ${wait_s}s waiting for $1"
    sleep 2
  done
}
status_is() { [ "$(as_ha mosquitto_sub -t "biscuit/${node}/status" -C 1 -W 3 2>/dev/null)" = "$1" ]; }
broker_up() { as_ha mosquitto_pub -t "biscuit/smoke/ready" -m 1 2>/dev/null; }

wait_for "the broker" broker_up
pass "broker accepts a mutual-TLS client"

# Options exactly as the Supervisor would write them: the manifest's defaults
# plus what an operator must supply (password, client certificate).
python3 - "${repo}/addon/config.yaml" "${node_pw}" "biscuit-${node}" >"${work}/data/options.json" <<'PY'
import json
import sys

import yaml

manifest, password, client = sys.argv[1:4]
with open(manifest, encoding="utf-8") as fh:
    options = yaml.safe_load(fh)["options"]
options["mqtt_password"] = password
options["mqtt_client_cert"] = f"/ssl/{client}.crt"
options["mqtt_client_key"] = f"/ssl/{client}.key"
json.dump(options, sys.stdout)
PY
cp "${certs}/ca.crt" "${work}/ssl/mqtt-ca.crt"
cp "${certs}/biscuit-${node}.crt" "${certs}/biscuit-${node}.key" "${work}/ssl/"
chmod -R a+rX "${work}/ssl"

# No --init: the manifest sets `init: false`, so the image's own s6 is PID 1.
start_app() {
  docker run -d --name "${app}" --platform "${platform}" --network "${net}" \
    -v "${work}/data:/data" -v "${work}/ssl:/ssl:ro" "${image}" >/dev/null
}
start_app

wait_for "the node to report online" status_is online
pass "node is online (TLS verified, client certificate + password accepted, ACL allows its topics)"

[ "$(docker exec "${app}" cat /proc/1/comm)" = "s6-svscan" ] || fail "PID 1 is not s6-svscan"
pass "s6-overlay is PID 1"

discovery="$(as_ha mosquitto_sub -t "homeassistant/+/biscuit_${node}/+/config" -v -W 5 2>/dev/null || true)"
grep -q "^homeassistant/sensor/biscuit_${node}/bt/config " <<<"${discovery}" ||
  fail "no Home Assistant discovery message for the node"
pass "MQTT discovery published ($(wc -l <<<"${discovery}") entities)"

# A stand-in for the Supervisor's ingress proxy: the same image (for its curl
# and jq), idle, holding the gateway's address.
docker run -d --name "${ingress}" --platform "${platform}" --network "${net}" \
  --ip "${ingress_ip}" --entrypoint sleep "${image}" 3600 >/dev/null
ui_ok() { docker exec "${ingress}" curl -fsS -D /tmp/ui.headers -o /tmp/ui.json "http://${app}:8099/app/api/overview" 2>/dev/null; }
wait_for "the web UI" ui_ok
# The overview is an allow-listed projection: it carries the node's display
# name and state, not its id.
docker exec "${ingress}" jq -e --arg name "$(jq -r '.name' "${work}/data/options.json")" \
  '.name == $name and .transport == "ble" and .attacks_enabled == false' /tmp/ui.json >/dev/null ||
  fail "the UI overview does not describe this node"
docker exec "${ingress}" grep -qi "^content-security-policy:.*default-src 'self'" /tmp/ui.headers ||
  fail "the unified UI is served without its Content-Security-Policy"
pass "unified UI answers the ingress gateway (${ingress_ip}) on 8099 with its Content-Security-Policy"

# The UI has no login of its own, so every other peer must be refused: another
# container on the same network (any other app on a real host), whatever it
# claims in its headers, and a process inside the container itself.
command_as() { # CONTAINER-OR-EMPTY URL [WRITE-HEADER-VALUE] -> HTTP status of an unauthenticated command
  local curl_args=(-s -o /dev/null -w '%{http_code}' -X POST
    -H 'Content-Type: application/json' -H "X-Forwarded-For: ${ingress_ip}"
    -H "X-Cookie-Jar-Request: ${3-1}"
    -d '{"command":"disconnect"}' "$2")
  if [ -n "$1" ]; then
    docker exec "$1" curl "${curl_args[@]}"
  else
    docker run --rm --platform "${platform}" --network "${net}" --entrypoint curl \
      "${image}" "${curl_args[@]}"
  fi
}
[ "$(command_as "${ingress}" "http://${app}:8099/api/command")" = "200" ] ||
  fail "the ingress gateway address cannot send a command"
[ "$(command_as "" "http://${app}:8099/api/command")" = "403" ] ||
  fail "another container on the network can send commands to the UI"
[ "$(command_as "${app}" "http://127.0.0.1:8099/api/command")" = "403" ] ||
  fail "a process inside the container can send commands to the UI"
# To a file first: `grep -q` leaving early would fail the pipeline under pipefail.
docker logs "${app}" >"${work}/refusals.log" 2>&1
grep -q "refused a web UI request from 172\.30\.33\." "${work}/refusals.log" ||
  fail "a refused peer is not reported in the log"
pass "every peer but the ingress gateway is refused (403), and the refusal is logged"

# Second, independent control on writes: even from the gateway address, a
# command without the header the UI's own script sends is refused, because a
# page on another site could make a signed-in browser send exactly that.
[ "$(command_as "${ingress}" "http://${app}:8099/api/command" 0)" = "403" ] ||
  fail "a command without the same-origin request header is accepted"
pass "a command a cross-site page could send is refused (403)"

key_state() { docker exec "${app}" sh -c 'stat -c %a /data/mac_hash.key /data/bridge.toml | tr "\n" " "; cat /data/mac_hash.key'; }
read -r key_mode toml_mode key <<<"$(key_state)"
if [ "${key_mode}" != "600" ] || [ "${toml_mode}" != "600" ]; then
  fail "state files are not mode 600"
fi
[[ "${key}" =~ ^[0-9a-f]{64}$ ]] || fail "the generated MAC hash key is not 256 bits of hex"
pass "per-install MAC hash key generated (256-bit, mode 600)"

if docker exec "${app}" grep -q -F -e "${node_pw}" -e "${key}" /data/bridge.toml; then
  fail "a secret is written into bridge.toml"
fi

docker stop -t 30 "${app}" >/dev/null
docker logs "${app}" >"${work}/app.log" 2>&1
grep -q "shutting down" "${work}/app.log" ||
  fail "the bridge was killed instead of shutting down on SIGTERM"
wait_for "the node to report offline" status_is offline
pass "clean shutdown: SIGTERM reaches the bridge and the node goes offline"

if grep -q -F -e "${node_pw}" -e "${key}" "${work}/app.log"; then
  fail "a secret appears in the log"
fi
pass "no secret in the log or in bridge.toml"

# The Supervisor recreates the container on every start; only /data persists.
docker rm "${app}" >/dev/null
start_app
wait_for "the recreated node to report online" status_is online
read -r _ _ key_after <<<"$(key_state)"
[ "${key_after}" = "${key}" ] || fail "the MAC hash key changed when the container was recreated"
pass "a recreated container reuses the hash key from /data and reconnects"

echo "== all add-on smoke checks passed for ${platform}"
