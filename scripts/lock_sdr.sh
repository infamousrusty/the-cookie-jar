#!/usr/bin/env bash
# Regenerate sdr/docker/{agent,service,mqtt,build}.txt, the hashed locks that the images of
# the SDR platform install.
#
# Usage: scripts/lock_sdr.sh [pip-compile option...]
#   without options   keep every pin that still satisfies the ranges
#   --upgrade         move every pin to the newest version that the ranges and the
#                     cooldown of 7 days allow
#
# It runs in the base image of the Dockerfile, because which packages are needed
# depends on the version of Python. Needs Docker. Review the diff like any change of a
# dependency. scripts/lock_addon.sh does the same for the app's image, and says why.
#
# LOCK_DOCKER_OPTIONS  more options for "docker run", such as those for a proxy
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image="$(sed -n -E 's/^FROM (python:[^ ]+) AS native$/\1/p' "${repo}/sdr/docker/Dockerfile")"
tool="$(grep -E '^pip-tools==' "${repo}/requirements-lock-tool.txt")"
[ -n "${image}" ] || {
  echo "lock_sdr: no base image in sdr/docker/Dockerfile" >&2
  exit 1
}

read -r -a options <<<"${LOCK_DOCKER_OPTIONS:-}"
# shellcheck disable=SC2016 # expanded inside the container
docker run --rm --user "$(id -u):$(id -g)" --env HOME=/tmp "${options[@]}" \
  --volume "${repo}/sdr:/sdr" --workdir /sdr/docker "${image}" bash -euc '
    python -m venv /tmp/tool
    /tmp/tool/bin/pip install --quiet --disable-pip-version-check "$1"
    shift
    for name in agent service mqtt build; do
      /tmp/tool/bin/python -m piptools compile --quiet --generate-hashes --strip-extras \
        --no-emit-index-url --no-emit-trusted-host --index-url https://pypi.org/simple \
        --uploaded-prior-to P7D --output-file="${name}.txt" "$@" "${name}.in"
    done
  ' lock "${tool}" "$@"
grep -c -E '^[A-Za-z0-9_.-]+==' "${repo}"/sdr/docker/{agent,service,mqtt,build}.txt
