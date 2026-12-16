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
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Copy the two packages from SRC_ROOT into DEST.
stage() {
  local src="$1" dest="$2"
  rm -rf "${dest}"
  mkdir -p "${dest}"
  cp -R "${src}/bridge/biscuit_bridge" "${dest}/biscuit_bridge"
  cp -R "${src}/receiver/wardrive_receiver" "${dest}/wardrive_receiver"
  find "${dest}" -type d -name '__pycache__' -prune -exec rm -rf {} +
  find "${dest}" -type f -name '*.py[cod]' -delete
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
    git -C "${repo}" archive HEAD addon bridge/biscuit_bridge receiver/wardrive_receiver |
      tar -x -C "${tmp}/src"
    slug="$(sed -n 's/^slug:[[:space:]]*//p' "${tmp}/src/addon/config.yaml" | tr -d '"')"
    if [[ ! "${slug}" =~ ^[a-z0-9_]+$ ]]; then
      echo "error: no usable slug in addon/config.yaml" >&2
      exit 1
    fi
    mv "${tmp}/src/addon" "${tmp}/${slug}"
    # The committed addon/CHANGELOG.md is a symlink to the repository-root
    # CHANGELOG.md. A store (repository) install follows that symlink in the
    # clone, but this bundle contains only the add-on folder, so the symlink
    # would dangle. Replace it with the real changelog from the same commit so
    # the Supervisor shows the release notes on the update screen of a
    # build-from-source install too. `|| true`: an older commit may not carry
    # the symlink, in which case there is nothing to dereference.
    if [ -L "${tmp}/${slug}/CHANGELOG.md" ] || [ ! -e "${tmp}/${slug}/CHANGELOG.md" ]; then
      rm -f "${tmp}/${slug}/CHANGELOG.md"
      git -C "${repo}" show HEAD:CHANGELOG.md >"${tmp}/${slug}/CHANGELOG.md" 2>/dev/null || true
    fi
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
