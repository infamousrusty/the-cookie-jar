#!/usr/bin/env bash
# HA add-on launcher: translate add-on options + the Mosquitto service into the
# environment the bridge expects, then exec it. Uses bashio on HAOS.
set -euo pipefail

CONFIG_PATH=/data/options.json

get() { jq -r ".$1" "$CONFIG_PATH"; }

export NODE_ID="$(get node_id)"
export SERIAL_PORT="$(get serial_port)"
export SERIAL_BAUD="$(get serial_baud)"
export MQTT_HOST="$(get mqtt_host)"
export MQTT_PORT="$(get mqtt_port)"
export MQTT_USERNAME="$(get mqtt_username)"

# Secrets: MQTT_PASSWORD and MAC_HASH_KEY are injected by the Supervisor from
# the add-on's protected options / a referenced secret. The CA cert is mounted
# read-only from the Mosquitto share.
export MQTT_CA_CERT="${MQTT_CA_CERT:-/ssl/mqtt-ca.crt}"

# Write a minimal TOML from the add-on options; privacy/node sections only,
# transport comes from the env above.
cat > /data/bridge.toml <<EOF
[privacy]
mac_mode = "$(get mac_mode)"
min_rssi = $(get min_rssi)
drop_randomised = $(get drop_randomised)

[node]
node_id = "${NODE_ID}"
name = "$(get name)"
EOF

exec python3 -m biscuit_bridge --config /data/bridge.toml
