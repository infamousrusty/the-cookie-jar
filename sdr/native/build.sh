#!/bin/bash
# Build the libraries that the agent needs for radios, from fixed commits:
#
#   sdr/native/build.sh PREFIX [WORK]
#
# PREFIX gets lib/, and share/sources/ with the source of each library and its
# licence. WORK is a folder for the downloads and the build; without it, a temporary
# one is used. Needs git, a C and a C++ compiler, make, autoconf, automake, libtool,
# pkg-config and cmake.
#
# Not from the packages of a distribution, because those are older: librtlsdr before
# 2.0.3 can hang when a USB transfer fails, and SoapyRemote before 0.5.4 does not check
# the lengths in what a server sends.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$1"
prefix=$(cd "$1" && pwd)
work=${2:-$(mktemp -d)}
mkdir -p "$work"
work=$(cd "$work" && pwd)
jobs=$(nproc)

fetch() { # NAME COMMIT ADDRESS
  local source="$work/$1"
  if [ "$(git -C "$source" rev-parse HEAD 2>/dev/null)" != "$2" ]; then
    rm -rf "$source"
    git init -q "$source"
    git -C "$source" fetch -q --depth 1 "$3" "$2"
    git -C "$source" checkout -q --detach FETCH_HEAD
  fi
  mkdir -p "$prefix/share/sources"
  git -C "$source" archive --format=tar.gz --prefix="$1-$2/" -o "$prefix/share/sources/$1-$2.tar.gz" HEAD
}

while read -r name _ commit _ address; do
  fetch "$name" "$commit" "$address"
done < <(grep -v '^#' "$here/sources.txt")
cp "$here/sources.txt" "$prefix/share/sources/"

# What fortified, relocation-proof libraries need: they read data of strangers.
export CFLAGS="-O2 -g0 -fstack-protector-strong -D_FORTIFY_SOURCE=3 -fstack-clash-protection"
export CXXFLAGS="$CFLAGS"
export LDFLAGS="-Wl,-z,relro,-z,now"
export PKG_CONFIG_PATH="$prefix/lib/pkgconfig"

# Without udev: there is none in a container, and the library reads /sys itself.
mkdir -p "$work/build-libusb"
(
  cd "$work/libusb"
  [ -x configure ] || NOCONFIGURE=1 ./autogen.sh
  cd "$work/build-libusb"
  "$work/libusb/configure" --prefix="$prefix" --libdir="$prefix/lib" \
    --disable-udev --disable-static --disable-dependency-tracking
  make -j"$jobs"
  make install
) >"$work/libusb.log" 2>&1 || {
  tail -40 "$work/libusb.log" >&2
  exit 1
}

with_cmake() { # NAME OPTION...
  local name=$1
  shift
  {
    # Libraries of the same prefix find each other wherever the prefix is put.
    cmake -S "$work/$name" -B "$work/build-$name" \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX="$prefix" \
      -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_PREFIX_PATH="$prefix" \
      -DCMAKE_INSTALL_RPATH="$prefix/lib" \
      "$@"
    cmake --build "$work/build-$name" -j"$jobs"
    cmake --install "$work/build-$name"
  } >"$work/$name.log" 2>&1 || {
    tail -40 "$work/$name.log" >&2
    exit 1
  }
}

# The television driver of the system lets go of a stick while it is used here.
with_cmake rtl-sdr -DDETACH_KERNEL_DRIVER=ON -DINSTALL_UDEV_RULES=OFF
with_cmake SoapySDR -DENABLE_PYTHON=OFF -DENABLE_PYTHON2=OFF -DENABLE_PYTHON3=OFF \
  -DENABLE_CSHARP=OFF -DENABLE_LUAJIT=OFF -DENABLE_DOCS=OFF -DENABLE_TESTS=OFF
with_cmake SoapyRTLSDR &
rtl=$!
# Avahi would announce and search in the network. Only listed addresses are used.
with_cmake SoapyRemote -DCMAKE_DISABLE_FIND_PACKAGE_Avahi=ON
wait $rtl

echo "built in $prefix:"
grep -v '^#' "$here/sources.txt" | awk '{print "  " $1, $2}'
