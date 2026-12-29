#!/bin/bash
# HTTPS for the platform, so that it can be reached from other machines:
#
#   sudo sdr/host/certificate.sh radio.home.arpa       make a certificate for this name
#   sudo sdr/host/certificate.sh 192.0.2.10            or for this address
#   sudo sdr/host/certificate.sh NAME CERTIFICATE KEY [AUTHORITY]
#                                                      take one that you have
#   sudo sdr/host/certificate.sh --remove              HTTPS off, certificate deleted
#
# The files go to /etc/cookie-jar-sdr/tls, and what Compose has to know to sdr/.env. Run
# "docker compose up --detach" in sdr/ afterwards, and after a new certificate
# "docker compose restart web".
#
# A certificate that this script makes comes from an authority that signs this one and
# nothing else: its key is deleted before the script ends. Browsers and other machines have
# to be told once to trust it, by the file ca.pem. It lasts for 825 days, the most that
# Apple's systems accept. Then run the script again, and give the new ca.pem to everybody.
set -euo pipefail
PATH=$PATH:/usr/sbin:/sbin

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=sdr/host/settings.sh
. "$here/settings.sh"
folder=${SDR_TLS_FOLDER:-/etc/cookie-jar-sdr/tls} # another one for tests
days=825
web=7100 # its user (cookie_jar_sdr/link/sockets.py)
overlay=compose.https.yaml

fail() {
  echo "certificate: $*" >&2
  exit 1
}

usage() {
  sed -n '2,/^set /{/^#/s/^# \{0,1\}//p}' "${BASH_SOURCE[0]}" >&2
  exit 1
}

# A name as in DNS, or an address. It ends up in a configuration, so nothing else may pass.
is_address() {
  local part='(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])'
  [[ $1 =~ ^($part\.){3}$part$ ]]
}
is_name() {
  [[ ${#1} -le 253 && $1 =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z]([a-z0-9-]{0,61}[a-z0-9])?$ ]]
}

# One certificate, and what openssl says if it makes none.
sign() { # FOLDER ARGUMENTS
  local folder=$1
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -sha256 -days "$days" \
    "${@:2}" 2>"$folder/said" || fail "openssl made no certificate: $(cat "$folder/said")"
}

# An authority, one certificate from it, and then no key of the authority any more.
make() { # NAME FOLDER
  # A rule about one kind of name says nothing about the other kinds. So there is one for
  # both: a name, and no address at all, or an address, and no name that exists (RFC 2606).
  local kind=DNS alone="permitted;DNS:$1"
  alone+=",excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0"
  if is_address "$1"; then
    kind=IP
    alone="permitted;IP:$1/255.255.255.255,permitted;DNS:invalid"
  fi
  # A subject may have 64 characters. It is for people; what counts is in subjectAltName.
  sign "$2" -keyout "$2/authority.key" -out "$2/ca.pem" -subj "/CN=Cookie Jar SDR, ${1:0:40}" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign" -addext "nameConstraints=critical,$alone"
  sign "$2" -CA "$2/ca.pem" -CAkey "$2/authority.key" \
    -keyout "$2/key.pem" -out "$2/certificate.pem" -subj "/CN=Cookie Jar SDR web" \
    -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
    -addext "extendedKeyUsage=serverAuth" -addext "subjectAltName=$kind:$1"
  rm "${2:?}/authority.key"
}

# Only what is a certificate. Some files have the key in them as well, and everybody may
# read a certificate.
certificates() { # FILE
  sed -n '/^-----BEGIN CERTIFICATE-----/,/^-----END CERTIFICATE-----/p' "$1"
}

# Files that somebody else has made.
take() { # NAME FOLDER CERTIFICATE KEY [AUTHORITY]
  local file
  for file in "${@:3}"; do
    [ -r "$file" ] || fail "cannot read $file"
  done
  certificates "$3" >"$2/certificate.pem"
  cat "$4" >"$2/key.pem"
  [ $# -lt 5 ] || certificates "$5" >"$2/ca.pem"
}

# Whether these files belong together and are for this name.
check() { # NAME FOLDER
  local what=-checkhost of_key of_certificate
  if is_address "$1"; then what=-checkip; fi
  of_certificate=$(openssl x509 -in "$2/certificate.pem" -noout -pubkey) ||
    fail "this is no certificate"
  of_key=$(openssl pkey -in "$2/key.pem" -passin pass: -pubout) ||
    fail "the key cannot be read. One with a password cannot be used"
  [ "$of_key" = "$of_certificate" ] || fail "the key does not belong to the certificate"
  openssl x509 -in "$2/certificate.pem" -noout "$what" "$1" | grep -q "does match" ||
    fail "the certificate is not for $1"
  openssl x509 -in "$2/certificate.pem" -noout -checkend 0 >/dev/null ||
    fail "the certificate has expired"
  [ ! -e "$2/ca.pem" ] ||
    openssl verify -x509_strict -CAfile "$2/ca.pem" -untrusted "$2/certificate.pem" \
      "$2/certificate.pem" >/dev/null || fail "the certificate is not from this authority"
}

# Compose starts what is in this list (COMPOSE_FILE), if it is called in sdr/. It would also
# take quotes and a comment there, and what is added to such a line would be lost.
simple() {
  [[ $(setting COMPOSE_FILE) =~ ^[A-Za-z0-9_./:-]*$ ]] ||
    fail "write the line COMPOSE_FILE in $settings without quotes, spaces and comments." \
      "Nothing was changed"
}
with_https() {
  local now
  now=$(setting COMPOSE_FILE)
  case ":${now:=compose.yaml}:" in
    *":$overlay:"*) ;;
    *) now=$now:$overlay ;;
  esac
  write_setting COMPOSE_FILE "$now"
}
without_https() {
  local now
  now=:$(setting COMPOSE_FILE):
  now=${now//":$overlay:"/:}
  now=${now#:}
  now=${now%:}
  if [ -z "$now" ] || [ "$now" = compose.yaml ]; then
    write_setting COMPOSE_FILE
  else
    write_setting COMPOSE_FILE "$now"
  fi
}

[ $# = 1 ] || [ $# = 3 ] || [ $# = 4 ] || usage
[ "$(id -u)" = 0 ] || fail "run it with sudo"

simple
if [ "$1" = --remove ]; then
  [ $# = 1 ] || usage
  rm -f "${folder:?}/certificate.pem" "${folder:?}/key.pem" "${folder:?}/authority/ca.pem"
  rmdir "${folder:?}/authority" "${folder:?}" 2>/dev/null || true
  without_https
  for name in SDR_SITE SDR_TLS_DIR SDR_AUTHORITY; do write_setting "$name"; done
  echo "Removed. Run in $(dirname "$here"): docker compose up --detach --remove-orphans"
  exit
fi

command -v openssl >/dev/null || fail "the program openssl is missing: apt install openssl"
site=${1,,}
is_address "$site" || is_name "$site" ||
  fail "not a name or an IPv4 address: $1. Neither https:// nor a port belongs here"
[ "$site" != localhost ] || fail "for this machine alone the platform needs no certificate"

# In memory, because a key that was on a disk can be found there.
fresh=$(mktemp -d /dev/shm/cookie-jar-sdr.XXXXXX)
trap 'rm -rf "${fresh:?}"' EXIT
if [ $# = 1 ]; then make "$site" "$fresh"; else take "$site" "$fresh" "${@:2}"; fi
check "$site" "$fresh"

install -d -m 0755 "$(dirname "$folder")" "$folder" "$folder/authority"
install -m 0444 "$fresh/certificate.pem" "$folder/certificate.pem"
install -o "$web" -g "$web" -m 0400 "$fresh/key.pem" "$folder/key.pem"
write_setting SDR_SITE "$site"
write_setting SDR_TLS_DIR "$folder"
if [ -e "$fresh/ca.pem" ]; then
  install -m 0444 "$fresh/ca.pem" "$folder/authority/ca.pem"
  write_setting SDR_AUTHORITY own
else
  rm -f "${folder:?}/authority/ca.pem"
  write_setting SDR_AUTHORITY
fi
with_https

echo "The certificate for $site is in $folder. It ends on" \
  "$(openssl x509 -in "$folder/certificate.pem" -noout -enddate | cut -d= -f2)."
if [ -e "$folder/authority/ca.pem" ]; then
  echo "Browsers have to trust $folder/authority/ca.pem. Its SHA-256 fingerprint is"
  openssl x509 -in "$folder/authority/ca.pem" -noout -fingerprint -sha256 | cut -d= -f2
fi
echo "Run in $(dirname "$here"): docker compose up --detach && docker compose restart web"
