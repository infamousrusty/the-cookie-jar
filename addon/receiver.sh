#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
# The upload receiver's launcher: turn the app's options into the receiver's
# configuration, then exec the receiver. Started and supervised by s6 as the
# `receiver` service (s6-rc.d/receiver), beside the bridge, which stays the
# container's main program.
#
# The receiver is a second process on purpose: parsing an upload is CPU-bound,
# and in the bridge's process it would stall node control.
#
# Exit codes, which s6-rc.d/receiver/finish turns into a restart decision:
#   0  the receiver is disabled, or was stopped             -> not restarted
#   2  the options or the receiver's state were refused     -> not restarted
#   *  anything else (a crash)                              -> restarted
#
# The receiver reads files that arrive over the network, and is given what it
# needs for that and no more: an environment without the Supervisor's token,
# which this one has, and an AppArmor profile of its own (apparmor.txt), under
# which it cannot get at the token or at the app's options some other way.
#
# COOKIE_JAR_DATA_DIR and COOKIE_JAR_RECEIVER exist so the tests can run this
# script outside the image.
set -euo pipefail

data_dir="${COOKIE_JAR_DATA_DIR:-/data}"
receiver="${COOKIE_JAR_RECEIVER:-/usr/local/bin/wardrive-receiver}"
options="${data_dir}/options.json"
config="${data_dir}/receiver.toml"
# Where the bridge's admin UI finds the receiver. run.sh renders the same path
# into the bridge's configuration; a test keeps the two equal.
admin_socket="/run/wardrive-receiver/admin.sock"
# The port inside the container. Which host port reaches it, if any, is the
# operator's choice in the app's Network settings.
ingest_port=8443

log() { echo "receiver.sh: $*" >&2; }

if [ ! -r "${options}" ]; then
  log "error: ${options} is missing or unreadable"
  exit 2
fi

enabled="$(jq -r 'if .receiver_enabled == true then "yes" else "no" end' "${options}")"
if [ "${enabled}" != "yes" ]; then
  log "the upload receiver is off (receiver_enabled); nothing listens on port ${ingest_port}"
  exit 0
fi

# The archive, the index and the node credentials are private to the app.
umask 077

# Same typed rendering as run.sh: a value of the wrong type stops the start,
# and an option value can never break out of its key.
tmp="$(mktemp "${config}.XXXXXX")"
trap 'rm -f "${tmp}"' EXIT
if ! jq -r --arg data_dir "${data_dir}" --arg socket "${admin_socket}" \
  --argjson port "${ingest_port}" '
  def str: if type == "string" then @json | gsub("\u007f"; "\\u007f")
           else error("expected a string, got \(type)") end;
  def path: if type == "string" and startswith("/") then str
            else error("expected an absolute path") end;
  def int: if type == "number" and . == floor then tostring
           else error("expected an integer, got \(type)") end;
  def strings: if type == "array" then map(str) | join(", ")
               else error("expected a list, got \(type)") end;
  def bool: if type == "boolean" then tostring
            else error("expected true or false, got \(type)") end;

  "# Rendered from options.json by receiver.sh on every start. Do not edit.",
  "[ingest]",
  # All interfaces of the container: the Supervisor decides whether a host
  # port leads here. TLS is not optional in the app.
  "host = \("0.0.0.0" | str)",
  "port = \($port | int)",
  "tls_cert = \(.receiver_tls_cert | path)",
  "tls_key = \(.receiver_tls_key | path)",
  "require_https = true",
  "trusted_proxies = [\(.receiver_trusted_proxies // [] | strings)]",
  "",
  "[storage]",
  "data_dir = \("\($data_dir)/receiver" | str)",
  "retention_days = \(.receiver_retention_days | int)",
  "",
  "[admin]",
  "socket = \($socket | str)",
  "",
  "[events]",
  # Absent from an options file written before the option existed: off.
  "first_seen = \(if has("receiver_first_seen_events") then .receiver_first_seen_events | bool else "false" end)"
' "${options}" >"${tmp}"; then
  log "error: the receiver options in ${options} are not usable"
  exit 2
fi
mv "${tmp}" "${config}"
trap - EXIT

# Said here, in the operator's terms, rather than left to a traceback: the
# usual first-run mistake is a certificate that is not there yet.
for name in receiver_tls_cert receiver_tls_key; do
  file="$(jq -r --arg name "${name}" '.[$name]' "${options}")"
  if [ ! -r "${file}" ]; then
    log "error: ${name} is ${file}, which does not exist or cannot be read." \
      "The receiver serves HTTPS only: put a certificate and key under /ssl" \
      "(the Let's Encrypt app writes them there) or set the two options"
    exit 2
  fi
done

# From here on there is a receiver, also while its socket is not there yet: a backup
# that begins now waits for it (wardrive-receiver backup-begin).
mkdir -p "${admin_socket%/*}"

# s6 starts a service in its own service directory.
cd /
exec env -i HOME=/ ${TZ:+"TZ=${TZ}"} "${receiver}" serve --config "${config}"
