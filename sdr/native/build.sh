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

# shellcheck source=sdr/native/fetch.sh
. "$here/fetch.sh"
fetch_all sources.txt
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

# What is linked into one library and not handed out as a file of its own.
inside="$work/inside"

with_cmake() { # NAME OPTION...
  local name=$1
  shift
  {
    # Libraries of the same prefix find each other wherever the prefix is put.
    cmake -S "$work/$name" -B "$work/build-$name" \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX="${into:-$prefix}" \
      -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_PREFIX_PATH="$prefix;$inside" \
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

# The streaming firmware of the ESP32-S31 (experimental). Its control interface speaks
# HTTP without encryption, so curl gets that and nothing else: no other protocol, no
# cookies, no sign-in, no redirect to elsewhere, no settings from the environment.
into=$inside with_cmake jsoncpp -DBUILD_SHARED_LIBS=OFF -DBUILD_OBJECT_LIBS=OFF \
  -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DJSONCPP_WITH_TESTS=OFF \
  -DJSONCPP_WITH_POST_BUILD_UNITTEST=OFF
without=()
for part in ALTSVC AWS COOKIES DICT DOH FILE FTP GOPHER HSTS HTTP_AUTH HTTPSIG IMAP IPFS LDAP \
  LDAPS MQTT NETRC POP3 PROXY RTSP SMTP TELNET TFTP WEBSOCKETS; do
  without+=("-DCURL_DISABLE_$part=ON")
done
into=$inside with_cmake curl -DBUILD_SHARED_LIBS=OFF -DBUILD_STATIC_LIBS=ON \
  -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DBUILD_CURL_EXE=OFF -DBUILD_TESTING=OFF \
  -DBUILD_LIBCURL_DOCS=OFF -DBUILD_MISC_DOCS=OFF -DENABLE_CURL_MANUAL=OFF \
  -DCURL_ENABLE_SSL=OFF -DCURL_ZLIB=OFF -DCURL_BROTLI=OFF -DCURL_ZSTD=OFF -DUSE_NGHTTP2=OFF \
  -DUSE_LIBIDN2=OFF -DCURL_USE_LIBPSL=OFF -DCURL_USE_LIBSSH2=OFF -DENABLE_UNIX_SOCKETS=OFF \
  "${without[@]}"
PKG_CONFIG_PATH="$inside/lib/pkgconfig:$PKG_CONFIG_PATH" \
  with_cmake SoapyESPSDR -DBUILD_TESTING=OFF

built sources.txt
