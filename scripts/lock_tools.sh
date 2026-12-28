#!/usr/bin/env bash
# Regenerate the hashed locks of the tools CI and contributors install, and of
# the standalone bridge image.
#
#   lock                          compiled from                on Python
#   requirements-dev.txt          requirements-dev.in          CI's (ci.yml)
#   requirements-docs.txt         requirements-docs.in         CI's (ci.yml)
#   requirements-lock-tool.txt    requirements-lock-tool.in    the app image's
#   bridge/requirements-lock.txt  bridge/requirements.txt      bridge/Dockerfile's
#
# A lock names one version of every package, direct or not, and the SHA-256 of
# every file of that version. Everything that installs one passes
# --require-hashes, so an install gets the same bytes or fails. The app image's
# own lock is scripts/lock_addon.sh's.
#
# Usage:
#   scripts/lock_tools.sh              keep every pin that still satisfies its
#                                      input; add or move only what must change
#   scripts/lock_tools.sh --upgrade    move every pin to the newest version the
#                                      inputs and the cooldown allow
#   (any other pip-compile option is passed through)
#
# Rules it enforces, the same as scripts/lock_addon.sh:
#   - Each lock is compiled on the Python minor version that installs it. Which
#     packages are needed depends on the interpreter (environment markers).
#     PYTHON_CI and PYTHON_IMAGE name the two interpreters; the defaults are
#     python<minor> for the versions read from ci.yml and the two Dockerfiles.
#   - It uses the pip-tools version pinned in requirements-lock-tool.in, which
#     must be installed for both interpreters.
#   - PyPI only, and nothing uploaded in the last 7 days: the same cooldown
#     Dependabot applies here.
#
# Review the diff like any dependency change. bridge/tests/test_tool_locks.py
# checks the results against their inputs.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${repo}"

fail() {
  echo "lock_tools: $*" >&2
  exit 1
}

ci_python="$(sed -n -E 's/^[[:space:]]*python-version: "([0-9]+\.[0-9]+)"$/\1/p' .github/workflows/ci.yml | sort -u)"
[[ "${ci_python}" =~ ^[0-9]+\.[0-9]+$ ]] || fail "cannot read one Python version from .github/workflows/ci.yml"
image_python="$(sed -n -E 's|^FROM ghcr\.io/home-assistant/base-python:([0-9]+\.[0-9]+)-.*|\1|p' addon/Dockerfile)"
[ -n "${image_python}" ] || fail "cannot read the Python version from the FROM line of addon/Dockerfile"
bridge_python="$(sed -n -E 's|^FROM python:([0-9]+\.[0-9]+)-slim@sha256:[0-9a-f]{64}$|\1|p' bridge/Dockerfile)"
[ "${bridge_python}" = "${image_python}" ] ||
  fail "bridge/Dockerfile is on Python '${bridge_python}' and addon/Dockerfile on ${image_python}; they are locked with one interpreter"

wanted="$(sed -n -E 's/^pip-tools==([^[:space:]]+).*/\1/p' requirements-lock-tool.in)"
[ -n "${wanted}" ] || fail "no pip-tools pin in requirements-lock-tool.in"

# check <interpreter> <minor version it must be>
check() {
  local python=$1 minor=$2 running have
  running="$("${python}" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
  [ "${running}" = "${minor}" ] ||
    fail "Python ${minor} is needed but ${python} is ${running:-not there}; set PYTHON_CI or PYTHON_IMAGE"
  have="$("${python}" -c 'from importlib.metadata import version; print(version("pip-tools"))' 2>/dev/null || true)"
  [ "${have}" = "${wanted}" ] ||
    fail "pip-tools ${wanted} is required for ${python} (found: ${have:-none}); install it with: ${python} -m pip install --require-hashes -r requirements-lock-tool.txt"
}

python_ci="${PYTHON_CI:-python${ci_python}}"
python_image="${PYTHON_IMAGE:-python${image_python}}"
check "${python_ci}" "${ci_python}"
check "${python_image}" "${image_python}"

# compile <interpreter> <input> <lock> [pip-compile options]
compile() {
  local python=$1 input=$2 lock=$3
  shift 3
  # No index but PyPI, whatever the caller's environment or pip configuration
  # says.
  env -u PIP_EXTRA_INDEX_URL -u PIP_INDEX_URL -u PIP_FIND_LINKS -u PIP_CONFIG_FILE \
    "${python}" -m piptools compile \
    --quiet \
    --generate-hashes \
    --strip-extras \
    --no-emit-index-url \
    --no-emit-trusted-host \
    --index-url https://pypi.org/simple \
    --uploaded-prior-to P7D \
    --output-file="${lock}" \
    "$@" \
    "${input}"
  echo "${lock}: $(grep -c -E '^[A-Za-z0-9_.-]+==' "${lock}") packages pinned"
}

compile "${python_ci}" requirements-dev.in requirements-dev.txt "$@"
compile "${python_ci}" requirements-docs.in requirements-docs.txt "$@"
# pip-tools needs pip and setuptools themselves. pip-compile leaves those two
# out of a lock unless told otherwise, and pip then refuses the lock in
# --require-hashes mode, so this one lock names them too.
compile "${python_image}" requirements-lock-tool.in requirements-lock-tool.txt --allow-unsafe "$@"
compile "${python_image}" bridge/requirements.txt bridge/requirements-lock.txt "$@"
