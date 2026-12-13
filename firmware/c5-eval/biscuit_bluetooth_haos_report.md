# Biscuit C5 + WROOM — Bluetooth Paths & Home Assistant Receiver Assessment (v1.7.0)

**Analyst:** Claude · **Date:** 2026-12-13 · **Images:** C5 `c5_scanner_v1.7.0`, WROOM `wroom_ble_v1.7.0`
**Handling:** Both images treated as untrusted data — statically parsed only, never executed or flashed.
**Convention:** *Verified* = read directly from the binary; *Inferred* = reasoned from strings/adjacency and labelled as such.

---

## 1. Executive summary

The Biscuit is a **two-MCU wireless tool**. The **ESP32-C5** owns Wi-Fi (dual-band 2.4/5 GHz) and the IP uplink; the **ESP32 WROOM** owns **Bluetooth** (BLE via NimBLE, plus classic-BT device *classification*) and an **ESP-NOW node mesh**. The two chips are joined by a **UART bridge** carrying a line/JSON framed protocol. All Bluetooth radio work lives on the WROOM; the C5 reaches IP networks.

**Direct answer on a Home Assistant (HAOS) receiver:** *as shipped, neither chip is a Home Assistant endpoint.* There is **no MQTT, no mDNS/zeroconf, no ESPHome native-API, no Matter/HomeKit, no CoAP** in either image. The only IP-facing service is the **C5's embedded HTTP/WebSocket server** (its own app/captive-portal control plane). So the firmware cannot be *pointed at* HAOS today — a receiver path has to be **added**, by one of three routes set out in §6.

**The most useful finding for the add-on:** the BLE observations the WROOM makes are already serialised as **plain-text `DATA:BT:<name>,<mac>,<rssi>,<type>` records** and pushed over the UART bridge to the C5. That stream — not the BLE radio — is the cleanest tap point for a HAOS bridge, and it already classifies device types (BLE, Classic, Meshtastic, Axon body-cam, etc.).

**Security headline:** no Secure Boot, no flash encryption, OTA is integrity-only (SHA-256, no code signing) on both chips, and the ESP-NOW mesh appears to use a **single hard-coded pre-shared key** (`BiscuitNode2026`, *inferred*). Treat the host as untrusted; the add-on should hold its own keys.

---

## 2. Image facts (verified)

| | C5 scanner | WROOM BLE |
|---|---|---|
| Chip | ESP32-C5 (`chip_id 0x0017`) | ESP32 (`chip_id 0x0000`) |
| Role | Wi-Fi + IP uplink | Bluetooth + ESP-NOW mesh |
| ESP-IDF | **v5.5.1** (built 2025-11-12) | **v4.4.5** (app desc built 2023-06-12 — generic `arduino-lib-builder` default; see note) |
| App bin size | 2,145,088 B | 1,807,840 B |
| Merged image | 8,388,608 B (full 8 MiB) | 6,002,144 B (padded only through the active slot) |
| Flash layout | nvs / otadata / app0 / app1 (dual-OTA, no factory) | identical layout |
| App SHA-256 vs manifest | **matches** `651ce45b…` | **matches** `33382e01…` |
| Internal integrity | bootloader + app checksums & SHA-256 **OK**, PT MD5 **OK** | all **OK** |
| Secure Boot v2 | not present | not present |
| Flash encryption | not enabled | not enabled |
| OTA anti-rollback (eFuse) | `secure_version=0` (none) | `secure_version=0` (none) |

> **Note on the WROOM build date:** the app-descriptor version string is the stock `esp-idf: v4.4.5` default from `arduino-lib-builder`, so the 2023 date reflects the *Arduino core baseline*, not when the Biscuit app was compiled. The custom application code (BLE/ESP-NOW logic below) is clearly present and current; only the descriptor field is generic. The WROOM runs the **older IDF 4.4.x / NimBLE** line, the C5 the newer **5.5.x** line.

SHA-256 of all artefacts is in `SHA256SUMS` in this folder (all re-verified `OK`).

---

## 3. Bluetooth capability (WROOM) — verified

### 3.1 Stack, roles, GATT
- **Stack:** NimBLE (`Initializing NimBLE...`, `BLE GATT Server initialized`). Bluedroid not used.
- **Role:** primarily **peripheral + GATT server** (advertises, accepts connections), and an active **observer/central scanner** for wardriving (`[BTWardrive] … BLE scan`). It both advertises services *and* scans the environment.
- **GATT services (128-bit UUIDs, verified):**
  - `4fafc201-1fb5-459e-8fcc-c5c9c331914b` — a widely-used ESP32 **BLE-OTA/DFU** service UUID → **firmware update over BLE** is exposed (strings: `BLE services created (including OTA and HID Automation)`).
  - `beb5483e-36e1-4688-b7f5-ea07361b26a8…26ac` — a block of five characteristics under the well-known Arduino example base UUID (Settings characteristic ends `…26ab`).
  - `fb1e4001/4002/4003-…-dfccb248601d` and `fb1e6001…6004-…` — two further custom service/characteristic sets (HID control + node-management, *inferred* from surrounding strings).
- **HID over GATT:** present (`HID Automation`, `[HID][GATT] subscribe/control`, `blehid1`, `usbhid1`, `hidscript1`, `hidota1`) — the device can act as a **Bluetooth HID (keyboard/mouse) emulator**, a common offensive feature. Relevant only as context; not a HAOS path.

### 3.2 Pairing / bonding / security (verified)
- **LE Secure Connections** with **optional bonding** (`Security: optional bonding + LE Secure Connections`).
- Bonds persisted in NVS (`NVS bonds at boot: %d`, `clearAllBonds`, `deleteBondStore`), with IRK/LTK handling and identity resolution (`identity_resolved`, `RepeatPairing`).
- A default/boot characteristic advertises its own posture as: `{"v":1,"mode":"optional","encrypted":false,"bonded":false,"bonds":0}` — i.e. **connections are unauthenticated and unencrypted by default** until a client bonds. A `node manager paired, releasing BLE for the rest of this boot` path shows BLE is also used as a *provisioning* channel for the ESP-NOW mesh, then shut down for the rest of that boot.

### 3.3 Classic Bluetooth
- The WROOM **classifies** classic-BT devices it sees: scan records tagged `,Classic` (e.g. a "JBL Flip"), alongside `,BLE`, `,MESHTASTIC`, `,AXON`. (*Inferred* that this is BT classic inquiry on the ESP32 radio; it is at minimum type-labelling of discovered devices.) No A2DP/HFP/SPP audio or serial profiles were found — it does not act as a classic-BT *endpoint*, only a scanner/classifier.

---

## 4. The BLE → UART → C5 → network data path (verified structure)

```text
          Bluetooth radio                 UART bridge                 Wi-Fi (2.4/5 GHz)
 ┌────────────────────────┐   line/JSON frames   ┌─────────────────────────┐   TLS/HTTP client
 │  WROOM (ESP32)          │  ◄───────────────►   │  C5 (ESP32-C5)          │  ─────────────────►  Internet
 │  • NimBLE GATT server   │  DATA:BT:<...>       │  • Wi-Fi STA + AP        │   (Wigle CSV upload,
 │  • BLE/classic scanner  │  RSP:..., {"v":1..}  │  • HTTP+WebSocket SERVER │    OTA, GPX)
 │  • HID-over-GATT        │  WROOM_UART_FETCH     │  • captive portal        │
 │  • ESP-NOW mesh "hub"   │  heartbeat/ping       │  • ESP-NOW (shares mesh) │
 └───────────┬────────────┘                       └────────────┬────────────┘
             │ ESP-NOW (static PMK "BiscuitNode2026", inferred)              │
             ▼                                                               ▼
   proximity DIY nodes (role-assigned: scan / deauth / HID; MAC-addressed)   local app over Wi-Fi
```

**Verified elements of the path:**
- **UART framing:** JSON status frames (`{"v":1,"event":"error","error":"invalid_frame"}`, `invalid_frame`), capability handshake (`UARTCAP`), heartbeat C5 presence detection (`[HEARTBEAT] Starting C5 detection… / C5 confirmed connected`), and combined telemetry carrying **both** chips' heap, CPU MHz, temperature and active OTA partition (`c5Connected`, `c5State`, `wroomHeap`, `c5Heap`, `temperatureC`,`wroomCpuMhz`,`c5CpuMhz`).
- **BLE payloads cross the bridge as text:** `DATA:BT:<name>,<mac>,<rssi>,<type>` records are produced on the WROOM and consumed by the C5 app (and surfaced to the phone app / Wigle upload). This is the stream a receiver would tap.
- **C5 egress:** Wi-Fi STA with a **TLS client** and **HTTP client** (`ESPHTTPD`, Wigle `WigleWifi-1.4` upload, OTA). The C5 also runs an **HTTP + WebSocket server** (`websocket`, `httpd` handler errors, captive portal) — reachable on its AP/LAN but serving the Biscuit app, not a HA protocol.
- **ESP-NOW mesh:** present on *both* chips (`ESP_ERR_ESPNOW_*` on C5; full hub on WROOM). The WROOM is the **hub/node-manager**: it runs discovery/enrollment, assigns **roles** (scan, deauth, HID) and **Wi-Fi channels** to nodes, and treats the C5 itself as a node. Peers are MAC-addressed and encrypted with a pre-shared key.

---

## 5. ESP-NOW "proximity node" mesh — directly relevant to the add-on

This is almost certainly the mechanism behind *"proximity DIY C5 nodes"*:
- The WROOM is an **ESP-NOW hub** (`Initializing ESP-NOW hub…`, `Hub active, waiting for nodes…`).
- Nodes **enroll** via a discovery/challenge flow (`Discovery started, timeout`, `challenge_admitted`, `HID node %s enrolled`), are added as **encrypted peers** (`esp_now_set_pmk`, `Encrypted peer limit reached`), and are assigned **roles** (`Role %s for node %d`, `Refusing deauth role for a non-dedicated Node`, `single-chip device node`).
- **Key management (inferred, high confidence):** the ESP-NOW primary master key (PMK) is the literal ASCII `BiscuitNode2026`, sitting immediately beside `esp_now_set_pmk` in the binary. If so, **every Biscuit node in the ecosystem shares one static, guessable key** — any device with the firmware (or the key) can join or spoof the mesh. This needs confirming by disassembly, but the string adjacency is strong.
- Node identity labels seen: `BiscuitNode…`, `nodeId`, role maps, and a `Refusing BiscuitNode OTA for a non-dedicated Node` guard (nodes can be OTA-updated over ESP-NOW).

**Implication for the add-on:** an add-on can present as an **ESP-NOW node** and receive role assignments and data from the hub using the existing protocol — but it would rely on that static PMK, which is a weak trust boundary. A dedicated, authenticated side-channel (the add-on holding its own keys) is the stronger design.

---

## 6. Home Assistant receiver assessment

### 6.1 What exists vs. what HAOS needs

| HAOS ingestion method | Present in firmware? | Evidence |
|---|---|---|
| ESPHome native API (Bluetooth Proxy) | **No** | no `aioesphomeapi`/ESPHome/`_esphomelib._tcp` strings |
| MQTT (e.g. to Mosquitto add-on) | **No** | no `mqtt`, no broker client |
| mDNS / zeroconf discovery | **No** | no `_tcp`/`mdns` service advertisement |
| Matter / Thread border router | **No** | C5 has an 802.15.4 PHY but no Matter/OTBR stack |
| HomeKit (HAP) | **No** | none |
| REST/webhook push | **Not to HA** | C5 HTTP *client* exists but targets the vendor/Wigle, not HA |
| Generic HTTP/WebSocket **server** | **Yes (C5)** | `ESPHTTPD`, `websocket`, httpd handlers — but serves the Biscuit app |

**Conclusion:** the stock firmware is **not** a Home Assistant receiver and cannot be configured into one. It is a self-contained scanner that uploads to its own app/Wigle. A HAOS path must be built.

### 6.2 Three routes to a HAOS Bluetooth receiver (ranked)

1. **Reflash a dedicated node with ESPHome (recommended for a pure HA BLE proxy).**
   The DIY/XIAO/C5-Dev boards are ordinary ESP32-C5/ESP32 hardware. Flashing **ESPHome with `bluetooth_proxy` + `esp32_ble_tracker`** turns one into a first-class **Home Assistant Bluetooth Proxy** over Wi-Fi (native API). This is the cleanest, best-supported, lowest-maintenance HA receiver — at the cost of giving up the Biscuit app on that unit. *Caveat: ESPHome's ESP32-C5 support maturity should be verified against the current ESPHome release before committing; the classic ESP32 (WROOM) is fully supported today.*

2. **Build the add-on as a UART→MQTT/HA bridge (recommended if you must keep Biscuit firmware).**
   Have the add-on (its own MCU, e.g. an ESP32 with Wi-Fi) consume the **`DATA:BT:` UART stream** the WROOM already emits, parse the `name,mac,rssi,type` records, and republish them to HAOS as **MQTT** (with MQTT discovery for auto-entities) or REST/webhook. This reuses the existing, documented-ish text protocol and keeps the Biscuit tool intact. Main work is confirming the exact UART framing (needs a logic-analyser capture or disassembly — not fully recoverable from strings).

3. **Join the add-on to the ESP-NOW mesh and bridge from there.**
   The add-on enrolls as an ESP-NOW node, receives observations/roles from the WROOM hub, and bridges to HA. Workable but depends on the **static `BiscuitNode2026` PMK** (weak), and the protocol framing is proprietary. Least recommended unless mesh participation is itself a goal.

### 6.3 Design constraints the firmware imposes on any receiver
- **Dual-band RF:** the C5 uses 2.4 **and** 5 GHz; an add-on front end must cover both. BLE/ESP-NOW are 2.4 GHz only.
- **Radio contention:** BLE, Wi-Fi and 802.15.4 are time-shared per chip (`[802154] Radio released, ready for WiFi`, `Start deferred while another WiFi operation owns the radio`). A receiver that must run **continuously** should have its **own radio** on the add-on, not borrow the host's.
- **No host root of trust:** Secure Boot and flash encryption are off on both chips; OTA is integrity-only. Don't let the add-on trust host firmware for anything security-critical; keep add-on credentials on the add-on.

---

## 7. Recommended next steps

1. **Confirm the UART framing** between WROOM and C5 — the single biggest unknown for routes 2 and 3. Capture a live inter-MCU UART with a logic analyser, or disassemble around `UARTCAP`/`DATA:BT:`/`invalid_frame`.
2. **Confirm the ESP-NOW PMK** (`BiscuitNode2026`) by disassembly before relying on — or warning about — the mesh trust model.
3. **Verify ESPHome's current ESP32-C5 support** if route 1 is preferred on a C5-class node; the WROOM (classic ESP32) is safe today.
4. **Decide the receiver topology:** dedicated ESPHome node (clean, separate) vs. add-on bridge that preserves the Biscuit tool (route 2). This is the main product decision.

*Raw artefacts in this folder: both merged + app images, `*.strings` dumps, `SHA256SUMS`, and `espimg.py` (the read-only ESP-IDF image parser used here). The earlier C5-only write-up is `c5_firmware_analysis.md`.*
