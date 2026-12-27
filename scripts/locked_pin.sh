#!/usr/bin/env bash
# Print one package's entry of a hashed lock: its pin and every hash.
#
#   scripts/locked_pin.sh <lock> <package, as the lock spells it>
#
# For the one place that needs a single package of a lock and cannot install
# the whole of it: the image jobs run on two architectures and need PyYAML
# only. The entry is installed with --require-hashes --no-deps, so this is for
# a package that needs no other; pip does not add what is missing.
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "usage: $0 <lock> <package>" >&2
  exit 2
fi
lock=$1
package=$2
[[ "${package}" =~ ^[a-z0-9][a-z0-9._-]*$ ]] || {
  echo "locked_pin: '${package}' is not a package name as a lock spells it" >&2
  exit 2
}

entry="$(awk -v start="${package}==" '
  index($0, start) == 1 { found = 1 }
  found && /^[[:space:]]*#/ { exit }
  found { print }
  found && !/\\$/ { exit }
' "${lock}")"

grep -q -E '^[[:space:]]+--hash=sha256:[0-9a-f]{64}' <<<"${entry}" || {
  echo "locked_pin: ${lock} has no hashed entry for ${package}" >&2
  exit 1
}
printf '%s\n' "${entry}"
