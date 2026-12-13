# Architecture — HAOS-controlled Biscuit recon fleet

## 1. Overview

A **Home Assistant OS (HAOS)** instance acts as the controller/coordinator for a
fleet of **Biscuit-family nodes** operating as remotely controlled recon
satellites. Nodes observe their RF environment (BLE/Classic Bluetooth, Wi-Fi,
GPS) and report observations and health to HAOS; HAOS issues commands to nodes.
All node↔controller traffic runs over an **authenticated, encrypted transport**
(MQTT over TLS, or ESPHome's encrypted native API) — never over the Biscuit
ESP-NOW mesh's shared static key.

```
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
   │ (reflashed DIY/C5/XIAO)│                        │ UART->MQTT bridge         │
   │ • bluetooth_proxy      │                        │ • taps WROOM DATA:BT:     │
   │ • esp32_ble_tracker    │                        │ • parses + minimises      │
   │ • GPS, status LED      │                        │ • republishes to MQTT     │
   │ • HA switches/buttons  │                        │ • stock firmware intact   │
   └──────────────────────┘                        └──────────────────────────┘
```

## 2. The two node routes

Both routes are in this repo; they are complementary, not exclusive.

| | **Route 1 — ESPHome node** (`esphome/`) | **Route 2 — UART→MQTT bridge** (`bridge/`) |
|---|---|---|
| Firmware | Reflash the unit with ESPHome | Keep stock Biscuit firmware |
| HA transport | Encrypted native API (+ optional MQTT) | MQTT over TLS |
| Gives up | The Biscuit tool on that unit | Nothing |
| Best for | A clean, maintained HA Bluetooth Proxy / recon node | Preserving the Biscuit tool while still feeding HA |
| Maturity | Fully supported on classic ESP32; **verify ESP32-C5** | Observation parsing proven; **UART command framing to confirm** |

Recommended starting posture: run **Route 1** on a dedicated node for reliable
HA Bluetooth coverage, and **Route 2** on any unit you want to keep as a Biscuit
tool while still surfacing its observations in HA.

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

**Inferred / to confirm on hardware:**
- ESP-NOW mesh keyed by a single hard-coded PSK (`BiscuitNode2026`) — strong
  string adjacency, not disassembly-confirmed. **Treated as untrusted either
  way** (see `security.md`).
- Exact UART **command** grammar (the record/telemetry formats are known; the
  command framing is not fully recovered). Route 2 therefore does not inject
  guessed frames by default.
- Board pin-outs (LED/GPS/UART pins are compile-time constants). Confirm from
  the board schematic before wiring; the ESPHome `substitutions` carry
  placeholders.

## 4. Data flow

1. A node observes an RF event (BLE advertisement, Classic BT device, Wi-Fi AP,
   GPS fix).
2. **Route 1:** ESPHome forwards it via the native API / bluetooth_proxy.
   **Route 2:** the WROOM writes a `DATA:BT:` line; the bridge parses it, applies
   data minimisation (hash/truncate MAC, RSSI floor), and publishes JSON to MQTT.
3. HAOS creates/updates entities via MQTT discovery and stores a short history
   (retention-limited in `recorder`).
4. The operator issues a command from the HA dashboard; it is published to the
   node's `cmd` topic (Route 2) or invoked as an ESPHome switch/button (Route 1).
5. The node services the command and (Route 2) replies on `cmd/result`.

## 5. Scope and lawful use

The fleet observes nearby devices, which can be **personal data**. It is built
for lawful use within an **authorised scope** — your own estate, a documented
security engagement, or research you are permitted to run. See
`legal-compliance.md`; the design bakes in data minimisation and retention
controls to support that.
