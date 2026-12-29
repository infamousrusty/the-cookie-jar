#!/bin/bash
# Prepare a Linux machine for RTL-SDR sticks in the agent's container:
#
#   sudo sdr/host/install.sh
#   sudo sdr/host/install.sh --remove
#
# It makes a system group, gives the sticks to that group, keeps the television driver
# of Linux away from them, and writes the number of the group to sdr/.env, where Compose
# reads it. A stick that is plugged in already is included. Running it again is
# harmless. Nothing else on the machine changes, and the container needs no further
# rights.
set -euo pipefail
# With some versions of sudo and su these two are missing.
PATH=$PATH:/usr/sbin:/sbin

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
settings=$(dirname "$here")/.env
rules=/etc/udev/rules.d/70-cookie-jar-sdr.rules
module=/etc/modprobe.d/cookie-jar-sdr.conf
group=sdr-usb

fail() {
  echo "install: $*" >&2
  exit 1
}

# The line with the group, and whatever else the file has. It keeps its owner.
write_settings() { # [NUMBER]
  local new
  new=$(mktemp "$settings.XXXXXX")
  if [ -e "$settings" ]; then
    grep -v '^SDR_USB_GROUP=' "$settings" >"$new" || true
    chown --reference="$settings" "$new"
    chmod --reference="$settings" "$new"
  else
    # Nothing here is secret, and whoever runs Compose must be able to read it.
    chown --reference="$here" "$new"
    chmod 0644 "$new"
  fi
  [ $# = 0 ] || echo "SDR_USB_GROUP=$1" >>"$new"
  if [ -s "$new" ]; then mv "$new" "$settings"; else rm -f "$new" "$settings"; fi
}

apply_rules() {
  udevadm control --reload
  udevadm trigger --action=change --subsystem-match=usb
  udevadm settle --timeout=10 || true
}

[ "$(id -u)" = 0 ] || fail "run it with sudo"
command -v udevadm >/dev/null || fail "this machine has no udev, so the rights of the stick have to be set in another way (docs/sdr/HARDWARE_SUPPORT.md)"

case ${1:-} in
  "")
    # A system group, because udev is about to ignore others.
    getent group "$group" >/dev/null || groupadd --system "$group"
    number=$(getent group "$group" | cut -d: -f3)
    install -m 0644 "$here/70-cookie-jar-sdr.rules" "$rules"
    install -m 0644 "$here/cookie-jar-sdr.conf" "$module"
    if grep -q '^dvb_usb_rtl28xxu ' /proc/modules; then
      modprobe --remove dvb_usb_rtl28xxu 2>/dev/null ||
        echo "The television driver is in use. It stays until the machine starts again."
    fi
    apply_rules
    write_settings "$number"
    echo "Done. The group $group has the number $number, which is in $settings now."
    ;;
  --remove)
    rm -f "$rules" "$module"
    apply_rules
    write_settings
    if getent group "$group" >/dev/null; then groupdel "$group"; fi
    echo "Removed. A stick that is plugged in keeps its rights until it is pulled out."
    ;;
  *)
    fail "the only option is --remove"
    ;;
esac
