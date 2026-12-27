#!/usr/bin/env bash
# Build the sniffer for one chip, check it, and put one flashable file in a folder:
#
#   build.sh <esp32c6|esp32c5|esp32h2> <folder>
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
  esp32c6 | esp32c5 | esp32h2) ;;
  *)
    echo "error: ${chip} has no 802.15.4 radio that this firmware knows" >&2
    exit 2
    ;;
esac

# Everything needed is in ESP-IDF: no component is looked up on the network.
export IDF_COMPONENT_MANAGER=0
version="$(cat "${source}/version.txt")"
file="sniffer802154-${version}-${chip}.bin"
idf() {
  idf.py -C "${source}" -B "${build}/out" -D "SDKCONFIG=${build}/sdkconfig" \
    -D "IDF_TARGET=${chip}" "$@"
}

idf build
python "${source}/check_image.py" "${build}/out" riscv32-esp-elf-nm
idf merge-bin -o "${into}/${file}"
(cd "${into}" && sha256sum "${file}" | tee "${file}.sha256")
