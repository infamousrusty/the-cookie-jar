# The Cookie Jar - Home Assistant app (add-on) image.
#
# The build context is this directory. Stage the bridge, receiver and radio
# packages into rootfs/ first with scripts/stage_addon.sh (CI and the release
# bundle both do). The Python dependencies come from requirements.txt beside this
# file: a lock with a hash for every file, written by scripts/lock_addon.sh.
#
# Base image: Home Assistant's Alpine + Python base (s6-overlay v3, bashio, jq),
# pinned by tag AND digest so a rebuild is the same build. The Supervisor
# stopped injecting BUILD_FROM in 2026.04.0 and no longer reads build.yaml, so
# the base must be named here. Dependabot (docker ecosystem) proposes bumps.

# -- the radio's two libraries in C --------------------------------------------
# On the machine that builds, whichever architecture the image is for: an
# emulated compiler would take minutes. The sources are the commits of releases,
# the same as in sdr/native/sources.txt; git's own checksum makes sure of them.
FROM --platform=$BUILDPLATFORM ghcr.io/home-assistant/base-python:3.13-alpine3.24-2026.11.1@sha256:e14a9fedad75787271e3a782f7f8b041f7f198c3a768102d609163f8ce8018e4 AS radio
ARG TARGETARCH
ADD https://github.com/libusb/libusb.git#87a55632db62c9bdc58cd31d3ccfa673f1bb017f /src/libusb
ADD https://github.com/osmocom/rtl-sdr.git#797f8143266d983c56d8f35d2d442527529dd8a5 /src/rtl-sdr
COPY radio/ /src/build/
RUN pip3 install --isolated --no-cache-dir --disable-pip-version-check --break-system-packages \
    --index-url https://pypi.org/simple --only-binary=:all: --require-hashes \
    -r /src/build/compiler.txt \
  && /src/build/build.sh "${TARGETARCH}" /src /out

# -- the app -------------------------------------------------------------------
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.24-2026.11.1@sha256:e14a9fedad75787271e3a782f7f8b041f7f198c3a768102d609163f8ce8018e4

# Provided by the Supervisor (and by CI) at build time.
ARG BUILD_VERSION=dev
ARG BUILD_ARCH

# Patch and trim the base before adding anything to it. The pinned base is a
# monthly snapshot, so Alpine security fixes published since are applied at
# build time (DL3017 objects that this makes a rebuild non-identical; for an
# image built on the user's host, running unpatched OpenSSL and BusyBox is the
# worse outcome, and CI rebuilds and re-tests the result weekly). tempio, a Go
# templating binary for Supervisor-style service scripts that this app never
# runs, is removed from the runtime filesystem rather than carried with its
# vulnerabilities.
# The openssl program makes the certificates of the upload receiver (receiver.sh) and of
# the radio's gate (radio.sh). Its
# library is in the base and has just been brought up to date with it (DL3018
# asks for a version, which Alpine would take away again with the next fix).
# hadolint ignore=DL3017,DL3018
RUN apk upgrade --no-cache \
  && apk add --no-cache openssl \
  && rm -f /usr/bin/tempio

WORKDIR /app
COPY requirements.txt ./
# The same bytes on every build, or no build. requirements.txt pins one
# version of every package, direct or not, for both programs (they share one
# interpreter and one site-packages), with the SHA-256 of each file.
#
# --require-hashes  a file whose digest is not in the lock is refused, and so
#                   is any package the lock does not name.
# --isolated        pip ignores its environment. The base image sets
#                   PIP_EXTRA_INDEX_URL to Home Assistant's wheel index, and
#                   with two indexes pip is free to take a package from
#                   either. Only PyPI is asked, and its files are the ones the
#                   hashes were taken from. It also drops the base image's pip
#                   configuration file, hence the two options spelled out here.
# --only-binary     wheels only: the image has no compiler, and refusing
#                   source distributions means no package's build script runs
#                   during the image build.
#
# pip then removes itself: a running app has no use for a package installer,
# and every current pip vendors pkg_resources from setuptools 70.3.0, which
# image scanners report against CVE-2025-47273.
RUN pip3 install --isolated --no-cache-dir --disable-pip-version-check --break-system-packages \
    --index-url https://pypi.org/simple --only-binary=:all: --require-hashes \
    -r requirements.txt \
  && python3 -m pip uninstall --yes --root-user-action=ignore pip
COPY rootfs/biscuit_bridge/ ./biscuit_bridge/
COPY rootfs/wardrive_receiver/ ./wardrive_receiver/
COPY rootfs/cookie_jar_sdr/ ./cookie_jar_sdr/
COPY rootfs/radio_console/ ./radio_console/
COPY run.sh receiver.sh radio.sh backup.sh this-copy.sh /
# The integration of this release, and the program that puts it into Home
# Assistant when the app starts (ADR-0034). Its path is named in apparmor.txt.
COPY rootfs/integration/ /usr/share/the-cookie-jar/integration/
COPY install_integration.py /usr/local/bin/install-integration
# What starts the upload receiver. Its path is named in apparmor.txt as well.
COPY start_receiver.py /usr/local/bin/wardrive-receiver
# What starts the radio's processes, once for each of them, because the path
# decides about the AppArmor profile. Their libraries come with their source.
COPY start_radio.py /usr/local/bin/radio-controller
COPY --from=radio /out/lib/ /usr/local/lib/radio/
COPY --from=radio /out/sources/ /usr/share/the-cookie-jar/sources/
# The bridge is the container's main program (CMD below). The upload receiver
# and the radio's processes are supervised s6 services beside it, which do
# nothing unless they are enabled in the options: s6-overlay/s6-rc.d/*, added to
# the `user` bundle.
COPY s6-overlay/ /etc/s6-overlay/
# The radio's processes meet at Unix sockets in /srv/radio/run. Each folder
# belongs to the user that listens in it, and the group is the one that may come
# near; "local" is for sdrctl. sdr/compose.yaml has the same ones as volumes, but
# for "serial": the bridge listens there, for what other machines bring.
RUN for name in api gate scanner dsp agent sdrctl; do \
      cp /usr/local/bin/radio-controller "/usr/local/bin/radio-${name}" || exit 1; \
    done \
  && chmod +x /run.sh /receiver.sh /radio.sh /backup.sh /this-copy.sh \
    /usr/local/bin/install-integration \
    /usr/local/bin/wardrive-receiver /usr/local/bin/radio-* \
    /etc/s6-overlay/s6-rc.d/*/run /etc/s6-overlay/s6-rc.d/*/finish \
  && for place in controller:7102:7101 node:7102:7103 scanner:7102:7106 \
      gate:7102:7107 api:7101:0 agent:7104:7103 local:7102:7102 serial:0:7102; do \
      folder="/srv/radio/run/${place%%:*}" \
      && mkdir -p "${folder}" && chown "${place#*:}" "${folder}" && chmod 2750 "${folder}" \
      || exit 1; \
    done \
  && python3 -m compileall -q /app/cookie_jar_sdr

# How long, in milliseconds, the init leaves the app to end once it was told to. In that
# time the app stops what it started on a connected Biscuit and lets go of it
# (biscuit_bridge/runner.py); the default of 3000 would cut that short.
ENV S6_KILL_GRACETIME=5000

# Labels the Supervisor reads when an image is not produced by the Home
# Assistant builder actions, plus the standard OCI annotations. The source
# label is what links a published image to this repository in the GitHub
# Container registry, so that the package inherits the repository's access
# permissions from its first publish.
LABEL \
  io.hass.version="${BUILD_VERSION}" \
  io.hass.type="app" \
  io.hass.arch="aarch64|amd64" \
  org.opencontainers.image.title="The Cookie Jar" \
  org.opencontainers.image.description="Home Assistant app: Biscuit BLE to MQTT bridge and admin UI" \
  org.opencontainers.image.source="https://github.com/infamousrusty/the-cookie-jar" \
  org.opencontainers.image.version="${BUILD_VERSION}" \
  org.opencontainers.image.licenses="Apache-2.0 AND GPL-2.0-or-later AND LGPL-2.1-or-later"

# Home Assistant add-ons run as root by design: the Supervisor owns /data and
# the add-on's s6 init starts as root, and privilege is constrained by the
# add-on's config.yaml (no privileged/full_access, minimal `map:`, host_dbus
# only) and apparmor.txt — not by a Dockerfile USER, which would break /data writes
# and BlueZ/D-Bus access. The radio's processes do run as users of their own
# (radio.sh). The standalone bridge image (../bridge/Dockerfile)
# runs as a non-root uid. See docs/security/quality-gates.md. The matching Trivy
# waiver (AVD-DS-0002) is in .trivyignore.yaml.
# nosemgrep: dockerfile.security.missing-user.missing-user
CMD ["/run.sh"]
