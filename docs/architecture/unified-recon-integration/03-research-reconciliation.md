# 03 — Research reconciliation

Source: "The Cookie Jar: Unified ESP32 Reconnaissance, Wardriving &
Device-Management Platform" (research dated 16 Dec 2026, uploaded to the
thread). It is treated as evidence, not as a specification. Its author could
not open the repository's internals (§2 of the report), so several of its
repository statements are stale or wrong; they are corrected here first.

## 1. Corrections to the research's view of the repository

| Research statement | Verified finding | Consequence |
| --- | --- | --- |
| "54 passing pytest tests" | 437 bridge, 261 receiver, 132 HA test functions; last recorded run 841 bridge + 224 HA cases | The test base is far larger; regression risk is managed by extending it, not building it |
| `docs/mqtt-schema.md` | Does not exist. Authoritative file is `docs/mqtt-topics.md` | Plan references `mqtt-topics.md` |
| Biscuit GATT UUIDs "partially verified", may just be Arduino example UUIDs | `docs/biscuit-ble-protocol.md` documents them from vendor sources; a real DIY ESP32-C5 Biscuit on firmware `v1.7.52` was claimed and controlled through an ESPHome proxy on 2026-12-15 (ADR-0015 context; project note `ble-connect-diagnosis`) | Resolved for the protocol path. The UUID reuse caveat still matters for **discovery**: matching on UUID alone can attract non-Biscuit devices, which the claim step (serial match) already defends against |
| "Custom integration = entities + config flow for the whole platform" (§10.2) | ADR-0011 (accepted): the integration is the Bluetooth-proxy transport only; ADR-0006: the add-on is the single runtime and operator surface; bridge entities come from MQTT discovery | **Not adopted.** Managed-device entities come from the app via MQTT discovery (ADR-P07) |
| "SQLite store must be built" (§13) | Receiver already has SQLite (WAL, schema v9, resumable migrations, audit, retention, quarantine, evidence archive) | Reuse; extend schema, do not build a second store |
| "Canonical observation schema" (§9.3) as new | `receiver/wardrive_receiver/models.py` `CanonicalObservation` (57 fields incl. cell, BLE adv, provenance) already exists | Reuse as the storage model; the new **live observation v1** wire format maps onto it |
| "Exporter needs WiGLE/GeoJSON/KML" | JSON, generic CSV and KML exist; WiGLE 1.6 CSV and GeoJSON do not | Small additive PR (PR-08) |
| "Add `uart:true`/`udev:true`" | `uart:` is present but commented out; the UART tap exists read-only | Enable with justification (ADR-P06) |
| Release state "`main`, 87 commits" | Trunk is `dev`; `main` moves by fast-forward promotion only (ADR-0009) | All programme PRs target `dev` |

## 2. Upstream verification performed for this plan

| Claim | Check | Result |
| --- | --- | --- |
| ESPHome proxy: 3 active connection slots by default, ≤5 recommended, 9 max | ESPHome docs (`bluetooth_proxy`, `esp32_ble`), via search on 2026-12-16 | **Confirmed.** `connection_slots` default 3, recommend ≤5; `esp32_ble.max_connections` default 3, range 1–9, shared with tracker/server |
| Add-ons renamed "apps" | developers.home-assistant.io source (`docs/apps/configuration.md`: "Each app (formerly known as an add-on)") | **Confirmed.** Schema unchanged |
| HACS built in as "Marketplace" in 2026.11 | HA 2026.11 release post title + secondary coverage | **Confirmed at headline level.** Whether `hacs.json` and the HACS validation action remain the right gate is **unverified** (risk R-19) |
| `uart`, `udev`, `usb`, `devices` manifest keys; `device(subsystem=tty)` option type | `docs/apps/configuration.md` | **Confirmed.** `uart: true` auto-maps all host serial devices; `udev: true` mounts the udev DB read-only (needed for `/dev/serial/by-id`) |
| Do `uart`/`udev`/`usb` lower the security rating? | Supervisor `supervisor/apps/utils.py::rating_security` | **No.** Rating is 5 + ingress (+2) + AppArmor profile (+1) + signed (+1); penalties only for listed capabilities, kernel modules, manager/admin role, host network/PID, Docker API/full access |
| Marauder is a pure human-text CLI | `ESP32Marauder/esp32_marauder/CommandLine.{h,cpp}` on `master`, `MARAUDER_VERSION "v1.21.2"` | **Partly wrong / outdated.** The research's version (~1.13/1.14) is stale. Upstream now has a framed machine protocol `@MARAUDER:{"protocol":1,"tx":…,"command":…,"status":…}` with `--machine <transaction-id>` on `protocolinfo`, SD streaming (`sdstream`, base64 framed) and SPIFFS backup/restore. **Scan output itself remains human text** (not covered by the machine protocol in the inspected source) |
| Marauder command set | Same file | `scanall`, `scansta`, `sniffbeacon`, `sniffprobe`, `sniffbt`, `btwardrive`, `wardrive`, `gpsdata`, `gps`, `nmea`, `stopscan`, `info`, `list`, `select`, `protocolinfo`, `sdstream`, `ls`, … plus intrusive `attack -t …`, `evilportal`, `karma`, `blespam`, `join`, `portscan`, `arpscan`, `pingscan`, `csimotion` |
| GhostESP: GPL-3.0, serial CLI, WebUI, GhostLink, WiGLE CSV | `GhostESP-Revival/GhostESP` README on `master` (badge "version 2.2") and `main/core/commandline.c` | **Confirmed** at README level. Also found: `wdstream` "companion streaming" command and `gpsbaud`; their output format is **unverified** |
| WiGLE CSV 1.6 header layout | api.wigle.net not reachable from this session (network allow-list) | **Unverified here.** The receiver already parses WiGLE pre-headers; the export header must be checked against the WiGLE spec in PR-08 (blocker for that PR's acceptance) |
| GhostESP single-radio AP vs scan conflict | docs.ghostesp.net not reachable | **Unverified here**; drives the decision to defer the HTTP transport, which does not depend on it being true |

## 3. Research-to-repository integration matrix

Classification key: **AI** already implemented · **EXT** implemented, needs
extension · **PART** partially implemented · **NEW** new module ·
**FWA** firmware-specific adapter · **HW** needs hardware changes ·
**HAOS** additional HAOS integration · **NS** not suitable · **RES** further
research.

| # | Research requirement | Class | Existing implementation | Gap | Proposed integration | PR |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Biscuit device management | EXT | Bridge BLE runner, integration, #84 app control | Single connection, no registry, no capability view | Device registry + sessions; Biscuit as reference adapter | PR-02, PR-03 |
| 2 | Firmware-agnostic adapter interface | NEW | Biscuit-specific parser/catalogue/commands | No abstraction | `platform/adapter.py` contract; Biscuit adapter wraps existing core | PR-01, PR-03 |
| 3 | Capability registry | NEW | Catalogue flags `attack`/`audit` | No abstract ids, no discovery | Capability ids + classes (passive/active/intrusive), per-device verified set | PR-01, PR-03 |
| 4 | Command dispatcher (auth, validation, rate limit, timeout, idempotency) | EXT | `commands.plan`, interlocks, MQTT refusal, UI guards | No per-device rate limit, no correlation id, no timeout model | Dispatcher around `plan()` | PR-03 |
| 5 | Transport manager | EXT | BLE client, UART tap, MQTT, HA WS [B0] | No common contract; no serial write | Transport contract; BLE + serial implementations | PR-02, PR-05 |
| 6 | UART/USB-CDC serial under HAOS | HAOS | Read-only tap; `uart:` disabled | Write path, exclusive lock, by-id, hot-plug | Serial transport, `uart`/`udev` keys | PR-05 |
| 7 | ESP32 Marauder support | FWA | — | Adapter | Serial adapter, passive verbs, `@MARAUDER` framing where offered | PR-05 |
| 8 | GhostESP support | FWA | — | Adapter; output format unverified | Serial adapter, conditional on transcript corpus | PR-06 |
| 9 | Piglet support | FWA (spike-gated) | WiGLE CSV import via upload listener | No verified machine control surface | Managed adapter via PR-13 WP once spike S4 confirms a stable machine interface; import retained as an additional capability (owner D6, 2026-12-16) | PR-08, PR-13 |
| 10 | Bruce | FWA (spike-gated) | — | AGPL-3.0; UI-centric; machine interface unverified | Managed adapter via PR-13 WP conditional on spike S4 (machine interface) + licence review; passive (WP-A) first, intrusive (WP-B) behind the three interlocks (owner D6) | PR-13 |
| 11 | Evil-M5Project | FWA (spike-gated) | WiGLE import | Machine control surface unverified | Managed adapter via PR-13 WP conditional on spike S4; import retained (owner D6) | PR-08, PR-13 |
| 12 | M5PORKCHOP | FWA (spike-gated, elevated risk) | — | No licence file; unstable; offensive-by-default | Managed adapter via PR-13 WP conditional on spike S4 **and** an owner licence/stability waiver (R-26); passive first, intrusive behind interlocks (owner D6) | PR-13 |
| 13 | CYD hardware | AI (indirect) | — | Revision collisions on by-id (CH340 without serial) | Handled by serial port identity rules | PR-05 |
| 14 | Wi-Fi HTTP/WebUI transport (GhostESP) | RES | — | AP/scan conflict, new network client surface | Deferred | — |
| 15 | TCP/WebSocket device transport | NS (now) | — | Few firmwares expose it | Deferred | — |
| 16 | MQTT as normalised bus | EXT | Topic tree, discovery, profiles | No per-device subtree | Additive `dev/<device_id>/…` subtree | PR-10 |
| 17 | HA BLE proxy for device management | AI (bounded) | Integration (ADR-0004/0011) | Slots (3 default) limit fleet | Keep; document slot budget; no add-on raw GATT | PR-10 docs |
| 18 | Passive BLE-proxy advertisement ingestion as recon | RES | — | Would process every nearby device's adverts; privacy/DPIA; Core-side processing (ADR-0006 driver) | Deferred pending DPIA | — |
| 19 | ESP-NOW mesh | NS | Treated as untrusted (security.md) | — | Ingest only through coordinator uploads | — |
| 20 | Canonical observation schema | AI | `CanonicalObservation` | Live wire format | Live observation v1 → canonical mapping | PR-01, PR-04 |
| 21 | Observation persistence (SQLite) | EXT | Receiver DB for uploads | Live path | Live batches over admin socket | PR-04 |
| 22 | Static survey sessions | NEW | — | Lifecycle, location, dedup | Survey engine in receiver | PR-07 |
| 23 | Duplicate detection | PART | Idempotent upload ids; device keys (S2) | Cross-source/session dedup | Session-scoped dedup key | PR-07 |
| 24 | GPS manager (fixed / HA zone / GNSS) | PART | Upload coordinates only | Live location source | Fixed (PR-07); HA zone + device GNSS (PR-09) | PR-07, PR-09 |
| 25 | Time consistency (`TIME:SYNC`, monotonic) | PART | Biscuit time sync replies | Per-source clock skew record | Receive-time stamping + skew field | PR-04 |
| 26 | Export WiGLE/GeoJSON/KML | EXT | JSON/CSV/KML, privacy profiles [B0] | WiGLE 1.6, GeoJSON | Add formats | PR-08 |
| 27 | Visualisation (map, counts) | AI [B0] | Data views, offline map | Survey layer | Survey filter | PR-07, PR-11 |
| 28 | HA entities per device | EXT | Node + receiver entities | Managed devices | MQTT discovery per device | PR-10 |
| 29 | HA config flow for multi-firmware | NS (in integration) | — | ADR-0011 | Device add flow lives in the app UI | PR-11 |
| 30 | Firmware provenance / OTA | RES | Firmware version read (DIS); OTA deferred in #82 | Signed updates unavailable upstream (no code signing on Biscuit) | Record version only; no OTA in programme | ADR-P10 |
| 31 | Intrusive capability isolation | AI (Biscuit) | ADR-0005 interlocks, MQTT refusal | New adapters | New adapters map intrusive verbs behind the same three interlocks (owner D1, 2026-12-16): WP-B of PR-05/PR-06, gated, audited, MQTT-refused | PR-03, PR-05, PR-06 |
| 32 | Adapter crash isolation | NEW | — | One bad stream must not stall others | Per-session task supervision, budgets | PR-02 |
| 33 | Storage wear / high-volume mode | RES | WAL; retention | Write amplification under live persistence | Batching; measure before adding a "USB SSD" mode | PR-04, PR-12 |
| 34 | Backup/restore consistency | PART | Supervisor hot backup of `/data` | SQLite WAL hot-backup consistency not proven | `backup_pre`/`backup_post` checkpoint | PR-12 |
| 35 | UK GDPR / DUAA 2025 / PECR / CMA / WTA / IPA | PART | `legal-compliance.md`, terms, interlocks | DPIA unsigned; references to ICO vs Information Commission | Docs update in PR-12; DPIA remains owner sign-off | PR-12 |
| 36 | Plugin SDK for third-party adapters | NS (now) | — | Maintenance load | Deferred | — |
| 37 | Kismet/PCAP preservation | RES | — | PCAP is payload-adjacent (WTA/IPA risk) | Not ingested | — |
| 38 | BT Classic (BR/EDR) observation | FWA | `bt_classic` already a kind in the live-observation schema; Biscuit `sniffbt` | HA BLE proxies are **BLE-only** (no BR/EDR); no BT Classic capability or transport path today | Add `bt.classic.scan` capability; source it via serial adapters (Marauder `sniffbt`/`btwardrive`, GhostESP) and an optional host BT adapter over `host_dbus`/BlueZ; proxy transport explicitly cannot carry it (owner D4, 2026-12-16) | PR-03, PR-05, PR-06 |

## 4. Firmware adapter decision summary

| Firmware | Decision | Reason |
| --- | --- | --- |
| Biscuit | **Reference adapter** (refactor existing) | Already integrated and hardware-proven |
| ESP32 Marauder | **First new adapter** (PR-05) | Serial-only, large installed base, upstream now ships a versioned machine framing for part of its CLI, C5 hardware overlaps with Biscuit's |
| GhostESP | **Second new adapter, conditional** (PR-06) | Richest interface, but its scan/stream output format is unverified; gate on a real-device transcript corpus |
| Piglet, Evil-M5 | **Managed adapter, spike-gated** (PR-13); file import retained (PR-08) | WiGLE CSV output proven; managed control surface conditional on spike S4 (owner D6) |
| Bruce | **Managed adapter, spike-gated** (PR-13) | AGPL-3.0, UI-centric; adapter conditional on spike S4 + licence review; passive (WP-A) then intrusive (WP-B) behind the three interlocks (owner D6) |
| M5PORKCHOP | **Managed adapter, spike-gated, elevated risk** (PR-13) | No licence file, unstable; adapter conditional on spike S4 **and** an owner licence/stability waiver (R-26) (owner D6) |

**Owner decision D6 (2026-12-16):** no firmware is excluded on capability grounds — "capability exists in other firmwares, an import-only design just hinders a certain subsection of devices". Every firmware with a usable machine interface gets a managed adapter; where the interface is unverified (Bruce, Evil-M5, Piglet, M5PORKCHOP) the adapter is deferred to PR-13 work packages, each gated on spike S4. Import remains an *additional* capability, never a ceiling. Mandatory conditions carried into PR-13: (a) legal notices present and surfaced; (b) the existing three-gate interlock system stays implicit for every intrusive verb; (c) transport-layer safety/security additions (per-adapter framing validation, exclusive port locks, control-character rejection, rate/length caps); (d) a user own-equipment attestation — the operator affirms all testing is on equipment and devices they own or are authorised to test, and that they accept the consequences otherwise. **Honest caveat:** software cannot verify target ownership; accountability is enforced through the interlocks, the attestation, immutable audit and MQTT refusal — not through any technical restriction on what a radio can observe or transmit.
