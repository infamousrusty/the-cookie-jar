#!/usr/bin/env bash
# Prove a built add-on image actually works, on the architecture it was built
# for. Run by CI after `docker build`; usable locally with Docker.
#
#   scripts/addon_smoke.sh IMAGE PLATFORM
#   scripts/addon_smoke.sh the-cookie-jar-addon:ci-aarch64 linux/arm64
#
# Three layers, cheapest first:
#
#   1. Static: labels, architecture, version, tools the launchers need, the
#      shipped packages being byte-identical to bridge/biscuit_bridge,
#      receiver/wardrive_receiver and sdr/cookie_jar_sdr, and the shipped changelog being the
#      repository's CHANGELOG.md.
#   2. Unit: the bridge and receiver test suites on the image's own interpreter
#      and installed dependencies (CI's test job runs an older Python on glibc;
#      the image is a newer Python on musl).
#   3. Integration: start the image the way the Supervisor does (s6 as PID 1,
#      options in /data/options.json, certificates under /ssl) against a real
#      Mosquitto broker running this repository's reference configuration and
#      ACL, with mutual TLS, on a network laid out like the Supervisor's.
#      Assert the node comes online, announces itself, serves the UI to the
#      ingress gateway address and to nobody else, keeps its secrets out of the
#      log, survives a restart with the same hash key, and goes offline cleanly
#      on stop. The upload receiver must stay off by default; switched on, it
#      must issue a node token through the UI, accept an upload over TLS with
#      it, come back after being killed, and shut down cleanly. It must have
#      nothing of the app's secrets, nor be able to read them. The radio
#      (ADR-0060) is off by default as well; switched on, without a stick,
#      because a runner has none, its six processes must run as users of their
#      own in their own AppArmor profiles, answer the UI, let another machine
#      join with a text that works once, come back after being killed, and give
#      the Supervisor's backup a whole copy. Then the
#      first install: the manifest's defaults with nothing in /ssl must leave
#      the app running and asking how to reach the broker, not stopped. Last,
#      the stock install (ADR-0014): the `homeassistant` profile against a
#      broker with one plain listener and the two system accounts, announced
#      by a stand-in for the Supervisor's service registry. The app must wait
#      while no broker is announced, join it without a restart once one is,
#      say which tier it is on, and keep the service password out of the log
#      and off the disk; and it must do the same where the Supervisor gives it
#      a socket and no token. Then the Mosquitto app's own image, as shipped,
#      with a login for the app and the access list its documentation describes:
#      measure what that list restricts, and check that the app, on its own
#      login there, still refuses an attack command sent over MQTT.
#
#      The app also puts its integration into Home Assistant (ADR-0034). On the
#      first install that is checked against a stand-in for Home Assistant's
#      configuration folder: the integration arrives whole, a copy the app did
#      not make is left alone, and it can be taken away again.
#
# Where the host enforces AppArmor and runs the image's architecture itself, the
# app runs under addon/apparmor.txt throughout, as the Supervisor starts it, and
# section 5 checks that Home Assistant's secrets are out of its reach. Elsewhere
# the script says so and goes on. On GitHub's amd64 runners it must be enforced.
#
# Needs: docker, openssl, jq, python3 with PyYAML; for the AppArmor part
# apparmor_parser and root (sudo).
set -euo pipefail

image="${1:?usage: $0 IMAGE PLATFORM}"
platform="${2:?usage: $0 IMAGE PLATFORM}"

# The broker under test. Pinned by tag and digest; bump by hand (Dependabot does
# not read image references in shell scripts). Pulled from the ECR mirror of the
# Docker official image, which is not subject to Docker Hub's anonymous limits.
broker_image="public.ecr.aws/docker/library/eclipse-mosquitto:2.0.23@sha256:6a332cc7a8dbe011cbc076180cbb76b37c6f0f55809682ea08e7980ef0112ad9"
# ECR Public has an anonymous download quota of its own, counted per address,
# and a shared runner can exhaust it ("Data limit exceeded"). These registries
# serve the same official image and are tried in order, always by the digest
# above: the digest fixes what runs, so a fallback changes only where it is
# downloaded from, never what is tested.
broker_mirrors=(mirror.gcr.io/library/eclipse-mosquitto docker.io/library/eclipse-mosquitto)
# The Mosquitto app as the Home Assistant app store ships it (section 7), by
# version and the digest of its multi-architecture index. Bump by hand, and read
# section 7's measurement again when you do.
mosquitto_app_image="ghcr.io/home-assistant/app-mosquitto:7.1.3@sha256:f126117ec9499f6b872f746255d68a7b44398ac1181dae47cc5ef39d2ffefcc1"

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
stock="${id}-stock"
registry="${id}-supervisor"
mosq="${id}-mosquitto"
appsup="${id}-appsupervisor"
info="${id}-info"
# The Supervisor's internal network: ingress requests always come from its
# gateway address, and apps get theirs from the upper half of the subnet.
hassio_subnet="172.30.32.0/23"
hassio_gateway="172.30.32.1"
hassio_app_range="172.30.33.0/24"
ingress_ip="172.30.32.2"
lists_host="raw.githubusercontent.com"
work="$(mktemp -d)"
# The Supervisor names a loaded profile after the app, so its own name ends the
# way this does. Loaded further down; empty options until then.
profile="smoke$$_the_cookie_jar"
confined=()
emulated="" # set where the image is for another CPU than this machine's
# Home Assistant installs made with Supervisor 2026.12 or later start apps
# without these four of Docker's default capabilities; earlier ones keep them.
# The app has to do without.
fewer=(--cap-drop AUDIT_WRITE --cap-drop MKNOD --cap-drop NET_RAW --cap-drop SETFCAP)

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
    echo "---- stock broker log ----" >&2
    docker logs "${stock}" >&2 2>&1 || true
    echo "---- stand-in Supervisor log ----" >&2
    docker logs "${registry}" >&2 2>&1 || true
    echo "---- Mosquitto app log ----" >&2
    docker logs "${mosq}" >&2 2>&1 || true
    echo "---- stand-in Supervisor (Mosquitto app) log ----" >&2
    docker logs "${appsup}" >&2 2>&1 || true
  fi
  docker rm -f "${app}" "${broker}" "${ingress}" "${stock}" "${registry}" "${mosq}" "${appsup}" "${info}" >/dev/null 2>&1 || true
  docker network rm "${net}" >/dev/null 2>&1 || true
  if [ "${#confined[@]}" -gt 0 ]; then
    if [ "${status}" -ne 0 ]; then
      echo "---- refused by the app's AppArmor profile ----" >&2
      refusals >&2 || true
    fi
    as_root apparmor_parser --remove "${work}/apparmor.txt" || true
  fi
  rm -rf "${work}" 2>/dev/null || true
  exit "${status}"
}
trap cleanup EXIT

as_root() { if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi; }
refusals() { as_root dmesg | grep -F 'apparmor="DENIED"' | grep -F "${profile}"; }
# What the app needs, its profile allows: nothing was refused but what this
# script asked for on purpose. What a `deny` rule refuses, the kernel does not
# log, so that is not seen here.
refused_so_far=0
nothing_refused() {
  refusals | tail -n "+$((refused_so_far + 1))" >"${work}/refused.log" || true
  [ ! -s "${work}/refused.log" ] || fail "the app was refused something it asks for in ordinary use (listed below)"
}

# The profile the Supervisor would start the app under, by a name of its own.
confine() {
  local here
  case "$(uname -m)" in
    x86_64) here=linux/amd64 ;;
    aarch64 | arm64) here=linux/arm64 ;;
    *) here="" ;;
  esac
  if [ "${here}" != "${platform}" ]; then
    # Emulated, every program is the emulator to the kernel, whose rules go by
    # the program's name.
    [ "${GITHUB_ACTIONS:-}" != "true" ] || fail "${platform} has to be tested on a machine of its own"
    emulated=yes
    echo "note  the app runs without its AppArmor profile: ${platform} is emulated here"
  elif [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" != "Y" ] ||
    ! command -v apparmor_parser >/dev/null; then
    [ "${GITHUB_ACTIONS:-}" != "true" ] || fail "this runner cannot enforce the app's AppArmor profile"
    echo "note  the app runs without its AppArmor profile: this host does not enforce one"
  else
    sed "s/^profile the_cookie_jar /profile ${profile} /" "${repo}/addon/apparmor.txt" >"${work}/apparmor.txt"
    grep -q "^profile ${profile} " "${work}/apparmor.txt" || fail "no profile found in addon/apparmor.txt"
    as_root apparmor_parser --replace --skip-cache "${work}/apparmor.txt" ||
      fail "the kernel does not take the app's AppArmor profile"
    confined=(--security-opt "apparmor=${profile}")
    pass "the app runs under its AppArmor profile from here on"
  fi
}

[ -n "${version}" ] || fail "no version in addon/config.yaml"
python3 -c 'import yaml' 2>/dev/null || fail "python3 with PyYAML is required"

# Pull the test broker by digest from the first registry that serves it, and use
# that reference from here on. Each refusal is printed, so a quota or outage
# stays visible in the log even when a mirror succeeds.
pull_broker() {
  local digest="${broker_image##*@}" tag ref out
  tag="${broker_image%@*}"
  tag="${tag##*:}"
  for ref in "${broker_image}" "${broker_mirrors[@]/%/:${tag}@${digest}}"; do
    if out="$(docker pull --quiet "${ref}" 2>&1)"; then
      [ "${ref}" = "${broker_image}" ] || echo "note  test broker pulled from ${ref%%/*}, by the same digest"
      broker_image="${ref}"
      return 0
    fi
    echo "note  ${ref%%/*} refused the test broker: ${out##*$'\n'}" >&2
  done
  fail "cannot pull the test broker ${digest} from any registry"
}
pull_broker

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

# One dependency resolution serves both programs: the receiver's floor for
# aiohttp (it closes idle connections only from 3.14.4) must have won.
in_image python3 -c '
import aiohttp, wardrive_receiver.service.server
assert tuple(int(p) for p in aiohttp.__version__.split(".")[:3]) >= (3, 14, 4), aiohttp.__version__'
pass "the receiver imports, on an aiohttp new enough for it"

# The image holds the versions in the lock (addon/requirements.txt), on this
# architecture. pip's --require-hashes already refuses a package the lock does
# not name, so this checks the other direction: every pin was installed, at
# that version. Names are compared in their normalised form.
locked="$(python3 - "${repo}/addon/requirements.txt" <<'PY'
import re
import sys

pins = set()
for line in open(sys.argv[1], encoding="utf-8"):
    match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)", line)
    if match:
        pins.add(re.sub(r"[-_.]+", "-", match.group(1)).lower() + "==" + match.group(2))
print("\n".join(sorted(pins)))
PY
)"
[ -n "${locked}" ] || fail "no pins found in addon/requirements.txt"
installed="$(in_image python3 -c '
import re
from importlib.metadata import distributions
print("\n".join(sorted({re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower() + "==" + d.version for d in distributions()})))')"
not_as_locked="$(LC_ALL=C comm -23 <(printf '%s\n' "${locked}") <(printf '%s\n' "${installed}"))"
[ -z "${not_as_locked}" ] ||
  fail "locked but not installed at that version: $(tr '\n' ' ' <<<"${not_as_locked}")"
pass "every package in the lock is installed at the locked version ($(wc -l <<<"${locked}") packages)"

# shellcheck disable=SC2016 # expanded by the shell inside the image
in_image sh -c 'for t in bash jq od head curl openssl; do command -v "$t" >/dev/null || { echo "missing $t" >&2; exit 1; }; done
  test -x /run.sh && test -x /usr/bin/with-contenv && test -x /usr/bin/bashio && test -x /init'
pass "launcher prerequisites (s6 init, with-contenv, bashio, jq)"

# shellcheck disable=SC2016 # expanded by the shell inside the image
in_image sh -c 'test -x /receiver.sh &&
  test -x /etc/s6-overlay/s6-rc.d/receiver/run && test -x /etc/s6-overlay/s6-rc.d/receiver/finish &&
  test "$(cat /etc/s6-overlay/s6-rc.d/receiver/type)" = longrun &&
  test -e /etc/s6-overlay/user-bundles.d/user/contents.d/receiver &&
  test "$(cat /etc/s6-overlay/user-bundles.d/user/type)" = bundle &&
  test -x /command/s6-permafailon'
pass "the receiver is an s6 service in the user bundle"

# shellcheck disable=SC2016 # expanded by the shell inside the image
in_image sh -c 'test -x /radio.sh && for name in controller api gate scanner dsp agent \
    decoder-rtl433 decoder-adsb decoder-ais decoder-aprs decoder-lora; do
    test -x "/usr/local/bin/radio-${name%%-*}" && test -x "/etc/s6-overlay/s6-rc.d/radio-${name}/run" &&
      test -e "/etc/s6-overlay/user-bundles.d/user/contents.d/radio-${name}" || { echo "radio-${name}" >&2; exit 1; }
  done'
# The library asks the kernel for the sticks of this machine. Any number will do.
in_image python3 -I -c '
import ctypes
assert ctypes.CDLL("/usr/local/lib/radio/librtlsdr.so.0").rtlsdr_get_device_count() >= 0'
pass "the radio's processes are s6 services, and its libraries load"
# Nothing to receive with is needed to see that each program of the decoders starts, and that it
# is the one for this processor.
# shellcheck disable=SC2016 # expanded by the shell inside the image
in_image sh -c 'cd /usr/local/lib/radio/bin && for asked in "rtl_433 -V" "readsb --version" "AIS-catcher -h" "multimon-ng -h"; do
    said="$(./${asked} 2>&1 || true)"
    case "${said}" in *"rtl_433 version"* | *"readsb version"* | *"(C)"*) ;; *) echo "${asked}: ${said}" >&2; exit 1 ;; esac
  done
  test "$(ls | wc -l)" = 4'
pass "the programs of the radio's decoders run"

# What the Dockerfile removes must not come back with a base bump.
# shellcheck disable=SC2016 # expanded by the shell inside the image
leftovers="$(in_image sh -c 'for t in tempio pip pip3; do command -v "$t"; done
  if python3 -c "import pip" 2>/dev/null; then echo "the pip module"; fi')"
[ -z "${leftovers}" ] || fail "removed tooling is present in the image: ${leftovers}"
pass "no tempio and no pip in the runtime filesystem"

# The changelog is staged into the package for the What's new view; it is
# compared with its own source below.
manifest="find biscuit_bridge -type f ! -name '*.py[cod]' ! -path biscuit_bridge/CHANGELOG.md | LC_ALL=C sort | xargs sha256sum"
shipped="$(in_image sh -c "cd /app && ${manifest}")"
source_tree="$(cd "${repo}/bridge" && sh -c "${manifest}")"
if [ -z "${shipped}" ] || [ "${shipped}" != "${source_tree}" ]; then
  fail "the shipped package differs from bridge/biscuit_bridge"
fi
pass "shipped package is byte-identical to bridge/biscuit_bridge ($(wc -l <<<"${shipped}") files)"

shipped="$(in_image sha256sum /app/biscuit_bridge/CHANGELOG.md | cut -d' ' -f1)"
[ "${shipped}" = "$(sha256sum "${repo}/CHANGELOG.md" | cut -d' ' -f1)" ] ||
  fail "the shipped changelog is not the repository's CHANGELOG.md"
pass "shipped changelog is the repository's CHANGELOG.md"

manifest="find wardrive_receiver -type f ! -name '*.py[cod]' | LC_ALL=C sort | xargs sha256sum"
shipped="$(in_image sh -c "cd /app && ${manifest}")"
source_tree="$(cd "${repo}/receiver" && sh -c "${manifest}")"
if [ -z "${shipped}" ] || [ "${shipped}" != "${source_tree}" ]; then
  fail "the shipped package differs from receiver/wardrive_receiver"
fi
pass "shipped package is byte-identical to receiver/wardrive_receiver ($(wc -l <<<"${shipped}") files)"

manifest="find cookie_jar_sdr -type f ! -name '*.py[cod]' | LC_ALL=C sort | xargs sha256sum"
shipped="$(in_image sh -c "cd /app && ${manifest}")"
source_tree="$(cd "${repo}/sdr" && sh -c "${manifest}")"
if [ -z "${shipped}" ] || [ "${shipped}" != "${source_tree}" ]; then
  fail "the shipped package differs from sdr/cookie_jar_sdr"
fi
# The app has a frame of its own around the console's pages.
manifest="find . -type f ! -name index.html ! -name sdr.js | LC_ALL=C sort | xargs sha256sum"
shipped="$(in_image sh -c "cd /app/radio_console && ${manifest}")"
source_tree="$(cd "${repo}/sdr/console" && sh -c "${manifest}")"
if [ -z "${shipped}" ] || [ "${shipped}" != "${source_tree}" ]; then
  fail "the radio's pages differ from sdr/console"
fi
pass "shipped radio is byte-identical to sdr/cookie_jar_sdr and sdr/console"

# The integration the app installs, and the program that installs it.
manifest="find the_cookie_jar -type f ! -name '*.py[cod]' | LC_ALL=C sort | xargs sha256sum"
shipped="$(in_image sh -c "cd /usr/share/the-cookie-jar/integration && ${manifest}")"
source_tree="$(cd "${repo}/custom_components" && sh -c "${manifest}")"
if [ -z "${shipped}" ] || [ "${shipped}" != "${source_tree}" ]; then
  fail "the shipped integration differs from custom_components/the_cookie_jar"
fi
[ "$(in_image sha256sum /usr/local/bin/install-integration | cut -d' ' -f1)" = "$(sha256sum "${repo}/addon/install_integration.py" | cut -d' ' -f1)" ] ||
  fail "the shipped installer is not addon/install_integration.py"
[ "$(in_image sha256sum /usr/local/bin/wardrive-receiver | cut -d' ' -f1)" = "$(sha256sum "${repo}/addon/start_receiver.py" | cut -d' ' -f1)" ] ||
  fail "the program that starts the receiver is not addon/start_receiver.py"
pass "shipped integration is byte-identical to custom_components/the_cookie_jar ($(wc -l <<<"${shipped}") files)"

# ---------------------------------------------------------------------------
echo "== 2. bridge and receiver unit tests on the image's interpreter"
# ---------------------------------------------------------------------------
test_deps="$(sed -n -E 's/^((pytest|PyYAML|hypothesis|bumble)==[^[:space:]]+).*/\1/p' "${repo}/requirements-dev.txt" | tr '\n' ' ')"
[ "$(wc -w <<<"${test_deps}")" -eq 4 ] || fail "expected pytest, PyYAML, hypothesis and bumble pins in requirements-dev.txt"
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
    python3 -m pytest -p no:cacheprovider -o addopts= -q bridge/tests &&
    python3 -m pytest -p no:cacheprovider -o addopts= -q receiver/tests"
pass "unit tests (bridge and receiver)"

# ---------------------------------------------------------------------------
echo "== 3. integration: real start against a mutual-TLS broker"
# ---------------------------------------------------------------------------
confine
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
# The upload receiver's certificate: nodes reach it by the app's name here.
leaf receiver serverAuth "DNS:${app}"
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
# plus what an operator must supply (password, client certificate). That
# leaves `mqtt_connection` at `ask`, which is also what an install from before
# the option existed gets on upgrade: with its CA certificate in place it must
# keep its verified TLS connection, and say that the choice should be made
# explicit.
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
cp "${certs}/receiver.crt" "${certs}/receiver.key" "${work}/ssl/"
chmod -R a+rX "${work}/ssl"

# No --init: the manifest sets `init: false`, so the image's own s6 is PID 1.
start_app() {
  docker run -d --name "${app}" --platform "${platform}" --network "${net}" \
    -e "SUPERVISOR_TOKEN=${not_for_the_receiver}" "${fewer[@]}" "${confined[@]}" \
    -v "${work}/data:/data" -v "${work}/ssl:/ssl:ro" "${image}" >/dev/null
}
# The Supervisor gives every app a token. The receiver must not have it (section 4).
not_for_the_receiver="$(openssl rand -hex 32)"
# With it the app asks for the Supervisor's version, the one thing that this
# stand-in answers: only from 2026.10.4 on is what a request says of its user's
# groups the Supervisor's own word.
mkdir -p "${work}/info"
cat >"${work}/info/supervisor.py" <<'PY'
import http.server
import json
import os

TOKEN = os.environ["SUPERVISOR_TOKEN"]


class Info(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        known = self.path == "/info" and self.headers.get("Authorization") == f"Bearer {TOKEN}"
        payload = json.dumps({"result": "ok", "data": {"supervisor": "2026.10.4"}}).encode()
        self.send_response(200 if known else 404)
        self.send_header("Content-Length", str(len(payload) if known else 0))
        self.end_headers()
        if known:
            self.wfile.write(payload)


http.server.ThreadingHTTPServer(("0.0.0.0", 80), Info).serve_forever()
PY
chmod -R a+rX "${work}/info"
docker run -d --name "${info}" --platform "${platform}" --network "${net}" \
  --network-alias supervisor -e "SUPERVISOR_TOKEN=${not_for_the_receiver}" \
  -v "${work}/info:/info:ro" --entrypoint python3 "${image}" /info/supervisor.py >/dev/null
start_app

wait_for "the node to report online" status_is online
pass "node is online (TLS verified, client certificate + password accepted, ACL allows its topics)"

[ "$(docker exec "${app}" cat /proc/1/comm)" = "s6-svscan" ] || fail "PID 1 is not s6-svscan"
pass "s6-overlay is PID 1"

discovery="$(as_ha mosquitto_sub -t "homeassistant/+/biscuit_${node}/+/config" -v -W 5 2>/dev/null || true)"
grep -q "^homeassistant/sensor/biscuit_${node}/scan/config " <<<"${discovery}" ||
  fail "no Home Assistant discovery message for the node"
if grep -q "/receiver_" <<<"${discovery}"; then
  fail "upload receiver entities are announced although the receiver is off"
fi
pass "MQTT discovery published ($(wc -l <<<"${discovery}") entities, none for the receiver while it is off)"

# A stand-in for the Supervisor's ingress proxy: the same image (for its curl
# and jq), idle, holding the gateway's address.
# It also has the name of the host that lookup lists come from (section 4), where
# nothing listens.
docker run -d --name "${ingress}" --platform "${platform}" --network "${net}" \
  --ip "${ingress_ip}" --network-alias "${lists_host}" --entrypoint sleep "${image}" 3600 >/dev/null
as_ingress() { docker exec -i "${ingress}" "$@"; }
# What the Supervisor adds when the signed-in user is an administrator.
as_admin() { as_ingress curl -H 'X-Remote-User-Groups: system-users,system-admin' "$@"; }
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

# What Home Assistant opens for the app is "/". It must lead to the interface,
# by a relative address: ingress serves the app below a path it is not told.
# No -f: an error status must reach the check below, which says what is wrong.
root_headers="$(as_ingress curl -sS -o /dev/null -D - "http://${app}:8099/" | tr -d '\r')"
grep -q '^HTTP/[0-9.]* 302' <<<"${root_headers}" || fail "the UI's root does not redirect to the interface"
grep -qi '^location: app/$' <<<"${root_headers}" ||
  fail "the UI's root does not redirect to the relative address app/"
[ "$(as_ingress curl -fsSL -o /dev/null -w '%{http_code} %{url_effective}' "http://${app}:8099/")" = "200 http://${app}:8099/app/" ] ||
  fail "following the UI's root does not arrive at the interface"
[ "$(as_ingress curl -s -o /dev/null -w '%{http_code}' "http://${app}:8099/api/state")" = "404" ] ||
  fail "the retired page's API is still served"
script_headers="$(as_ingress curl -sS -o /dev/null -D - "http://${app}:8099/app/assets/app.js" | tr -d '\r')"
grep -qi '^cache-control: no-cache$' <<<"${script_headers}" ||
  fail "a browser may go on running the scripts of the version before an update"
pass "the address Home Assistant opens (/) leads to the interface, and the retired page is gone"

# What's new: the running version's notes come from the shipped changelog.
as_ingress curl -fsS "http://${app}:8099/app/api/changes" 2>/dev/null |
  jq -e --arg v "${version}" \
    '.available and .version == $v and ([.releases[] | select(.installed)] | length == 1)
     and (.releases[] | select(.installed) | .version == $v and (.sections | length > 0))' >/dev/null ||
  fail "the UI does not show the release notes of ${version}"
pass "the UI shows the release notes of ${version} from the shipped changelog"

link_is() { [ "$(as_ingress curl -fsS "http://${app}:8099/app/api/overview" 2>/dev/null | jq -c '.connection')" = "$1" ]; }
link_is '{"profile":"tls","tier":"tls-mutual","shared_account":false}' ||
  fail "the UI does not report a mutual-TLS connection on the node's own account"
docker logs "${app}" >"${work}/upgrade.log" 2>&1
grep -q -F "mqtt_connection is ask and mqtt_ca_cert names a certificate, so the tls profile is used." "${work}/upgrade.log" ||
  fail "an install that has not chosen a profile is not told that tls was used for it"
pass "an install with its CA certificate in place keeps verified TLS while mqtt_connection is ask, and is told so"

# The UI has no login of its own, so every other peer must be refused: another
# container on the same network (any other app on a real host), whatever it
# claims in its headers, and a process inside the container itself.
# The command is the Devices view's "disconnect" for this app's own Biscuit:
# accepted, it is queued and answered 202.
command_path="app/api/control/devices/local/command"
command_as() { # CONTAINER-OR-EMPTY URL [WRITE-HEADER-VALUE] [GROUPS] -> HTTP status of a command
  local curl_args=(-s -o /dev/null -w '%{http_code}' -X POST
    -H 'Content-Type: application/json' -H "X-Forwarded-For: ${ingress_ip}"
    -H "X-Cookie-Jar-Request: ${3-1}" -H "X-Remote-User-Groups: ${4-system-admin}"
    -d '{"command":"disconnect"}' "$2")
  if [ -n "$1" ]; then
    docker exec "$1" curl "${curl_args[@]}"
  else
    docker run --rm --platform "${platform}" --network "${net}" --entrypoint curl \
      "${image}" "${curl_args[@]}"
  fi
}
[ "$(command_as "${ingress}" "http://${app}:8099/${command_path}")" = "202" ] ||
  fail "an administrator cannot send a command through the ingress gateway"
[ "$(command_as "${ingress}" "http://${app}:8099/${command_path}" 1 system-users)" = "403" ] ||
  fail "somebody who is not an administrator can send a command"
[ "$(as_ingress curl -s "http://${app}:8099/app/api/receiver")" = '{"error": "role_unknown"}' ] ||
  fail "a request that does not say whose it is is answered"
[ "$(command_as "" "http://${app}:8099/${command_path}")" = "403" ] ||
  fail "another container on the network can send commands to the UI"
[ "$(command_as "${app}" "http://127.0.0.1:8099/${command_path}")" = "403" ] ||
  fail "a process inside the container can send commands to the UI"
# To a file first: `grep -q` leaving early would fail the pipeline under pipefail.
docker logs "${app}" >"${work}/refusals.log" 2>&1
grep -q "refused a web UI request from 172\.30\.33\." "${work}/refusals.log" ||
  fail "a refused peer is not reported in the log"
pass "every peer but the ingress gateway is refused (403), and the refusal is logged"
pass "behind the gateway only an administrator can send a command"

# Second, independent control on writes: even from the gateway address, a
# command without the header the UI's own script sends is refused, because a
# page on another site could make a signed-in browser send exactly that.
[ "$(command_as "${ingress}" "http://${app}:8099/${command_path}" 0)" = "403" ] ||
  fail "a command without the same-origin request header is accepted"
pass "a command a cross-site page could send is refused (403)"

# The upload receiver is off unless the operator turns it on: its service ran,
# said so, and stopped; nothing listens on its port; the UI offers nothing.
ingest_url="https://${app}:8443/api/biscuit_wardrive/v1/ingest"
docker cp "${certs}/ca.crt" "${ingress}:/tmp/fleet-ca.crt"
receiver_view() { as_admin -fsS "http://${app}:8099/app/api/receiver" 2>/dev/null; }
docker logs "${app}" >"${work}/default.log" 2>&1
grep -q "the upload receiver is off" "${work}/default.log" ||
  fail "the receiver service did not report that it is off"
[ "$(receiver_view | jq -c '[.enabled, has("sources"), has("status")]')" = "[false,false,false]" ] ||
  fail "the UI does not report the receiver as off"
if as_ingress curl -sk -m 5 -o /dev/null "${ingest_url}"; then
  fail "something listens on the upload port although the receiver is off"
fi
if docker exec "${app}" test -e /data/receiver.toml -o -e /data/receiver; then
  fail "a disabled receiver left state in /data"
fi
pass "the upload receiver is off by default: no listener, no state, bridge unaffected"

# What the Supervisor runs in the app before and after it makes a backup, which it
# gives up if one of the two fails.
hook() { # backup_pre | backup_post
  local command
  command="$(sed -n "s/^$1: \"\(.*\)\"\$/\1/p" "${repo}/addon/config.yaml")"
  [ -n "${command}" ] || fail "no $1 in addon/config.yaml"
  # shellcheck disable=SC2086 # split into words, as the Supervisor does
  docker exec "${app}" ${command} >"${work}/hook.log" 2>&1 || fail "$1 fails: $(cat "${work}/hook.log")"
  [ ! -s "${work}/hook.log" ] || fail "$1 complains: $(cat "${work}/hook.log")"
}
grep -q "the radio is off" "${work}/default.log" || fail "the radio did not report that it is off"
if docker exec "${app}" sh -c 'test -e /data/radio || test -e /srv/radio/run/api/web.sock'; then
  fail "a radio that is off left state in /data or listens"
fi
pass "the radio is off by default: no process, no state"
hook backup_pre
hook backup_post
pass "a backup can be made while the upload receiver and the radio are off"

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

# ---------------------------------------------------------------------------
echo "== 4. integration: the upload receiver, switched on"
# ---------------------------------------------------------------------------
docker stop -t 30 "${app}" >/dev/null
docker rm "${app}" >/dev/null
# The operator also makes the connection profile explicit, as the log asked.
jq '.receiver_enabled = true | .receiver_tls_cert = "/ssl/receiver.crt" | .receiver_tls_key = "/ssl/receiver.key"
    | .mqtt_connection = "tls"
    | .radio_enabled = true | .radio_stick = "/sys/devices/none/usb1/1-9"
    | .radio_machines = true' \
  "${work}/data/options.json" >"${work}/options.next"
cat "${work}/options.next" >"${work}/data/options.json"
start_app
wait_for "the node to report online beside the receiver" status_is online
link_is '{"profile":"tls","tier":"tls-mutual","shared_account":false}' ||
  fail "the tls profile does not report a mutual-TLS connection"
docker logs "${app}" >"${work}/explicit.log" 2>&1
if grep -q -F "mqtt_connection is ask" "${work}/explicit.log"; then
  fail "an install that chose the tls profile is still told to choose"
fi
pass "the tls profile, chosen explicitly, connects the same way without the reminder"

# Rule 7 (ADR-0014; the owner's decision of 2026-12-15): an attack command that
# arrives over MQTT is refused on every profile, even from Home Assistant's own
# account on a broker with an ACL. The refusal is the answer on cmd/result.
attack='{"command":"run","key":"atk_rickroll","confirm":"atk_rickroll"}'
attack_refused() { # CLIENT... -> true when an attack published by that client is refused
  "$@" mosquitto_sub -t "biscuit/${node}/cmd/result" -C 1 -W 20 >"${work}/attack.result" 2>/dev/null &
  local result_sub=$!
  sleep 3
  "$@" mosquitto_pub -t "biscuit/${node}/cmd" -m "${attack}" -q 1
  wait "${result_sub}" || true
  jq -e '.ok == false and .error == "attack_not_accepted_over_mqtt"' "${work}/attack.result" >/dev/null
}
attack_refused as_ha ||
  fail "an attack command over MQTT was not refused on the tls profile: $(cat "${work}/attack.result")"
pass "an attack command sent over MQTT is refused on the tls profile too (rule 7)"

# What is not a command is refused with a code, and the command behind it is
# taken. The bridge's own tests cover this in detail; here it runs with the
# interpreter and the settings of this image.
brackets() { head -c "$1" /dev/zero | tr '\0' '['; }
not_commands=('1' '[]' 'null' '{' "$(brackets 4096)" "$(brackets 100000)")
as_ha mosquitto_sub -t "biscuit/${node}/cmd/result" -C 7 -W 60 >"${work}/intake.result" 2>/dev/null &
intake_sub=$!
sleep 3
for message in "${not_commands[@]}" '{"command":"ping"}'; do
  as_ha mosquitto_pub -t "biscuit/${node}/cmd" -m "${message}" -q 1
done
wait "${intake_sub}" || true
jq -s -e '
  [.[:-1][].error] == ["payload_not_object", "payload_not_object", "payload_not_object",
                       "invalid_json", "invalid_json", "command_too_long"]
  and .[-1].ok and .[-1].command == "ping"' "${work}/intake.result" >/dev/null ||
  fail "the command intake did not answer as documented: $(head -c 2000 "${work}/intake.result")"
pass "what is not a command is refused with a code, and the next command is taken"

receiver_ready() { [ "$(receiver_view | jq -r '.reachable')" = "true" ]; }
wait_for "the receiver to answer the admin UI" receiver_ready
[ "$(receiver_view | jq -c '[.status.sources, (.sources | length)]')" = "[0,0]" ] ||
  fail "a new receiver does not start empty"
pass "the receiver runs as a second service and the admin UI reaches it"

# The part that reads files from the network has none of the app's secrets: not
# in its environment, and by its profile not by asking for them either.
# shellcheck disable=SC2016 # expanded by the shell inside the container
receiver_pid="$(docker exec "${app}" sh -c 'for p in /proc/[0-9]*; do
    if tr "\0" " " <"$p/cmdline" 2>/dev/null | grep -q "wardrive-receive[r] serve"; then echo "${p#/proc/}"; fi
  done')"
[[ "${receiver_pid}" =~ ^[0-9]+$ ]] || fail "not one process, but: '${receiver_pid}' runs as the receiver"
[ "$(docker exec "${app}" cat /run/s6/container_environment/SUPERVISOR_TOKEN)" = "${not_for_the_receiver}" ] ||
  fail "the container has no token: the checks below would show nothing"
docker exec "${app}" cat "/proc/${receiver_pid}/environ" | tr '\0' '\n' >"${work}/receiver.env"
grep -q -x "HOME=/" "${work}/receiver.env" || fail "the receiver's environment cannot be read"
if grep -v -x -E "HOME=/|(TZ|LC_CTYPE)=.*" "${work}/receiver.env" >&2; then
  fail "the receiver's environment holds more than it needs (above)"
fi
if [ "${#confined[@]}" -gt 0 ]; then
  [ "$(docker exec "${app}" cat "/proc/${receiver_pid}/attr/current")" = "${profile}//receiver (enforce)" ] ||
    fail "the receiver does not run in its own profile"
  nothing_refused
  # It says why it cannot take a file for its configuration: that it may not
  # read it, or that it is not one. The second is what the same program says in
  # the app's own profile, so the file is there to be read.
  for secret in /data/options.json /data/mac_hash.key /run/s6/container_environment/SUPERVISOR_TOKEN /proc/1/environ; do
    docker exec "${app}" python3 /usr/local/bin/wardrive-receiver serve --config "${secret}" >"${work}/asked" 2>&1 || true
    if ! grep -q "cannot read configuration ${secret}: " "${work}/asked" || grep -q "Permission denied" "${work}/asked"; then
      fail "${secret} cannot be read at all: the check that follows would show nothing"
    fi
    docker exec "${app}" env -i HOME=/ /usr/local/bin/wardrive-receiver serve --config "${secret}" >"${work}/asked" 2>&1 || true
    grep -q "cannot read configuration ${secret}: .*Permission denied" "${work}/asked" ||
      fail "the receiver's profile lets it read ${secret}: $(cut -c1-60 "${work}/asked")"
  done
  pass "the receiver runs in a profile of its own and cannot read the options, a key or the token"

  # The kinds of socket that each profile leaves. The app's own has them all, so
  # that a kernel or a container that refuses one by itself is not mistaken for
  # the profile.
  sockets() { # PROFILE
    docker run --rm --platform "${platform}" "${fewer[@]}" --security-opt "apparmor=$1" \
      --entrypoint python3 "${image}" -I -c '
import socket
for family, kind in (
    ("INET", "STREAM"), ("INET", "DGRAM"), ("INET6", "STREAM"), ("INET6", "DGRAM"),
    ("UNIX", "STREAM"), ("NETLINK", "RAW"),
):
    try:
        socket.socket(getattr(socket, f"AF_{family}"), getattr(socket, f"SOCK_{kind}")).close()
    except PermissionError:
        continue
    except OSError:
        pass  # a kernel without IPv6, which asks the profile first
    print(family, kind)' | paste -s -d, -
  }
  internet="INET STREAM,INET DGRAM,INET6 STREAM,INET6 DGRAM"
  [ "$(sockets "${profile}")" = "${internet},UNIX STREAM,NETLINK RAW" ] ||
    fail "the app cannot open the sockets that this check goes by: $(sockets "${profile}")"
  [ "$(sockets "${profile}//receiver")" = "${internet},UNIX STREAM" ] ||
    fail "the receiver's profile leaves it other sockets: $(sockets "${profile}//receiver")"
  [ "$(sockets "${profile}//integration")" = "UNIX STREAM" ] ||
    fail "the installer's profile leaves it other sockets: $(sockets "${profile}//integration")"
  pass "the receiver has internet sockets and no netlink one, and the installer has neither"
  [ "$(sockets "${profile}//radio")" = "UNIX STREAM" ] ||
    fail "the radio's profile leaves it other sockets: $(sockets "${profile}//radio")"
  [ "$(sockets "${profile}//radio_agent")" = "UNIX STREAM,NETLINK RAW" ] ||
    fail "the profile of the radio's agent leaves it other sockets: $(sockets "${profile}//radio_agent")"
  [ "$(sockets "${profile}//radio_gate")" = "INET STREAM,UNIX STREAM" ] ||
    fail "the profile of the radio's gate leaves it other sockets: $(sockets "${profile}//radio_gate")"
  [ "$(sockets "${profile}//radio_decoder")" = "UNIX STREAM" ] ||
    fail "the profile of the radio's decoders leaves it other sockets: $(sockets "${profile}//radio_decoder")"
  pass "only the radio's gate has an internet socket, and only its agent a netlink one"
  # A decoder starts its program and no other one.
  decoder_starts() { # PROGRAM ARGUMENT
    docker run --rm --platform "${platform}" "${fewer[@]}" --user 7110:7110 \
      --security-opt "apparmor=${profile}//radio_decoder" --entrypoint python3 "${image}" -I -c '
import subprocess, sys
try:
    subprocess.run(sys.argv[1:], capture_output=True, timeout=60)
except PermissionError:
    print("refused")
else:
    print("started")' "$@"
  }
  [ "$(decoder_starts /usr/local/lib/radio/bin/readsb --version)" = "started" ] ||
    fail "the profile of the radio's decoders keeps them from starting their programs"
  [ "$(decoder_starts /bin/busybox true)" = "refused" ] ||
    fail "the profile of the radio's decoders lets them start another program"
  pass "the radio's decoders can start their programs, and no shell"
  refused_so_far="$(refusals | wc -l)"
fi
pass "the receiver has neither the Supervisor's token nor anything else in its environment"
# It says so only after it has tried to open one and was refused.
docker logs "${app}" >"${work}/receiver.log" 2>&1
if [ -n "${emulated}" ]; then
  grep -q -F "does not keep the receiver from opening other sockets" "${work}/receiver.log" ||
    fail "the receiver does not say that this machine cannot hold it to its sockets"
  echo "note  the receiver runs without its limit on sockets: an emulated CPU has no such filter"
else
  grep -q -F "from here on the receiver can open sockets to the network only" "${work}/receiver.log" ||
    fail "the receiver does not give up the sockets that it does not need"
  pass "the receiver can open sockets to the network only"
fi

# The radio, switched on in the same options. Its stick is not there, as when
# somebody has pulled it out: the agent runs and finds none.
radio_ask() { # PATH [curl arguments...] -> the answer to an administrator, as ingress passes the request on
  as_ingress curl -fsS -H "X-Remote-User-Groups: ${groups-system-users,system-admin}" -H "X-Remote-User-Id: $(printf '%032d' 7)" -H "X-Remote-User-Name: smoke" \
    "${@:2}" "http://${app}:8099/app/api/radio/v1/$1" 2>/dev/null
}
radio_node() { # The app's own machine, and not another one that has joined
  [ "$(radio_ask nodes | jq -c '[.nodes[] | select(.name != "Shed").state]' 2>/dev/null)" = '["online"]' ]
}
wait_for "the radio's processes to find each other" radio_node
[ "$(radio_ask me | jq -r '.role')" = "administrator" ] || fail "the radio does not know who asks"
[ "$(radio_ask devices | jq -c '.radios')" = "[]" ] || fail "the radio has found a stick that is not there"
if groups=system-users radio_ask me >/dev/null || groups="" radio_ask me >/dev/null; then
  fail "the radio answers somebody who is no administrator"
fi
pass "the radio's processes work together and answer the UI, for administrators only"

radio_pid() { # NAME, with its first letter in brackets, and USER, if there are several
  # shellcheck disable=SC2016 # expanded by the shell inside the container
  docker exec "${app}" sh -c 'for p in /proc/[0-9]*; do
      if tr "\0" " " <"$p/cmdline" 2>/dev/null | grep -q "/usr/local/bin/radio-'"$1"' "; then
        if [ -z "'"${2:-}"'" ] || [ "$(stat -c %u "$p")" = "'"${2:-}"'" ]; then echo "${p#/proc/}"; fi
      fi
    done'
}
for process in '[c]ontroller:7102:radio' '[a]pi:7101:radio' '[g]ate:7107:radio_gate' '[s]canner:7106:radio' '[d]sp:7103:radio' '[a]gent:7104:radio_agent' \
  '[d]ecoder:7110:radio_decoder' '[d]ecoder:7111:radio_decoder' '[d]ecoder:7112:radio_decoder' \
  '[d]ecoder:7113:radio_decoder' '[d]ecoder:7115:radio_decoder'; do
  IFS=: read -r name user own <<<"${process}"
  pid="$(radio_pid "${name}" "${user}")"
  [[ "${pid}" =~ ^[0-9]+$ ]] || fail "not one process, but: '${pid}' runs as the radio's ${name} with the user ${user}"
  # A process may read the environment of another one of the same user.
  docker exec -u "${user}:${user}" "${app}" cat "/proc/${pid}/environ" | tr '\0' '\n' >"${work}/radio.env"
  grep -q -x "HOME=/" "${work}/radio.env" || fail "the environment of the radio's ${name} cannot be read"
  if grep -v -x -E '(HOME|TZ|LC_CTYPE|PATH|PYTHONPATH|TMPDIR|OPENBLAS_NUM_THREADS|SDR_[A-Z_]+)=.*' "${work}/radio.env" >&2; then
    fail "the environment of the radio's ${name} holds more than it needs (above)"
  fi
  if [ "${#confined[@]}" -gt 0 ]; then
    [ "$(docker exec "${app}" cat "/proc/${pid}/attr/current")" = "${profile}//${own} (enforce)" ] ||
      fail "the radio's ${name} does not run in the profile ${own}"
  fi
done
[ "${#confined[@]}" -eq 0 ] || pass "each of the radio's processes runs in its AppArmor profile"
pass "each of the radio's processes has a user of its own, and no secret in its environment"

# Another machine brings its radios: it has the same programs, the text that an administrator
# has made in the app, and nothing else.
radio_ask me/confirmation -X POST -H "X-Cookie-Jar-Request: 1" >/dev/null ||
  fail "the radio does not take a confirmation"
invitation="$(radio_ask enrolments -H "X-Cookie-Jar-Request: 1" -H "Content-Type: application/json" \
  -d "{\"name\": \"Shed\", \"url\": \"https://${app}:8444\"}" | jq -r .text)"
machine() { # ARGUMENT... -> sdrctl on another machine, with the text of the invitation
  docker run --rm -i --network "${net}" --user 7108:7108 --read-only --cap-drop ALL \
    --entrypoint /usr/local/bin/radio-sdrctl "${image}" "$@" <<<"${invitation}"
}
[ "$(machine invitation)" = "${app} 8444" ] || fail "the text for another machine names another place"
[ "$(docker exec "${app}" stat -c '%a %u' /data/radio-gate/key.pem)" = "400 7107" ] ||
  fail "the key of the radio's gate can be read by others"
joined="$(machine join --file /dev/shm/node.json)" || fail "another machine cannot join: ${joined}"
[ "$(radio_ask nodes | jq -c '[.nodes[] | select(.name == "Shed").state]')" = '["pending"]' ] ||
  fail "a machine that has joined does not wait for a yes"
if machine join --file /dev/shm/node.json 2>/dev/null; then
  fail "a text for another machine works twice"
fi
[ "$(as_ingress curl -ks -o /dev/null -w '%{http_code}' "https://${app}:8444/api/v1/me")" = "404" ] ||
  fail "the radio's gate offers more than machines need"
pass "another machine joins at the radio's gate with a text that works once, and waits for a yes"

# As the Supervisor does before a backup, which it gives up if this fails.
hook backup_pre
hook backup_post
[ "$(docker exec "${app}" sh -c 'ls /data/radio/backups | grep -c "^manual-.*[.]db$"')" = "1" ] ||
  fail "a backup does not get a copy of the radio's settings"
[ "$(docker exec "${app}" stat -c '%a %u' /data/radio)" = "700 7102" ] ||
  fail "the radio's settings can be read by others"
docker exec "${app}" kill -9 "$(radio_pid '[d]sp')"
radio_down_seen() {
  docker logs "${app}" >"${work}/radio.log" 2>&1
  grep -q "radio.sh: dsp exited unexpectedly (code 256, signal 9)" "${work}/radio.log"
}
wait_for "s6 to notice the killed process of the radio" radio_down_seen
wait_for "the radio to come back" radio_node
status_is online || fail "the bridge went offline when a process of the radio was killed"
[ "${#confined[@]}" -eq 0 ] || nothing_refused
pass "a backup gets a whole copy of the radio's settings, and a killed process comes back"

# A backup that is put back must not let a machine in that was shut out since. The Supervisor
# tells nobody, but one file is in no backup: to the radio, its loss is a restore.
shed="$(radio_ask nodes | jq -r '.nodes[] | select(.name == "Shed").node_id')"
shed_is() { [ "$(radio_ask nodes | jq -r '.nodes[] | select(.name == "Shed").state' 2>/dev/null)" = "$1" ]; }
radio_ask "nodes/${shed}" -X PATCH -H "X-Cookie-Jar-Request: 1" -H "Content-Type: application/json" \
  -d '{"admitted": true}' >/dev/null || fail "an administrator cannot let another machine in"
shed_is offline || fail "a machine that was let in still waits"
again() { # The controller starts again, as with the app.
  local before
  before="$(radio_pid '[c]ontroller')"
  docker exec "${app}" kill -9 "${before}"
  controller_is_new() { [ "$(radio_pid '[c]ontroller')" != "${before}" ] && radio_node; }
  wait_for "the radio's controller to come back" controller_is_new
}
again
shed_is offline || fail "a machine that was let in waits again after an ordinary start"
docker exec "${app}" rm /data/this-copy
again
shed_is pending || fail "a machine is let in by a backup that was put back"
[ "${#confined[@]}" -eq 0 ] || nothing_refused
pass "after a restored backup, other machines wait for an administrator again"

# The bridge reads the receiver's counters and publishes them for Home
# Assistant: through the same per-node broker rules as everything else, so
# this also shows that those rules cover the receiver's topics.
receiver_topic() { as_ha mosquitto_sub -t "biscuit/${node}/receiver/$1" -C 1 -W 3 2>/dev/null; }
receiver_reported() { [ "$(receiver_topic status)" = "$1" ]; }
receiver_counts() { [ "$(receiver_topic state | jq -c '[.nodes, .uploads]' 2>/dev/null)" = "$1" ]; }
wait_for "the receiver to be reported to Home Assistant" receiver_reported online
wait_for "the receiver's counters to reach the broker" receiver_counts "[0,0]"
discovery="$(as_ha mosquitto_sub -t "homeassistant/+/biscuit_${node}/+/config" -v -W 5 2>/dev/null || true)"
[ "$(grep -c "/biscuit_${node}/receiver_" <<<"${discovery}")" = "10" ] ||
  fail "the receiver's ten entities are not announced to Home Assistant"
pass "the receiver is announced to Home Assistant and its counters are on the broker"

upload() { # TOKEN IDEMPOTENCY-KEY -> HTTP status of one small capture
  printf '%s\n' 'WigleWifi-1.6,appRelease=1.0,model=Biscuit' \
    'MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters' \
    'AA:BB:CC:DD:EE:FF,smoke-network,WIFI,2026-10-12 00:01:00,54.5,-1.1,-58,8' |
    as_ingress curl -s -o /dev/null -w '%{http_code}' --cacert /tmp/fleet-ca.crt \
      -H "Authorization: Bearer $1" -H "Idempotency-Key: $2" -H 'Content-Type: text/csv' \
      --data-binary @- "${ingest_url}"
}
[ "$(upload "not-a-token" first)" = "401" ] || fail "an upload without a valid token is not refused"
if as_ingress curl -s -m 5 -o /dev/null "http://${app}:8443/api/biscuit_wardrive/v1/ingest"; then
  fail "the upload port answers plain HTTP"
fi

# The path a Home Assistant user takes: register the node in the admin UI.
issued="$(as_admin -fsS -X POST -H 'Content-Type: application/json' \
  -H 'X-Cookie-Jar-Request: 1' -d '{"name":"smoke node","quota_per_hour":5}' \
  "http://${app}:8099/app/api/receiver/nodes")"
token="$(jq -r '.token' <<<"${issued}")"
[[ "${token}" =~ ^[A-Za-z0-9_-]{43}$ ]] || fail "the admin UI did not issue a node token"
[ "$(upload "${token}" first)" = "200" ] || fail "an upload with the issued token is not accepted"
[ "$(receiver_view | jq -c '[.status.sources, .status.uploads, .status.observations]')" = "[1,1,1]" ] ||
  fail "the accepted upload is not in the receiver's index"
pass "a node registered in the admin UI uploads over TLS; without its token: 401; plain HTTP: no answer"

# A lookup list is fetched by the receiver, from a host with a name. Here that
# name is the stand-in's, which refuses the connection: to get that far, the
# receiver has to be able to look a name up and to open a connection.
answer="$(as_admin -sS -X POST -H 'Content-Type: application/json' -H 'X-Cookie-Jar-Request: 1' \
  -d "$(jq -n -c --arg url "https://${lists_host}/smoke/list/main/list.json" --arg pin "$(printf '%064d' 0)" \
    '{name: "smoke list", kind: "ieee_oui", url: $url, expected_sha256: $pin}')" \
  "http://${app}:8099/app/api/data/lookups")"
[ "$(jq -r '.error' <<<"${answer}")" = "lookup_fetch_failed" ] ||
  fail "a lookup list on a host that refuses the connection was not answered as such: ${answer}"
docker logs "${app}" >"${work}/lookup.log" 2>&1
grep -q "lookup list fetch failed: error=ClientConnectorError$" "${work}/lookup.log" ||
  fail "the receiver did not get as far as the host: $(grep "lookup list fetch" "${work}/lookup.log")"
pass "the receiver looks up the host of a lookup list and connects to it"

read -r toml_mode dir_mode <<<"$(docker exec "${app}" stat -c %a /data/receiver.toml /data/receiver | tr '\n' ' ')"
if [ "${toml_mode}" != "600" ] || [ "${dir_mode}" != "700" ]; then
  fail "the receiver's configuration or state directory is readable by others"
fi
pass "receiver state is private (receiver.toml 600, /data/receiver 700)"

# Supervision: kill the receiver outright. s6 must bring it back, with the
# node still registered, and the bridge must not notice. ([r] keeps the pattern
# from matching the shell that runs it.)
# shellcheck disable=SC2016 # expanded by the shell inside the container
docker exec "${app}" sh -c 'for p in /proc/[0-9]*; do
    if tr "\0" " " <"$p/cmdline" 2>/dev/null | grep -q "wardrive-receive[r] serve"; then kill -9 "${p#/proc/}"; fi
  done'
receiver_down_seen() { # to a file first, as above: `grep -q` and pipefail
  docker logs "${app}" >"${work}/supervision.log" 2>&1
  grep -q "receiver: exited unexpectedly (code 256, signal 9)" "${work}/supervision.log"
}
wait_for "s6 to notice the killed receiver" receiver_down_seen
wait_for "the receiver to come back" receiver_ready
[ "$(upload "${token}" second)" = "200" ] || fail "the restarted receiver does not accept the node's token"
status_is online || fail "the bridge went offline when the receiver was killed"
pass "a killed receiver is restarted by s6 with its nodes intact; the bridge stays online"

# The counters follow (the bridge asks once a minute): one node, two uploads.
# Counts only: the node's name and token are not in what is published.
wait_for "the new counts to reach the broker" receiver_counts "[1,2]"
receiver_topic state >"${work}/receiver-state.json"
if grep -q -F -e "smoke node" -e "${token}" "${work}/receiver-state.json"; then
  fail "the receiver's published state carries a node name or token"
fi
pass "Home Assistant sees the receiver's counts change, and only counts"

# While a backup is made nothing is written, and all that was is in the index itself.
hook backup_pre
[ "$(upload "${token}" third)" = "503" ] || fail "an upload is accepted while a backup is made"
if docker exec "${app}" test -s /data/receiver/wardrive.sqlite3-wal; then
  fail "a backup would hold an index whose last changes are in another file"
fi
hook backup_post
[ "$(upload "${token}" third)" = "200" ] || fail "no upload is accepted after a backup"
pass "uploads wait while a backup is made, and are accepted again after it"

docker stop -t 30 "${app}" >/dev/null
docker logs "${app}" >"${work}/receiver.log" 2>&1
grep -q "wardrive_receiver.service.server: shutting down" "${work}/receiver.log" ||
  fail "the receiver was killed instead of shutting down on stop"
grep "shutting down" "${work}/receiver.log" | grep -v wardrive_receiver >"${work}/bridge-stop.log" || true
[ -s "${work}/bridge-stop.log" ] || fail "the bridge was killed instead of shutting down on stop"
if grep -q -F -e "${token}" -e "${node_pw}" "${work}/receiver.log"; then
  fail "a node token or the broker password appears in the log"
fi
wait_for "the node to report offline" status_is offline
pass "clean shutdown of both programs; no token in the log"

# ---------------------------------------------------------------------------
echo "== 5. first install: the manifest's defaults and nothing in /ssl"
# ---------------------------------------------------------------------------
# What an install from the app store has before the operator has done
# anything: no connection profile chosen and no CA certificate. The app must
# stay up under s6, connect to nothing, and ask in its log and in its own
# interface which of the two profiles to use (set-up findings, ADR-0014). No
# install is put on the plain-text profile without that choice.
docker rm "${app}" >/dev/null
mkdir "${work}/first-data" "${work}/first-ssl"
python3 - "${repo}/addon/config.yaml" >"${work}/first-data/options.json" <<'PY'
import json
import sys

import yaml

with open(sys.argv[1], encoding="utf-8") as fh:
    json.dump(yaml.safe_load(fh)["options"], sys.stdout)
PY
chmod a+rx "${work}/first-ssl"
# The token the Supervisor gives every app, present from the first start as it
# is on a real host.
supervisor_token="$(openssl rand -hex 32)"
to_supervisor=(-e "SUPERVISOR_TOKEN=${supervisor_token}")
start_first() {
  docker run -d --name "${app}" --platform "${platform}" --network "${net}" \
    "${to_supervisor[@]}" "${fewer[@]}" "${confined[@]}" \
    -v "${work}/first-data:/data" -v "${work}/first-ssl:/ssl:ro" \
    -v "${work}/homeassistant:/homeassistant" "${image}" >/dev/null
}
# Home Assistant's configuration folder as the manifest maps it: with secrets,
# sign-in tokens and an integration of somebody else's.
mkdir -p "${work}/homeassistant/.storage" "${work}/homeassistant/custom_components/other"
echo "wifi_password: not-for-the-app" >"${work}/homeassistant/secrets.yaml"
echo '{"tokens": "not-for-the-app"}' >"${work}/homeassistant/.storage/auth"
echo '{"domain": "other"}' >"${work}/homeassistant/custom_components/other/manifest.json"
docker rm -f "${info}" >/dev/null
start_first

setup_view() { as_ingress curl -fsS "http://${app}:8099/app/api/overview" 2>/dev/null; }
# The broker's findings. BLE-01 (no Bluetooth: this container has no D-Bus) is
# checked on its own below, and HOST-01 is there where AppArmor is not.
broker_findings() { setup_view | jq -c '.setup |= map(select(.code | startswith("MQTT-")))'; }
setup_is() { [ "$(broker_findings | jq -c '[.mqtt_connected, [.setup[] | [.code, .rechecked]]]')" = "$1" ]; }
wait_for "the app to ask for a connection profile" setup_is '[false,[["MQTT-02",false]]]'
[ "$(broker_findings | jq -r '.setup[0].problem')" = "mqtt_connection is ask: how to reach the MQTT broker has not been chosen yet" ] ||
  fail "the finding does not name the option: $(setup_view | jq -c '.setup')"
broker_findings | jq -e '.setup[0].fix | contains("mqtt_connection to homeassistant") and contains("to tls")' >/dev/null ||
  fail "the finding's fix does not name both profiles"
link_is '{"profile":"ask","tier":"","shared_account":false}' ||
  fail "an install that has not chosen a profile reports a connection tier"
pass "with no profile chosen the UI answers and names the option and both choices (MQTT-02)"

finding_logged() { # to a file first, as above: `grep -q` and pipefail
  docker logs "${app}" >"${work}/first.log" 2>&1
  grep -q -F "not connecting to the MQTT broker until that is resolved" "${work}/first.log"
}
wait_for "the set-up finding in the log" finding_logged
[ "$(grep -c -F "set-up needed [MQTT-02] mqtt_connection is ask: how to reach the MQTT broker has not been chosen yet." "${work}/first.log")" = "1" ] ||
  fail "the set-up finding is not in the log exactly once"
if grep -q -e "Traceback" -e "connecting to the MQTT broker at" -e "connecting to the MQTT broker the" "${work}/first.log"; then
  fail "the bridge raised, or tried a broker, with a set-up finding outstanding"
fi
[ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "${app}")" = "true 0" ] ||
  fail "the app did not stay up with a set-up finding outstanding"
status_is offline || fail "the node's status changed although nothing may connect"
pass "the app stays up under s6, logs the finding once and opens no broker connection"

# No Bluetooth here (no system D-Bus in the container): one finding that
# clears by itself, one log line for it, and no traceback, however long the
# app runs. Before alpha.6 this was a warning every 30 seconds.
ble_finding() { setup_view | jq -e '[.setup[] | select(.code == "BLE-01") | .rechecked] == [true]' >/dev/null; }
wait_for "the Bluetooth set-up finding" ble_finding
docker logs "${app}" >"${work}/first.log" 2>&1
[ "$(grep -c -F "set-up needed [BLE-01] " "${work}/first.log")" = "1" ] ||
  fail "the Bluetooth finding is not in the log exactly once"
[ "$(grep -c -F "Bluetooth discovery failed (" "${work}/first.log")" = "1" ] ||
  fail "discovery failures are logged more than once for one cause"
pass "no Bluetooth on the host is one finding (BLE-01) and one log line, no traceback"

# Nothing answers as the Supervisor here, so the app's sidebar entry cannot be
# switched on: said once, and asked for again at the next start (section 6).
sidebar_given_up() {
  docker logs "${app}" >"${work}/first.log" 2>&1
  grep -q -F "sidebar entry not switched on (unreachable" "${work}/first.log"
}
wait_for "the app to give up on its sidebar entry for now" sidebar_given_up
[ ! -e "${work}/first-data/sidebar-entry-added" ] ||
  fail "the app will not ask for its sidebar entry again, although nothing took the request"
pass "without a Supervisor to ask, the sidebar entry is left for the next start"

# -- the integration, in Home Assistant's folder -----------------------------
ha_folder="${work}/homeassistant"
# As the static check in section 1, less the installer's own note.
arrived="$(cd "${ha_folder}/custom_components" && as_root sh -c "find the_cookie_jar -type f ! -name .installed-by-the-app.json | LC_ALL=C sort | xargs sha256sum")"
[ "${arrived}" = "${source_tree}" ] ||
  fail "what the app installed in Home Assistant is not custom_components/the_cookie_jar"
grep -q -F "integration: installed version ${version} in Home Assistant" "${work}/first.log" ||
  fail "the app does not say that it installed the integration"
[ ! -e "${ha_folder}/.the_cookie_jar" ] || fail "the installer left its work folder behind"
installer_said() { docker exec "${app}" cat /run/the-cookie-jar/integration.json | jq -r "$1"; }
[ "$(installer_said '.outcome + " " + .version')" = "installed ${version}" ] ||
  fail "the installer's outcome is not recorded for the interface"
# Through env, as run.sh starts it: what `docker exec` starts itself is always
# in the app's own profile.
install_again() { docker exec "${app}" env -i HOME=/ /usr/local/bin/install-integration "$1" 2>/dev/null; }
install_again install
[ "$(installer_said .outcome)" = "current" ] || fail "an integration that is in place is not left as it is"
pass "the first start puts the integration into Home Assistant, whole; the next one leaves it as it is"

as_root sh -c "echo '# mine' >>'${ha_folder}/custom_components/the_cookie_jar/const.py'"
install_again install
[ "$(installer_said .outcome)" = "updated" ] || fail "a copy somebody has changed is left in place"
kept="$(installer_said '.changed | join(" ")')"
[[ "${kept}" =~ ^\.the_cookie_jar/changed-1-[0-9a-f]{6}$ ]] || fail "a copy somebody has changed is not reported"
[ "$(tail -n 1 "${ha_folder}/${kept}/const.py")" = "# mine" ] || fail "the changed copy is not kept"
cmp -s "${repo}/custom_components/the_cookie_jar/const.py" "${ha_folder}/custom_components/the_cookie_jar/const.py" ||
  fail "the app's own copy is not back in its place"
pass "a copy somebody has changed is replaced, kept and reported"

if [ "${#confined[@]}" -gt 0 ]; then
  [ "$(installer_said .confined)" = "true" ] || fail "the installer does not run in its own profile"
  nothing_refused
  # The app's own processes are root and the folder is mapped for writing, so
  # nothing but the profile is in the way: a container without it can read this.
  [ "$(docker run --rm --platform "${platform}" -v "${ha_folder}:/homeassistant:ro" --entrypoint cat \
    "${image}" /homeassistant/secrets.yaml)" = "$(cat "${ha_folder}/secrets.yaml")" ] ||
    fail "the stand-in for secrets.yaml cannot be read at all: the checks below would show nothing"
  docker exec "${app}" cat /data/options.json >/dev/null || fail "the app cannot read its own data"
  # `touch` on a file that is there proves nothing: it sets the file's times,
  # which AppArmor does not decide on. On a name that is not, it creates a file.
  for refused in \
    "cat /homeassistant/secrets.yaml" \
    "cat /homeassistant/.storage/auth" \
    "ls /homeassistant" \
    "cat /homeassistant/custom_components/the_cookie_jar/manifest.json" \
    "tee -a /homeassistant/custom_components/the_cookie_jar/manifest.json" \
    "cp /data/options.json /homeassistant/custom_components/the_cookie_jar/manifest.json" \
    "cp /data/options.json /homeassistant/custom_components/other/__init__.py" \
    "touch /homeassistant/custom_components/the_cookie_jar/new.py" \
    "rm /homeassistant/custom_components/the_cookie_jar/manifest.json" \
    "mv /homeassistant/secrets.yaml /homeassistant/moved.yaml" \
    "chmod 666 /homeassistant/secrets.yaml" \
    "ln -s /homeassistant/secrets.yaml /homeassistant/custom_components/the_cookie_jar/x" \
    "cp /data/options.json /usr/local/bin/install-integration" \
    "cp /data/options.json /usr/share/the-cookie-jar/integration/the_cookie_jar/manifest.json" \
    "cp /data/options.json /app/biscuit_bridge/__init__.py"; do
    # shellcheck disable=SC2086 # a command and its arguments
    if docker exec "${app}" ${refused} >/dev/null 2>&1; then
      fail "the app's profile allows: ${refused}"
    fi
  done
  pass "the app's processes cannot read or change Home Assistant's files, nor the installer or what it installs"
  # Asked for on purpose, all of these; and a log without them would show nothing.
  refused_so_far="$(refusals | wc -l)"
  [ "${refused_so_far}" -gt 0 ] || fail "the kernel's log does not show what the profile refuses"
fi

install_again remove
[ "$(installer_said .outcome)" = "removed" ] || fail "the integration cannot be taken away again"
[ "$(as_root ls "${ha_folder}/custom_components")" = "other" ] ||
  fail "after removal the custom_components folder is not what it was"
# From the Marketplace, HACS or by hand: a copy without the installer's note.
as_root cp -r "${repo}/custom_components/the_cookie_jar" "${ha_folder}/custom_components/"
as_root sh -c "echo '{\"version\": \"0.0.1\"}' >'${ha_folder}/custom_components/the_cookie_jar/manifest.json'"
for action in install remove; do
  install_again "${action}"
  [ "$(installer_said '.outcome + " " + .version')" = "elsewhere 0.0.1" ] ||
    fail "a copy the app did not put there is not recognised (${action})"
done
grep -q '"0.0.1"' "${ha_folder}/custom_components/the_cookie_jar/manifest.json" ||
  fail "a copy the app did not put there was changed"
as_root rm -r "${ha_folder}/custom_components/the_cookie_jar"
pass "the integration can be taken away again, and a copy from elsewhere is left alone"

docker stop -t 30 "${app}" >/dev/null
docker logs "${app}" >"${work}/first.log" 2>&1
grep -q "shutting down" "${work}/first.log" ||
  fail "the bridge was killed instead of shutting down on SIGTERM"
pass "clean shutdown without a broker connection"

# ---------------------------------------------------------------------------
echo "== 6. stock install: the homeassistant profile and the announced broker"
# ---------------------------------------------------------------------------
# The layout a Home Assistant OS host has with the Mosquitto broker app and no
# certificates: one plain listener on 1883, the `addons` and `homeassistant`
# system accounts, no ACL, and a service entry in the Supervisor that names the
# broker and carries the `addons` password. The mutual-TLS broker goes first,
# so the name core-mosquitto can only mean the stock one.
docker rm -f "${broker}" >/dev/null
docker rm "${app}" >/dev/null
mkdir "${work}/stock" "${work}/registry" "${work}/api"
addons_pw="$(openssl rand -hex 32)"
core_pw="$(openssl rand -hex 32)"
printf '%s\n' 'listener 1883' 'allow_anonymous false' \
  'password_file /mosquitto/config/passwd' 'persistence false' >"${work}/stock/mosquitto.conf"
docker run --rm --user "$(id -u):$(id -g)" -v "${work}/stock:/mosquitto/config" \
  --entrypoint sh "${broker_image}" -c "
    mosquitto_passwd -b -c /mosquitto/config/passwd addons ${addons_pw} &&
    mosquitto_passwd -b /mosquitto/config/passwd homeassistant ${core_pw}"
chmod -R a+rX "${work}/stock"

# The parts of the Supervisor this app uses, with the app's token: its service
# registry, GET /services/mqtt, and the app's own options, POST
# /addons/self/options, where the app switches its sidebar entry on once. The
# registry says "Service not enabled" (HTTP 400) until the entry file exists,
# which is what the Supervisor answers while no broker app is running, and gives
# the entry once it does. It listens in both places a current Supervisor does: on
# the network, where it wants the token, and on a socket, where whoever opens it
# is this app and a token has no place. The log records what was asked, and which
# way.
cat >"${work}/registry/supervisor.py" <<'PY'
import http.server
import json
import os
import pathlib
import socket
import socketserver
import sys
import threading

TOKEN = os.environ["SUPERVISOR_TOKEN"]
ENTRY = pathlib.Path(sys.argv[1])
SOCKET = sys.argv[2]


class Registry(http.server.BaseHTTPRequestHandler):
    def _token_ok(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def address_string(self):
        return "network"

    def do_GET(self):
        if not self._token_ok():
            self._send(401, {"result": "error", "message": "Unauthorized"})
        elif self.path != "/services/mqtt":
            self._send(404, {"result": "error", "message": "Not found"})
        elif not ENTRY.exists():
            self._send(400, {"result": "error", "message": "Service not enabled"})
        else:
            self._send(200, {"result": "ok", "data": json.loads(ENTRY.read_text())})

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if not self._token_ok():
            self._send(401, {"result": "error", "message": "Unauthorized"})
        elif self.path != "/addons/self/options":
            self._send(404, {"result": "error", "message": "Not found"})
        elif asked != {"ingress_panel": True}:
            self._send(400, {"result": "error", "message": "Not the sidebar entry"})
        else:
            self._send(200, {"result": "ok", "data": {}})

    def _send(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class OnSocket(Registry):
    def _token_ok(self):
        return "Authorization" not in self.headers

    def do_GET(self):
        if self.path == "/info" and self._token_ok():
            self._send(200, {"result": "ok", "data": {"supervisor": "2026.12.4"}})
        else:
            super().do_GET()

    def address_string(self):
        return "socket"


class SocketServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


by_socket = SocketServer(SOCKET, OnSocket)
os.chmod(SOCKET, 0o600)
threading.Thread(target=by_socket.serve_forever, daemon=True).start()
http.server.ThreadingHTTPServer(("0.0.0.0", 80), Registry).serve_forever()
PY
chmod -R a+rX "${work}/registry"
# Where the Supervisor binds the socket of an app: AppArmor may go by this path, and not
# by the one that the app opens it under.
its_folder=/run/os/supervisor/apps/the_cookie_jar
docker run -d --name "${registry}" --platform "${platform}" --network "${net}" \
  --network-alias supervisor -e "SUPERVISOR_TOKEN=${supervisor_token}" -e PYTHONUNBUFFERED=1 \
  -v "${work}/registry:/registry:ro" -v "${work}/api:${its_folder}" --entrypoint python3 "${image}" \
  /registry/supervisor.py /registry/mqtt.json "${its_folder}/supervisor.sock" >/dev/null

# The operator's one action: choose the profile. Everything else stays at the
# manifest's defaults, including a host, port and user name that do not apply.
jq '.mqtt_connection = "homeassistant"' "${work}/first-data/options.json" >"${work}/options.next"
cat "${work}/options.next" >"${work}/first-data/options.json"
start_first

wait_for "the app to report that no broker is announced" setup_is '[false,[["MQTT-01",true]]]'
broker_findings | jq -e '.setup[0].fix | contains("Mosquitto broker app") and contains("checked again")' >/dev/null ||
  fail "the finding does not say to start the broker app, or that it is checked again"
[ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "${app}")" = "true 0" ] ||
  fail "the app did not stay up while no broker is announced"
pass "with no broker announced the app waits and says so (MQTT-01, checked again by itself)"

# The broker app starts and registers itself. Nothing restarts the bridge.
docker run -d --name "${stock}" --network "${net}" --network-alias core-mosquitto \
  -v "${work}/stock:/mosquitto/config:ro" "${broker_image}" >/dev/null
as_core() { # mosquitto client inside the stock broker, as Home Assistant Core's account
  docker exec "${stock}" "$1" -h localhost -p 1883 -u homeassistant -P "${core_pw}" "${@:2}"
}
stock_up() { as_core mosquitto_pub -t "biscuit/smoke/ready" -m 1 2>/dev/null; }
wait_for "the stock broker" stock_up
if docker exec "${stock}" mosquitto_pub -h localhost -p 1883 -t "biscuit/smoke/ready" -m 1 2>/dev/null; then
  fail "the stock broker accepts a client without an account"
fi
# Written beside the entry and renamed, so the registry never reads half of it.
jq -n --arg password "${addons_pw}" '{addon: "core_mosquitto", host: "core-mosquitto", port: 1883,
  ssl: false, protocol: "3.1.1", username: "addons", password: $password}' >"${work}/registry/mqtt.next"
chmod a+r "${work}/registry/mqtt.next"
mv "${work}/registry/mqtt.next" "${work}/registry/mqtt.json"

stock_status_is() { [ "$(as_core mosquitto_sub -t "biscuit/${node}/status" -C 1 -W 3 2>/dev/null)" = "$1" ]; }
wait_for "the node to join the announced broker" stock_status_is online
wait_for "the finding to clear once the broker is joined" setup_is '[true,[]]'
[ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "${app}")" = "true 0" ] ||
  fail "the app was restarted to join the announced broker"
pass "the node joins the broker the Supervisor announces, without a restart"

# The tier is never left for the operator to work out.
link_is '{"profile":"homeassistant","tier":"local","shared_account":true}' ||
  fail "the UI does not report the local tier on the shared service account"
[ "$(as_core mosquitto_sub -t "biscuit/${node}/connection" -C 1 -W 5 2>/dev/null)" = "local" ] ||
  fail "the connection tier is not published for Home Assistant"
as_core mosquitto_sub -t "homeassistant/sensor/biscuit_${node}/broker_connection/config" -C 1 -W 5 >/dev/null 2>&1 ||
  fail "no Home Assistant entity for the connection tier"
docker logs "${app}" >"${work}/stock.log" 2>&1
grep -q -F "mqtt_connection is homeassistant: plain MQTT to core-mosquitto:1883 (core_mosquitto) inside this host, with the Supervisor's shared service account." "${work}/stock.log" ||
  fail "the log does not say which broker, transport and account are in use"
grep -q -F "This connection is not protected from other apps on this host" "${work}/stock.log" ||
  fail "the log does not state the limit of the local tier"
pass "the tier is visible: UI, log (with its limit), a retained topic and an entity"

# The service password lives in the bridge's memory only. (s6 keeps the
# container's environment, the token included, under /run; that is the
# Supervisor's own hand-over and the password is not part of it.)
if grep -q -F -e "${addons_pw}" -e "${supervisor_token}" "${work}/stock.log"; then
  fail "the service password or the Supervisor token appears in the log"
fi
# Regular files only: /run holds s6's FIFOs and sockets, and reading a FIFO
# nobody writes to never returns.
held_in() { # NEEDLE DIRECTORY... -> true when a regular file there holds NEEDLE
  [ -n "$(docker exec "${app}" find "${@:2}" -type f -exec grep -l -F -e "$1" {} + 2>/dev/null)" ]
}
if held_in "${addons_pw}" /data /tmp /run; then
  fail "the service password is written to disk"
fi
if held_in "${supervisor_token}" /data /tmp; then
  fail "the Supervisor token is written to the app's own files"
fi
# The check itself must be able to find something: the token is in s6's copy
# of the container environment.
held_in "${supervisor_token}" /run ||
  fail "the search for secrets on disk finds nothing even where one is known to be"
docker logs "${registry}" >"${work}/registry.log" 2>&1
grep -q -F '"GET /services/mqtt HTTP/1.1" 200' "${work}/registry.log" ||
  fail "the stand-in Supervisor never served the MQTT service entry"
if grep -q -v -F -e '"GET /services/mqtt HTTP/1.1"' -e '"GET /core/websocket HTTP/1.1"' \
  -e '"POST /addons/self/options HTTP/1.1" 200' "${work}/registry.log"; then
  fail "the app asked the Supervisor for something other than the MQTT service entry, its sidebar entry and Home Assistant"
fi
[ "$(grep -c -F '"POST /addons/self/options HTTP/1.1" 200' "${work}/registry.log")" = 1 ] ||
  fail "the app did not switch its sidebar entry on, or did it more than once"
pass "the service password is neither logged nor written to disk; the Supervisor is asked for nothing but the MQTT service entry, Home Assistant's API and, once, the sidebar entry"

docker stop -t 30 "${app}" >/dev/null
docker logs "${app}" >"${work}/stock.log" 2>&1
grep -q "shutting down" "${work}/stock.log" ||
  fail "the bridge was killed instead of shutting down on SIGTERM"
wait_for "the node to report offline on the announced broker" stock_status_is offline
pass "clean shutdown: the node goes offline on the announced broker"

# The same install where the Supervisor gives the app a socket and no token, which
# is what the network and the token are being replaced by. The folder is mounted
# as the Supervisor mounts it.
if grep -q '^socket ' "${work}/registry.log"; then
  fail "the app used a socket that its container was not told of"
fi
docker rm "${app}" >/dev/null
to_supervisor=(-e SUPERVISOR_SOCKET=/run/supervisor/api/supervisor.sock -v "${work}/api:/run/supervisor/api:ro")
start_first
wait_for "the node to join the broker announced over the socket" stock_status_is online
if docker exec "${app}" test -e /run/s6/container_environment/SUPERVISOR_TOKEN; then
  fail "the container has a token: this shows nothing about the socket"
fi
docker logs "${app}" >"${work}/stock.log" 2>&1
grep -q -F "reaching the Supervisor over the socket it gave this app" "${work}/stock.log" ||
  fail "the log does not say how the app reaches the Supervisor"
docker logs "${registry}" >"${work}/registry.log" 2>&1
grep -q -E '^socket .*"GET /services/mqtt HTTP/1.1" 200' "${work}/registry.log" ||
  fail "the service entry was not read over the socket"
socket_asked_for_home_assistant() {
  docker logs "${registry}" >"${work}/registry.log" 2>&1
  grep -q -E '^socket .*"GET /core/websocket HTTP/1.1"' "${work}/registry.log"
}
wait_for "the app to ask for Home Assistant over the socket" socket_asked_for_home_assistant
# Who is an administrator rests on the Supervisor's version, which is asked there as well.
as_admin -fsS "http://${app}:8099/app/api/control/devices" >/dev/null ||
  fail "with a socket and no token an administrator is not known as one"
docker logs "${registry}" >"${work}/registry.log" 2>&1
grep -q -E '^socket .*"GET /info HTTP/1.1" 200' "${work}/registry.log" ||
  fail "the Supervisor's version was not read over the socket"
[ "${#confined[@]}" -eq 0 ] || nothing_refused
docker stop -t 30 "${app}" >/dev/null
to_supervisor=(-e "SUPERVISOR_TOKEN=${supervisor_token}")
pass "with a socket and no token the app does the same: the announced broker, Home Assistant and who is an administrator"

# The operator's own broker without TLS (owner decision 4): the hidden switch,
# under tls, to a broker on this host. Then the switch together with
# homeassistant, which is a conflict and connects to nothing.
docker rm "${app}" >/dev/null
# Kept to put back afterwards: section 7 starts from the stock install's options.
cp "${work}/first-data/options.json" "${work}/stock-options.json"
jq --arg password "${addons_pw}" '.mqtt_connection = "tls" | .mqtt_plain_text = true
  | .mqtt_host = "core-mosquitto" | .mqtt_port = 1883 | .mqtt_username = "addons"
  | .mqtt_password = $password' "${work}/first-data/options.json" >"${work}/options.next"
cat "${work}/options.next" >"${work}/first-data/options.json"
start_first
wait_for "the node to join its own broker over plain MQTT" stock_status_is online
wait_for "the plain-MQTT tier in the UI" link_is '{"profile":"plain","tier":"local","shared_account":false}'
[ "$(as_core mosquitto_sub -t "biscuit/${node}/connection" -C 1 -W 5 2>/dev/null)" = "local" ] ||
  fail "the plain-MQTT tier is not published for Home Assistant"
docker logs "${app}" >"${work}/stock.log" 2>&1
grep -q -F "mqtt_plain_text is true: plain MQTT, not encrypted, to core-mosquitto:1883, a broker on this host." "${work}/stock.log" ||
  fail "the log does not warn that the connection is not encrypted"
if grep -q -F -e "${addons_pw}" "${work}/stock.log"; then
  fail "the broker password appears in the log"
fi
pass "plain MQTT by the hidden opt-in: connects to a broker on this host, tier local, warned of"

docker stop -t 30 "${app}" >/dev/null
docker rm "${app}" >/dev/null
jq '.mqtt_connection = "homeassistant"' "${work}/first-data/options.json" >"${work}/options.next"
cat "${work}/options.next" >"${work}/first-data/options.json"
start_first
wait_for "the conflict between the two choices" setup_is '[false,[["MQTT-12",false]]]'
pass "plain MQTT with homeassistant is a set-up finding (MQTT-12), not a silent choice"
docker stop -t 30 "${app}" >/dev/null
cat "${work}/stock-options.json" >"${work}/first-data/options.json"

# ---------------------------------------------------------------------------
echo "== 7. the Mosquitto app as shipped: logins and an access list (${platform})"
# ---------------------------------------------------------------------------
# The broker most Home Assistant hosts run, as it ships: the Mosquitto app's
# own image, started the way the Supervisor starts it (s6 as PID 1, options
# from the Supervisor, /share and /ssl mapped, /data its own), against a
# stand-in for the parts of the Supervisor it uses: its options, the service
# registry it announces itself in, the discovery call, and the check of a Home
# Assistant login. The app gets a login of its own (`logins`) and the access
# list its documentation describes (`customize` -> `acl_file`).
#
# What is measured is what that access list does, because ADR-0014 rests on
# it: whether a login can be held to its own topics on this broker. Then The
# Cookie Jar joins the broker the app announced, with its own login, and
# refuses an attack command sent over MQTT (ADR-0014, rule 7).
docker stop -t 30 "${app}" >/dev/null 2>&1 || true
docker rm -f "${app}" "${stock}" "${registry}" >/dev/null
mkdir -p "${work}/appsup/state" "${work}/share/mosquitto" "${work}/mosquitto-ssl"
cj_pw="$(openssl rand -hex 32)"
visitor_pw="$(openssl rand -hex 32)"

# The Mosquitto app's options as the Supervisor would hand them over: the
# manifest's defaults, one login for The Cookie Jar, and the customize folder.
jq -n --arg password "${cj_pw}" '{logins: [{username: "cookie-jar", password: $password}],
  log_dest: [], log_type: [], require_certificate: false, certfile: "fullchain.pem",
  keyfile: "privkey.pem", customize: {active: true, folder: "mosquitto"}}' \
  >"${work}/appsup/options.json"
# A Home Assistant user, checked by the Supervisor when it logs in to the broker.
jq -n --arg password "${visitor_pw}" '{"ha-visitor": $password}' >"${work}/appsup/users.json"

# The access list, as the app's documentation lays it out: the two system
# accounts keep everything, The Cookie Jar's login gets its own subtree and its
# discovery entries, and nobody else is listed. Under Mosquitto's own rules an
# unlisted login may do nothing at all.
printf '%s\n' 'acl_file /share/mosquitto/accesscontrollist' >"${work}/share/mosquitto/acl.conf"
printf '%s\n' 'user addons' 'topic readwrite #' '' 'user homeassistant' 'topic readwrite #' '' \
  'user cookie-jar' "topic readwrite biscuit/${node}/#" \
  "topic write homeassistant/+/biscuit_${node}/#" >"${work}/share/mosquitto/accesscontrollist"
# Proof that the folder is read at all: one more file, with an effect that can
# be seen from outside (a listener on 1885, inside the container only).
printf '%s\n' 'listener 1885 127.0.0.1' 'protocol mqtt' >"${work}/share/mosquitto/probe.conf"

cat >"${work}/appsup/supervisor.py" <<'PY'
"""The parts of the Supervisor that the Mosquitto app and The Cookie Jar use."""

import http.server
import json
import os
import pathlib
import sys
import uuid

TOKEN = os.environ["SUPERVISOR_TOKEN"]
HERE = pathlib.Path(sys.argv[1])
STATE = pathlib.Path(sys.argv[2])
ENTRY = STATE / "mqtt.json"


class Supervisor(http.server.BaseHTTPRequestHandler):
    def _token_ok(self):
        # bashio sends the token as a bearer token; the app's nginx forwards
        # login checks with X-Supervisor-Token.
        return self.headers.get("Authorization") == f"Bearer {TOKEN}" or (
            self.headers.get("X-Supervisor-Token") == TOKEN
        )

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def _send(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _ok(self, data=None):
        self._send(200, {"result": "ok", "data": data if data is not None else {}})

    def _refuse(self, status, message):
        self._send(status, {"result": "error", "message": message})

    def do_GET(self):
        if not self._token_ok():
            return self._refuse(401, "Unauthorized")
        if self.path == "/addons/self/options/config":
            return self._ok(json.loads((HERE / "options.json").read_text()))
        if self.path == "/services/mqtt":
            if not ENTRY.exists():
                return self._refuse(400, "Service not enabled")
            return self._ok(json.loads(ENTRY.read_text()))
        return self._refuse(404, "Not found")

    def do_POST(self):
        if not self._token_ok():
            return self._refuse(401, "Unauthorized")
        if self.path == "/services/mqtt":
            # The Supervisor names the app that announced the service.
            entry = {**self._body(), "addon": "core_mosquitto"}
            nxt = STATE / "mqtt.next"
            nxt.write_text(json.dumps(entry))
            nxt.replace(ENTRY)
            return self._ok()
        if self.path == "/discovery":
            self._body()
            return self._ok({"uuid": uuid.uuid4().hex})
        if self.path == "/auth":
            body = self._body()
            users = json.loads((HERE / "users.json").read_text())
            password = body.get("password")
            if password is not None and users.get(body.get("username")) == password:
                return self._ok({"group_ids": []})
            return self._refuse(401, "Unauthorized")
        return self._refuse(404, "Not found")

    def do_DELETE(self):
        if not self._token_ok():
            return self._refuse(401, "Unauthorized")
        if self.path == "/services/mqtt":
            ENTRY.unlink(missing_ok=True)
            return self._ok()
        return self._refuse(404, "Not found")


http.server.ThreadingHTTPServer(("0.0.0.0", 80), Supervisor).serve_forever()
PY
chmod -R a+rX "${work}/appsup" "${work}/share" "${work}/mosquitto-ssl"
chmod a+rwx "${work}/appsup/state"
docker run -d --name "${appsup}" --platform "${platform}" --network "${net}" \
  --network-alias supervisor -e "SUPERVISOR_TOKEN=${supervisor_token}" -e PYTHONUNBUFFERED=1 \
  -v "${work}/appsup:/appsup" --entrypoint python3 "${image}" \
  /appsup/supervisor.py /appsup /appsup/state >/dev/null

# The Mosquitto app. The hostname is what it announces; /data is its own.
docker run -d --name "${mosq}" --platform "${platform}" --network "${net}" \
  --hostname core-mosquitto --network-alias core-mosquitto \
  -e "SUPERVISOR_TOKEN=${supervisor_token}" --tmpfs /data \
  -v "${work}/share:/share:ro" -v "${work}/mosquitto-ssl:/ssl:ro" \
  "${mosquitto_app_image}" >/dev/null

announced() { [ -s "${work}/appsup/state/mqtt.json" ]; }
wait_for "the Mosquitto app to announce itself to the Supervisor" announced
jq -e '.addon == "core_mosquitto" and .host == "core-mosquitto" and .port == 1883 and .ssl == false
  and .username == "addons" and (.password | length) == 64' "${work}/appsup/state/mqtt.json" >/dev/null ||
  fail "the Mosquitto app's service entry is not the one ADR-0014 describes"
addons_pw="$(jq -r .password "${work}/appsup/state/mqtt.json")"
pass "the Mosquitto app ${mosquitto_app_image%%@*} starts and announces core-mosquitto:1883, plain, as addons"

mosq_client() { # TOOL USER PASSWORD ARGS... -> a client inside the Mosquitto app, on 1883
  docker exec "${mosq}" "$1" -h localhost -p 1883 -u "$2" -P "$3" "${@:4}"
}
logs_in() { mosq_client mosquitto_pub "$1" "$2" -t "probe/login" -m 1 -q 1 2>/dev/null; }
wait_for "the broker to accept the system account" logs_in addons "${addons_pw}"
logs_in cookie-jar "${cj_pw}" || fail "the login from the app's options is refused"
logs_in ha-visitor "${visitor_pw}" || fail "a Home Assistant login is refused"
if logs_in cookie-jar "${visitor_pw}" || logs_in nobody "${cj_pw}"; then
  fail "the broker accepts a wrong password or an unknown user"
fi
docker exec "${mosq}" mosquitto_pub -h 127.0.0.1 -p 1885 -u addons -P "${addons_pw}" \
  -t probe/folder -m 1 2>/dev/null ||
  fail "the customize folder is not read (the listener it adds is not there)"
pass "logins: the app's own and Home Assistant's are accepted, wrong ones refused; the customize folder is read"

reaches() { # TOPIC USER PASSWORD -> true when that login's publish reaches a subscriber with every right
  local mark
  mark="$(openssl rand -hex 8)"
  mosq_client mosquitto_sub addons "${addons_pw}" -t "$1" -C 1 -W 10 >"${work}/seen" 2>/dev/null &
  local sub=$!
  sleep 3
  mosq_client mosquitto_pub "$2" "$3" -t "$1" -m "${mark}" -q 1 2>/dev/null || true
  wait "${sub}" || true
  [ "$(cat "${work}/seen")" = "${mark}" ]
}
reads() { # TOPIC USER PASSWORD -> true when that login receives what is published there
  local mark
  mark="$(openssl rand -hex 8)"
  mosq_client mosquitto_sub "$2" "$3" -t "$1" -C 1 -W 10 >"${work}/seen" 2>/dev/null &
  local sub=$!
  sleep 3
  mosq_client mosquitto_pub addons "${addons_pw}" -t "$1" -m "${mark}" -q 1 2>/dev/null || true
  wait "${sub}" || true
  [ "$(cat "${work}/seen")" = "${mark}" ]
}
# The measurement itself works: a login with every right reaches the subscriber.
reaches "biscuit/${node}/probe" homeassistant "$(docker exec "${mosq}" jq -r .homeassistant.password /data/system_user.json)" ||
  fail "the probe cannot see a publish that every rule allows"
# Measured on Mosquitto app 7.1.3: its login plugin answers every logged-in
# user as a superuser, and Mosquitto asks it before the access list, so the
# list is never consulted. If any line below fails, the app now enforces its
# access list: revisit ADR-0014 rule 7 and the guide in homeassistant/mosquitto.
reaches "outside/probe" cookie-jar "${cj_pw}" ||
  fail "the access list now stops the app's login publishing outside its subtree"
reads "outside/probe" cookie-jar "${cj_pw}" ||
  fail "the access list now stops the app's login reading outside its subtree"
reaches "biscuit/${node}/cmd" ha-visitor "${visitor_pw}" ||
  fail "the access list now stops an unlisted Home Assistant login publishing commands"
pass "measured: the access list does not restrict any login; anything that can log in can publish to biscuit/${node}/cmd"

# The Cookie Jar on the broker the app announced, with the login made for it.
jq --arg password "${cj_pw}" '.mqtt_connection = "homeassistant" | .mqtt_username = "cookie-jar"
  | .mqtt_password = $password' "${work}/first-data/options.json" >"${work}/options.next"
cat "${work}/options.next" >"${work}/first-data/options.json"
start_first
as_visitor() { mosq_client "$1" ha-visitor "${visitor_pw}" "${@:2}"; }
own_status_is() { [ "$(as_visitor mosquitto_sub -t "biscuit/${node}/status" -C 1 -W 3 2>/dev/null)" = "$1" ]; }
wait_for "the node to join the Mosquitto app with its own login" own_status_is online
wait_for "the UI to report the local tier on the app's own login" \
  link_is '{"profile":"homeassistant","tier":"local","shared_account":false}'
pass "the node joins the Mosquitto app with its own login, on the local tier"

# Rule 7: the attack a Home Assistant login sends is refused, though this
# broker let that login publish there.
attack_refused as_visitor ||
  fail "an attack command over MQTT was not refused on the app's own login: $(cat "${work}/attack.result")"
pass "an attack command sent over MQTT is refused on the app's own login too (rule 7)"

docker stop -t 30 "${app}" >/dev/null
wait_for "the node to report offline on the Mosquitto app" own_status_is offline
docker stop -t 30 "${mosq}" >/dev/null
[ ! -e "${work}/appsup/state/mqtt.json" ] ||
  fail "the Mosquitto app did not withdraw its service entry on stop"
pass "clean shutdown: the node goes offline, and the Mosquitto app withdraws its service entry"

if [ "${#confined[@]}" -gt 0 ]; then
  nothing_refused
  pass "nothing the app does in ordinary use is refused by its profile"
fi

echo "== all add-on smoke checks passed for ${platform}"
