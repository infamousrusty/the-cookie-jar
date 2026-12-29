#!/usr/bin/env bash
# Test an image: run.sh <image.raw.zst> [options for pytest]
# Its .SHA256SUMS file and the Debian package have to be beside it, as mkosi leaves them.
#
# Needs root for a network namespace, in which everything then happens, and:
# qemu-system-x86, qemu-utils, ovmf, mtools, dnsmasq-base, nmap, iproute2, iputils-ping,
# openssh-client, openssl, gpg, zstd and pytest. With /dev/kvm it takes a few minutes,
# without about a quarter of an hour.
set -euo pipefail

image="$(realpath "${1:?the image is missing}")"
shift
here="$(dirname "$(realpath "$0")")"

unshare --net -- python3 -m pytest --config-file=/dev/null --rootdir="$here" \
  -p no:cacheprovider --image="$image" "$here" "$@"
