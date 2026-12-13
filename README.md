# the-cookie-jar — HAOS-controlled Biscuit recon fleet

A buildable project for running a fleet of **Biscuit-family nodes** as remotely
controlled recon satellites under a **Home Assistant OS (HAOS)** controller.
Nodes observe their RF environment (BLE / Classic Bluetooth, Wi-Fi, GPS) and
report to HAOS over an authenticated, encrypted transport; HAOS coordinates and
commands them.

This is the practical follow-on to the firmware analysis in
`firmware/c5-eval/` (two-MCU Biscuit: ESP32-C5 Wi-Fi + ESP32 WROOM BLE, joined
by a UART bridge). It is for **lawful use within an authorised scope** — your
own estate, a documented security engagement, or permitted research. Read
[`docs/legal-compliance.md`](docs/legal-compliance.md) first.

## What's here

```
docs/            architecture, BLE protocol reference, MQTT schema, provisioning/OTA, security, compliance
homeassistant/   Mosquitto (TLS) config + ACLs, HA config/package, dashboard
esphome/         Route 1: dedicated ESPHome recon node (bluetooth_proxy, GPS, control)
bridge/          Route 2: BLE<->MQTT bridge for stock-firmware units (Python, tested)
addon/           Home Assistant add-on wrapper for the bridge (device-management UI)
firmware/        (existing) static firmware analysis this design is grounded in
```

## Two ways a node reaches Home Assistant

- **Route 1 — ESPHome node** (`esphome/`): reflash a DIY/C5-Dev/XIAO Biscuit
  board with ESPHome. It becomes a first-class HA Bluetooth Proxy + BLE scanner
  with GPS and HA-controllable active scanning. Cleanest, best-supported path;
  you give up the Biscuit tool on that unit.
- **Route 2 — BLE↔MQTT bridge** (`bridge/`): keep stock Biscuit firmware. The
  bridge connects to a Biscuit over its **publicly documented BLE GATT protocol**
  (the one the Biscuit Manager app uses), runs Wi-Fi (2.4/5 GHz) and Bluetooth
  scans, and republishes observations to HA over MQTT/TLS with discovery. An
  **add-on web UI** lets a user see, select and manage devices. Keeps the Biscuit
  tool intact.

See [`docs/architecture.md`](docs/architecture.md) for the full design and
[`docs/biscuit-ble-protocol.md`](docs/biscuit-ble-protocol.md) for the confirmed
command grammar and its sources.

## Quick start

1. **Broker:** set up Mosquitto with TLS, per-node credentials and ACLs —
   [`homeassistant/mosquitto/README.md`](homeassistant/mosquitto/README.md).
2. **Home Assistant:** merge the snippets in
   [`homeassistant/configuration.yaml`](homeassistant/configuration.yaml),
   drop in the fleet package and the `Biscuit Recon` dashboard, and connect the
   MQTT integration to the broker over TLS.
3. **Nodes:** pick a route per unit —
   - Route 1: configure and flash [`esphome/biscuit-recon-node.yaml`](esphome/biscuit-recon-node.yaml).
   - Route 2: deploy the bridge ([`bridge/README.md`](bridge/README.md)) or the
     add-on in [`addon/`](addon/).
4. **Verify & comply:** run the hardening checklist in
   [`docs/security.md`](docs/security.md) and the compliance checklist in
   [`docs/legal-compliance.md`](docs/legal-compliance.md).

## Design principles

- **Security-first.** TLS everywhere, per-node credentials + ACLs, non-root
  runtime. The Biscuit ESP-NOW mesh's shared static key is **not** used as a
  trust boundary; every node is treated as an untrusted host.
- **Data minimisation by default.** MAC hashing/truncation, RSSI floor, short
  retention — observations are personal data.
- **Honest about unknowns.** The bridge emits only the Biscuit's *documented*
  BLE commands. Firmware functions outside that surface (GPS/GPX, 802.15.4,
  offensive modes) are not driven from here — no guessed frames.

## Status

Working and tested: the bridge's parser, command translation, data minimisation
and web UI (`cd bridge && python -m pytest` → 54 tests). Node control uses the
confirmed BLE GATT grammar (`docs/biscuit-ble-protocol.md`). Reference configs
for the broker, HA, ESPHome and the add-on are in place. Open items — an
end-to-end run needs a BLE adapter + a live Biscuit; ESP32-C5 ESPHome support
and board pin-outs still to confirm on hardware — are tracked in the docs.
