#!/usr/bin/env bash
# Build the listener for one chip, check it, and put two files in a folder, the whole
# flash and the program alone:
#
#   build.sh <esp32c5|esp32c6|esp32s3> <folder>
#
# For ESP-IDF v5.5.7 with its environment set up, as in its container image. The
# source is not written to and nothing is downloaded.
set -euo pipefail

chip="${1:?the chip}"
into="$(cd "${2:?the folder for the file}" && pwd)"
source="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
build="$(mktemp -d)"
trap 'rm -rf "${build}"' EXIT

case "${chip}" in
  esp32c5 | esp32c6) nm=riscv32-esp-elf-nm ;;
  esp32s3) nm=xtensa-esp32s3-elf-nm ;;
  *)
    echo "error: the listener is not for the ${chip}" >&2
    exit 2
    ;;
esac

# Everything needed is in ESP-IDF: no component is looked up on the network.
export IDF_COMPONENT_MANAGER=0
version="$(cat "${source}/version.txt")"
file="cookiejar-listener-${version}-${chip}.bin"
idf() {
  idf.py -C "${source}" -B "${build}/out" -D "SDKCONFIG=${build}/sdkconfig" \
    -D "IDF_TARGET=${chip}" "$@"
}

idf build
python "${source}/check_image.py" "${build}/out" "${nm}"
idf merge-bin -o "${into}/${file}"
# The program alone, for a board that has it already and is to keep its settings.
update="${file%.bin}-update.bin"
cp "${build}/out/listener.bin" "${into}/${update}"
(cd "${into}" && for one in "${file}" "${update}"; do sha256sum "${one}" | tee "${one}.sha256"; done)
