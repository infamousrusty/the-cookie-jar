# Container image for the Biscuit UART->MQTT bridge.
# Runs standalone (docker run) or as the base for the Home Assistant add-on in
# ../addon. Non-root, minimal, no build toolchain in the final layer.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

# Create an unprivileged user; access to the serial device is granted at run
# time via --device and group membership, not by running as root.
RUN useradd --system --create-home --uid 10001 biscuit

WORKDIR /app
# requirements-lock.txt is the hashed lock of requirements.txt
# (scripts/lock_tools.sh): one version of every package and a SHA-256 for
# every file. Wheels only, from PyPI only, the same bytes on every build.
COPY requirements-lock.txt .
RUN pip install --no-cache-dir --disable-pip-version-check \
    --index-url https://pypi.org/simple --only-binary=:all: --require-hashes \
    -r requirements-lock.txt

COPY biscuit_bridge/ ./biscuit_bridge/

USER biscuit
ENTRYPOINT ["python", "-m", "biscuit_bridge"]
CMD ["--config", "/config/bridge.toml"]
