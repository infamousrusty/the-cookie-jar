#!/usr/bin/env bash
# Fetch the source of the one library that the gateway builds itself: fetch.sh
#
# mkosi calls this before a build (image/mkosi.sync), because the build has no network.
# The commit is the one that the radio platform uses (sdr/native/sources.txt), and what
# git gives for a commit cannot change behind its number. The archive goes into the
# package as well: librtlsdr is under the GPL.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
name=rtl-sdr
read -r _ version commit _ address < <(grep "^$name " "$here/../../sdr/native/sources.txt")
target="$here/$name-$version-$commit.tar.gz"
[[ ! -s "$target" ]] || exit 0

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git init --quiet "$work"
git -C "$work" fetch --quiet --depth 1 "$address" "$commit"
rm -f "$here/$name"-*.tar.gz
git -C "$work" archive --format=tar.gz --prefix="$name/" --output="$work/source.tar.gz" "$commit"
mv "$work/source.tar.gz" "$target"
echo "fetched $name $version"
