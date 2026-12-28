#!/usr/bin/env bash
# Write the gateway image to the disk of the machine it is for, with your set-up file.
#
#   sudo ./write-image.sh <image.raw.zst> <disk> <setup.toml>
#
# Run it on the gateway itself from a live Linux on a USB stick, or on another
# computer with the disk in an adapter. EVERYTHING on the disk is lost.
set -euo pipefail

die() {
  echo "write-image: $*" >&2
  exit 1
}

[[ $# -eq 3 ]] || die "usage: sudo $0 <image.raw.zst> <disk, such as /dev/nvme0n1> <setup.toml>"
image="$(realpath "$1")"
disk="$(realpath "$2")"
setup="$(realpath "$3")"

[[ $EUID -eq 0 ]] || die "this needs root"
for tool in lsblk mcopy sha256sum wipefs zstd; do
  command -v "$tool" >/dev/null ||
    die "$tool is missing. On Debian or Ubuntu: sudo apt install mtools zstd"
done
[[ -f "$image" ]] || die "there is no image $image"
[[ -f "$setup" ]] || die "there is no set-up file $setup"
if grep --quiet "PRIVATE KEY" "$setup"; then
  die "$setup holds a private key. Use the public one, from the file that ends in .pub"
fi
[[ -b "$disk" && "$(lsblk --nodeps --noheadings --output TYPE "$disk")" =~ ^(disk|loop)$ ]] ||
  die "$disk is not a whole disk"
mounted="$(lsblk --noheadings --output MOUNTPOINTS "$disk")"
if [[ "$mounted" =~ [^[:space:]] ]]; then
  die "something on $disk is in use. Unmount it first, and make sure that it is the right disk"
fi

sums=("$(dirname "$image")"/*.SHA256SUMS)
[[ ${#sums[@]} -eq 1 && -f "${sums[0]}" ]] || die "the .SHA256SUMS file has to be beside the image"
(cd "$(dirname "$image")" &&
  grep --fixed-strings -- "$(basename "$image")" "${sums[0]}" | sha256sum --check --strict) ||
  die "the image is damaged, or not the one that the checksum is for"

echo
lsblk --output NAME,SIZE,MODEL,SERIAL,FSTYPE,LABEL "$disk"
echo
read -r -p "Everything on this disk will be lost. Type its name ($disk) to go on: " answer
[[ "$answer" == "$disk" ]] || die "nothing was written"

wipefs --all --quiet "$disk"
zstd --decompress --stdout "$image" | dd of="$disk" bs=4M iflag=fullblock conv=fsync status=progress

# The start partition begins at the first megabyte of the image.
partition="$disk@@1M"
mmd -D s -i "$partition" ::/cookie-jar
mcopy -o -i "$partition" "$setup" ::/cookie-jar/setup.toml
sync "$disk"
echo "Done. Put the disk into the gateway, or restart it without the USB stick."
