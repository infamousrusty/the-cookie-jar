# Architecture of The Cookie Jar

## 1. Overview

A **Home Assistant OS (HAOS)** instance acts as the controller/coordinator for a
fleet of **Biscuit-family nodes** operating as remotely controlled recon
satellites. Nodes observe their RF environment (BLE/Classic Bluetooth, Wi-Fi,
GPS) and report observations and health to HAOS; HAOS issues commands to nodes.
Node↔controller traffic runs over an **authenticated, encrypted transport**
(MQTT over TLS, or ESPHome's encrypted native API) unless the operator chooses
otherwise: plain MQTT inside the Home Assistant host or on the local network is
possible, and is shown as such ([security](security.md)). It never runs over the
Biscuit ESP-NOW mesh's shared static key.

> **Future direction.** The planned extension into a multi-firmware platform
> (serial transports, further firmware adapters, live persistence, static
> surveys and interchange formats) is specified in the unified recon
> integration workplan at `docs/architecture/unified-recon-integration/`
> (browse it on GitHub — it uses Mermaid diagrams): its PRs, ADRs (P01–P16) and
> tasks. Each programme PR lands separately under the normal review and CI
> gates.

```text
                         ┌───────────────────────────────┐
                         │        Home Assistant OS        │
                         │  • Mosquitto (MQTT/TLS) broker  │
                         │  • MQTT discovery -> entities    │
                         │  • Dashboards, automations       │
                         │  • Recorder (retention limits)   │
                         └───────┬───────────────┬─────────┘
                    native API    │   MQTT/TLS    │  MQTT/TLS
                 (encrypted)      │   8883        │  8883
             ┌───────────────────┘               └──────────────────┐
             ▼                                                        ▼
   ┌──────────────────────┐                        ┌──────────────────────────┐
   │ Route 1: ESPHome node │                        │ Route 2: stock Biscuit +  │
   │ (reflashed DIY/C5/XIAO)│                        │ BLE<->MQTT bridge         │
   │ • bluetooth_proxy      │                        │ • BLE GATT control surface│
   │ • esp32_ble_tracker    │                        │ • scanap/scanall/sniffbt  │
   │ • GPS, status LED      │                        │ • parses + minimises      │
   │ • HA switches/buttons  │                        │ • republishes to MQTT     │
   │                        │                        │ • add-on UI: list/select  │
   └──────────────────────┘                        └──────────────────────────┘
                                                      stock firmware intact
```

**Node control surface (Route 2):** the Biscuit's **publicly documented BLE
GATT protocol** (what the Biscuit Manager app uses). The bridge is a BLE central
that connects to a chosen Biscuit, subscribes to notifications, issues the
confirmed `CMD:` commands, parses the `DATA:`/`RSP:`/`STATUS:`/`ERROR:`/`TIME:`
stream, and republishes to MQTT. See `biscuit-ble-protocol.md`. An add-on web UI
lets a user see, select and manage devices. (An optional passive inter-MCU UART
tap remains available for observation only.)

## 2. The two node routes

Both routes are in this repo; they are complementary, not exclusive.

| | **Route 1 — ESPHome node** (`esphome/`) | **Route 2 — BLE↔MQTT bridge** (`bridge/`) |
|---|---|---|
| Firmware | Reflash the unit with ESPHome | Keep stock Biscuit firmware |
| Node link | — (HA native API) | BLE GATT (documented Biscuit protocol) |
| HA transport | Encrypted native API (+ optional MQTT) | MQTT over TLS |
| Control | HA switches/buttons | HA commands + add-on UI → `CMD:` over BLE |
| Gives up | The Biscuit tool on that unit | Nothing |
| Best for | A clean, maintained HA Bluetooth Proxy / recon node | Preserving the Biscuit tool while observing + controlling from HA |
| Maturity | **Experimental**: checked with ESPHome for four chips, not reported from a board. An ordinary Bluetooth proxy is not this and is supported | In use. The command grammar is confirmed by the documentation and by captures from a device |

Start with **Route 2**: keep the Biscuit's own firmware, and use the app. For coverage
beyond the host, add ordinary Bluetooth proxies. Route 1, a board that listens by itself,
is for trying out ([known limitations](known-limitations.md#other-ways-to-run-it)).

### Route 2: one product in two halves (no host adapter required)

The Cookie Jar controls a stock Biscuit over its Bluetooth GATT surface from two
places, which are released together under one version
([ADR-0034](architecture/decisions/0034-one-product-the-app-installs-its-integration.md)):

| | **The app** (`addon/`, with `bridge/` and `receiver/`) | **Its integration** (`custom_components/the_cookie_jar/`) |
|---|---|---|
| Runs in | its own container | Home Assistant |
| Bluetooth source | a **local adapter** in the host | **any adapter or ESPHome Bluetooth proxy** |
| Host Bluetooth adapter | only for its own Bluetooth | **not required** |
| Gives you | the interface for every Biscuit, those of the integration included; uploads, map and export; MQTT | the Biscuit's device, entities and actions; the connection through proxies |
| Installed by | you, from the app store | the app, at its start |

The app installs the integration, sees which version Home Assistant has loaded,
and offers the restart that loads a new one:

```text
 image (signed)                 Home Assistant's configuration
 /usr/share/.../integration ──▶ custom_components/the_cookie_jar
        install-integration      (the only paths its AppArmor profile allows)
        at each start

 app ◀── WebSocket API: devices, commands, version loaded ──▶ integration ◀─▶ proxies
```

The two are made to be the same release, and meet in different ones all the same:
between an update of the app and the restart of Home Assistant, and where somebody
looks after the integration by hand. Each says which version of the commands
between them it speaks and the oldest it still works with
(`bridge/biscuit_bridge/handshake.py`, the same file in both), when the app starts,
every ten minutes from then on, and each time a page asks for the Biscuits. So the
two come to the same answer:

| Versions | The app | The integration, in Home Assistant's Repairs |
|---|---|---|
| Both the same, or one apart that both understand | Uses it. **Devices** names an update that is due | Nothing, or that the app is newer |
| Integration too old for the app | Does not use it and says what to update, and that a Biscuit can be stopped with its button in Home Assistant | That the integration is older than the app |
| App too old for the integration | The same | That the app is too old |
| Biscuit Recon, the earlier name | Uses it while Biscuits are taken over | |

A command that only ends something (a scan, an attack, a capture, a list of what
was heard) goes through whatever the versions are.

| Version of the commands | Releases | Works with |
|---|---|---|
| 1 | the first under the name `the_cookie_jar` | 1, and Biscuit Recon |

The version goes up with every change that the other half would misread or refuse,
a new field in what the app sends included: Home Assistant refuses a message with a
field it does not know. A new command, or a new field in an answer, needs none.

ESPHome Bluetooth Proxy **active connections** are brokered inside HA core, so
only code running in HA (the integration) can use them. The integration routes
GATT via `async_ble_device_from_address(..., connectable=True)` +
`bleak_retry_connector`, so a Biscuit seen only through a remote proxy node is
discovered and controllable exactly like a local one. Flash
`esphome/bluetooth-proxy-node.yaml` on an ESP32 to add coverage. Both models
reuse the same tested core (parser, catalogue, attack gating, minimisation).

## 3. Verified vs assumed (grounding)

Design decisions trace back to the firmware analysis in
`firmware/c5-eval/`. Split explicitly:

**Verified (read from the firmware images):**

- Two-MCU system: ESP32-C5 (Wi-Fi/IP) + ESP32 WROOM (BLE/ESP-NOW), joined by a
  UART bridge.
- The WROOM emits plain-text `DATA:BT:<name>,<mac>,<rssi>,<type>` records and
  `{"v":1,...}` JSON telemetry/error frames over that UART.
- As shipped, neither chip speaks MQTT, mDNS, ESPHome API, or Matter — so a HA
  path must be added (hence routes 1 and 2).
- No Secure Boot, no flash encryption; OTA is integrity-only (no code signing)
  on both chips.
- C5 is dual-band 2.4/5 GHz Wi-Fi 6; it also carries an 802.15.4 PHY time-shared
  with Wi-Fi.

**Verified from vendor/3rd-party documentation (see `biscuit-ble-protocol.md`):**

- The **BLE GATT control grammar** — service/characteristic UUIDs, the
  `CMD:<command>:[params]` syntax, the confirmed commands
  (`scanap`/`scanall`/`sniffbt:type=all`/`stopscan` and the others of the
  Commands Reference), the `DATA:`/`RSP:`/`STATUS:`/`ERROR:`/`TIME:` response
  prefixes, the layout of most `DATA:` records, and the one-central rule. This
  is the documented 3rd-party integration surface the Manager app uses, so
  Route 2 controls the device over BLE with confirmed commands — no guessing.

**Inferred / to confirm on hardware:**

- ESP-NOW mesh keyed by a single hard-coded PSK (a fixed key in the firmware):
  strong string adjacency, not disassembly-confirmed. **Treated as untrusted
  either way** (see `security.md`).
- The layout of the Find My, Meta, nyanBOX, Biscuit and iBeacon records, and the
  `sniffbt` types that ask for them: read from the published firmware v1.7.52,
  not seen from a device yet.
- Board pin-outs (LED/GPS/UART pins are compile-time constants). Confirm from
  the board schematic before wiring; the ESPHome `substitutions` carry
  placeholders.
- How the firmware's 802.15.4 scan and Foxhunt are started over the BLE surface,
  and what they send: the vendor describes them without a command, so neither is
  emitted. Attack commands are documented, and are part of the catalogue
  ([what the commands can do](command-catalogue.md#what-the-commands-can-do)).

## 4. Data flow

1. The operator (HA dashboard or the add-on UI) selects a Biscuit and starts a
   scan. Route 2 writes the confirmed `CMD:` over BLE; Route 1 toggles an
   ESPHome switch.
2. The device streams observations. **Route 1:** ESPHome forwards BLE adverts via
   the native API / bluetooth_proxy. **Route 2:** the Biscuit emits
   `DATA:AP:`/`DATA:STA:`/`DATA:BT:` lines; the bridge parses them, applies data
   minimisation (hash/truncate MAC, RSSI floor), and publishes JSON to MQTT.
   Detections, probe requests and disconnect frames are shown in the app's Live
   results only
   ([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md)).
3. HAOS creates/updates entities via MQTT discovery and stores a short history
   (retention-limited in `recorder`).
4. Command acknowledgements come back on `cmd/result`; scan/connection state is
   published to retained topics and reflected in the add-on UI.

## 5. Scope and lawful use

The fleet observes nearby devices, which can be **personal data**. It is built
for lawful use within an **authorised scope** — your own estate, a documented
security engagement, or research you are permitted to run. See
`legal-compliance.md`; the design bakes in data minimisation and retention
controls to support that.
