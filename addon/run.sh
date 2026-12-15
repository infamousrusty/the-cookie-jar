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
# COOKIE_JAR_DATA_DIR and COOKIE_JAR_ROOT exist so the tests can run this script
# outside the image: the first replaces /data, the second is put in front of
# the certificate paths when they are checked (never in the configuration).
set -euo pipefail

data_dir="${COOKIE_JAR_DATA_DIR:-/data}"
root="${COOKIE_JAR_ROOT:-}"
options="${data_dir}/options.json"
config="${data_dir}/bridge.toml"
key_file="${data_dir}/mac_hash.key"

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

# -- non-secret configuration -------------------------------------------------
# @json yields a double-quoted, escaped string, which is also a valid TOML basic
# string once DEL (the one control character JSON leaves bare and TOML forbids)
# is escaped too, so an option value can never break out of its key.
tmp="$(mktemp "${config}.XXXXXX")"
trap 'rm -f "${tmp}"' EXIT
jq -r --arg data_dir "${data_dir}" --arg ingress_gateway "${ingress_gateway}" \
  --arg receiver_socket "${receiver_socket}" '
  def str: if type == "string" then @json | gsub("\u007f"; "\\u007f")
           else error("expected a string, got \(type)") end;
  def opt: if . == null or . == "" then empty else str end;
  def int: if type == "number" and . == floor then tostring
           else error("expected an integer, got \(type)") end;
  def bool: if type == "boolean" then tostring else error("expected a boolean, got \(type)") end;

  "# Rendered from options.json by run.sh on every start. Do not edit.",
  "transport = \(.transport | str)",
  "",
  "[ble]",
  "discover_interval = \(.ble_discover_interval | int)",
  "",
  "[mqtt]",
  "host = \(.mqtt_host | str)",
  "port = \(.mqtt_port | int)",
  "username = \(.mqtt_username | str)",
  "tls = true",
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
  (if (.receiver_enabled | bool) == "true"
   then "", "[receiver]", "admin_socket = \($receiver_socket | str)"
   else empty end)
' "${options}" >"${tmp}"
mv "${tmp}" "${config}"
trap - EXIT

# -- broker certificates ------------------------------------------------------
# Said here, in the operator's terms, rather than left to the bridge: the usual
# first-run mistake is a certificate that is not there yet, and the TLS library
# reports that without naming the file.
tls_file() { # OPTION -> the option's value, or nothing when it is unset
  jq -r --arg name "$1" '.[$name] // ""' "${options}"
}
require_tls_file() { # OPTION HINT...
  local name="$1" file
  shift
  file="$(tls_file "${name}")"
  if [ ! -f "${root}${file}" ] || [ ! -r "${root}${file}" ]; then
    log "error: ${name} is ${file}, which does not exist or cannot be read." "$@"
    exit 1
  fi
}

require_tls_file mqtt_ca_cert \
  "The app talks to the broker over TLS only: copy the CA certificate that" \
  "signed the broker's certificate into Home Assistant's /ssl folder under" \
  "that name, or set the option to where it is"

client_cert="$(tls_file mqtt_client_cert)"
client_key="$(tls_file mqtt_client_key)"
if [ -n "${client_cert}" ] && [ -n "${client_key}" ]; then
  for name in mqtt_client_cert mqtt_client_key; do
    require_tls_file "${name}" \
      "Put this node's certificate and key under /ssl, or clear both options" \
      "if the broker does not ask for client certificates"
  done
elif [ -n "${client_cert}${client_key}" ]; then
  log "error: mqtt_client_cert and mqtt_client_key must be set together;" \
    "only one of them is. Set both for a broker that asks for client" \
    "certificates, or clear both"
  exit 1
fi
unset client_cert client_key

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
