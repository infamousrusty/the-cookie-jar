#!/usr/bin/env bash
# Check that ESPHome takes the examples in esphome/, on every chip they are said to be for.
#
#   pip install -r requirements-esphome.txt
#   scripts/check_esphome.sh
#
# It validates them (`esphome config`) and compiles nothing. A warning fails it as well:
# that is how ESPHome announces that an option is going away. It works on a copy, with
# secrets made up here, and writes nothing into the repository.
set -euo pipefail
cd "$(dirname "$0")/.."

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
cp -R esphome/. "${work}/"
# The same names as in the example, so that one that is missing there is noticed.
key="$(head -c 32 /dev/urandom | base64)"
sed "s|REPLACE_WITH_BASE64_32_BYTES|${key}|" esphome/secrets.example.yaml >"${work}/secrets.yaml"

# Pins that exist on each chip and are free. The first set is what the file itself has.
declare -A pins=(
  [esp32]=""
  [esp32c5]="-s led_pin GPIO8 -s gps_rx_pin GPIO9 -s gps_tx_pin GPIO10"
  [esp32c6]="-s led_pin GPIO18 -s gps_rx_pin GPIO20 -s gps_tx_pin GPIO21"
  [esp32s3]="-s led_pin GPIO48 -s gps_rx_pin GPIO16 -s gps_tx_pin GPIO17"
)

failed=0
check() {
  local file="$1" chip="$2" said
  shift 2
  if said="$(esphome -s chip "${chip}" "$@" config "${work}/${file}" 2>&1)" &&
    ! grep -q '^WARNING' <<<"${said}"; then
    echo "ok: ${file} on ${chip}"
  else
    echo "::error::${file} on ${chip}"
    # What it found, without the configuration that it prints after a warning.
    sed -e '/^INFO/d' -e '/^substitutions:$/,$d' <<<"${said}"
    failed=1
  fi
}

for chip in esp32 esp32c5 esp32c6 esp32s3; do
  # shellcheck disable=SC2086 # several arguments in one text, all of them from above
  check cookie-jar-node.yaml "${chip}" ${pins[${chip}]}
  check bluetooth-proxy-node.yaml "${chip}"
done
exit "${failed}"
