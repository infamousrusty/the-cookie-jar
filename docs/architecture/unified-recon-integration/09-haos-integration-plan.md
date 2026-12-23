# 09 — HAOS compatibility and lifecycle

## 1. Platform facts this plan relies on (verified 2026-12-16)

| Fact | Source |
| --- | --- |
| Add-ons are "apps" in current HA; manifest schema unchanged | developers.home-assistant.io `docs/apps/configuration.md` |
| `uart: true` auto-maps all host UART/serial devices; `udev: true` mounts the host udev DB read-only; `usb: true` maps raw `/dev/bus/usb`; `devices:` maps fixed paths; option type `device(subsystem=tty)` exists | same |
| `backup` (`hot` or `cold`), `backup_pre`, `backup_post`, `backup_exclude` exist | same |
| `homeassistant_api: true` gives the Core API proxy at `http://supervisor/core/api` | same (used by GitHub #84) |
| Security rating = 5, +2 ingress, +1 AppArmor profile, +1 signed; penalties for listed capabilities, kernel modules, manager/admin role, host network/PID, Docker/full access. `uart`/`udev`/`usb`/`host_dbus` carry no penalty | `home-assistant/supervisor` `supervisor/apps/utils.py::rating_security` |
| ESPHome proxy active connections: default 3, ≤5 recommended, max 9 shared with tracker/server | esphome.io `bluetooth_proxy`, `esp32_ble` |
| HACS is built in as "Marketplace" since 2026.11 | HA 2026.11 release post |

Not verifiable from this session (host not on the network allow-list):
WiGLE CSV spec, GhostESP docs site. Both are tracked as PR blockers, not as
assumptions.

## 2. Manifest change plan (cumulative)

| Key | Today | After | PR | Justification |
| --- | --- | --- | --- | --- |
| `host_dbus` | `true` | `true` | — | BlueZ for the host-adapter Biscuit path |
| `homeassistant_api` | `false` | `true` | GitHub #84 [B0] | Proxied Biscuits; HA home location (PR-09) reuses it |
| `uart` | commented | `true` | PR-05 | Serial devices; no rating penalty |
| `udev` | absent | `true` | PR-05 | `/dev/serial/by-id` stable names |
| `usb` | absent | absent | — | Not needed (CDC-ACM/USB-serial appear as tty) |
| `devices` | absent | absent | — | Cannot follow operator choice |
| `backup_pre` / `backup_post` | absent | receiver CLI checkpoint/resume | PR-12 | SQLite WAL consistency |
| `apparmor` | default | custom profile | other lane (roadmap) | Must include serial paths once PR-05 lands |
| `ports` | `8443/tcp: null` | unchanged | — | Ingest listener (ADR-0007) |
| `privileged`, `full_access`, `host_network` | absent | absent | — | Never |

Protection mode stays on. `hassio_role` stays `default`.

## 3. Lifecycle scenarios

| Scenario | Expected behaviour | Owner PR | Test |
| --- | --- | --- | --- |
| Initial installation | No devices, no persistence, no surveys; app starts with `ask` broker profile (ADR-0014); serial ports listed but untouched | PR-02, PR-05 | image smoke "first install" + PTY present |
| App start | Registry loaded; sessions for present ports start; absent ones `waiting_for_device`; DB migrated before listeners open | PR-02, PR-04 | smoke |
| App stop | `stopscan` to ready sessions (2 s cap), live sink flush (5 s cap), transports closed, LWT; receiver finishes batch, checkpoints | PR-02, PR-04, PR-12 | `test_chaos_sessions.py`, smoke |
| HA Core restart | Bridge unaffected; MQTT discovery restated when Core's MQTT integration re-subscribes (birth message handling already exists); proxied-Biscuit list shows `homeassistant_unavailable` until WS reconnects [B0] | PR-10 | real-HA test restart |
| Supervisor restart | App container keeps running; ingress briefly unavailable; Supervisor service registry re-read on next MQTT attempt (existing) | — | existing broker-profile tests |
| App upgrade | New image; `/data` preserved; DB migrations resumable; registry version check; manifest privilege change prompts the user | all | upgrade fixture test (RP-22) |
| Database migration failure | Receiver exits 2 (not restarted, existing contract), finding visible via bridge; bridge keeps device control; persistence off | PR-04 | migration fault injection |
| Device disconnection (BLE) | Existing behaviour (session `lost`, back-off) | PR-02 | transport tests |
| Device reconnection (serial replug) | `waiting_for_device` → `ready` when by-id reappears, no operator action | PR-05 | PTY test |
| Bluetooth proxy loss | Integration path only: existing reachability reporting (`BiscuitUnreachableError`, connection path sensor); app shows reason [B0] | — | existing |
| Slot exhaustion on proxies | Integration reports unreachable; docs give slot budget: ≤ (slots − other integrations' pinned connections) Biscuits per proxy | PR-10 docs | — (HIL) |
| USB device removal mid-command | Write raises → command result `failed` `device_lost`; session `lost` | PR-05 | PTY close mid-write |
| Network outage (broker) | Existing back-off; live persistence unaffected (local socket) | — | existing |
| Storage exhaustion | Disk floor → persistence stops, `STO-04`, uploads 507, UI and MQTT continue | PR-12 | tmpfs-limited test |
| Backup | `backup_pre` checkpoints WAL and pauses writes ≤ 60 s; `backup_post` resumes; pause auto-expires | PR-12 | hook tests + tar-during-load test |
| Restore | Start-up integrity check; failure → DB quarantined, rebuilt from archive (`restore_archive_sync`), finding | PR-12 | corrupted-DB test |
| HA OS major upgrade | No dependence on Supervisor internals beyond documented manifest keys and service registry | all | — |

## 4. Bluetooth proxy realism

- Active connections through proxies belong to HA Core; the app cannot open
  them (ADR-0004). This programme does not change that.
- A Biscuit needs a persistent connection while scanning (notify stream). At
  the default 3 slots, a single proxy supports at most 3 Biscuits and fewer
  if other integrations pin slots. The plan documents this budget and does
  **not** propose proxies as a fleet backbone.
- Passive advertisement ingestion from proxies as a recon source is
  **deferred** (03 matrix row 18): it would process every nearby BLE device
  HA hears, which needs a DPIA and would run in Core.
- **Bluetooth Classic (BR/EDR) cannot ride the proxy transport** (owner D4,
  ADR-P16). HA/ESPHome Bluetooth proxies are BLE-only. The `bt.classic.scan`
  capability is therefore sourced only through serial adapters whose firmware
  supports it (Marauder `sniffbt`/`btwardrive`, GhostESP where confirmed) and
  an optional host Bluetooth adapter via BlueZ over `host_dbus` (already
  granted, no rating penalty). The dispatcher refuses a BT Classic verb aimed
  at a proxy-only device with `capability_unavailable_on_transport`.

## 5. Supported-interface rule

The app uses only: manifest keys documented on developers.home-assistant.io,
`GET /services/mqtt` (existing), the Core API/WebSocket via the Supervisor
proxy [B0], ingress headers (`X-Remote-User-*`) [B0]. Any new Supervisor
endpoint needs an ADR amendment.

## 6. Version support

Minimum HA version stays whatever the integration manifest and app base
require at B0. The serial features add no Core requirement. The programme
re-tests against current stable HA in `home-assistant.yml` (existing
`requirements-ha-test.txt` pin, Dependabot-bumped).
