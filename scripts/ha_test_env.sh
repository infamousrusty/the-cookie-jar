#!/usr/bin/env bash
# Make a Python environment that has a Home Assistant core, its test harness and
# the Bluetooth stack that release ships, for tests/ha_integration.
#
#   scripts/ha_test_env.sh <requirements file> <new folder>
#
# requirements-ha-test.txt has the current Home Assistant and
# requirements-ha-test-min.txt the oldest that is supported.
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "usage: $0 <requirements file> <new folder>" >&2
  exit 2
fi
requirements=$1
folder=$2
here="$(cd "$(dirname "$0")" && pwd)"

"${PYTHON:-python3.14}" -m venv "$folder"
"$folder/bin/pip" install --quiet --upgrade pip
"$folder/bin/pip" install --quiet -r "$requirements"

# What the components need, at the versions this release of Home Assistant pins.
core="$("$folder/bin/python" -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent)')"
"$folder/bin/python" "$here/ha_test_requirements.py" >"$folder/components.txt"
"$folder/bin/pip" install --quiet -r "$folder/components.txt" -c "$core/package_constraints.txt"

"$folder/bin/python" -c 'from homeassistant.const import __version__; print("Home Assistant", __version__)'
cat "$folder/components.txt"
