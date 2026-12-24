# 01 — Existing architecture (as inspected)

**Baseline inspected:** `infamousrusty/the-cookie-jar`, branch `dev` at
`f046082` (PR #79, after release `1.0.0-alpha.5`, `a38b34e`), 16 December
2026. 277 tracked files, ~34,200 lines of Python.

**In-flight work that changes this baseline before the programme starts**
(open on GitHub at inspection time; all target `dev`):

| GitHub PR | State | What it changes that this programme depends on |
| --- | --- | --- |
| #81 | release PR | Cuts `1.0.0-alpha.6` |
| #82 | ready | Catalogue `ParamSpec` allow-list, `fixed_params`, `sniffbt` type surface, 63 commands, `start_bt_scan` service. **Breaking** `run_command` args |
| #83 | draft | Plain MQTT to own broker by hidden opt-in |
| #84 | draft | Proxied Biscuits driven from the app via HA WebSocket API (`ha_devices.py`, integration `websocket.py`, ADR-0016, `homeassistant_api: true`) |
| #85–#88 | drafts, stacked | App data views (`/app/api/data/*`), offline map and saved searches, export with privacy profiles and lookup lists, opt-in first-seen events |

Every statement below is about `f046082` unless marked **[B0]**, which means
"true once #81–#88 are merged". The programme's baseline is **B0**.

## 1. Repository map

| Functional area | Path | Responsibility |
| --- | --- | --- |
| Add-on (app) manifest | `addon/config.yaml` | Slug `the_cookie_jar`, ingress UI (8099), `host_dbus: true` (BlueZ), `map: ssl:ro`, `services: mqtt:want`, port `8443/tcp` (receiver, unpublished by default), `init: false` (s6), image `ghcr.io/infamousrusty/the-cookie-jar-addon`. `uart:` commented out |
| Add-on entry point | `addon/run.sh` | Renders `/data/options.json` → `/data/bridge.toml` with a typed `jq` program, passes secrets via environment only, then `exec python -m biscuit_bridge` |
| Second service | `addon/receiver.sh`, `addon/s6-overlay/s6-rc.d/receiver/` | s6 longrun for the upload receiver; exit 0/2 = not restarted, other = restart; disabled unless `receiver_enabled` |
| Image | `addon/Dockerfile`, `addon/requirements.txt` (hashed lock), `scripts/stage_addon.sh`, `scripts/lock_addon.sh` | Digest-pinned HA base-python 3.13 Alpine; `--require-hashes`, wheels only, PyPI only; pip removed |
| Bridge runtime | `bridge/biscuit_bridge/__main__.py`, `runner.py` | One asyncio process: BLE transport ↔ MQTT ↔ command queue ↔ web UI. **One Biscuit connection at a time** (`runner.py` docstring: "owns at most one connection") |
| Bridge config | `bridge/biscuit_bridge/config.py`, `bridge/config.example.toml` | TOML + env; sections `ble`, `serial`, `mqtt`, `privacy`, `webui`, `attacks`, `legal`, `node` |
| BLE transport | `bridge/biscuit_bridge/ble_transport.py` | `bleak` central; Biscuit service UUID match; notify-before-command; `TIME:SYNC` reply |
| UART tap | `bridge/biscuit_bridge/uart_reader.py` | Read-only inter-MCU tap (`transport = "uart"`), pyserial, reopen on error. No command path |
| Stream framing | `bridge/biscuit_bridge/stream.py` | `LineAssembler` (bounded lines, UTF-8 across chunks), `MinInterval` rate gate |
| Protocol parser | `bridge/biscuit_bridge/parser.py` | `DATA:AP/STA/BT`, `RSP:`, `STATUS:`, `ERROR:`, `TIME:`, `{"v":1}` telemetry → typed frames |
| Command model | `catalogue.py`, `commands.py` | Catalogue of Biscuit commands with `attack`/`audit` flags; `plan()` validates and translates; three attack interlocks (ADR-0005) |
| Identity / privacy | `identity.py` | `raw`/`hashed` (keyed BLAKE2b)/`truncated` MAC modes, locally-administered detection |
| Legal interlock | `legal.py`, `acceptance.py`, `accept_terms.py` | Region terms registry, hash-chained acceptance ledger |
| MQTT | `mqtt_publisher.py`, `preflight.py`, `supervisor.py` | Topic tree `biscuit/<node_id>/…`, HA discovery, LWT, back-off 1–60 s, connection profiles `ask`/`homeassistant`/`tls` (ADR-0014), set-up findings `MQTT-01..11` |
| UI listener | `webui.py` | Who may connect, and `/` redirecting to the unified UI. Its legacy single page was retired in 1.0.0-alpha.8 |
| Unified UI | `webui_app/server.py`, `webui_app/static/*` | Ingress sub-app, strict CSP + Trusted Types, overview, upload-node admin, diagnostics; **[B0]** `/api/control/devices` (#84), `/api/data/*`, map, export, settings (#85–#87) |
| UI access control | `access.py` | Ingress gateway (`172.30.32.2`) allow-list on the TCP peer; cross-site write guard (`X-Cookie-Jar-Request`) |
| Receiver bridge-side | `receiver_admin.py`, `receiver_entities.py`, `receiver_diagnostics.py`, `receiver_errors.py` | Narrow client of the receiver's admin Unix socket; counters as MQTT entities; second allow-list on diagnostics |
| Receiver core | `receiver/wardrive_receiver/` (`parser.py`, `database.py`, `models.py`, `exports.py`, `security.py`, `classification.py`, `enrichment.py`, `lookup_lists.py`, `events.py`, `saved_searches.py`) | Pure logic: bounded parsers (WiGLE CSV, Biscuit JSON v1, `DATA:` streams), SQLite index (WAL, schema v9), canonical observation model, exports (JSON/CSV/KML), token registry, classification, offline enrichment |
| Receiver service | `receiver/wardrive_receiver/service/` | Bearer HTTPS ingest listener (ADR-0007), admin API on a 0600 Unix socket, archive (evidence of record), retention, quarantine, diagnostics, CLI |
| HA custom integration | `custom_components/biscuit_recon/` | Bluetooth-proxy transport for Biscuits (ADR-0004/0011): config flow (BLE discovery, serial claim), options flow (region, terms, attack switch), coordinator (`establish_connection`), sensors, connectivity binary sensor, 3 passive buttons (ADR-0015), services `run_command`/`stop_scan`, diagnostics; vendored core in `core/` |
| Vendored core sync | `scripts/sync_core.sh`, `bridge/tests/test_core_sync.py` | Byte-identical copy of `parser`, `catalogue`, `commands`, `identity`, `legal`, `onboarding`, `stream` into the integration |
| ESPHome route | `esphome/biscuit-recon-node.yaml`, `esphome/bluetooth-proxy-node.yaml`, `esphome/common/biscuit-base.yaml` | Route 1 reflashed node; proxy node. ESP32-C5 support and pin-outs unconfirmed |
| HA reference config | `homeassistant/` | `configuration.yaml`, fleet package, dashboard, Mosquitto and EMQX references + ACLs |
| Firmware evidence | `firmware/c5-eval/` | Static analysis of Biscuit C5/WROOM images (two-MCU split, no secure boot, OTA integrity-only) |
| Docs / ADRs | `docs/`, `docs/architecture/decisions/0001–0015` (+0016 in #84), `scripts/adr.py` | MkDocs strict site, MADR records with generated index |
| CI/CD | `.github/workflows/*.yml`, `.github/actions/addon-image/` | See section 6 |
| Legal | `legal/terms/`, `custom_components/biscuit_recon/legal/terms/` | Regional terms texts anchored by SHA-256 |

## 2. Runtime topology (current)

Two processes in one container, plus one optional component in HA Core:

1. **Bridge** (`python -m biscuit_bridge`, container main program): owns BLE,
   the optional UART tap, the MQTT session, the ingress web UI and the
   receiver monitor.
2. **Receiver** (`python -m wardrive_receiver serve`, s6 service): owns the
   HTTPS upload listener, the archive, SQLite index, retention, and an admin
   API on `/run/wardrive-receiver/admin.sock`.
3. **`biscuit_recon` integration** (HA Core): owns Biscuits reachable through
   HA Bluetooth (proxies or local adapter). **[B0]** The app reaches it
   through the Core WebSocket API (`biscuit_recon/devices`,
   `biscuit_recon/command`) with `homeassistant_api: true`.

Key properties established by inspection:

- **Live observations are not persisted.** `runner._on_line` →
  `pub.publish_observation` publishes to MQTT only, with nothing queued while
  disconnected. Only node uploads reach SQLite.
- **No device registry.** The bridge holds a transient list of discovered
  Biscuits and one connected address; the integration's config entries are a
  per-Biscuit registry inside HA; the receiver's "sources" are upload
  credentials, not devices.
- **No capability model.** The catalogue is Biscuit-specific; buttons and the
  app derive passive/attack status from catalogue flags.
- **No survey/session concept.** The receiver groups by upload; KML/map views
  group by `source_collection`/upload, not by survey.
- **No location source in the bridge.** Location exists only inside uploaded
  files (`CurrentLatitude`, …).

## 3. Diagram — current repository architecture

```mermaid
flowchart LR
  subgraph HAOS["Home Assistant OS host"]
    subgraph Core["HA Core"]
      BT["bluetooth / habluetooth"]
      INT["biscuit_recon integration<br/>(config flow, entities,<br/>run_command, buttons)"]
      MQTTI["MQTT integration<br/>(discovery entities)"]
      WS["WebSocket API [B0 #84]"]
    end
    subgraph App["the_cookie_jar app container"]
      BR["bridge process<br/>runner · ble_transport · uart_reader<br/>parser · catalogue · commands<br/>mqtt_publisher · preflight"]
      UI["ingress UI<br/>webui.py (listener)<br/>webui_app (unified)"]
      RX["receiver process (s6)<br/>ingest · archive · SQLite v9<br/>retention · admin.sock"]
    end
    MQ["Mosquitto / EMQX app"]
    SUP["Supervisor<br/>(services, ingress)"]
  end
  BIS1["Biscuit (stock fw)"]
  BIS2["Biscuit behind<br/>ESPHome BT proxy"]
  NODE["Upload node /<br/>script (bearer token)"]
  ESPN["ESPHome recon node<br/>(Route 1)"]

  BIS1 -- "BLE GATT<br/>(host adapter via D-Bus)" --> BR
  BIS2 -- "BLE via proxy" --> BT --> INT
  BR <-- "MQTT (tls / homeassistant)" --> MQ <--> MQTTI
  BR --- UI
  UI -- "Unix socket" --> RX
  NODE -- "HTTPS 8443 bearer" --> RX
  UI -. "[B0] HA WebSocket" .-> WS --> INT
  BR -- "GET /services/mqtt" --> SUP
  ESPN -- "native API" --> Core
```

## 4. Diagram — add-on startup and shutdown (current)

```mermaid
sequenceDiagram
  participant S6 as s6-overlay (PID 1)
  participant RUN as run.sh
  participant BR as bridge
  participant RXS as receiver.sh
  participant RX as receiver
  S6->>RUN: CMD /run.sh
  RUN->>RUN: options.json → bridge.toml (typed jq), secrets → env
  RUN->>BR: exec python -m biscuit_bridge
  S6->>RXS: start longrun "receiver"
  alt receiver_enabled = false
    RXS-->>S6: exit 0 (not restarted)
  else enabled
    RXS->>RX: render receiver.toml, exec serve
    RX->>RX: recover staging, open SQLite (WAL), listeners
  end
  BR->>BR: preflight broker (findings, never exit)
  BR->>BR: web UI up (ingress allow-list)
  BR->>BR: BLE discovery loop, command loop, MQTT back-off loop
  Note over S6,RX: SIGTERM on stop
  BR->>BR: publish offline (LWT), disconnect BLE, close UI
  RX->>RX: stop listeners, drain worker pool, close DB
```

## 5. Dependency map

### 5.1 Internal module dependencies (bridge)

```mermaid
flowchart TD
  main[__main__] --> runner
  main --> webui
  runner --> ble_transport --> stream
  runner --> uart_reader --> stream
  runner --> parser
  runner --> commands --> catalogue
  runner --> identity
  runner --> acceptance --> legal
  runner --> mqtt_publisher --> preflight --> supervisor
  runner --> receiver_entities --> receiver_admin
  webui --> webui_app
  webui_app --> receiver_admin
  webui_app --> receiver_diagnostics
  webui --> access
```

No circular dependencies were found at module level (imports are one-way
from `runner`/`webui` to leaf modules). The **bottleneck is `runner.py`**: it
is the only place that knows about the connection, the command queue, the
scan state, observation counts, time sync and the MQTT publisher. Any
multi-device or multi-firmware work must split it.

### 5.2 Cross-package coupling

| Coupling | Mechanism | Risk |
| --- | --- | --- |
| bridge ↔ integration | Vendored core (`sync_core.sh`) | Drift is CI-guarded; any core change is a two-component change and a coordinated release |
| bridge ↔ receiver | Admin Unix socket, HTTP/JSON, two allow-lists; contract test `receiver/tests/test_admin_ui_contract.py` | Low; contract is tested both sides |
| app ↔ integration | **[B0]** HA WebSocket commands `biscuit_recon/*` | Two independently released artefacts must agree; integration updates via HACS/Marketplace, app via the app store |
| app ↔ broker | MQTT profiles, retained topics, discovery | Topic tree is a public contract (`docs/mqtt-topics.md`) |

### 5.3 Third-party runtime dependencies

| Component | Dependency | Constraint |
| --- | --- | --- |
| bridge | `paho-mqtt>=2.1,<3`, `bleak>=0.22,<1`, `aiohttp>=3.9,<4`, `pyserial>=3.5,<4` | Ranges in `bridge/requirements.txt`; image installs the hashed lock. `bleak 0.22.3` declares `requires-python <3.14` (roadmap row) |
| receiver | `aiohttp>=3.14.4,<4` | Security floor (idle-connection close) |
| integration | `bleak-retry-connector>=3.5.0`, HA `bluetooth_adapters` | HA Core provides `bleak`/`habluetooth` |
| image | `ghcr.io/home-assistant/base-python:3.13-alpine3.24-2026.11.1@sha256:e14a…` | Digest-pinned; Dependabot docker ecosystem |

### 5.4 Platform- and hardware-specific dependencies

- BlueZ over host D-Bus (`host_dbus: true`) and a local adapter for the
  bridge BLE path.
- HA Bluetooth stack and ESPHome proxies with active connections for the
  integration path.
- Supervisor service registry (`services: mqtt:want`) for the `homeassistant`
  profile; **[B0]** Core WebSocket via Supervisor proxy.
- `/ssl` read-only share for certificates.
- Serial: `pyserial` is already a dependency, but **`uart:` is disabled** in
  the manifest; the UART tap is unusable under HAOS today without editing the
  manifest.

## 6. CI/CD inventory

| Workflow | Jobs (required-check names) |
| --- | --- |
| `ci.yml` | `Python quality & tests` (ruff, mypy, bridge pytest + coverage 85 % on the pure core, receiver pytest `--cov-fail-under=83`, core sync, workflow shell check) |
| `quality.yml` | actionlint + zizmor, yamllint, markdownlint, ShellCheck + shfmt, Hadolint |
| `security.yml` | Gitleaks (all branches), Bandit, Semgrep (`p/default`, `p/python`) |
| `codeql.yml` | CodeQL Python (repository is public) |
| `dependency-audit.yml` | OSV-Scanner (blocking on shipped lock, advisory on toolchain), Trivy fs/config, Dependency Review |
| `home-assistant.yml` | hassfest, HACS validation, HA integration tests (95 % floor), add-on linter, add-on image build+smoke+Trivy on amd64 and aarch64 (`scripts/addon_smoke.sh`) |
| `docs.yml` | ADR validation, MkDocs `--strict`, Lychee (release-aware) |
| `release-please.yml` | Release PR on `dev`; draft→attach→verify→tag→publish on `main`; image build/sign/attest; optional Docker Hub mirror |
| `promote.yml` | `dev → staging → main` fast-forward with approve-only draft promotion PR |

Test inventory (test functions, not parametrised cases): `bridge/tests` 437,
`receiver/tests` 261, `tests/ha_integration` 132. The last recorded full run
(PR #84 thread) collected 841 bridge cases and 224 HA cases.

## 7. Existing security controls relevant to the programme

- Untrusted input never parsed in HA Core for uploads (ADR-0006); bounded
  framing for radio streams (`stream.py`), fuzzed parser (Hypothesis).
- Offensive commands: three interlocks in the shared core, audited; refused
  over MQTT on every profile (#79). **[B0]** full catalogue from the app via
  the integration's gated path (#84, RUSTY's 2026-12-16 decision).
- Ingress-only UI, gateway allow-list, cross-site write guard, strict CSP,
  Trusted Types; **[B0]** admin-group check on data routes (#85).
- Ingest boundary separate from UI (ADR-0007): hashed tokens, quotas, caps,
  TLS only, lock-out.
- Data minimisation: MAC modes, RSSI floor, retention (1–365 days), share-safe
  exports, counts-only entities, diagnostics with two allow-lists.
- Supply chain: SHA-pinned actions, hashed lock, signed GHCR image (cosign),
  SBOMs, provenance.
- Not yet present: AppArmor profile (roadmap row, owned by the "general
  public accessible" lane), encryption at rest (speculative), DPIA sign-off.
