# 02 — Existing functionality and regression protection

Status values: **Implemented** (on `dev` `f046082`, tested in CI),
**Implemented [B0]** (in an open PR that lands before the programme),
**Partial**, **Missing**. "Integration impact" says what the programme does
to it.

## 1. Feature inventory

| Feature | Existing implementation (verified) | Location | Status | Integration impact |
| --- | --- | --- | --- | --- |
| Biscuit BLE discovery (host adapter) | Periodic `bleak` scan matching service UUID `4fafc201-…914b` | `bridge/biscuit_bridge/ble_transport.py` `discover()`; `runner._discovery_loop` | Implemented | Becomes the BLE discovery source of the device manager (PR-02); behaviour unchanged |
| Biscuit discovery via HA Bluetooth/proxies | Manifest `bluetooth` matcher → config flow | `custom_components/biscuit_recon/manifest.json`, `config_flow.py` | Implemented | Unchanged (ADR-0011 stands) |
| Claim-based onboarding | Serial number claim checked against GATT DIS read | `onboarding.py`, `config_flow.async_step_claim`, `coordinator.async_probe_device` | Implemented | Pattern reused for serial device "identify" step (PR-05) |
| Device registry | Transient discovered list + one connected address (bridge); config entries (integration); upload sources (receiver) | `runner.py`, HA config entries, `security.SourceTokenRegistry` | **Missing** as a platform concept | New persistent registry (PR-02) |
| Multi-device control in the app | One BLE connection at a time; **[B0]** proxied Biscuits listed and commanded via HA | `runner.py`; `ha_devices.py` (#84) | Partial | Device manager with N sessions (PR-02) |
| Serial communication | Read-only inter-MCU UART tap, reopen on error; manifest `uart:` commented out | `uart_reader.py`, `addon/config.yaml` | Partial (not usable under HAOS without manifest edit; no write path) | Bidirectional serial transport + `uart`/`udev` manifest keys (PR-05) |
| BLE communication | GATT write/notify, `TIME:SYNC` replies rate-limited, status read | `ble_transport.py`; integration `coordinator.py` | Implemented | Wrapped behind transport contract (PR-02/03), no protocol change |
| Command model and gating | Catalogue with `attack`/`audit`; `plan()`; three interlocks; MQTT attack refusal; **[B0]** `ParamSpec` validated args | `catalogue.py`, `commands.py`, `runner._refused_over_mqtt` | Implemented | Biscuit adapter wraps it (PR-03); interlocks remain the single gate |
| Capability discovery | None; capability implied by catalogue + firmware version string | — | Missing | Capability registry (PR-03) |
| Reconnaissance: Wi-Fi/BLE scan control | `scanap`/`scanall`/`sniffbt`/`stopscan`, buttons, services | `catalogue.py`, `button.py`, `services.yaml` | Implemented | Mapped to capability ids `wifi.scan`, `ble.scan`, `scan.stop` |
| Live observation publish | Parsed, minimised (MAC mode, RSSI floor), published per record to MQTT, not queued | `runner._on_line`, `mqtt_publisher.publish_observation` | Implemented | Kept; a second, optional sink persists (PR-04) |
| Live observation persistence | — | — | **Missing** | PR-04 |
| Upload ingest | HTTPS bearer listener, quotas, caps, idempotent replay, archive-then-index, quarantine | `receiver/wardrive_receiver/service/ingest.py`, `receiver.py`, `archive.py` | Implemented | Unchanged; ADR-0007 boundary preserved |
| Data storage | SQLite WAL, schema v9, migration_state, lookup sets, audit log | `receiver/wardrive_receiver/database.py` | Implemented | Extended with schema v10 (live batches) and v11 (surveys) |
| Retention | Days-based retention, quarantine expiry, deletion from DB file | `service/receiver.py`, `database.py` | Implemented | Must cover live batches and surveys (PR-04, PR-07) |
| Exports | JSON, CSV (generic), KML; share-safe privacy transforms; **[B0]** privacy profiles, pinned lookup lists, audited download | `exports.py`, `security.apply_export_privacy`; #87 | Implemented | WiGLE 1.6 CSV and GeoJSON added (PR-08) |
| WiGLE CSV import | Pre-header detected; columns mapped | `parser.extract_csv_records` | Implemented | Pre-header provenance (`appRelease`, `model`) captured (PR-08) |
| Classification / enrichment | Offline rules, IEEE OUI, BT company ids, provenance digests (S8) | `classification.py`, `enrichment.py`, `lookup_lists.py` | Implemented | Applied to live batches unchanged |
| Survey / session model | — (grouping by upload / `source_collection`) | — | Missing | PR-07 |
| GPS / location | Only from uploaded rows | `parser.py`, `database.py` | Partial | Fixed location (PR-07), HA zone + device GNSS (PR-09) |
| Map / data views | **[B0]** dashboard, observations, devices, uploads, audit; offline map (tiles off), saved searches | #85, #86 | Implemented [B0] | Survey filter and layer (PR-07/PR-11) |
| First-seen events | **[B0]** opt-in HA event entity | #88 | Implemented [B0] | Extended to live sources only after PR-04 (not in this programme by default) |
| HA entities (bridge) | MQTT discovery: node status, scan state, telemetry, receiver counters, connection tier | `mqtt_publisher.py`, `receiver_entities.py` | Implemented | Per managed device entities added (PR-10); existing entity unique ids frozen |
| HA entities (integration) | Link, scan state, last BT/AP, last seen, connection path, connectivity, 3 buttons | `sensor.py`, `binary_sensor.py`, `button.py` | Implemented | Unchanged |
| HA services | `biscuit_recon.run_command`, `stop_scan`; **[B0]** `start_bt_scan` | `__init__.py`, `services.yaml` | Implemented | Unchanged |
| API (app) | `/api/state`, `/api/command` (legacy; removed in 1.0.0-alpha.8); `/app/api/overview`, receiver admin routes; **[B0]** `/app/api/control/*`, `/app/api/data/*` | `webui.py`, `webui_app/server.py` | Implemented | New `/app/api/control/managed/*` and `/app/api/data/surveys/*` (PR-07, PR-11) |
| AuthN/AuthZ | Ingress (HA auth), gateway allow-list, cross-site guard; **[B0]** `system-admin` group check | `access.py`, `server.py` | Implemented | Every new route uses the same guards; route-walk test extended |
| Audit logging | Attack/audit commands, acceptance ledger, receiver audit table | `runner.py`, `acceptance.py`, `database.audit_action_sync` | Implemented | Dispatcher writes one audit line per dispatched command for all adapters (PR-03) |
| Health monitoring | Overview API, set-up findings, connectivity sensor, receiver status entity | `preflight.py`, `server._overview_snapshot` | Implemented | Per-device health and transport state (PR-02, PR-05) |
| Background workers | BLE discovery loop, command loop, MQTT reconnect loop, receiver monitor, receiver retention timer, cert watcher | `runner.py`, `receiver_entities.py`, `service/server.py` | Implemented | Device session supervisor added (PR-02) |
| Diagnostics | Integration diagnostics (redacted), receiver support diagnostics (two allow-lists) | `diagnostics.py`, `service/diagnostics.py`, `receiver_diagnostics.py` | Implemented | Device registry summary (counts, adapter, transport kind; no identifiers) (PR-12) |
| Legal interlock | Regional terms, ledger, options-flow terms step | `legal.py`, `acceptance.py`, `legal_store.py` | Implemented | Reused for any gated capability of any adapter |
| ESPHome route | Recon node + proxy node YAML | `esphome/` | Partial (C5 unconfirmed) | Out of programme scope except proxy guidance |
| Release / distribution | release-please prerelease track, signed GHCR image, promotion flow | `.github/workflows/` | Implemented | Unchanged; programme PRs follow it |

## 2. Regression-protection inventory

Each existing capability, the test that protects it today, and the extra
check the programme adds. "Gate" is the CI job that must stay green.

| # | Capability that must keep working | Existing protection | Programme addition | Gate |
| --- | --- | --- | --- | --- |
| RP-01 | Biscuit BLE connect, notify-before-command, time sync | `bridge/tests/test_transport_framing.py`, `test_stream.py` | Same tests run against the BLE session wrapper (PR-02); golden transcript replay test | ci.yml |
| RP-02 | Every catalogue command produces the same `CMD:` frame | `test_attacks.py`, `test_scan_options.py` [B0] | Golden frame table over all 63 keys, before/after PR-03 byte-identical | ci.yml |
| RP-03 | Three attack interlocks and audit, all paths | `test_attacks.py`, `tests/ha_integration/test_options_flow.py`, `test_websocket.py` [B0] | Interlock matrix test across dispatcher entry points (UI, MQTT, HA WS) | ci.yml, home-assistant.yml |
| RP-04 | Attack commands refused over MQTT on every profile | `test_broker_profiles.py`, `addon_smoke.sh` | Per-device command topics (PR-10) included in the same refusal test | ci.yml, home-assistant.yml |
| RP-05 | MQTT topic tree and retained restatement | `test_mqtt_broker.py`, `docs/mqtt-topics.md` | Topic contract snapshot test: legacy topics byte-identical; new topics additive | ci.yml |
| RP-06 | Existing HA entity unique ids and names (bridge discovery) | `bridge/tests/test_discovery.py`, `tests/ha_integration/test_mqtt_discovery.py` | Frozen unique-id list fixture; a changed id fails | home-assistant.yml |
| RP-07 | Integration entities, buttons, services | `tests/ha_integration/test_setup.py`, `test_buttons.py`, `test_service_guards.py` | None needed (integration untouched) except core-sync | home-assistant.yml |
| RP-08 | Vendored core byte-identical | `test_core_sync.py` | Platform package stays bridge-only (not vendored) | ci.yml |
| RP-09 | Upload ingest trust boundary | `receiver/tests/test_service_ingest.py`, `test_core_hardening.py` | Live-batch route is admin-socket only; test that ingest port rejects `/v1/live/*` | ci.yml |
| RP-10 | Retention and quarantine | `test_service_retention.py` | Retention covers live batches and survey rows | ci.yml |
| RP-11 | SQLite upgrade path v1→v9 | `test_database.py` | v9→v10→v11 upgrade on a populated fixture, idempotent, interrupted-migration resume | ci.yml |
| RP-12 | Exports and privacy transforms | `test_sprint4_features.py` and export tests | WiGLE/GeoJSON exports reuse the same transforms; share-safe default test | ci.yml |
| RP-13 | Ingress-only UI, cross-site guard, CSP, admin check | `test_webui_access.py`, `test_webui_unified.py`, `test_receiver_data.py` [B0] | Route-walk includes every new route | ci.yml |
| RP-14 | Set-up findings and degraded start | `test_startup_errors.py` | New findings (`SER-*`, `STO-*`) follow the same contract | ci.yml |
| RP-15 | Add-on options rendering and secrets handling | `test_addon_packaging.py` | New options rendered by the typed `jq`; unknown option rejected | ci.yml |
| RP-16 | Add-on image start, smoke on both arches | `scripts/addon_smoke.sh` | Smoke adds a PTY-backed serial device mapped into the container (PR-05) | home-assistant.yml |
| RP-17 | Receiver entities counts-only | `test_receiver_entities.py` | Device entities carry no MAC/serial/SSID (PR-10) | ci.yml |
| RP-18 | Diagnostics redaction | integration `diagnostics.py` tests, `test_service_diagnostics.py` | Registry section allow-listed | ci.yml |
| RP-19 | Version sync across manifest/config/package | `test_version_sync.py` | Unchanged | ci.yml |
| RP-20 | Release and promotion | live-proven on alpha.2–alpha.5 | Unchanged; no workflow edits planned except added test steps | release-please.yml |
| RP-21 | Proxied Biscuit control from the app [B0] | `test_websocket.py`, `bridge/tests/test_ha_devices*.py` (#84) | Device manager lists proxied Biscuits as `transport=ha_bluetooth` read-through, never as a second owner | ci.yml, home-assistant.yml |
| RP-22 | Upgrade from 1.0.0-alpha.N with existing `/data` | Image smoke "hash key reused when container recreated" | Upgrade test: alpha.6 `/data` fixture (bridge.toml, ledger, receiver state, DB v9) starts on the new image with no finding | home-assistant.yml |

**Manual validation (owner hardware, not CI):** RP-01 and RP-21 on a real
Biscuit (`v1.7.52`, DIY C5) through a host adapter and through an ESPHome
proxy, once per release that touches the BLE path. Mock results are never
recorded as hardware compatibility.
