#!/usr/bin/env bash
# Regenerate addon/requirements.txt, the hashed lock the app image installs.
#
# The image used to install the version ranges in the requirements.txt of each
# program (requirements.in names them), so two builds of the same commit could contain
# different packages. The lock names one version of every package, direct or
# not, and the SHA-256 of every file of that version, and the Dockerfile
# installs with --require-hashes: a rebuild installs the same bytes or fails.
#
# Usage:
#   scripts/lock_addon.sh              keep every pin that still satisfies the
#                                      ranges; add or move only what must change
#   scripts/lock_addon.sh --upgrade    move every pin to the newest version the
#                                      ranges and the cooldown allow
#   scripts/lock_addon.sh --upgrade-package aiohttp
#                                      move one package (any pip-compile option
#                                      is passed through)
#
# Rules it enforces:
#   - It runs on the image's own Python minor version. Which packages are
#     needed depends on the interpreter (environment markers), so a lock
#     compiled on another version can be wrong for the image.
#   - It uses the pip-tools version pinned in requirements-lock-tool.txt.
#   - PyPI only, and nothing uploaded in the last 7 days: the same cooldown
#     Dependabot applies here, so a compromised or broken release has time to
#     be withdrawn before it can be locked.
#
# Review the diff like any dependency change. bridge/tests/test_addon_packaging.py
# checks the result against the ranges; the image jobs install it for both
# architectures.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${repo}"

fail() {
  echo "lock_addon: $*" >&2
  exit 1
}

python="${PYTHON:-python3}"
image_python="$(sed -n -E 's|^FROM ghcr\.io/home-assistant/base-python:([0-9]+\.[0-9]+)-.*|\1|p' addon/Dockerfile)"
[ -n "${image_python}" ] || fail "cannot read the Python version from the FROM line of addon/Dockerfile"
running="$("${python}" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
[ "${running}" = "${image_python}" ] ||
  fail "the image runs Python ${image_python} but ${python} is ${running}; set PYTHON to a ${image_python} interpreter"

wanted="$(sed -n -E 's/^pip-tools==([^[:space:]]+).*/\1/p' requirements-lock-tool.txt)"
[ -n "${wanted}" ] || fail "no pip-tools pin in requirements-lock-tool.txt"
have="$("${python}" -c 'from importlib.metadata import version; print(version("pip-tools"))' 2>/dev/null || true)"
[ "${have}" = "${wanted}" ] ||
  fail "pip-tools ${wanted} is required (found: ${have:-none}); install it with: ${python} -m pip install -r requirements-lock-tool.txt"

# --isolated-style hygiene for the resolver itself: no index but PyPI, whatever
# the caller's environment or pip configuration says.
env -u PIP_EXTRA_INDEX_URL -u PIP_INDEX_URL -u PIP_FIND_LINKS -u PIP_CONFIG_FILE \
  "${python}" -m piptools compile \
  --quiet \
  --generate-hashes \
  --strip-extras \
  --no-emit-index-url \
  --no-emit-trusted-host \
  --index-url https://pypi.org/simple \
  --uploaded-prior-to P7D \
  --output-file=addon/requirements.txt \
  "$@" \
  addon/requirements.in

pins="$(grep -c -E '^[A-Za-z0-9_.-]+==' addon/requirements.txt)"
echo "addon/requirements.txt: ${pins} packages pinned"
