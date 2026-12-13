# Biscuit UART → MQTT bridge

A passive tap that reads the Biscuit **WROOM → C5** inter-MCU UART stream and
republishes observations to Home Assistant over **MQTT (TLS)**, with MQTT
discovery so entities appear automatically. It keeps the **stock Biscuit
firmware intact** — nothing is reflashed.

This is route 2 of the three Home Assistant integration routes identified in the
firmware analysis (`firmware/c5-eval/biscuit_bluetooth_haos_report.md`). Route 1
(a dedicated ESPHome node) lives in `../esphome/`.

## What it does today

- Parses the observed `DATA:BT:<name>,<mac>,<rssi>,<type>` records and the
  `{"v":1,...}` JSON telemetry/error frames. **Verified** record format;
  robust against a desynced or hostile stream (never raises, bounds memory).
- Applies **data minimisation** before anything leaves the node: MAC hashing
  (keyed BLAKE2b), OUI truncation, RSSI floor, optional dropping of randomised
  MACs. See `../docs/legal-compliance.md`.
- Publishes to a defined topic tree with Home Assistant discovery and a Last
  Will (`offline`) so a dead bridge shows as offline. See
  `../docs/mqtt-topics.md`.
- Accepts HA → node commands it can service locally (ping, status, set RSSI
  floor, re-announce). **Does not** inject guessed frames onto the UART:
  firmware command framing is unverified, so write-to-UART is gated off by
  default. See `biscuit_bridge/commands.py`.

## Install (standalone)

```bash
cd bridge
python -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp config.example.toml bridge.toml   # edit for your node/broker
export MQTT_PASSWORD='…'              # never commit secrets
export MAC_HASH_KEY="$(openssl rand -hex 32)"
python -m biscuit_bridge --config bridge.toml
```

For an always-on host use `systemd/biscuit-bridge.service`. For Home Assistant
OS, build the add-on in `../addon/` (wraps this image).

## Tests

```bash
cd bridge
pip install -r requirements.txt pytest
python -m pytest -q
```

Tests cover the parser and the identity/minimisation logic and need no hardware.

## Hardware wiring (to confirm on a live unit)

The bridge expects a serial device presenting the WROOM→C5 line stream. The
cleanest tap is a USB-UART adapter on the WROOM TX line (read-only). Exact pins
are **not** recoverable from the firmware image (compile-time constants); take
them from the board schematic / a logic-analyser capture before wiring. See
`../docs/provisioning-ota.md`.

## Known limits / next steps

- UART **command** framing is unverified — only observation parsing is proven
  from the firmware. Confirm with a logic analyser before enabling
  `allow_uart_write`.
- Wi-Fi observation records (Wigle CSV path) are not parsed yet; the topic slot
  exists (`observation/wifi`) for when they are added.
