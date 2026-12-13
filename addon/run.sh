#!/usr/bin/env bash
# HA add-on launcher: translate add-on options + the Mosquitto service into the
# environment the bridge expects, then exec it. The web UI is served on 8099 and
# fronted by HA ingress.
set -euo pipefail

CONFIG_PATH=/data/options.json
get() { jq -r ".$1" "$CONFIG_PATH"; }

export TRANSPORT="$(get transport)"
export NODE_ID="$(get node_id)"
export MQTT_HOST="$(get mqtt_host)"
export MQTT_PORT="$(get mqtt_port)"
export MQTT_USERNAME="$(get mqtt_username)"
export WEBUI_PORT=8099

# Secrets: MQTT_PASSWORD and MAC_HASH_KEY are injected by the Supervisor from
# the add-on's protected options / a referenced secret. The CA cert is mounted
# read-only from the /ssl share.
export MQTT_CA_CERT="${MQTT_CA_CERT:-/ssl/mqtt-ca.crt}"

# Attacks are opt-in and audited; default off.
if [ "$(get attacks_enabled)" = "true" ]; then export ATTACKS_ENABLED=true; fi
export AUDIT_LOG=/config/biscuit-audit.log

cat > /data/bridge.toml <<EOF
transport = "${TRANSPORT}"

[ble]
discover_interval = $(get ble_discover_interval)

[privacy]
mac_mode = "$(get mac_mode)"
min_rssi = $(get min_rssi)
drop_randomised = $(get drop_randomised)

[webui]
enabled = true
port = 8099

[node]
node_id = "${NODE_ID}"
name = "$(get name)"
EOF

exec python3 -m biscuit_bridge --config /data/bridge.toml
