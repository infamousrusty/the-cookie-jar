# 04 — Target architecture

## 1. Principles carried from the repository

1. **One runtime, one operator surface** (ADR-0006): the app hosts every
   device session, the store and the UI. Nothing untrusted is parsed in HA
   Core.
2. **The integration stays a Bluetooth-proxy transport** (ADR-0011/0015,
   ADR-0016 [B0]). It is not promoted to "the entity layer for everything".
3. **Separate trust boundaries fail independently** (ADR-0007): the upload
   listener, the admin socket and the ingress UI stay distinct. Live
   persistence uses the admin socket, never the ingest port.
4. **One gate for offensive capability** (ADR-0005): the three interlocks in
   the shared core; nothing new bypasses or duplicates them. Every adapter —
   including the spike-gated further firmwares (PR-13, owner D6) — uses this one
   gate, and arming attacks additionally requires the operator own-equipment
   attestation (ADR-P15).
5. **Evolve, do not rename.** The Python package stays `biscuit_bridge`, the
   topic root stays `biscuit/<node_id>/`, the slug stays `the_cookie_jar`.
   Renames would break `/data`, retained topics and entity ids for no
   functional gain (recorded as accepted naming debt).
6. **Capabilities are per-transport.** The capability registry carries
   `wifi.*`, `ble.*` and (owner D4, ADR-P16) `bt.classic.scan`. BT Classic is
   BLE-proxy-impossible, so a proxy-only transport declares it unsupported and
   the dispatcher refuses to route it there; serial adapters and an optional
   host BlueZ path carry it.

## 2. Component boundaries (end state)

| Boundary | Owns | Does not own |
| --- | --- | --- |
| **App: bridge process** | Device registry, device sessions, transports (BLE host adapter, serial, UART tap), firmware adapters, capability registry, command dispatcher, internal event bus, MQTT session and discovery, ingress UI and its APIs, live sink to the store | Parsing uploads; the database; anything in HA Core |
| **App: receiver process** | Upload listener, archive (evidence of record), SQLite index, live-batch acceptance (admin socket), survey engine, retention, exports, diagnostics | Device I/O; MQTT; UI |
| **`biscuit_recon` integration** | Biscuits reached through HA Bluetooth (proxies/local), their config entries, entities, services, buttons, WebSocket commands for the app | Any other firmware; any survey or storage concept |
| **MQTT broker** | Transport for entities (discovery) and passive commands | Attack-class commands (refused by the bridge on every profile) |
| **ESPHome** | Route 1 nodes and Bluetooth proxies | Device management |
| **Supervisor** | Ingress, service registry, device mapping (`uart`, `udev`), backups | — |

### 2.1 New modules (proposed paths)

All under `bridge/biscuit_bridge/` unless noted. **Proposed** — none exist yet.

| Module | Responsibility | Pure logic? |
| --- | --- | --- |
| `platform/ids.py` | Device id generation and validation (`d_` + 26-char Crockford base32, random; never derived from a MAC or serial) | Yes |
| `platform/capabilities.py` | Capability id registry, classes, schema of arguments | Yes |
| `platform/envelope.py` | Event envelope v1 dataclass + validation | Yes |
| `platform/observation.py` | Live observation v1 wire model + mapping from adapter frames | Yes |
| `platform/errors.py` | Stable error codes shared by dispatcher, API, MQTT results | Yes |
| `platform/registry.py` | Persistent device registry (`/data/devices.json`, atomic, versioned) | Pure core + thin I/O |
| `platform/adapter.py` | Adapter protocol (identify, capabilities, encode, decode) | Yes |
| `platform/dispatcher.py` | Validation, interlocks via `commands.plan`, rate limit, timeout, correlation, audit | Mostly |
| `platform/sessions.py` | Device session state machine, supervision, back-off, fault budgets | No (asyncio) |
| `platform/bus.py` | In-process fan-out of envelopes to sinks (MQTT, live sink, UI state) with bounded queues | No |
| `transports/base.py`, `transports/ble.py`, `transports/serial.py`, `transports/uart_tap.py` | Transport contract and implementations (BLE wraps `ble_transport.BiscuitBleClient`; tap wraps `uart_reader.UartReader`) | No |
| `adapters/biscuit.py` | Reference adapter over `parser`, `catalogue`, `commands` | Yes |
| `adapters/marauder.py` | ESP32 Marauder serial adapter | Yes |
| `adapters/ghostesp.py` | GhostESP serial adapter (conditional) | Yes |
| `adapters/{bruce,evil_m5,piglet,m5porkchop}.py` | Further firmware serial adapters, spike-gated (PR-13, owner D6) | Yes |
| `live_sink.py` | Batches live observations to the receiver admin socket | No |
| `receiver/wardrive_receiver/service/live.py` | `POST /v1/live/batch` on the admin socket | No |
| `receiver/wardrive_receiver/surveys.py` | Survey lifecycle, association, dedup (pure) | Yes |
| `receiver/wardrive_receiver/service/surveys.py` | `/v1/surveys/*` admin routes | No |

The vendored integration core (`custom_components/biscuit_recon/core/`)
is **not** extended: `platform/` is bridge-only, so the sync surface does not
grow (RP-08).

## 3. Diagram — proposed target architecture

Legend: solid = existing; **`NEW`** prefix = proposed; dashed = optional.

```mermaid
flowchart LR
  subgraph Core["HA Core"]
    INT["biscuit_recon<br/>(proxy transport, unchanged)"]
    MQTTI["MQTT integration<br/>(discovery entities)"]
    WS["WebSocket API"]
    ZONE["zone.home / REST"]
  end
  subgraph App["the_cookie_jar app"]
    direction TB
    subgraph BR["bridge process"]
      REG["NEW device registry"]
      SES["NEW session supervisor"]
      DSP["NEW dispatcher<br/>(wraps commands.plan + interlocks)"]
      CAP["NEW capability registry"]
      ADP["NEW adapters<br/>biscuit · marauder · ghostesp"]
      TRN["transports<br/>BLE(existing) · NEW serial · UART tap"]
      BUS["NEW event bus"]
      PUB["mqtt_publisher<br/>+ NEW per-device discovery"]
      LSK["NEW live sink"]
      UI["webui_app<br/>+ NEW managed devices, surveys"]
      HAD["ha_devices [B0]<br/>(read-through)"]
    end
    subgraph RX["receiver process"]
      ING["ingest listener (8443)"]
      ADM["admin.sock<br/>+ NEW /v1/live, /v1/surveys"]
      SRV["NEW survey engine"]
      DB[("SQLite<br/>v9 → NEW v10/v11")]
      EXP["exports<br/>+ NEW WiGLE 1.6, GeoJSON"]
    end
  end
  USB["Marauder / GhostESP<br/>(USB-CDC)"]
  BIS["Biscuit (BLE)"]
  PBIS["Biscuit via proxy"]
  BIS --> TRN
  USB --> TRN
  TRN --> SES --> ADP --> BUS
  UI --> DSP --> CAP
  DSP --> ADP
  REG --- SES
  BUS --> PUB --> MQTTI
  BUS --> LSK --> ADM --> DB
  ING --> DB
  SRV --- DB
  EXP --- DB
  UI --> ADM
  UI --> HAD --> WS --> INT
  PBIS --> INT
  UI -.-> ZONE
```

## 4. Domain model

```mermaid
classDiagram
  class Device {
    device_id: str  // d_XXXXXXXXXXXXXXXXXXXXXXXXXX
    label: str
    adapter: str    // biscuit | marauder | ghostesp
    endpoint: Endpoint
    firmware: FirmwareInfo?
    capabilities: CapabilitySet
    state: SessionState
    created_at, last_seen_at
  }
  class Endpoint {
    transport: ble | serial | uart_tap | ha_bluetooth
    locator: str   // ble address | /dev/serial/by-id/... | HA device id
    usb: vid, pid, serial?, by_path
  }
  class FirmwareInfo {
    name, version, build?, reported_by: identify|dis|banner
  }
  class CapabilitySet {
    declared: set  // from adapter for this firmware range
    verified: set  // confirmed by identify/probe on this device
    offered: set   // passive always; intrusive only when the 3 interlocks pass
  }
  class SurveySession {
    survey_id, name, state, location: Location, members: device_id[]
    started_at, ended_at?, retention_days
  }
  class Location { source: fixed|ha_zone|gnss, lat, lon, alt_m?, accuracy_m }
  Device "1" --> "1" Endpoint
  Device "1" --> "0..1" FirmwareInfo
  Device "1" --> "1" CapabilitySet
  SurveySession "1" --> "*" Device : members
  SurveySession "1" --> "1" Location
```

A proxied Biscuit appears in the app's device list as a **read-through**
record (`transport = ha_bluetooth`, owner = integration). The app never opens
a second connection to it and never stores it in the registry as its own;
it is listed from the integration's WebSocket answer on each request [B0].

## 5. Sequences

### 5.1 Device discovery

```mermaid
sequenceDiagram
  participant UI as App UI (ingress)
  participant BR as bridge
  participant BLE as BLE discovery (existing)
  participant SER as NEW serial enumerator
  participant HA as integration WS [B0]
  UI->>BR: GET /app/api/control/devices
  par
    BR->>BLE: cached scan results (Biscuit UUID match)
  and
    BR->>SER: list /dev/serial/by-id (udev DB), by-path fallback
    SER-->>BR: ports {by_id, vid, pid, serial?, owner_hint: busy?}
  and
    BR->>HA: biscuit_recon/devices
  end
  BR-->>UI: {managed[], candidates{ble[], serial[]}, homeassistant[]}
  Note over SER: Enumeration reads names only. No port is opened<br/>or written until the operator binds it to an adapter.
```

### 5.2 Device registration

```mermaid
sequenceDiagram
  actor Op as Operator
  participant UI as App UI
  participant REG as NEW registry
  participant SES as NEW sessions
  participant ADP as adapter
  Op->>UI: Add device: port by-id + adapter "marauder"
  UI->>REG: validate (port exists, not bound, adapter known)
  REG->>REG: allocate device_id, persist devices.json (atomic)
  REG->>SES: start session(device_id)
  SES->>ADP: identify()
  ADP-->>SES: FirmwareInfo + declared capabilities
  alt identify fails / wrong firmware
    SES-->>UI: state=unidentified, finding SER-04
    Note over SES: Port released, no further writes.
  else ok
    SES-->>UI: state=ready
  end
```

### 5.3 Capability negotiation

```mermaid
sequenceDiagram
  participant SES as session
  participant ADP as adapter
  participant CAP as capability registry
  participant POL as policy
  SES->>ADP: identify()
  ADP-->>SES: firmware name+version
  SES->>CAP: declared_for(adapter, version)
  CAP-->>SES: declared set (versioned table in adapter)
  SES->>ADP: probe(declared) (e.g. Marauder "help"/"protocolinfo --machine")
  ADP-->>SES: verified ⊆ declared
  SES->>POL: offered = verified ∩ policy(adapter)
  Note over POL: Passive always offered. Intrusive verbs (every adapter)<br/>offered only when terms+switch+confirm pass (ADR-P05); never over MQTT.
  SES-->>CAP: publish CapabilitySet(declared, verified, offered)
```

### 5.4 Command dispatch

```mermaid
sequenceDiagram
  participant SRC as source (UI / MQTT / HA button via integration)
  participant DSP as NEW dispatcher
  participant PLN as commands.plan (existing core)
  participant ADP as adapter
  participant T as transport
  participant AUD as audit
  SRC->>DSP: CommandRequest{device_id, capability|key, args, confirm, origin, correlation_id}
  DSP->>DSP: device exists, state ready, capability ∈ offered
  DSP->>DSP: origin = mqtt and class ≠ passive → refuse (existing rule)
  DSP->>PLN: Biscuit: plan(payload, attacks_enabled, terms_accepted)
  Note over DSP,PLN: Other adapters: adapter.validate(args) against ParamSpec-style allow-list
  DSP->>DSP: per-device token bucket, single in-flight per device
  DSP->>ADP: encode(capability, validated args) → frame
  ADP->>T: write_line(frame) with timeout
  T-->>DSP: written / error
  DSP->>AUD: audit line (always for audited/gated, sampled counter for passive)
  DSP-->>SRC: CommandResult{correlation_id, status, code}
```

### 5.5 Telemetry ingestion

```mermaid
sequenceDiagram
  participant T as transport
  participant LA as LineAssembler (existing)
  participant ADP as adapter.decode
  participant BUS as event bus
  participant SINK as sinks
  T->>LA: bytes
  LA->>ADP: bounded line
  ADP-->>BUS: Envelope{type: observation|telemetry|status|command_ack|error}
  BUS->>SINK: MQTT (minimised), live sink (batch), UI state
  Note over BUS: Bounded per-sink queues. A slow sink drops<br/>with a counter, it never blocks the session.
```

### 5.6 Wardriving observation data flow

```mermaid
flowchart LR
  A["radio frame<br/>(DATA:AP, Marauder line,<br/>GhostESP line)"] --> B["adapter.decode<br/>→ LiveObservation v1"]
  B --> C["identity.pseudonymise<br/>(mac_mode, RSSI floor,<br/>drop randomised)"]
  C --> D["MQTT observation topic<br/>(not retained)"]
  C --> E["live sink batch<br/>≤500 rec / ≤5 s"]
  E --> F["admin.sock /v1/live/batch"]
  F --> G["archive batch JSONL<br/>(evidence)"]
  G --> H["normalise → CanonicalObservation<br/>classify · enrich (existing)"]
  H --> I["survey association<br/>+ dedup aggregate"]
  I --> J[("SQLite")]
  J --> K["exports<br/>JSON/CSV/KML/WiGLE/GeoJSON"]
  U["node upload (8443)"] --> G
```

### 5.7 Static survey lifecycle

```mermaid
stateDiagram-v2
  [*] --> draft: create (name, location, members)
  draft --> active: start (location confirmed)
  active --> paused: pause / all members offline
  paused --> active: resume
  active --> closed: stop
  paused --> closed: stop
  closed --> [*]: retention expiry (rows + aggregates deleted)
  note right of active
    Survives app restart: state is in SQLite,
    on start the engine resumes "active" surveys
    and records a gap marker for the downtime.
  end note
```

### 5.8 Home Assistant integration and entity lifecycle

```mermaid
sequenceDiagram
  participant REG as registry
  participant PUB as mqtt_publisher
  participant BRK as broker
  participant HA as HA MQTT integration
  REG->>PUB: device added (device_id)
  PUB->>BRK: homeassistant/<component>/<node>_<device_id>_<entity>/config (retained)
  BRK->>HA: discovery → device (via_device = node) + entities
  loop running
    PUB->>BRK: biscuit/<node>/dev/<device_id>/state (retained), availability
  end
  REG->>PUB: device removed
  PUB->>BRK: empty retained config per entity (removes entities)
  PUB->>BRK: clear retained state topics
  Note over PUB,HA: On every broker (re)connect: restate discovery + state (existing pattern).
```

### 5.9 Transport failure and reconnection

```mermaid
stateDiagram-v2
  [*] --> idle
  idle --> connecting: start
  connecting --> identifying: transport open
  identifying --> ready: identify ok
  identifying --> unidentified: identify fails (no retry storm, operator action)
  ready --> degraded: decode errors > budget / write timeout
  degraded --> ready: healthy for 60 s
  ready --> lost: EIO / ENODEV / BLE disconnect
  degraded --> lost
  lost --> backoff
  backoff --> connecting: delay 1→60 s (jitter)
  lost --> waiting_for_device: serial node vanished (USB unplug)
  waiting_for_device --> connecting: udev shows same by-id again
  ready --> idle: stop / device removed
  note right of lost
    Scan state reset to idle on reconnect,
    an active survey records a gap.
  end note
```

### 5.10 Add-on startup and shutdown (target)

```mermaid
sequenceDiagram
  participant S6 as s6
  participant RUN as run.sh
  participant BR as bridge
  participant RXS as receiver.sh
  participant RX as receiver
  S6->>RUN: start
  RUN->>RUN: render bridge.toml (+ NEW options: persist_live_observations)
  RUN->>BR: exec
  S6->>RXS: start
  alt receiver_enabled or persist_live_observations
    RXS->>RX: serve (listener only if receiver_enabled)
    RX->>RX: migrate DB v9→v10→v11 (resumable), resume active surveys (gap marker)
  else
    RXS-->>S6: exit 0
  end
  BR->>BR: load devices.json (version check, unknown version → finding, read-only)
  BR->>BR: start sessions (serial ports that exist, others waiting_for_device)
  BR->>BR: MQTT, discovery restate, UI
  Note over BR,RX: SIGTERM
  BR->>BR: stop scans politely (stopscan per ready session, 2 s cap), flush live sink (5 s cap)
  BR->>BR: close transports (release exclusive locks), LWT offline
  RX->>RX: finish in-flight batch, checkpoint WAL, close
```

## 6. Responsibilities summary for the boundaries the brief listed

| Concern | Placement | Rationale |
| --- | --- | --- |
| Add-on vs integration | Add-on = all device I/O except proxied BLE; integration = proxied Biscuits only | ADR-0006/0011, Core must not parse untrusted streams |
| Device registry | Bridge (`/data/devices.json`) | Small, frequently read, owned by the session owner; SQLite stays the receiver's |
| Capability registry | Bridge, static tables per adapter + per-device verified set | Needs no persistence beyond the registry |
| Transport abstraction | Bridge `transports/` | Wraps existing clients |
| Firmware adapters | Bridge `adapters/` pure modules | Testable without hardware |
| Recon/wardriving engine | Split: decode in adapters (bridge); normalisation, dedup, surveys in receiver | Receiver already owns normalisation and the DB |
| GPS services | Survey fixed location (receiver), HA zone lookup (bridge via Core REST), GNSS from adapters (bridge → observation) | Each where its data originates |
| Storage | Receiver SQLite | Single writer |
| API | Bridge ingress API is the only browser API; receiver admin API is internal | ADR-0007 |
| MQTT | Entities + passive commands | Existing contract |
| ESPHome proxies | Integration only | Only Core can use active proxy connections |
| Direct BLE | Bridge (host adapter) | Existing |
| UART/USB serial | Bridge, `uart`+`udev` | New |
| Network-connected devices | Out of programme (deferred) | AP/scan conflict, exposure |
