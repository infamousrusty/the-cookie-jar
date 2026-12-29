#!/bin/bash
# Build the programs of the decoders, from fixed commits:
#
#   sdr/native/build-decoders.sh PREFIX [WORK]
#
# PREFIX gets bin/, and share/sources/ with the source of each program and its licence. WORK
# is a folder for the downloads and the build; without it, a temporary one is used. Needs git,
# a C and a C++ compiler, make, cmake, pkg-config, zlib and zstd.
#
# None of them can open a radio or a connection of its own as far as that can be left out:
# they get samples on their input and answer on their output. The image has no network either.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$1/bin"
prefix=$(cd "$1" && pwd)
work=${2:-$(mktemp -d)}
mkdir -p "$work"
work=$(cd "$work" && pwd)
jobs=$(nproc)
# shellcheck source=sdr/native/fetch.sh
. "$here/fetch.sh"
fetch_all decoders.txt

logged() { # NAME COMMAND...
  local name=$1
  shift
  "$@" >>"$work/$name.log" 2>&1 || {
    tail -40 "$work/$name.log" >&2
    exit 1
  }
}

with_cmake() { # NAME FILE OPTION...
  local name=$1 file=$2
  shift 2
  logged "$name" cmake -S "$work/$name" -B "$work/build-$name" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DCMAKE_EXE_LINKER_FLAGS="$LDFLAGS -pie" "$@"
  logged "$name" cmake --build "$work/build-$name" -j"$jobs"
  install -m 0755 "$work/build-$name/$file" "$prefix/bin/"
}

with_cmake rtl_433 src/rtl_433 -DENABLE_RTLSDR=OFF -DENABLE_SOAPYSDR=OFF -DENABLE_OPENSSL=OFF \
  -DENABLE_THREADS=OFF -DBUILD_TESTING=OFF -DBUILD_DOCUMENTATION=OFF
with_cmake AIS-catcher AIS-catcher -DMINIMAL=ON
with_cmake multimon-ng multimon-ng -DX11_SUPPORT=OFF

# Its makefile sets the protections itself, and stops if they are set twice.
readsb() {
  make -C "$work/readsb" -j"$jobs" DISABLE_INTERACTIVE=yes \
    OPTIMIZE="-O2 -g0 -fstack-protector-strong -fstack-clash-protection -fPIE" \
    LDFLAGS="$LDFLAGS -pie" readsb
}
(
  unset CFLAGS CXXFLAGS LDFLAGS
  LDFLAGS="-Wl,-z,relro,-z,now"
  logged readsb readsb
)
install -m 0755 "$work/readsb/readsb" "$prefix/bin/"

built decoders.txt
