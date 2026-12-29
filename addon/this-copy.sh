#!/usr/bin/env bash
# Print the mark of this copy of /data, and make it if there is none.
#
# Nobody tells an app that a backup was put back. But the Supervisor deletes /data before it
# does that, and this file is in no backup (backup_exclude in config.yaml). So a new mark means
# a new installation, or a backup that was put back.
#
# A part of the app that lets others in looks at this before each start. It keeps the mark that
# it knows among its own files. If this one is another, it first lets everybody wait for an
# administrator, and then keeps the new mark. In that order a crash repeats the first step and
# leaves nothing out, and a part that is switched on much later notices it as well. It must not
# start if the first step fails.
#
# A snapshot of the whole machine brings both marks back. Nothing in here can notice that.
#
# Services start at the same time, so they take turns here and get the same answer.
# COOKIE_JAR_DATA_DIR exists so the tests can run this outside the image.
set -euo pipefail

data_dir="${COOKIE_JAR_DATA_DIR:-/data}"
file="${data_dir}/this-copy"

exec 9<"${data_dir}"
flock 9

mark="$(tr -d '\0' 2>/dev/null <"${file}" || true)"
if ! [[ "${mark}" =~ ^[0-9a-f]{32}$ ]]; then
  # Also in the place of a file that is empty or damaged: too many may wait then, never too few.
  mark="$(head -c 16 /dev/urandom | od -An -v -tx1 | tr -d ' \n')"
  [[ "${mark}" =~ ^[0-9a-f]{32}$ ]]
  fresh="$(mktemp "${file}.XXXXXX")"
  trap 'rm -f "${fresh:?}"' EXIT
  printf '%s\n' "${mark}" >"${fresh}"
  mv -f "${fresh}" "${file}"
fi
printf '%s\n' "${mark}"
