# the-cookie-jar — HAOS-controlled Biscuit recon fleet

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/infamousrusty/the-cookie-jar/badge)](https://scorecard.dev/viewer/?uri=github.com/infamousrusty/the-cookie-jar)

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

```text
docs/                 architecture, BLE protocol ref, command catalogue, MQTT schema, provisioning/OTA, security, compliance
homeassistant/        Mosquitto and EMQX (TLS) setup + ACLs, HA config/package, dashboard
esphome/              recon node + Bluetooth Proxy node configs
bridge/               Route 2 (add-on model): BLE<->MQTT bridge for stock units (Python, tested)
addon/                Home Assistant add-on wrapper for the bridge (device-management UI)
custom_components/    Route 2 (integration model): proxy-capable HA integration, no host adapter
firmware/             (existing) static firmware analysis this design is grounded in
```

## Two ways a node reaches Home Assistant

- **Route 1 — ESPHome node** (`esphome/`): reflash a DIY/C5-Dev/XIAO Biscuit
  board with ESPHome. It becomes a first-class HA Bluetooth Proxy + BLE scanner
  with GPS and HA-controllable active scanning. Cleanest, best-supported path;
  you give up the Biscuit tool on that unit.
- **Route 2 — control a stock Biscuit over its documented BLE GATT protocol**
  (the one the Biscuit Manager app uses), running Wi-Fi (2.4/5 GHz) and Bluetooth
  scans and the full documented command catalogue. Two deployment models:
  - *Add-on* (`bridge/` + `addon/`): republishes to HA over MQTT/TLS with a
    device-management web UI. Needs a local Bluetooth adapter on the add-on host.
  - *Custom integration* (`custom_components/biscuit_recon/`): uses HA's own
    Bluetooth stack, so Biscuits are reached through **ESPHome Bluetooth Proxy
    nodes** — **no Bluetooth adapter on the HA host required** — and appear in
    HA's native Discovered devices. Recommended for proxy-node deployments.

See [`docs/architecture.md`](docs/architecture.md) for the full design and
[`docs/biscuit-ble-protocol.md`](docs/biscuit-ble-protocol.md) for the confirmed
command grammar and its sources.

## Quick start

On Home Assistant OS, with a Biscuit in range of a Bluetooth proxy:

1. [Add this repository to the app store](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Finfamousrusty%2Fthe-cookie-jar)
   and install and start **The Cookie Jar**. It adds itself to the sidebar and
   starts with the host from then on. On Home Assistant 2026.3 or earlier,
   switch on **Advanced mode** in your user profile first: its store does not
   list an experimental app otherwise.
2. [Add this repository to HACS](https://my.home-assistant.io/redirect/marketplace_repository/?owner=infamousrusty&repository=the-cookie-jar&category=integration),
   download **Biscuit Recon** and restart Home Assistant. The integration holds
   the Bluetooth connection.
3. Add your Biscuit under **Settings → Devices & services**
   ([what it asks for](docs/onboarding.md)).
4. Open **The Cookie Jar** in the sidebar, choose **Live results** and press
   **Scan Wi-Fi** or **Scan Bluetooth**.

No broker is needed for that. For a Biscuit in range of the host's own Bluetooth
adapter, do step 1, press **Connect** beside it under **Devices**, then step 4.
[`docs/quickstart.md`](docs/quickstart.md) has the longer version.

### A fleet

1. **Broker:** set up Mosquitto with TLS, per-node credentials and ACLs —
   [`homeassistant/mosquitto/README.md`](homeassistant/mosquitto/README.md).
   On EMQX, the same posture is in
   [`homeassistant/emqx/README.md`](homeassistant/emqx/README.md).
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

- **Security-first.** TLS with verification to your own broker, and per-node
  credentials and ACLs. Plain MQTT is used only where you choose it, inside the
  host or on the local network, and is shown as such
  ([security](docs/security.md)). The Biscuit ESP-NOW mesh's shared static key is **not** used as a
  trust boundary; every node is treated as an untrusted host.
- **Data minimisation by default.** The addresses of Bluetooth devices and Wi-Fi
  clients are hashed, weak signals dropped, and retention is short: observations
  are personal data ([what is stored](docs/legal-compliance.md)).
- **Known commands only.** Nothing is sent but the firmware's own commands that
  are in [the catalogue](docs/command-catalogue.md), with every argument checked.
  **They include attacks**, which are off by default and need three separate
  steps; some other commands transmit too. Read
  [what the commands can do](docs/command-catalogue.md#what-the-commands-can-do)
  before you connect a Biscuit.

## Status

Pre-release (alpha), built and tested without a real Biscuit in the loop. The
automated tests cover the bridge and its interface, the upload receiver, the
integration inside a real Home Assistant core, and the app's image against a real
broker ([testing](docs/testing.md)). Node control uses the
confirmed BLE GATT grammar (`docs/biscuit-ble-protocol.md`). Reference configs
for the broker, HA, ESPHome and the add-on are in place. Open items — an
end-to-end run needs a BLE adapter + a live Biscuit; ESP32-C5 ESPHome support
and board pin-outs still to confirm on hardware — are tracked in the docs.
