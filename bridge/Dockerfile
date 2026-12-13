# Container image for the Biscuit UART->MQTT bridge.
# Runs standalone (docker run) or as the base for the Home Assistant add-on in
# ../addon. Non-root, minimal, no build toolchain in the final layer.
FROM python:3.12-slim

# Create an unprivileged user; access to the serial device is granted at run
# time via --device and group membership, not by running as root.
RUN useradd --system --create-home --uid 10001 biscuit

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY biscuit_bridge/ ./biscuit_bridge/

USER biscuit
ENTRYPOINT ["python", "-m", "biscuit_bridge"]
CMD ["--config", "/config/bridge.toml"]
