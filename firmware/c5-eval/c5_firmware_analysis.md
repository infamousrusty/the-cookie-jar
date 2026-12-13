# Biscuit C5 Firmware — Static Analysis (v1.7.0)

**Analyst:** Claude · **Date:** 2026-12-13 · **Scope:** Static-only evaluation of the vendor C5 image to inform the bespoke RF add-on board design.
**Handling:** Treated as untrusted data. Not executed, not flashed. Parsing done with a read-only Python parser; files passed as arguments.

---

## 1. Executive summary

The latest vendor firmware for the ESP32‑C5 half of the "Biscuit" device is **v1.7.0**, built 2025‑11‑12, downloaded 2026‑12‑13 from `https://firmware.biscuitshop.us/Biscuit_V1/Prod/`. It is a WiFi/BLE wireless-survey and offensive-testing tool ("wardriving", BLE spoofing, deauth/beacon/CSA attacks, GPS logging). Structurally it is a **standard unencrypted, unsigned ESP‑IDF v5.5.1 dual‑OTA image** — all internal checksums and hashes verify.

Two findings matter most for the add-on design:

1. **The product is a two‑MCU system.** The ESP32‑C5 ("scanner") is the WiFi brain; a separate **ESP32 WROOM** co‑processor handles BLE, and the two communicate over a **UART bridge** with a command protocol. The C5 even downloads the WROOM's firmware and pushes it over that UART. **This UART bridge is the natural integration point for a proximity/RF add-on** — not the radio itself.
2. **The C5 is dual-band (2.4 GHz + 5 GHz) WiFi 6.** The firmware explicitly configures 5 GHz PHY. An add-on RF front end must account for 5 GHz, not just 2.4 GHz.

No Secure Boot and no Flash Encryption are enabled. For a DIY/maker ecosystem this is expected and convenient (you can reflash freely), but it means **the firmware offers no hardware root of trust** — relevant if the add-on ever needs to trust the host.

---

## 2. Provenance and integrity (verified facts)

| Item | Value |
|---|---|
| Manifest URL | `https://firmware.biscuitshop.us/Biscuit_V1/Prod/manifest.json` |
| Manifest `last-modified` | 2026‑11‑15 21:06:44 GMT (served via Cloudflare) |
| C5 version | `v1.7.0` |
| C5 merged image | `c5_scanner_v1.7.0.merged.bin`, 8,388,608 bytes (8 MiB, full flash) |
| C5 app image | `c5_scanner_v1.7.0.bin`, 2,145,088 bytes |
| WROOM version | `v1.7.0` (`wroom_ble_v1.7.0.*`) — **not downloaded/analysed in this pass** |

**SHA‑256 (computed locally):**

```
181e0e4a961f13989d374debbdad59899c436b8e7efd6025cc8ceac261e12700  c5_scanner_v1.7.0.merged.bin
651ce45b2e45e8dc8d12bc0be8407515b54200566a11c0f78554d57306713d1a  c5_scanner_v1.7.0.bin
7aae82af0d5e77f1812de207424eca5ea8db0cfcae9f6ea1cd21523467e441df  manifest.json
```

- The `c5_scanner_v1.7.0.bin` hash **matches the manifest's declared `c5.sha256`** exactly (`651ce45b…`). Integrity confirmed against the vendor's own record.
- The merged image's embedded app slot is **byte-identical** to the standalone app bin (both copies, app0 and app1).
- Every ESP‑IDF internal check passes: bootloader segment checksum + appended SHA‑256 **OK**; app checksum + appended SHA‑256 **OK**; partition-table MD5 **OK**.

> Note: the manifest's own authenticity rests entirely on TLS. The vendor flash utility performs no signature or hash verification beyond the HTTPS transport (recorded previously), and the firmware itself has both `https://` **and** `http://` base URLs compiled in (see §6).

---

## 3. Flash layout (8 MiB, ESP32‑C5)

Parsed directly from the image. Flash mode **DIO**, declared size **8 MB**, chip ID `0x0017` (ESP32‑C5).

| Region | Offset | Size | Notes |
|---|---|---|---|
| (unused) | `0x000000` | 8 KiB | `0xFF` padding |
| bootloader | `0x002000` | ~20.8 KiB | IDF v5.5.1, built 2025‑11‑12 10:33 |
| partition table | `0x008000` | 3 KiB | MD5 OK |
| `nvs` (data/nvs) | `0x009000` | 20 KiB | erased (`0xFF`) in this image |
| `otadata` (data/ota) | `0x00e000` | 8 KiB | points to **app0** (slot 0 active) |
| `app0` (app/ota_0) | `0x010000` | 4032 KiB | the v1.7.0 app |
| `app1` (app/ota_1) | `0x400000` | 4032 KiB | identical copy of app0 |
| (free) | `0x7f0000` | 64 KiB | `0xFF` to end |

- **Dual‑OTA, no factory partition** → updates are A/B; a failed update can roll back to the other slot.
- `nvs` is blank in the distributed image, so **runtime config/calibration lives in NVS and is populated on first boot** (settings are loaded/saved to NVS at runtime — see strings `Settings loaded from NVS`, `NIMBLE_NVS`, `flocklure config`). Any add-on that stores pairing/identity state should assume NVS is the vendor's store and avoid key collisions.
- No partition carries the `encrypted` flag.

---

## 4. Toolchain / build identity

| Field | Bootloader | App |
|---|---|---|
| ESP‑IDF | `v5.5.1-710-g8410210c9a` | `v5.5.1-710-g8410210c9a` |
| Project name | — | `arduino-lib-builder` |
| App version string | — | `45c1b25` (looks like a git short hash) |
| Built | Nov 12 2025 10:33:48 | Nov 12 2025 10:18:17 |
| `secure_version` | 1 (descriptor field only) | **0** |
| ELF SHA‑256 (app) | — | `0abe7960019f14267be6272c17f457c8e3838e2845c25b1dc861f1077c447db1` |

The app is built on the **Arduino‑ESP32 core** via `arduino-lib-builder` on top of ESP‑IDF 5.5.1. That is useful for the add-on: a companion node can reuse the Arduino‑ESP32 / ESP‑IDF 5.5.x API surface and be confident of compatibility.

---

## 5. Hardware & architecture signals relevant to the add‑on

### 5.1 Two‑MCU split with a UART bridge (key integration surface)
- The C5 is the **WiFi scanner/attack engine**; a separate **ESP32 WROOM** handles **BLE** (the product ships a `wroom_ble_v1.7.0` image alongside).
- They talk over UART: strings `c5_uart`, `Ready for commands from WROOM`, `WROOM_UART_FETCH` / `WROOM_UART_FETCH2`, `BRIDGE`, `[HID][UART]`.
- The C5 performs **UART-side OTA of the WROOM**: it fetches the WROOM firmware over HTTP and streams it to the WROOM (`[OTA-UART] WROOM fw …`, with a `WROOM firmware SHA-256 mismatch` guard).
- **Implication:** the cleanest, lowest-risk way to attach a proximity/RF add-on is to speak this existing UART command protocol (as a third node on the bridge, or by tapping the documented command set) rather than contending for the C5's own radio. The exact framing isn't fully recoverable from strings alone; recovering it needs disassembly or a logic-analyzer capture of a live unit.

### 5.2 Radio capability
- **Dual-band WiFi**: `Failed to set dual-band protocol`, NVS keys `sta.phym5g` / `sta.phybw5g` / `ap.phym5g` / `ap.phybw5g`. The C5 is a **2.4 GHz + 5 GHz Wi‑Fi 6 (802.11ax)** part and the firmware uses 5 GHz. An RF add-on (antenna, any front-end/PA/LNA, shielding) must be specified for **both bands**, not 2.4 GHz only.
- **802.15.4 radio present and arbitrated against WiFi**: `[802154] Radio released, ready for WiFi`, plus `Zigbee` / `Thread` and `Scan started: meshtastic`. The C5's 802.15.4 PHY is time-shared with WiFi. If the add-on wants concurrent 802.15.4 (e.g. a dedicated proximity mesh), **budget a separate radio on the add-on** rather than relying on the C5's shared one.
- **GPS**: the C5 ingests NMEA and emits GPX (`ESP32 GPS Logger`, `<gpx version="1.1">`) — a GPS is wired to the C5 (almost certainly a spare UART). Confirm UART allocation before claiming pins for the add-on.
- **LED**: addressable LED driven via RMT (`[LED] stable RMT init failed on GPIO%d`) — a WS2812-style status LED. Pin is parameterised, not hard-coded in a string.

> **Pin-out caveat:** the firmware does **not** expose a GPIO pin map in plaintext strings (pin numbers are compile-time constants, printed only via `%d` format specifiers). A definitive pin-out requires either the vendor schematic, the board-variant headers in source, or disassembly. Do not design connector pin assignments from this image alone.

### 5.3 Supported board variants (design-target shortlist)
The firmware enumerates hardware variants by name:

`Biscuit Ultra`, `Biscuit Crumb`, `C5-Dev Biscuit`, `Xiao Biscuit`, `T-Dongle Biscuit`, `Waveshare Biscuit`, `DIY Biscuit`.

For a **"proximity DIY C5 node"**, the `DIY Biscuit`, `C5-Dev Biscuit` and `Xiao Biscuit` (Seeed XIAO ESP32‑C5 form factor) variants are the relevant reference designs — the add-on should target those footprints/headers. Device identity is reported as `model=Biscuit V1`, `board=Biscuit V1`, `brand=BiscuitProject`, `display=Headless`.

---

## 6. Security evaluation (for the add‑on trust model)

**Context:** this is a maker/pentest tool; the absence of lockdown is partly a deliberate feature (free reflashing). The points below are stated as facts and their design consequences, not as defects to "fix" in the vendor image.

| Control | State in this image | Evidence | Consequence for the add-on |
|---|---|---|---|
| **Secure Boot v2** | **Not enabled** | No `0xE7` signature block at the 4 KiB boundary after either the bootloader (`0x8000`) or the app (`0x21c000`). | The host cannot prove its own integrity to an add-on. Don't design the add-on to *trust* the host firmware as authoritative for anything safety-critical. |
| **Flash encryption** | **Not enabled** | No partition has the encrypted flag; `nvs`/app readable as plaintext. | Anything the add-on writes to the host's flash/NVS is readable by anyone with the device. Keep add-on secrets on the add-on. |
| **Code signing of OTA** | **None** (integrity only) | Only SHA‑256 vs manifest; no signature. | The update chain's only real protection is TLS to `firmware.biscuitshop.us`. |
| **OTA transport** | HTTPS, but `http://` fallback compiled in | Both `https://…/Biscuit_V1/` and `http://…/Biscuit_V1/` strings present. | If the add-on ever proxies or triggers updates, force HTTPS; a plaintext path exists. |
| **OTA app-level safety** | **Good** | SHA‑256 of download **and** flash read‑back verified; boot‑health `rollback guard` with automatic rollback on failed boot (`ESP_OTA_IMG_PENDING_VERIFY`, `rolling back`). | Robust against bricking; not against a malicious-but-well-formed image (no signature). |
| **Anti‑rollback (eFuse)** | **Not enforced** | App `secure_version=0`. | A downgrade to an older signed-by-nobody image is possible. |

**Net:** integrity of *this* download is confirmed against the vendor's manifest, and the device won't brick itself on a bad update. But there is **no cryptographic authenticity** anywhere in the boot or update chain — trust reduces to "whoever controls the TLS endpoint / the file on the server." The earlier-recorded fact that the vendor flash utility also does no verification is consistent with this. **Design the add-on as a peer that holds its own keys, not as something that inherits trust from the host.**

---

## 7. Functional inventory (context only)

WiFi: `wardrive`, `sniffpmkid`, `deauth`, `beacon`/`probe` spam, `csa`, `badmsg`, `quiettime`, `captive_portal`, `JamDetect` (24 GHz jam-detection handshake, `JAM:READY:wifi24`), `foxhunt` (RSSI direction-finding), channel-subset control.
BLE (via WROOM): clone/replay advertisements, GATT emulation/proxy (`biscuit.gatt-*/v1`), HID, spoof suites `bt_apple/windows/samsung/google/flipper/airtag/all`, scans for `airtag/findmy/samsung/flipper/meshtastic/ibeacon/nyanbox`.
Other scans: `skimmer`, `axon`, `dronedetect`, `flock`/`flockwardrive`/`flocksig` (ALPR/"Flock"-camera recon), `meshrecon`.
Telemetry: Wigle-format CSV (`WigleWifi-1.4`), GPX tracks, a rich `[WD-HEALTH]` counter line.

The **`foxhunt`/RSSI direction-finding** and **`biscuit`/`nyanbox` node-scan** paths are the closest existing features to a "proximity node" concept and are worth reading in depth (disassembly) when specifying the add-on's proximity behaviour.

---

## 8. Recommended next steps

1. **Pull and analyse the WROOM image** (`wroom_ble_v1.7.0.merged.bin`) the same way — the BLE/proximity logic and the *other* end of the UART protocol live there. This is the bigger unknown for a proximity node.
2. **Recover the UART bridge protocol** — not possible from strings alone. Either disassemble the C5 app around `c5_uart`/`WROOM_UART_FETCH`, or capture a live unit's inter‑MCU UART with a logic analyser. This defines the add-on's software interface.
3. **Get the pin-out from the schematic / board-variant source**, not the binary. Target the `DIY`/`C5-Dev`/`Xiao` footprints.
4. **Confirm the RF spec as dual-band (2.4 + 5 GHz)** in the add-on front-end, and decide whether the add-on carries its own 802.15.4 radio rather than sharing the C5's.
5. **Add-on trust model:** assume an untrusted, unsigned host; the add-on should hold its own keys and not rely on host firmware integrity.

*Files and hashes are saved in `/mnt/project-files/firmware/c5-eval/` (`SHA256SUMS`).*
