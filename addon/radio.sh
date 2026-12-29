#!/usr/bin/env bash
# The radio's launcher. The radio is several processes beside the bridge, which stays the
# container's main program. s6 starts and supervises each of them (s6-rc.d/radio-*):
#
#   radio.sh run PROCESS                    start it: controller, api, gate, scanner, dsp, agent,
#                                           or decoder-KIND
#   radio.sh finish PROCESS CODE SIGNAL     it has ended; say whether s6 starts it again
#   radio.sh backup                         before the Supervisor copies /data for a backup
#   radio.sh sdrctl ARGUMENT...             look after the radio's database
#
# They do nothing unless the radio is switched on in the options (radio_enabled), the agent
# not without a stick (radio_stick), the gate not unless radios on other machines are wanted
# (radio_machines), and the decoders not if somebody has switched them off (radio_decoders).
#
# The processes find each other at Unix sockets, and the kernel says who is at the other end. So
# each has a user of its own, and none of them is root. They take samples from a USB stick and
# read what the air says, and are given what they need for that and no more: an environment
# without the Supervisor's token, folders of their own, no network (cookie_jar_sdr/confine.py),
# and an AppArmor profile (apparmor.txt). The gate alone has a port, and can call nobody. Each
# decoder starts somebody else's program, and its folder and its user are not shared with another.
#
# Exit codes of a process, which "finish" turns into a restart decision:
#   0  the radio is off, or was stopped                     -> not started again
#   2  its settings were refused                            -> not started again
#   *  anything else (a crash)                              -> started again
#
# It takes nothing from the container's environment, which holds the Supervisor's token, but for
# the time zone. "backup" and "sdrctl" are also run from outside (docker exec), where s6's
# programs are not on the PATH and its with-contenv does not work.
#
# COOKIE_JAR_DATA_DIR, COOKIE_JAR_SYSTEM_RUN_DIR and COOKIE_JAR_PROGRAMS exist so the tests can
# run this script outside the image.
set -euo pipefail
PATH="${PATH}:/command"

data_dir="${COOKIE_JAR_DATA_DIR:-/data}"
system_run="${COOKIE_JAR_SYSTEM_RUN_DIR:-/run}"
programs="${COOKIE_JAR_PROGRAMS:-/usr/local/bin}"
options="${data_dir}/options.json"
# What the radio has to keep: its settings, what was found, and copies of the settings.
state="${data_dir}/radio"
# What the gate shows to other machines: a certificate that it has made itself, and its key.
gate_files="${data_dir}/radio-gate"
# Where the processes meet. The folders are in the image, each with the users that may enter it
# (Dockerfile). run.sh renders the path of the api's socket in there; a test keeps them equal.
meeting_place=/srv/radio/run
# A copy of the database, which "backup" asks for, may take this many seconds.
patience=30

log() { echo "radio.sh: $*" >&2; }

# Only a real true switches the radio on.
is_on() { [ "$(jq -r '.radio_enabled == true' "${options}")" = true ]; }
# And only a real true lets other machines in.
has_gate() { [ "$(jq -r '.radio_machines == true' "${options}")" = true ]; }
# The decoders belong to the radio. Only a real false leaves them out: options from before there
# were any do not name them.
has_decoders() { [ "$(jq -r '.radio_decoders != false' "${options}")" = true ]; }

# Each decoder that is in the image, with its user (cookie_jar_sdr/link/sockets.py).
decoders=(rtl433:7110 adsb:7111 ais:7112 aprs:7113 lora:7115)

# Make the certificate of the gate, once. Nobody has to vouch for it, because the text by which
# a machine joins has it in it, and that machine takes no other. So it is not renewed either: a
# new one would shut everybody out. It is in the app's backups, and a restored app is known to
# its machines.
make_certificate() {
  local fresh="${gate_files}.new"
  if [ -s "${gate_files}/key.pem" ] && [ -s "${gate_files}/certificate.pem" ]; then
    return
  fi
  # Each step by itself, because "set -e" does not hold where the caller asks how it went.
  rm -rf "${fresh}" "${gate_files}" &&
    mkdir -m 0700 "${fresh}" &&
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 10950 \
      -keyout "${fresh}/key.pem" -out "${fresh}/certificate.pem" -subj "/CN=The Cookie Jar" \
      -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
      -addext "extendedKeyUsage=serverAuth" 2>/dev/null &&
    chown 7107:7107 "${fresh}/key.pem" &&
    chmod 0400 "${fresh}/key.pem" &&
    chmod 0444 "${fresh}/certificate.pem" &&
    chmod 0755 "${fresh}" &&
    mv "${fresh}" "${gate_files}" || return 1
  log "the gate has a certificate of its own now"
}

# Run a program of the radio in the place of this script: as its own user, and with these
# settings as its whole environment.
become() { # USER OTHER_GROUPS PROGRAM [NAME=VALUE...] [-- ARGUMENT...]
  local user="$1" others="$2" program="${programs}/radio-$3" settings=()
  local zone="${system_run}/s6/container_environment/TZ"
  shift 3
  [ ! -r "${zone}" ] || settings+=("TZ=$(cat "${zone}")")
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    settings+=("$1")
    shift
  done
  [ "$#" -eq 0 ] || shift
  exec s6-applyuidgid -u "${user}" -g "${user}" -G "${others}" \
    env -i HOME=/ SDR_RUN_DIR="${meeting_place}" "${settings[@]}" \
    "${program}" "$@"
}

run() { # PROCESS
  local stick newest kinds entry settings=()
  if [ ! -r "${options}" ]; then
    log "error: ${options} is missing or unreadable"
    exit 2
  fi
  if ! is_on; then
    [ "$1" != controller ] || log "the radio is off (radio_enabled)"
    exit 0
  fi
  # /run is for root: the Supervisor's socket and the host's system bus are in it. The radio's
  # processes are not root, and meet elsewhere.
  chmod 0700 "${system_run}"
  # If the machine runs out of memory, the radio goes first, and not the bridge or Home
  # Assistant.
  echo 500 2>/dev/null >/proc/self/oom_score_adj || true
  # s6 starts a service in its own service directory.
  cd /

  case "$1" in
    controller)
      mkdir -p "${state}"
      chown 7102:7102 "${state}"
      chmod 0700 "${state}"
      # Whoever was shut out since a backup was made must not be let in by it (this-copy.sh).
      # The Supervisor copies the database while the radio writes to it, so what comes back from
      # a backup can also be half of one state and half of another. "backup" below has put a
      # whole copy beside it.
      mark="$("${0%/*}/this-copy.sh")"
      newest="$(find "${state}/backups" -name 'manual-*.db' 2>/dev/null | sort | tail -n 1 || true)"
      if ! "$0" sdrctl settle --mark "${mark}" ${newest:+--copy "${newest}"} >&2; then
        log "error: the radio does not start, because its settings could not be checked"
        exit 1
      fi
      # It puts the certificate into the text for a new machine. Without one it makes no text.
      ! has_gate || settings+=(SDR_CA_FILE="${gate_files}/certificate.pem")
      become 7102 7102 controller SDR_STATE_DIR="${state}" SDR_SIGN_IN=home-assistant \
        "${settings[@]}"
      ;;
    api) become 7101 7101 api SDR_SIGN_IN=home-assistant ;;
    gate)
      has_gate || exit 0
      if ! make_certificate; then
        log "error: the certificate of the gate could not be made in ${gate_files}"
        exit 1
      fi
      become 7107 7107 gate SDR_GATE_LISTEN=0.0.0.0:8444 \
        SDR_GATE_CERTIFICATE="${gate_files}/certificate.pem" SDR_GATE_KEY="${gate_files}/key.pem"
      ;;
    scanner) become 7106 7106 scanner ;;
    dsp)
      kinds="${decoders[*]%%:*}"
      ! has_decoders || settings+=(SDR_DECODERS="${kinds// /,}")
      become 7103 7103 dsp OPENBLAS_NUM_THREADS=1 "${settings[@]}"
      ;;
    decoder-*)
      has_decoders || exit 0
      for entry in "${decoders[@]}"; do
        [ "${1#decoder-}" = "${entry%%:*}" ] || continue
        # What its program writes goes to memory, and not to the disk of the host once a second.
        become "${entry#*:}" "${entry#*:}" decoder SDR_DECODER="${entry%%:*}" \
          SDR_VERSIONS=/usr/local/lib/radio/decoders.txt TMPDIR=/dev/shm \
          PATH=/usr/local/lib/radio/bin PYTHONPATH=/app
      done
      log "error: no such decoder: ${1#decoder-}"
      exit 2
      ;;
    agent)
      stick="$(jq -r '.radio_stick // ""' "${options}")"
      if [ -z "${stick}" ]; then
        log "the radio has no stick (radio_stick); choose one in the app, under Radio"
        exit 0
      fi
      # Linux gives the nodes of USB devices to root's group. The agent is in it for the one
      # stick that this container may open. PYTHONPATH is for the process that it starts for a
      # radio.
      become 7104 0 agent SDR_DRIVERS=rtlsdr SDR_USB_PLACE="${stick}" \
        SDR_NATIVE_DIR=/usr/local/lib/radio PYTHONPATH=/app
      ;;
    *)
      log "error: no such process: $1"
      exit 2
      ;;
  esac
}

finish() { # PROCESS CODE SIGNAL, where CODE is 256 if a signal ended it
  case "$2" in
    # 125 tells s6-supervise that the stop is permanent.
    0) exit 125 ;;
    2)
      # Starting it again cannot fix that, and a loop would bury the one log line that says
      # what is wrong.
      log "$1 is not started again; fix the configuration and restart the app"
      exit 125
      ;;
  esac
  log "$1 exited unexpectedly (code $2, signal ${3:-0})"
  # A crash is started again (s6 does that when this exits 0). Five within a minute is a crash
  # loop: s6-permafailon says so and stops it, and leaves everything else running.
  exec s6-permafailon 60 5 1-255,SIGHUP,SIGINT,SIGQUIT,SIGABRT,SIGKILL,SIGSEGV,SIGTERM,SIGBUS \
    sh -c 'exit 0'
}

# The Supervisor gives up the whole backup of the app if this fails, and waits for as long as it
# runs. So it always ends, and well. Only the newest copy stays. While the radio is off nobody
# writes to the database, and it is copied as it lies. The name of the copy is for nobody here.
backup() {
  if is_on; then
    timeout -k 5 "${patience}" "$0" sdrctl backup --keep 1 >/dev/null ||
      log "the radio's settings go into the backup as they lie, without a copy that is whole"
  fi
  exit 0
}

case "${1:-}" in
  run) run "${2:-}" ;;
  finish) finish "${2:-}" "${3:-}" "${4:-}" ;;
  backup) backup ;;
  sdrctl)
    shift
    become 7102 7102 sdrctl SDR_STATE_DIR="${state}" -- "$@"
    ;;
  *)
    log "error: run PROCESS, finish PROCESS CODE SIGNAL, backup, or sdrctl ARGUMENT..."
    exit 2
    ;;
esac
