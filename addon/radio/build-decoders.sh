#!/bin/sh
# Build the programs of the radio's decoders for this image:
#
#   build-decoders.sh TARGETARCH SOURCES OUT
#
# The arguments, the compiler and the reasons are those of build.sh. SOURCES has the programs at
# the commits of sdr/native/decoders.txt, and zlib/ and zstd/, which only readsb asks for: they
# are built into it. OUT gets bin/ and sources/.
#
# None of the programs can open a radio, and what else can be left out is left out: they get
# samples on their input and answer on their output (docs/sdr/DECODER_PLUGINS.md).
set -eu

case "$1" in
  amd64) machine=x86_64 ;;
  arm64) machine=aarch64 ;;
  *)
    echo "build-decoders.sh: no such architecture here: $1" >&2
    exit 2
    ;;
esac
sources="$2"
out="$3"

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
export ZIG_GLOBAL_CACHE_DIR="${work}/cache" ZIG_LOCAL_CACHE_DIR="${work}/cache"
# The day that a program says it was built on, which would differ with every build.
export SOURCE_DATE_EPOCH=0
mkdir -p "${out}/bin" "${out}/sources"

target="-target ${machine}-linux-musl"
guarded="-fstack-protector-strong -fstack-clash-protection -fPIE -Wno-date-time"
linked="-pie -s -Wl,-z,relro,-z,now"

quiet() { # COMMAND...: say something only if it goes wrong
  "$@" >"${work}/log" 2>&1 || {
    tail -n 40 "${work}/log" >&2
    exit 1
  }
}

# CMake wants one name for a compiler and one for the program that makes libraries.
for tool in cc c++ ar ranlib; do
  printf '#!/bin/sh\nexec python3 -m ziglang %s "$@"\n' "${tool}" >"${work}/${tool}"
  chmod +x "${work}/${tool}"
done

with_cmake() { # NAME FILE OPTION...
  name="$1"
  file="$2"
  shift 2
  quiet cmake -G Ninja -S "${sources}/${name}" -B "${work}/${name}" \
    -DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR="${machine}" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER="${work}/cc" -DCMAKE_CXX_COMPILER="${work}/c++" \
    -DCMAKE_AR="${work}/ar" -DCMAKE_RANLIB="${work}/ranlib" \
    -DCMAKE_C_FLAGS="${target} ${guarded}" -DCMAKE_CXX_FLAGS="${target} ${guarded}" \
    -DCMAKE_EXE_LINKER_FLAGS="${target} ${linked}" \
    -DCMAKE_FIND_ROOT_PATH="${work}/nothing" -DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY \
    -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY -DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=ONLY \
    -DCMAKE_DISABLE_FIND_PACKAGE_PkgConfig=ON -DCMAKE_DISABLE_FIND_PACKAGE_Git=ON "$@"
  quiet cmake --build "${work}/${name}"
  install -m 0755 "${work}/${name}/${file}" "${out}/bin/"
}

with_cmake rtl_433 src/rtl_433 -DENABLE_RTLSDR=OFF -DENABLE_SOAPYSDR=OFF -DENABLE_OPENSSL=OFF \
  -DENABLE_THREADS=OFF -DBUILD_TESTING=OFF -DBUILD_DOCUMENTATION=OFF
# It asks for a library that musl has inside the C library; Zig takes the option for it.
with_cmake AIS-catcher AIS-catcher -DMINIMAL=ON -DDL_LIBRARY=-ldl
with_cmake multimon-ng multimon-ng -DX11_SUPPORT=OFF

# readsb has a makefile of its own, for the machine that it runs on. Its list of files is taken
# from there, so that a file which it gains is not missed.
readsb="${sources}/readsb"
# shellcheck disable=SC2016  # the dollar is one of make
files="$(sed -n '/^readsb: /,/^[[:blank:]]*\$(SDR_OBJ)/p' "${readsb}/Makefile" |
  grep -o '[a-z0-9_/]*[.]o' | sed 's/[.]o$/.c/')"
[ -n "${files}" ] || {
  echo "build-decoders.sh: readsb's makefile has no list of files where it was" >&2
  exit 1
}
version="$(cat "${readsb}/version")"
# What its makefile sets, too: a smaller table where the processor has a smaller cache.
[ "${machine}" = x86_64 ] || guarded="${guarded} -DSC16Q11_TABLE_BITS=8"
(
  cd "${readsb}"
  # The words are options and names of files without a blank.
  # shellcheck disable=SC2086
  quiet "${work}/cc" ${target} ${guarded} -std=c11 -O2 -g0 -fno-common -pthread \
    -D_GNU_SOURCE -D_DEFAULT_SOURCE -DDISABLE_INTERACTIVE -DHAVE_UNISTD_H -DZSTD_DISABLE_ASM \
    "-DMODES_READSB_VERSION=\"${version}\"" "-DREADSB_SHORT_VERSION=\"${version}\"" \
    '-DREADSB_SHORT_COMMIT=""' -w -I "${sources}/zlib" -I "${sources}/zstd/lib" ${linked} \
    -o "${out}/bin/readsb" ${files} "${sources}"/zlib/*.c \
    "${sources}"/zstd/lib/common/*.c "${sources}"/zstd/lib/compress/*.c \
    "${sources}"/zstd/lib/decompress/*.c -lm
)

for name in rtl_433 AIS-catcher multimon-ng readsb zlib zstd; do
  # Without the recordings that multimon-ng is tested with: nothing is built from them.
  tar -czf "${out}/sources/${name}.tar.gz" --exclude=multimon-ng/test -C "${sources}" "${name}"
done
