#!/usr/bin/env bash
# What the Supervisor runs in the app before and after it copies /data for a backup
# (backup_pre and backup_post in config.yaml). The app goes on running meanwhile.
#
#   backup.sh begin    the radio puts a whole copy of its settings beside its database, then
#                      the upload receiver holds every change
#   backup.sh end      the upload receiver goes on
#
# There is one command for each side and the app has several parts, so they are called here.
# The radio comes first, so that uploads are not refused while it works.
#
# It always succeeds, also where a part is off or fails: the Supervisor gives up the whole
# backup of the app if this does not, and a backup with one part that has to be put right
# after a restore is better than none.
#
# It is run with "docker exec", where s6's with-contenv and bashio do not work.
# COOKIE_JAR_PROGRAMS exists so the tests can run this outside the image.
set -uo pipefail

here="${0%/*}"
programs="${COOKIE_JAR_PROGRAMS:-/usr/local/bin}"

part() { # name, command...
  local name="$1"
  shift
  "$@" || echo "backup.sh: warning: the ${name} did not get ready (code $?)" >&2
}

case "${1:-}" in
  begin)
    part radio "${here}/radio.sh" backup
    part "upload receiver" "${programs}/wardrive-receiver" backup-begin
    ;;
  end) part "upload receiver" "${programs}/wardrive-receiver" backup-end ;;
  *) echo "backup.sh: warning: begin or end is needed, not '${1:-}'" >&2 ;;
esac
exit 0
