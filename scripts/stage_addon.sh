#!/usr/bin/env bash
# Stage the add-on's build context, or bundle the add-on for a release.
#
# A Home Assistant app (add-on) is built with its own directory as the Docker
# build context, so it cannot COPY from ../bridge. What the image needs is
# copied next to the Dockerfile instead:
#
#   rootfs/biscuit_bridge/             the bridge package (no bytecode caches)
#   rootfs/wardrive_receiver/          the upload receiver package, which the
#                                      image runs as a second service
#   rootfs/cookie_jar_sdr/             the SDR platform, whose processes are the
#                                      app's radio (addon/radio.sh)
#   rootfs/radio_console/              the pages of its console that the app shows
#   rootfs/radio_decoders.txt          the programs of its decoders, with versions
#   rootfs/integration/the_cookie_jar/ the Home Assistant integration, which the
#                                      app installs (addon/install_integration.py)
#   rootfs/biscuit_bridge/CHANGELOG.md the repository's changelog, which the
#                                      app's "What's new" view reads
#
# The Python dependencies are not staged: the image installs
# addon/requirements.txt, the hashed lock that is already in the build context
# (scripts/lock_addon.sh writes it).
#
# Usage:
#   scripts/stage_addon.sh
#       Stage addon/rootfs/ (git-ignored) from the working tree, ready for
#       `docker build addon`.
#
#   scripts/stage_addon.sh --bundle OUT.tar.gz
#       Write the installable add-on folder as a tarball whose top-level
#       directory is the add-on slug. Built from the HEAD commit only, in a
#       temporary directory: uncommitted and untracked files never reach it and
#       the working tree is not touched. Reproducible: sorted entries, fixed
#       owner and permissions, timestamps from SOURCE_DATE_EPOCH (default: the
#       HEAD commit).
#
#       The bundle is the build-from-source install: its manifest has no
#       `image:` key, so the Supervisor builds the image on the host from the
#       bundled Dockerfile instead of pulling the published one.
#
#       addon/CHANGELOG.md is a link to the root CHANGELOG.md, so that the
#       Supervisor's app page and update dialog read the one changelog from
#       the app repository (ADR-0017). Outside the repository that link would
#       point at nothing, so the bundle carries the file itself in its place.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Copy the packages, the radio's pages, the integration, and the changelog the
# bridge's UI shows, from SRC_ROOT into DEST.
stage() {
  local src="$1" dest="$2"
  rm -rf "${dest}"
  mkdir -p "${dest}"
  cp -R "${src}/bridge/biscuit_bridge" "${dest}/biscuit_bridge"
  cp -R "${src}/receiver/wardrive_receiver" "${dest}/wardrive_receiver"
  cp -R "${src}/sdr/cookie_jar_sdr" "${dest}/cookie_jar_sdr"
  cp -R "${src}/sdr/console" "${dest}/radio_console"
  # The frame around the pages is the app's own; this one belongs to a platform
  # that runs by itself.
  rm "${dest}/radio_console/index.html" "${dest}/radio_console/sdr.js"
  cp "${src}/sdr/native/decoders.txt" "${dest}/radio_decoders.txt"
  mkdir "${dest}/integration"
  cp -R "${src}/custom_components/the_cookie_jar" "${dest}/integration/the_cookie_jar"
  find "${dest}" -type d -name '__pycache__' -prune -exec rm -rf {} +
  find "${dest}" -type f -name '*.py[cod]' -delete
  cp "${src}/CHANGELOG.md" "${dest}/biscuit_bridge/CHANGELOG.md"
}

case "${1:-}" in
  "")
    stage "${repo}" "${repo}/addon/rootfs"
    echo "staged addon/rootfs: $(find "${repo}/addon/rootfs" -type f | wc -l) files"
    ;;
  --bundle)
    out="${2:?--bundle needs an output path}"
    tmp="$(mktemp -d)"
    trap 'rm -rf "${tmp}"' EXIT
    mkdir "${tmp}/src"
    git -C "${repo}" archive HEAD addon bridge/biscuit_bridge receiver/wardrive_receiver \
      sdr/cookie_jar_sdr sdr/console sdr/native/decoders.txt \
      custom_components/the_cookie_jar CHANGELOG.md |
      tar -x -C "${tmp}/src"
    slug="$(sed -n 's/^slug:[[:space:]]*//p' "${tmp}/src/addon/config.yaml" | tr -d '"')"
    if [[ ! "${slug}" =~ ^[a-z0-9_]+$ ]]; then
      echo "error: no usable slug in addon/config.yaml" >&2
      exit 1
    fi
    mv "${tmp}/src/addon" "${tmp}/${slug}"
    # The changelog link becomes the file it points at (see above).
    rm -f "${tmp}/${slug}/CHANGELOG.md"
    cp "${tmp}/src/CHANGELOG.md" "${tmp}/${slug}/CHANGELOG.md"
    # Drop the registry image, and the comment lines directly above it, so this
    # copy builds locally. Everything else in the manifest stays as committed.
    awk '
      /^#/ { held = held $0 "\n"; next }
      /^image:/ { held = ""; next }
      { printf "%s", held; held = ""; print }
      END { printf "%s", held }
    ' "${tmp}/${slug}/config.yaml" >"${tmp}/config.yaml"
    mv "${tmp}/config.yaml" "${tmp}/${slug}/config.yaml"
    stage "${tmp}/src" "${tmp}/${slug}/rootfs"
    epoch="${SOURCE_DATE_EPOCH:-$(git -C "${repo}" log -1 --format=%ct)}"
    mkdir -p "$(dirname "${out}")"
    tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@${epoch}" \
      --mode='u=rwX,go=rX' -C "${tmp}" -cf - "${slug}" | gzip -n >"${out}"
    echo "bundled ${out} (top-level directory: ${slug}/)"
    ;;
  *)
    echo "usage: $0 [--bundle OUT.tar.gz]" >&2
    exit 2
    ;;
esac
