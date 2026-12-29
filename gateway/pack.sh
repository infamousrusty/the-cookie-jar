#!/usr/bin/env bash
# Pack the image that was built, and what it takes to set a gateway up, into one file:
#
#   pack.sh <folder>
#
# It prints the path of the file. What it holds is what docs/gateway/README.md works with.
set -euo pipefail

to="$(realpath "${1:?the folder for the result is missing}")"
here="$(dirname "$(realpath "$0")")"
built="$here/image/mkosi.output"

images=("$built"/cookie-jar-gateway_*.raw.zst)
[[ ${#images[@]} -eq 1 && -f "${images[0]}" ]] || {
  echo "pack: there has to be one image in $built" >&2
  exit 1
}
name="$(basename "${images[0]}" .raw.zst)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/cookie-jar-gateway/packages"
ln "${images[0]}" "$work/cookie-jar-gateway/" 2>/dev/null || cp "${images[0]}" "$work/cookie-jar-gateway/"
cp "$built/$name".{SHA256SUMS,manifest} "$here/write-image.sh" "$here/setup.example.toml" \
  "$here/../LICENSE" "$work/cookie-jar-gateway/"
cp "$built"/cookie-jar-gateway-*.deb "$work/cookie-jar-gateway/packages/"
chmod -R u=rwX,go=rX "$work/cookie-jar-gateway"
# The image is compressed already.
tar --create --file "$to/$name.tar" --directory "$work" --sort=name --owner=0 --group=0 \
  --numeric-owner cookie-jar-gateway
echo "$to/$name.tar"
