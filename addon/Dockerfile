# HA add-on image: reuse the bridge package on top of the HA base image.
ARG BUILD_FROM
FROM ${BUILD_FROM}

RUN apk add --no-cache python3 py3-pip

WORKDIR /app
COPY rootfs/requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt
COPY rootfs/biscuit_bridge/ ./biscuit_bridge/
COPY run.sh /run.sh
RUN chmod +x /run.sh

# Home Assistant add-ons run as root by design: the Supervisor owns /data and
# the add-on's s6 init starts as root, and privilege is constrained by the
# add-on's config.yaml (no privileged/full_access, minimal `map:`, host_dbus
# only) and AppArmor — not by a Dockerfile USER, which would break /data writes
# and BlueZ/D-Bus access. The standalone bridge image (../bridge/Dockerfile)
# runs as a non-root uid. See docs/security/quality-gates.md. The matching Trivy
# waiver (AVD-DS-0002) is in .trivyignore.yaml.
# nosemgrep: dockerfile.security.missing-user.missing-user
CMD ["/run.sh"]
