#!/usr/bin/env bash
# Print the one changelog link that cannot resolve yet, as a lychee exclusion.
#
# release-please writes each changelog heading as a link to the comparison
# between the previous tag and the new one. The release PR merges into dev
# before the new tag exists: the tag is created only once the commit has been
# promoted to main and the release job has run. In between, that one link is a
# 404 on every link check, on dev and on main, at every release.
#
# This script names exactly that link and nothing else:
#   - it reads the version release-please recorded for the next release;
#   - if the tag for that version exists, it prints nothing, so the link is
#     checked like any other from then on;
#   - if the tag does not exist, it prints an anchored regular expression that
#     matches only the comparison ending at that version.
#
# It fails (and so does the job) if the version cannot be read or GitHub cannot
# be asked. A missing answer must not turn into an exclusion.
#
# Usage: REPO=owner/name GH_TOKEN=... lychee_pending_release.sh [MANIFEST]
set -euo pipefail

manifest="${1:-.release-please-manifest.json}"
repo="${REPO:?set REPO to owner/name}"
server="${GITHUB_SERVER_URL:-https://github.com}"

# The output is passed to a command line that the lychee action evaluates, so
# every part that reaches it is restricted to characters with no meaning to a
# shell. Refuse anything else instead of quoting it.
if [[ ! "${repo}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  echo "lychee_pending_release: unexpected repository name" >&2
  exit 1
fi
if [[ ! "${server}" =~ ^https://[A-Za-z0-9.-]+$ ]]; then
  echo "lychee_pending_release: unexpected server URL" >&2
  exit 1
fi

if ! version="$(jq -er '."." | strings' "${manifest}")"; then
  echo "lychee_pending_release: no version for \".\" in ${manifest}" >&2
  exit 1
fi
if [[ ! "${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$ ]]; then
  echo "lychee_pending_release: unexpected version in ${manifest}" >&2
  exit 1
fi
tag="v${version}"

# matching-refs answers 200 with a list (empty when nothing matches), so "no
# such tag" and "could not ask" stay distinguishable: the second is an error.
# It matches by prefix (v1.0.0 also returns v1.0.0-alpha.1), hence the exact
# comparison below.
refs="$(gh api "repos/${repo}/git/matching-refs/tags/${tag}" --jq '.[].ref')"
if grep -Fxq "refs/tags/${tag}" <<<"${refs}"; then
  exit 0
fi

escape() {
  # A dot is the only character these values may contain that a regular
  # expression treats specially.
  printf '%s' "${1//./\\.}"
}

printf '^%s/%s/compare/v[^/]+\\.\\.\\.%s$\n' \
  "$(escape "${server}")" "$(escape "${repo}")" "$(escape "${tag}")"
