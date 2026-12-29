#!/usr/bin/env bash
# Write the gateway image to the disk of the machine it is for, with your set-up file.
#
#   sudo ./write-image.sh <image.raw.zst> <disk> <setup.toml>
#
# Run it on the gateway itself from a live Linux on a USB stick, or on another
# computer with the disk in an adapter. EVERYTHING on the disk is lost.
#
# For a virtual machine, name a new file instead of a disk. This needs no root:
#
#   ./write-image.sh <image.raw.zst> <gateway.qcow2> <setup.toml>
set -euo pipefail

die() {
  echo "write-image: $*" >&2
  exit 1
}

[[ $# -eq 3 ]] ||
  die "usage: sudo $0 <image.raw.zst> <disk, such as /dev/nvme0n1, or a new .qcow2 file> <setup.toml>"
image="$(realpath "$1")"
disk="$(realpath "$2")"
setup="$(realpath "$3")"

if [[ "$disk" == *.qcow2 && ! -b "$disk" ]]; then
  virtual=yes tools=(mcopy qemu-img sha256sum zstd) packages="mtools qemu-utils zstd"
else
  virtual=no tools=(lsblk mcopy sha256sum wipefs zstd) packages="mtools zstd"
  [[ $EUID -eq 0 ]] || die "this needs root"
fi
for tool in "${tools[@]}"; do
  command -v "$tool" >/dev/null ||
    die "$tool is missing. On Debian or Ubuntu: sudo apt install $packages"
done
[[ -f "$image" ]] || die "there is no image $image"
[[ -f "$setup" ]] || die "there is no set-up file $setup"
if grep --quiet --fixed-strings "AAAA..." "$setup"; then
  die "$setup still has the key of the example in it. Enter your own public key"
fi
if grep --quiet "PRIVATE KEY" "$setup"; then
  die "$setup holds a private key. Use the public one, from the file that ends in .pub"
fi
if [[ $virtual == yes ]]; then
  [[ ! -e "$disk" ]] || die "$disk exists already. Nothing was written"
else
  [[ -b "$disk" && "$(lsblk --nodeps --noheadings --output TYPE "$disk")" =~ ^(disk|loop)$ ]] ||
    die "$disk is not a whole disk"
  mounted="$(lsblk --noheadings --output MOUNTPOINTS "$disk")"
  if [[ "$mounted" =~ [^[:space:]] ]]; then
    die "something on $disk is in use. Unmount it first, and make sure that it is the right disk"
  fi
fi

sums=("$(dirname "$image")"/*.SHA256SUMS)
[[ ${#sums[@]} -eq 1 && -f "${sums[0]}" ]] || die "the .SHA256SUMS file has to be beside the image"
(cd "$(dirname "$image")" &&
  grep --fixed-strings -- "$(basename "$image")" "${sums[0]}" | sha256sum --check --strict) ||
  die "the image is damaged, or not the one that the checksum is for"

add_setup() { # The start partition begins at the first megabyte of the image.
  mmd -D s -i "$1@@1M" ::/cookie-jar
  mcopy -o -i "$1@@1M" "$setup" ::/cookie-jar/setup.toml
}

if [[ $virtual == yes ]]; then
  # Beside the result, because there is room for it. Unpacked it takes 4 GB for a moment.
  work="$(mktemp -d "$(dirname "$disk")/.write-image.XXXXXX")"
  trap 'rm -rf "$work"' EXIT
  zstd --quiet --decompress --sparse "$image" -o "$work/raw"
  add_setup "$work/raw"
  qemu-img convert -f raw -O qcow2 "$work/raw" "$work/qcow2"
  qemu-img resize -q -f qcow2 "$work/qcow2" 8G
  mv --no-clobber "$work/qcow2" "$disk"
  echo "Done. $disk is the disk of a virtual machine with UEFI."
  exit
fi

echo
lsblk --output NAME,SIZE,MODEL,SERIAL,FSTYPE,LABEL "$disk"
echo
read -r -p "Everything on this disk will be lost. Type its name ($disk) to go on: " answer
[[ "$answer" == "$disk" ]] || die "nothing was written"

wipefs --all --quiet "$disk"
zstd --decompress --stdout "$image" | dd of="$disk" bs=4M iflag=fullblock conv=fsync status=progress

add_setup "$disk"
sync "$disk"
echo "Done. Put the disk into the gateway, or restart it without the USB stick."
