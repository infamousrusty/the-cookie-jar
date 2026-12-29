#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
# The Cookie Jar launcher: turn the app's options into the bridge's
# configuration, then exec the bridge. The web UI listens on 8099 and accepts
# connections from Home Assistant's ingress gateway only.
#
# The Supervisor writes the validated options to /data/options.json and nothing
# else: it does not inject options as environment variables. So everything the
# bridge needs is derived here:
#
#   - non-secret settings are rendered into /data/bridge.toml by one typed jq
#     program (a value of the wrong type, or a missing one, stops the start);
#   - secrets (MQTT password, MAC hash key) are passed in the environment of the
#     bridge process only, never written into the TOML and never logged.
#
# Which broker is used is decided by the bridge, not here: this script passes
# on mqtt_connection and the broker options as they are. For the homeassistant
# profile the bridge reads the announced broker from the Supervisor itself, over
# the socket or with the token this container was started with (SUPERVISOR_SOCKET,
# SUPERVISOR_TOKEN), so the service password is never written anywhere. The broker's certificates are not
# checked here either. A setting the bridge cannot use stops the broker
# connection, not the app: the interface stays up and says what is missing
# (set-up findings).
#
# Before that it has the app's Home Assistant integration installed, or updated
# to this release, by install_integration.py: the one program in the container
# that Home Assistant's configuration folder is open to (apparmor.txt).
#
# COOKIE_JAR_DATA_DIR and COOKIE_JAR_INSTALLER exist so the tests can run this
# script outside the image.
set -euo pipefail

data_dir="${COOKIE_JAR_DATA_DIR:-/data}"
options="${data_dir}/options.json"
config="${data_dir}/bridge.toml"
key_file="${data_dir}/mac_hash.key"
installer="${COOKIE_JAR_INSTALLER:-/usr/local/bin/install-integration}"
# Where the installer says what came of it, for the web UI.
integration_status="/run/the-cookie-jar/integration.json"

log() { echo "run.sh: $*" >&2; }

if [ ! -r "${options}" ]; then
  log "error: ${options} is missing or unreadable"
  exit 1
fi

# Everything created below is private to the app (the audit log, the acceptance
# ledger and the hash key live in the same directory).
umask 077

# The web UI has no login: ingress authenticates the user. The container sits
# on a network shared with every other app on the host, so the UI must refuse
# everyone but the Supervisor's ingress gateway, whose address is fixed
# (developers.home-assistant.io, "Presenting your app"). It binds all
# interfaces because that gateway reaches it over the container network.
ingress_gateway="172.30.32.2"
# Where the upload receiver (receiver.sh, a second s6 service) listens for
# administration. Only the admin UI uses it, and only when the receiver is
# enabled; receiver.sh renders the same path, and a test keeps the two equal.
receiver_socket="/run/wardrive-receiver/admin.sock"
# The radio (radio.sh, six more s6 services): where its interface answers, which
# a test compares with radio.sh, and the files of its pages in the image.
radio_socket="/srv/radio/run/api/web.sock"
radio_pages="/app/radio_console"
# Where the bridge waits for the serial devices of other machines (ADR-0083). The
# radio's controller calls there, at the same path in its own settings.
gateway_socket="/srv/radio/run/serial/bridge.sock"

# -- non-secret configuration -------------------------------------------------
# @json yields a double-quoted, escaped string, which is also a valid TOML basic
# string once DEL (the one control character JSON leaves bare and TOML forbids)
# is escaped too, so an option value can never break out of its key.
tmp="$(mktemp "${config}.XXXXXX")"
trap 'rm -f "${tmp}"' EXIT
jq -r --arg data_dir "${data_dir}" --arg ingress_gateway "${ingress_gateway}" \
  --arg receiver_socket "${receiver_socket}" \
  --arg integration_status "${integration_status}" \
  --arg radio_socket "${radio_socket}" --arg radio_pages "${radio_pages}" \
  --arg gateway_socket "${gateway_socket}" '
  def str: if type == "string" then @json | gsub("\u007f"; "\\u007f")
           else error("expected a string, got \(type)") end;
  def opt: if . == null or . == "" then empty else str end;
  def int: if type == "number" and . == floor then tostring
           else error("expected an integer, got \(type)") end;
  def list(item): if type == "array" then "[" + (map(item) | join(", ")) + "]"
                  else error("expected a list, got \(type)") end;
  def bool: if type == "boolean" then tostring else error("expected a boolean, got \(type)") end;
  # An install made before this option existed has no value for it: that is
  # "ask", never a profile chosen for the operator.
  def profile: (. // "ask") | str;

  "# Rendered from options.json by run.sh on every start. Do not edit.",
  "addon = true",
  "",
  "[ble]",
  "discover_interval = \(.ble_discover_interval | int)",
  "auto_reconnect = \(.ble_auto_reconnect != false)",
  "link_state = \("\($data_dir)/link.json" | str)",
  "",
  "[mqtt]",
  "connection = \(.mqtt_connection | profile)",
  (.mqtt_service_provider | opt | "service_provider = \(.)"),
  "host = \(.mqtt_host | str)",
  "port = \(.mqtt_port | int)",
  "username = \(.mqtt_username | str)",
  # Plain MQTT only when the operator switched it on (a hidden option).
  "tls = \(if .mqtt_plain_text == true then "false" else "true" end)",
  "ca_cert = \(.mqtt_ca_cert | str)",
  (.mqtt_client_cert | opt | "client_cert = \(.)"),
  (.mqtt_client_key | opt | "client_key = \(.)"),
  "",
  "[privacy]",
  "mac_mode = \(.mac_mode | str)",
  "min_rssi = \(.min_rssi | int)",
  "drop_randomised = \(.drop_randomised | bool)",
  "",
  "[webui]",
  "enabled = true",
  "host = \("0.0.0.0" | str)",
  "port = 8099",
  "allowed_peers = [\($ingress_gateway | str)]",
  (.map_tile_url | opt | "map_tile_url = \(.)"),
  (.map_tile_attribution | opt | "map_tile_attribution = \(.)"),
  "",
  "[capture]",
  # Absent in options saved before the option existed: off.
  "enabled = \(.capture_enabled == true)",
  "",
  "[boards]",
  "registry = \("\($data_dir)/devices.json" | str)",
  # Absent in options saved before the option existed: none.
  "ports = \(.board_ports // [] | list(str))",
  # Other machines come in through the gate of the radio, so both options count.
  (if .radio_enabled == true and .radio_machines == true
    then "gateways = \($gateway_socket | str)" else empty end),
  "",
  "[homeassistant]",
  "devices = true",
  "sidebar_marker = \("\($data_dir)/sidebar-entry-added" | str)",
  "integration_status = \($integration_status | str)",
  "changed_marker = \("\($data_dir)/changed-copies-reported" | str)",
  "",
  "[attacks]",
  "enabled = \(.attacks_enabled | bool)",
  "audit_log = \("\($data_dir)/biscuit-audit.log" | str)",
  "",
  "[legal]",
  "region = \(.legal_region | str)",
  "acceptance_log = \("\($data_dir)/biscuit-acceptance.jsonl" | str)",
  "",
  "[node]",
  "node_id = \(.node_id | str)",
  "name = \(.name | str)",
  "",
  "[receiver]",
  # Also while the receiver is off: what was announced is taken back then.
  "announced = \("\($data_dir)/senders-announced.json" | str)",
  (if (.receiver_enabled | bool) == "true"
   then "admin_socket = \($receiver_socket | str)",
     "keeping = \("\($data_dir)/keeping.json" | str)"
   else empty end),
  "",
  "[radio]",
  # The app can switch it on by itself, so it is offered while it is off. Absent
  # in options saved before the options existed: off, and no stick.
  "offered = true",
  "pages = \($radio_pages | str)",
  "remembered = \("\($data_dir)/radio-stick" | str)",
  (.radio_stick | opt | "stick = \(.)"),
  (if .radio_enabled == true then "socket = \($radio_socket | str)" else empty end),
  "machines = \(.radio_enabled == true and .radio_machines == true)"
' "${options}" >"${tmp}"
mv "${tmp}" "${config}"
trap - EXIT

# -- the integration in Home Assistant ----------------------------------------
# Absent in options saved before the option existed: install. The installer gets
# the choice and nothing else, neither the options nor this environment, which
# holds the Supervisor's token. Whatever comes of it, the app starts: it has two
# minutes, for a disk that does not answer. What it had not finished is put right
# at the next start.
choice="$(jq -r '.integration // "install"' "${options}")"
if [ -x "${installer}" ]; then
  timeout -k 10 120 env -i HOME=/ "${installer}" "${choice}" ||
    log "the integration was not looked after (option integration: ${choice@Q})"
else
  log "error: ${installer} is missing; the integration was not looked after"
fi

# -- secrets ------------------------------------------------------------------
mqtt_password="$(jq -r '.mqtt_password // ""' "${options}")"
if [ -n "${mqtt_password}" ]; then
  export MQTT_PASSWORD="${mqtt_password}"
fi

# MAC hash key: an operator-supplied key wins (set the same key on every node
# that must produce comparable pseudonyms). Otherwise this install gets its own
# random 256-bit key, generated once and kept in /data, so the privacy-preserving
# default works without anyone having to invent a secret. Deleting the file
# rotates the key and unlinks earlier pseudonyms from later ones.
mac_hash_key="$(jq -r '.mac_hash_key // ""' "${options}")"
if [ -z "${mac_hash_key}" ] && [ "$(jq -r '.mac_mode' "${options}")" = "hashed" ]; then
  if [ ! -s "${key_file}" ]; then
    key_tmp="$(mktemp "${key_file}.XXXXXX")"
    head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"${key_tmp}"
    if [ "$(wc -c <"${key_tmp}")" -ne 64 ]; then
      rm -f "${key_tmp}"
      log "error: could not generate a MAC hash key"
      exit 1
    fi
    mv "${key_tmp}" "${key_file}"
    log "generated a per-install MAC hash key (${key_file})"
  fi
  mac_hash_key="$(cat "${key_file}")"
fi
if [ -n "${mac_hash_key}" ]; then
  export MAC_HASH_KEY="${mac_hash_key}"
fi
unset mqtt_password mac_hash_key

exec python3 -m biscuit_bridge --config "${config}"
