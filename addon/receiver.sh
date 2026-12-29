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

# Where the reason lies why there is no receiver, for the page "Upload nodes": a code on the
# first line, and below it what the log says too. Gone as soon as the receiver starts.
stopped="${COOKIE_JAR_RECEIVER_STOPPED:-${admin_socket%/*}/stopped}"
# The certificate that this app makes for itself, and which one it settled on (ADR-0091).
own="${data_dir}/receiver/tls"
settled="${data_dir}/receiver/certificate"

log() { echo "receiver.sh: $*" >&2; }

# Say why there is no receiver, and leave it stopped.
refuse() { # CODE TEXT...
  local code="$1"
  shift
  log "error: $*"
  mkdir -p "${stopped%/*}" && printf '%s\n%s\n' "${code}" "$*" >"${stopped}" || true
  exit 2
}

# One of its own, so that nobody has to have one. It is no authority's: a sender is given its
# fingerprint together with its token, and then trusts this certificate and no other.
# Its names are for senders that insist on one: whoever connects by address says
# the-cookie-jar.internal, a name that leads nowhere on the internet.
make_certificate() {
  [ ! -s "${own}/key.pem" ] || [ ! -s "${own}/certificate.pem" ] || return 0
  # Each step by itself, because "set -e" does not hold where the caller asks how it went.
  rm -rf "${own}.new" "${own}" &&
    mkdir -p "${own}.new" &&
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 10950 \
      -keyout "${own}.new/key.pem" -out "${own}.new/certificate.pem" -subj "/CN=The Cookie Jar" \
      -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
      -addext "extendedKeyUsage=serverAuth" \
      -addext "subjectAltName=DNS:the-cookie-jar.internal,DNS:homeassistant.local" 2>/dev/null &&
    chmod 0400 "${own}.new/key.pem" &&
    mv "${own}.new" "${own}" || return 1
  log "the receiver has a certificate of its own now"
}

rm -f "${stopped}"

if [ ! -r "${options}" ]; then
  refuse options_unusable "${options} is missing or unreadable"
fi

enabled="$(jq -r 'if .receiver_enabled == true then "yes" else "no" end' "${options}")"
if [ "${enabled}" != "yes" ]; then
  log "the upload receiver is off (receiver_enabled); nothing listens on port ${ingest_port}"
  exit 0
fi

# The archive, the index and the node credentials are private to the app.
umask 077

# The files that the two options name, or the app's own certificate? "auto" settles on one at
# the first start and stays with it: senders know one certificate, and a file that appears
# under /ssl for another purpose must not lock all of them out.
tls_cert="$(jq -r '.receiver_tls_cert' "${options}")"
tls_key="$(jq -r '.receiver_tls_key' "${options}")"
in_ssl=no
[ ! -r "${tls_cert}" ] || [ ! -r "${tls_key}" ] || in_ssl=yes
wanted="$(jq -r '.receiver_certificate // "auto"' "${options}")"
newly_settled=
if [ "${wanted}" = auto ]; then
  wanted="$(cat "${settled}" 2>/dev/null || true)"
  if [ "${wanted}" != own ] && [ "${wanted}" != ssl ]; then
    wanted=own
    [ "${in_ssl}" = no ] || wanted=ssl
    newly_settled="${wanted}"
  fi
  # For as long as those files are away: HTTPS with another certificate, which senders refuse,
  # is better than an app whose pages are gone as well. The page says so.
  [ "${wanted}/${in_ssl}" != ssl/no ] || wanted=ssl_missing
fi
own_cert="" own_key=""
case "${wanted}" in
  ssl) ;;
  own | ssl_missing) own_cert="${own}/certificate.pem" own_key="${own}/key.pem" ;;
  *) refuse options_unusable "receiver_certificate is neither auto, own nor ssl" ;;
esac

# Same typed rendering as run.sh: a value of the wrong type stops the start,
# and an option value can never break out of its key.
tmp="$(mktemp "${config}.XXXXXX")"
trap 'rm -f "${tmp}"' EXIT
if ! jq -r --arg data_dir "${data_dir}" --arg socket "${admin_socket}" \
  --argjson port "${ingest_port}" --arg certificate "${wanted}" \
  --arg own_cert "${own_cert}" --arg own_key "${own_key}" '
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
  # The two options are looked at in any case: a wrong one is wrong before it is used.
  (.receiver_tls_cert | path) as $cert | (.receiver_tls_key | path) as $key |
  "tls_cert = \(if $own_cert == "" then $cert else $own_cert | path end)",
  "tls_key = \(if $own_key == "" then $key else $own_key | path end)",
  "certificate = \($certificate | str)",
  "require_https = true",
  "trusted_proxies = [\(.receiver_trusted_proxies // [] | strings)]",
  "",
  "[storage]",
  "data_dir = \("\($data_dir)/receiver" | str)",
  "retention_days = \(.receiver_retention_days | int)",
  # Absent from an options file written before the option existed: not remembered.
  "remember_devices_days = \(if has("receiver_remember_devices_days") then .receiver_remember_devices_days | int else "0" end)",
  "",
  "[admin]",
  "socket = \($socket | str)",
  "",
  "[events]",
  # Absent from an options file written before the option existed: off.
  "first_seen = \(if has("receiver_first_seen_events") then .receiver_first_seen_events | bool else "false" end)",
  "home_assistant_details = \(if has("receiver_home_assistant_details") then .receiver_home_assistant_details | bool else "false" end)"
' "${options}" >"${tmp}"; then
  refuse options_unusable "the receiver options in ${options} are not usable"
fi
mv "${tmp}" "${config}"
trap - EXIT

# Said here, in the operator's terms, rather than left to a traceback.
if [ -n "${own_cert}" ]; then
  mkdir -p "${data_dir}/receiver"
  make_certificate ||
    refuse certificate_not_made "the app could not make its own certificate in ${own}"
  [ "${wanted}" = own ] ||
    log "warning: ${tls_cert} or ${tls_key} is gone. Until both are back the receiver uses" \
      "its own certificate, which the senders do not know"
elif [ "${in_ssl}" = no ]; then
  refuse certificate_missing "receiver_certificate is ssl, but ${tls_cert} or ${tls_key} does" \
    "not exist or cannot be read. Put both there, or set receiver_certificate to own"
fi
if [ -n "${newly_settled}" ]; then
  mkdir -p "${data_dir}/receiver"
  printf '%s\n' "${newly_settled}" >"${settled}"
fi

# From here on there is a receiver, also while its socket is not there yet: a backup
# that begins now waits for it (wardrive-receiver backup-begin). It is the folder of that socket.
mkdir -p "${stopped%/*}"

# s6 starts a service in its own service directory.
cd /
exec env -i HOME=/ ${TZ:+"TZ=${TZ}"} "${receiver}" serve --config "${config}"
