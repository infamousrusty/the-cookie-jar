# shellcheck shell=bash
# For the scripts beside this file: lines in sdr/.env, where Compose reads them.
settings=$(dirname "${here:?}")/.env

# What a line says now, or nothing.
setting() { # NAME
  [ ! -e "$settings" ] || sed -n "s/^$1=//p" "$settings" | tail -n 1
}

# Set a line, or take it out. Whatever else the file has stays, and so does its owner.
write_setting() { # NAME [VALUE]
  local new
  new=$(mktemp "$settings.XXXXXX")
  if [ -e "$settings" ]; then
    grep -v "^$1=" "$settings" >"$new" || true
    chown --reference="$settings" "$new"
    chmod --reference="$settings" "$new"
  else
    # Nothing here is secret, and whoever runs Compose must be able to read it.
    chown --reference="$here" "$new"
    chmod 0644 "$new"
  fi
  [ $# = 1 ] || echo "$1=$2" >>"$new"
  if [ -s "$new" ]; then mv "$new" "$settings"; else rm -f "${new:?}" "${settings:?}"; fi
}
