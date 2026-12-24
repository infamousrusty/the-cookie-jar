# Biscuit BLE ↔ MQTT bridge

Connects to a Biscuit over its **publicly documented BLE GATT protocol** (the
same one the Biscuit Manager app uses), runs scans, and republishes observations
to Home Assistant over **MQTT (TLS)** with discovery. Keeps the **stock Biscuit
firmware intact** — nothing is reflashed. Ships an **add-on web UI** to see,
select and manage devices.

This is route 2 of the integration options (see `../docs/architecture.md`).
Route 1 (a dedicated ESPHome node) lives in `../esphome/`.

## What it does

- **BLE transport** (`ble_transport.py`): discovers Biscuit devices by service
  UUID, connects, subscribes to the Response characteristic, answers
  `TIME:REQUEST:`, and writes `CMD:` commands. Only one central at a time.
- **Observability across bands**: `CMD:scanap:` / `CMD:scanall:` (Wi-Fi 2.4 **and**
  5 GHz, with band labelling) and `CMD:sniffbt:type=all` (BLE + Classic). Parses
  `DATA:AP:`/`DATA:STA:`/`DATA:BT:` + `RSP:`/`STATUS:`/`ERROR:`/`TIME:`.
- **Remote control**: HA (via MQTT `cmd`) or the web UI issues validated,
  documented commands — connect/disconnect, start Wi-Fi/BT scan, stop. Confirmed
  grammar (`../docs/biscuit-ble-protocol.md`); undocumented/offensive commands
  are rejected.
- **Data minimisation** before anything leaves the node: keyed-hash / truncate
  MAC, RSSI floor, optional drop of randomised MACs (`identity.py`).
- **MQTT + discovery** with a Last Will, device list, and connection/scan state
  (`../docs/mqtt-topics.md`).
- **Web interface** (`webui_app/`, served by `webui.py`): the Biscuits in
  range and those Home Assistant reaches, Connect, scans and the full command
  catalogue, live counts, and the wardrive data views — behind Home Assistant
  ingress in the app, on loopback for a standalone bridge. `/` leads to it.

## Install (standalone, needs a Bluetooth adapter)

```bash
cd bridge
python -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp config.example.toml bridge.toml       # edit for your node/broker
export MQTT_PASSWORD='…'
export MAC_HASH_KEY="$(openssl rand -hex 32)"
python -m biscuit_bridge --config bridge.toml
# web interface on http://localhost:8099 (it opens at /app/)
```

On Linux confirm a working BLE adapter with `hciconfig` (look for `UP RUNNING`).
For Home Assistant OS, build the add-on in `../addon/`. For an always-on Linux
host use `systemd/biscuit-bridge.service`.

## Tests

```bash
cd bridge
pip install -r requirements.txt pytest
python -m pytest -q        # 54 tests: parser, commands, identity, web UI
```

Tests need no hardware or network. The BLE transport itself requires a real
adapter + a Biscuit to exercise end-to-end; the logic around it is unit-tested.

## Transports

- `transport = "ble"` (default): observe **and** control over the documented
  GATT surface.
- `transport = "uart"`: optional passive inter-MCU tap (observe only), for a
  wired `DATA:BT:` tap. Pins are not in the firmware image — confirm from the
  schematic (`../docs/provisioning-ota.md`).

## Known limits / next steps

- Needs a BLE adapter and a live Biscuit for an end-to-end run (not testable in
  CI without hardware).
- Only the documented command set is emitted. GPS/GPX, 802.15.4 and offensive
  modes exist in firmware but aren't in the documented BLE surface, so they are
  not controlled from here yet.
- One BLE central per Biscuit: close the phone app; one bridge per device.
