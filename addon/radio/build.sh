#!/bin/sh
# Build the two C libraries that the radio needs, for the C library of this image (musl):
#
#   build.sh TARGETARCH SOURCES OUT
#
# TARGETARCH is amd64 or arm64, as Docker says it. SOURCES has libusb/ and rtl-sdr/ at the
# commits that the Dockerfile names, the same as in sdr/native/sources.txt. OUT gets lib/ with
# the libraries and sources/ with their source, which their licences ask for.
#
# The compiler is Zig's, from a pinned package of PyPI (compiler.txt). It has the headers of
# musl for every machine, so that both architectures are built at full speed on either of them.
# Alpine's own packages are not used: librtlsdr before 2.0.3 can hang when a USB transfer fails.
set -eu

case "$1" in
  amd64) machine=x86_64 ;;
  arm64) machine=aarch64 ;;
  *)
    echo "build.sh: no such architecture here: $1" >&2
    exit 2
    ;;
esac
usb="$2/libusb"
rtl="$2/rtl-sdr"
out="$3"
where=/usr/local/lib/radio

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
export ZIG_GLOBAL_CACHE_DIR="${work}/cache" ZIG_LOCAL_CACHE_DIR="${work}/cache"
mkdir -p "${out}/lib" "${out}/sources" "${work}/config"
# libusb's configure script would write this file. What it would say is below, as options.
: >"${work}/config/config.h"

library() { # NAME ARGUMENT...
  name="$1"
  shift
  python3 -m ziglang cc -target "${machine}-linux-musl" -std=gnu11 -O2 -g0 -fPIC -pthread \
    -fvisibility=hidden -fstack-protector-strong -fstack-clash-protection -Wall \
    -shared -s -Wl,-z,relro,-z,now -Wl,-rpath,"${where}" -Wl,-soname,"${name}" \
    -o "${out}/lib/${name}" "$@"
}

# Without udev: there is none in a container, and the library reads /sys itself.
library libusb-1.0.so.0 \
  -D_GNU_SOURCE -DPLATFORM_POSIX=1 -DENABLE_LOGGING=1 \
  '-DDEFAULT_VISIBILITY=__attribute__((visibility("default")))' \
  '-DPRINTF_FORMAT(a,b)=__attribute__((__format__(__printf__,a,b)))' \
  -DHAVE_ASM_TYPES_H=1 -DHAVE_CLOCK_GETTIME=1 -DHAVE_EVENTFD=1 -DHAVE_NFDS_T=1 \
  -DHAVE_PIPE2=1 -DHAVE_PTHREAD_CONDATTR_SETCLOCK=1 -DHAVE_PTHREAD_SETNAME_NP=1 \
  -DHAVE_SYS_TIME_H=1 -DHAVE_TIMERFD=1 \
  -I "${work}/config" -I "${usb}/libusb" \
  "${usb}/libusb/core.c" "${usb}/libusb/descriptor.c" "${usb}/libusb/hotplug.c" \
  "${usb}/libusb/io.c" "${usb}/libusb/strerror.c" "${usb}/libusb/sync.c" \
  "${usb}/libusb/os/events_posix.c" "${usb}/libusb/os/threads_posix.c" \
  "${usb}/libusb/os/linux_usbfs.c" "${usb}/libusb/os/linux_netlink.c"

# The television driver of the system lets go of a stick while it is used here.
library librtlsdr.so.0 \
  -Drtlsdr_EXPORTS -DDETACH_KERNEL_DRIVER=1 \
  -I "${rtl}/include" -I "${usb}/libusb" \
  "${rtl}/src/librtlsdr.c" "${rtl}/src/tuner_e4k.c" "${rtl}/src/tuner_fc0012.c" \
  "${rtl}/src/tuner_fc0013.c" "${rtl}/src/tuner_fc2580.c" "${rtl}/src/tuner_r82xx.c" \
  "${out}/lib/libusb-1.0.so.0" -lm

for name in libusb rtl-sdr; do
  tar -czf "${out}/sources/${name}.tar.gz" -C "$2" "${name}"
done
