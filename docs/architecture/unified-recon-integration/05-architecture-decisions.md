# 05 — Architecture decisions (proposed)

Existing accepted records 0001–0015 stand; ADR-0016 lands with GitHub #84.
The records below are **proposed**. They are numbered `P01`–`P14` here and get
real numbers (0017 onward, via `python scripts/adr.py new`) when PR-01 lands
them. Each was investigated against the code; none restates a decision the
repository has already made unless it changes its scope.

---

## ADR-P01 — Responsibilities of the app and the integration in a multi-firmware platform

- **Context.** ADR-0006 made the app the single runtime; ADR-0011 limited
  `biscuit_recon` to the Bluetooth-proxy transport; ADR-0015 added three passive
  buttons; ADR-0016 [B0] lets the app drive proxied Biscuits through Core's
  WebSocket API. The research (§10.2) proposes that the integration become the
  entity/config-flow layer for all devices.
- **Problem.** Where do new firmware families, their entities and their
  configuration live?
- **Alternatives.** (a) Integration owns entities + config flows for every
  device, app owns I/O. (b) App owns I/O, entities (via MQTT discovery) and
  device configuration; integration remains proxy-only. (c) New second
  integration for managed devices.
- **Decision.** (b).
- **Rationale.** (a) reintroduces two operator surfaces (rejected in
  ADR-0011), requires a Core↔app control channel for every device and pushes
  configuration of untrusted serial devices into Core. MQTT discovery already
  carries the app's entities, is tested against real Core
  (`tests/ha_integration/test_mqtt_discovery.py`) and needs no new artefact.
  (c) adds a third release unit for no capability gain.
- **Consequences.** Managed-device entities depend on a broker connection
  (true today for the node's own entities). Devices are added in the app UI,
  not in HA's "Add integration" dialog. Proxy-only Biscuits remain the one
  integration-owned class.
- **Security.** No new Core-side parsing; integration attack surface
  unchanged.
- **Dependencies.** ADR-0006, 0011, 0015, 0016; MQTT profiles (ADR-0014).

## ADR-P02 — Device identity and registry

- **Context.** No platform registry exists. MAC addresses are personal data
  (`identity.py`, `legal-compliance.md`), and MQTT topics and entity ids are
  retained and recorded.
- **Problem.** A stable id for a device across reconnects, port changes and
  upgrades that does not leak identifiers.
- **Alternatives.** (a) Id = BLE address / USB serial. (b) Keyed hash of the
  locator. (c) Random id at registration, locator bound in the registry.
- **Decision.** (c): `d_` + 26 Crockford base32 characters from
  `secrets.token_bytes(16)`. Registry `/data/devices.json`, schema-versioned,
  atomic write (temp + fsync + rename + dir fsync, as
  `receiver/wardrive_receiver/service/state.py` does).
- **Rationale.** (a) leaks identifiers into topics/recorder; (b) changes when
  the key rotates or the port path changes; (c) is stable and opaque.
- **Consequences.** Re-adding a device after removal yields a new id (new
  entities). A serial device that re-enumerates at a different by-id path
  needs an operator re-bind; the UI offers it when VID/PID/serial match.
- **Security.** Registry is in `/data` (app-private, `umask 077`). Ids carry
  no information.
- **Dependencies.** None.

## ADR-P03 — Capability model

- **Context.** The Biscuit catalogue encodes behaviour per command key with
  `attack`/`audit` flags. Other firmwares expose overlapping functions with
  different grammars and versions.
- **Problem.** A firmware-neutral way to say "this device can do X" without
  assuming capability from a model name.
- **Alternatives.** (a) Expose each firmware's raw command list. (b) Abstract
  capability ids with classes, declared per adapter version range and
  verified per device. (c) Free-form tags.
- **Decision.** (b). Ids (v1): `device.identify`, `device.status`,
  `device.reboot`, `scan.stop`, `wifi.scan.ap`, `wifi.scan.station`,
  `wifi.scan.all`, `wifi.sniff.beacon`, `wifi.sniff.probe`, `ble.scan`,
  `ble.scan.typed`, `gps.position`, `storage.list`, `storage.fetch`. Classes:
  `passive` (receive-only, no transmission beyond what scanning requires),
  `active` (transmits probes/joins but is not offensive), `intrusive`
  (offensive; ADR-0005 applies). Each capability has an argument allow-list in
  the `ParamSpec` style introduced by GitHub #82. Three sets per device:
  declared, verified, offered.
- **Rationale.** Lets UI, MQTT buttons and surveys work across adapters; keeps
  the Biscuit catalogue as the source of truth for Biscuit (mapped, not
  replaced).
- **Consequences.** The Biscuit catalogue keys remain addressable directly
  (backward compatibility); capability ids are an additional addressing mode.
  Firmware-specific extras stay as adapter-scoped keys (`marauder:packetcount`).
- **Security.** Class is assigned in code review, not inferred at runtime; a
  verb whose class is unknown is not mapped.
- **Dependencies.** GitHub #82 (`ParamSpec`).

## ADR-P04 — Transport abstraction and session supervision

- **Context.** `runner.py` owns exactly one BLE connection and all state.
  Serial devices add N concurrent byte streams of untrusted input to the same
  event loop.
- **Problem.** Run many device sessions without one faulty stream degrading
  the others or the UI/MQTT.
- **Alternatives.** (a) One process per device (s6 service each). (b) One
  asyncio task tree per session in the bridge, with budgets. (c) Threads.
- **Decision.** (b). Transport contract: `open()`, `close()`,
  `write_line(bytes, timeout)`, `lines()` (async iterator over
  `LineAssembler` output), `health()`. Serial reads run in a dedicated thread
  per port feeding a bounded queue (pyserial is blocking; this mirrors
  `uart_reader.py`). Each session has: a line budget (token bucket, default
  200 lines/s, excess dropped and counted), a decode-error budget (≥20
  errors/min → `degraded`; ≥100 → `lost` and back-off), exception containment
  per line, and one in-flight command.
- **Rationale.** (a) gives OS isolation but multiplies s6 services and
  requires IPC for every command; measured parsing cost is per-line and
  bounded, so in-process budgets suffice. Revisit trigger: a session's decode
  path exceeds 5 % of one core at its budget in the PR-12 performance test.
- **Consequences.** `runner.py` is split; the existing Biscuit BLE path
  becomes session type `ble/biscuit` with identical behaviour.
- **Security.** Bounded framing stays mandatory (`stream.LineAssembler`);
  every decoder is fuzzed.
- **Dependencies.** ADR-P02.

## ADR-P05 — Firmware adapter architecture and offensive-capability policy

- **Context.** Marauder and GhostESP CLIs include deauthentication, evil
  portal, beacon/BLE spam, Karma and network joins. The Biscuit path offers
  its full catalogue behind three interlocks (RUSTY, 2026-12-16).
- **Problem.** How adapters are structured, and which verbs new adapters may
  send.
- **Alternatives.** (a) Map every verb (passive and intrusive), with intrusive
  verbs behind the three interlocks. (b) Passive class only for new adapters
  in v1. (c) Free-text console passthrough.
- **Decision.** Adapters are pure modules implementing `identify`,
  `declared_capabilities(version)`, `probe`, `encode`, `decode`, with a
  transcript corpus as their test oracle. **(a)** for Marauder and GhostESP:
  intrusive verbs are mapped as capability class `intrusive` and gated by the
  same three interlocks as the Biscuit path (terms acceptance → `attacks_enabled`
  master switch → per-invocation confirmation), audited, and refused over MQTT
  on every profile (owner decision D1, 2026-12-16). **(c) is prohibited**
  (no raw console in the UI or API): every intrusive verb is an explicit,
  reviewed catalogue entry with an argument allow-list, never operator free text.
- **Rationale.** The owner chose parity with the Biscuit path: one gate, one
  audit trail, no second-class adapter. The interlock machinery already exists
  in the shared core and holds identically whichever adapter encodes the frame.
- **Consequences.** Each new adapter carries an intrusive-verb catalogue
  that must be curated per firmware version (what the firmware actually
  supports, each verb's exact arguments). This enlarges the corpus (intrusive
  verbs need transcripts too), the review surface and the legal footprint
  (CMA 1990, WTA 2006, IPA 2016 — the same posture as the Biscuit catalogue).
  The "lab-only authorised testing" framing in `docs/legal-compliance.md`
  and the terms interlock apply unchanged. A verb whose class cannot be
  established from the firmware docs is **not** mapped (no guessing).
- **Security.** Encoders emit only frames built from allow-listed verbs and
  validated arguments (no string concatenation of operator input). Intrusive
  verbs are absent from the `offered` set until all three interlocks pass, and
  can never arrive over MQTT (dispatcher rule). Default device posture is
  passive: `attacks_enabled` is off until the operator arms it per device.
- **Dependencies.** ADR-0005, ADR-P03. **Owner decision D1 (map attacks,
  behind interlocks).**

## ADR-P06 — Serial (UART/USB-CDC) device access under HAOS

- **Context.** `uart:` is commented out in `addon/config.yaml`. HAOS maps
  serial devices with `uart: true` (all host serial devices) and exposes
  `/dev/serial/by-id` only with `udev: true` (read-only udev DB). Neither
  lowers the security rating (`rating_security`, verified). The same host
  often has a Zigbee/Thread coordinator on USB serial owned by another app.
- **Problem.** Give the app serial access without endangering other
  devices.
- **Alternatives.** (a) `devices:` with fixed paths (cannot follow user
  choice). (b) `uart: true` + `udev: true` + operator binding. (c) `usb: true`
  raw USB (unnecessary).
- **Decision.** (b). Rules: never open a port that is not bound to an
  adapter by the operator; open with `exclusive=True` (TIOCEXCL); refuse a port
  that is already open elsewhere (`EBUSY` → finding `SER-02`); never write
  before `identify`, and `identify` uses a read-only banner/`info`-class
  request defined per adapter; by-id preferred, by-path fallback shown with a
  warning when the device has no USB serial (CH340/CYD).
- **Rationale.** Safety against clobbering a Zigbee coordinator matters more
  than auto-discovery convenience.
- **Consequences.** No "auto-detect firmware on all ports" feature.
- **Security.** Container gains read/write on all mapped tty nodes; the
  binding rule and AppArmor (roadmap row) are the compensating controls.
- **Dependencies.** AppArmor profile (other lane) must allow `/dev/tty*`,
  `/dev/serial/**`.

## ADR-P07 — MQTT for managed devices and event normalisation

- **Context.** Public topic contract `biscuit/<node_id>/…`
  (`docs/mqtt-topics.md`). Research proposes `cookiejar/cmd|evt/<device>`.
- **Problem.** Expose N devices without breaking the existing contract.
- **Alternatives.** (a) New root `cookiejar/`. (b) Additive subtree
  `biscuit/<node_id>/dev/<device_id>/…`. (c) Overload existing node topics.
- **Decision.** (b): `availability`, `state` (retained JSON), `observation/<kind>`
  (not retained, QoS 0, per-device rate cap), `cmd` (passive capabilities only),
  `cmd/result`. Internally every event is an **Envelope v1** (see
  08-interface-contracts); the MQTT payloads are projections of envelopes, not
  the envelope itself.
- **Rationale.** Existing ACLs (`biscuit/<id>/#`) already cover the subtree;
  no broker change; legacy topics untouched.
- **Consequences.** Topic root keeps the "biscuit" name for non-Biscuit
  devices (naming debt, documented).
- **Security.** Same attack refusal over MQTT; device ids opaque.
- **Dependencies.** ADR-P02, ADR-0014.

## ADR-P08 — Observation data model

- **Context.** `CanonicalObservation` is the storage model; the bridge's MQTT
  payloads are per-type JSON. No wire format exists between bridge and
  receiver.
- **Decision.** **Live observation v1** (08-interface-contracts §4): minimal,
  typed, version-tagged, carrying `device_id`, `adapter`, firmware, receive
  time, device time (if any), identifier as already minimised by the bridge's
  `mac_mode`, and a `raw` line capped at 512 bytes. The receiver maps it to
  `CanonicalObservation` (`raw_json` keeps the wire record).
- **Alternatives.** Reuse the MQTT payloads (lossy, per-type); send
  `CanonicalObservation` from the bridge (couples bridge to receiver
  internals).
- **Security.** Identifier minimisation happens **before** the data leaves
  the bridge, so the store never sees more than MQTT does.
- **Dependencies.** ADR-P09.

## ADR-P09 — Database strategy and the live persistence path

- **Context.** Receiver: single SQLite writer on a worker pool, WAL, evidence
  archive is authoritative, schema v9 with resumable migrations.
- **Problem.** Persist live observations and surveys without a second store or
  a second writer.
- **Alternatives.** (a) Bridge writes SQLite directly. (b) Bridge sends
  batches to the receiver over the admin socket. (c) Bridge posts to the
  ingest listener with a token. (d) JSONL files picked up by the receiver.
- **Decision.** (b) `POST /v1/live/batch` on the admin Unix socket; batch =
  ≤500 observations or ≤5 s; the receiver archives the batch as JSONL evidence
  (same layout as uploads, `kind = live`) then indexes it. Schema v10 adds
  `uploads.kind`, `uploads.source_device_id`, `uploads.adapter`,
  `uploads.firmware`; v11 adds survey tables.
- **Rationale.** (a) breaks single-writer; (c) crosses the ingest trust
  boundary with an internal producer and needs a token in the bridge; (d)
  adds a polling protocol. (b) reuses the archive-then-index path, retention
  and quarantine unchanged.
- **Consequences.** The receiver must run when live persistence is on, even
  with the upload listener off: the service starts when `receiver_enabled` OR
  `persist_live_observations`; the listener only when `receiver_enabled`.
  When the receiver is down, the bridge holds at most 10,000 observations in
  memory and then drops the oldest with a counter and a finding `STO-02`.
- **Security.** Admin socket stays 0600 in a private directory; the new route
  validates every field and caps batch size (1 MiB).
- **Dependencies.** ADR-P08.

## ADR-P10 — API design

- **Decision.** Browser API remains the ingress sub-app under `/app/api/`,
  with namespaces `control/*` (device manager, [B0] HA devices) and `data/*`
  ([B0] receiver data). New: `control/managed/*`, `control/ports`,
  `data/surveys/*`. JSON only; request bodies rebuilt from validated fields;
  errors are stable codes from `platform/errors.py`; every state-changing
  route under the cross-site guard and the `system-admin` check [B0]. API
  version is implicit (same artefact as the UI); internal admin-socket routes
  are versioned `/v1/`.
- **Alternatives.** REST on a new port (rejected: second browser origin);
  GraphQL (rejected: dependency and surface).
- **Security.** Route-walk test enforces guards on every route (extends #85's
  test).

## ADR-P11 — Retention, location privacy and backup consistency

- **Decision.** Live batches and survey rows obey `receiver_retention_days`;
  a survey can only shorten its own retention. Stored coordinates are rounded
  to a configurable precision (default 5 decimal places ≈1.1 m for fixed survey
  points, which are the operator's own premises; observation coordinates from
  GNSS keep source precision and are reduced on share-safe export as today).
  Backups: `backup: hot` stays; add `backup_pre` to checkpoint the WAL
  (`PRAGMA wal_checkpoint(TRUNCATE)` via the admin socket) and `backup_post`
  to resume writes; restore is validated by `PRAGMA integrity_check` at start
  with quarantine of a failed DB copy and rebuild from the archive
  (`restore_archive_sync` exists).
- **Security.** UK GDPR storage limitation; erasure tools (roadmap row
  "data-subject rights") must cover live and survey data.
- **Dependencies.** ADR-P09; owner DPIA.

## ADR-P12 — Device firmware update strategy

- **Context.** Biscuit OTA is integrity-only (no code signing,
  `firmware/c5-eval/`); #82 deferred Biscuit OTA; Marauder/GhostESP update via
  SD/web/self-OTA.
- **Decision.** The platform **records** firmware name/version and exposes it
  as a diagnostic entity; it performs **no** firmware update or flashing in
  this programme. A known-minimum-version table per adapter drives a
  "firmware too old" finding.
- **Rationale.** Without vendor signatures the platform cannot establish
  provenance; flashing from a home-automation app is a high-impact, low-value
  operation.

## ADR-P13 — Testing architecture for adapters and transports

- **Decision.** Three layers: (1) pure decoder/encoder tests against a
  **transcript corpus** (`bridge/tests/transcripts/<adapter>/<version>/*.log`)
  captured from real devices, each file with provenance header (device,
  firmware, date, who captured) and redaction of real identifiers;
  (2) transport tests over a PTY pair (`os.openpty`) emulating the device from
  the corpus; (3) image smoke with a PTY-backed device mapped into the
  container. Hypothesis fuzzing for every decoder. Hardware-in-the-loop is a
  manual, recorded procedure per release; mocks never count as compatibility.
- **Consequences.** An adapter PR cannot merge without a real-device corpus.

## ADR-P14 — Backward compatibility and contract versioning

- **Decision.** Frozen contracts: MQTT legacy topics and payloads, existing
  entity unique ids, add-on option names and meanings, `/data` file locations,
  integration services and WebSocket commands [B0]. New contracts carry a
  version (`v` field or `/v1/` path). Additive changes only within a major;
  removal needs a deprecation release and owner approval. Every PR that touches
  a frozen contract includes the snapshot test update and a CHANGELOG
  "Compatibility" note.

## ADR-P15 — Managed-adapter inclusion policy, transport-layer safety, and operator own-equipment attestation

- **Context.** Owner decision D6 (2026-12-16): "capability exists in other
  firmwares, an import-only design just hinders a certain subsection of
  devices." No firmware is to be excluded on capability grounds. The owner
  further directed: ensure legal notices exist, keep the existing three-gate
  system implicit, add transport-layer safety/security, and add a
  user-responsibility clause — "the legal requirement is for the user to ensure
  all tests are performed on their own equipment and devices only, and that they
  understand the consequences otherwise. We don't make the rules, but we enforce
  it this time, for safety."
- **Problem.** Admit every firmware with a usable machine interface without
  (a) shipping an adapter we cannot test, (b) weakening the interlocks, or
  (c) implying the platform can police lawful use.
- **Decision.**
  1. **Inclusion by interface, not by reputation.** Any firmware exposing a
     machine-usable control/telemetry interface earns a managed adapter.
     Firmwares whose interface is unverified (Bruce, Evil-M5, Piglet,
     M5PORKCHOP) are admitted through **PR-13** work packages, each gated on
     spike **S4** (confirm a stable machine interface on real hardware) and,
     for M5PORKCHOP, an owner licence/stability waiver (R-26). File import
     (PR-08) is retained as an *additional* capability for any of them, never
     a substitute.
  2. **Interlocks stay implicit and universal.** Every intrusive verb of every
     adapter is class `intrusive` and passes the same three gates (terms →
     `attacks_enabled` → per-invocation confirm), is audited, and is refused
     over MQTT — identical to the Biscuit path (ADR-P05). No adapter may
     introduce its own gating or bypass.
  3. **Transport-layer safety additions** (apply to every serial adapter):
     per-adapter framing validation on decode (reject frames that do not match
     the adapter's declared grammar); control-character and length rejection on
     encode (injection safety is control-char rejection, not length alone);
     exclusive port locks (TIOCEXCL, ADR-P06); per-device rate and concurrency
     budgets (ADR-P04); and a read-only `identify` before any write.
  4. **Operator own-equipment attestation.** Arming `attacks_enabled` for a
     device requires the operator to affirm, in a recorded, timestamped,
     versioned attestation, that all testing is on equipment and devices they
     own or are explicitly authorised to test, and that they accept the
     consequences otherwise. The attestation is stored in the terms/acceptance
     ledger (fail-closed, #78) alongside the existing terms acceptance; its
     text lives in `docs/legal-compliance.md` and is surfaced in the UI before
     the master switch can be set.
- **Honest caveat (recorded, not hidden).** Software cannot verify target
  ownership or authorisation. The attestation, interlocks, immutable audit and
  MQTT refusal enforce **accountability**, not a technical guarantee of lawful
  use. We state this plainly to the owner and in the legal notice rather than
  implying a control we do not have.
- **Alternatives.** (a) Exclude unverified firmwares (owner rejected).
  (b) Import-only for the long tail (owner rejected — "hinders a certain
  subsection of devices"). (c) Technical target restriction (rejected — not
  achievable; would give false assurance).
- **Consequences.** PR-13 grows the corpus and review surface per adapter; each
  WP carries its own interlock-matrix test, transport-safety test and legal
  note. The attestation is a new acceptance-ledger entry (migration + tests).
- **Dependencies.** ADR-0005, ADR-P03, ADR-P05, ADR-P06, #78 (acceptance
  ledger). **Owner decision D6.**

## ADR-P16 — Bluetooth Classic (BR/EDR) observation

- **Context.** Owner decision D4 (2026-12-16): "yes, where possible build and
  allow BT classic." The live-observation schema already carries a
  `bt_classic` kind, and the Biscuit catalogue has `sniffbt`.
- **Problem.** HA/ESPHome Bluetooth proxies are **BLE-only** — they cannot
  observe BR/EDR. A BT Classic path therefore cannot ride the proxy transport.
- **Decision.** Add a `bt.classic.scan` capability (class `passive`) to the
  capability model. Source it through (a) serial adapters whose firmware
  supports it (Marauder `sniffbt`/`btwardrive`, GhostESP where its corpus
  confirms the output format) and (b) an optional host Bluetooth adapter via
  `host_dbus`/BlueZ on the HAOS host. The proxy transport explicitly declares
  it **cannot** carry `bt.classic.scan`; the dispatcher refuses to route a BT
  Classic verb to a proxy-only device with a stable error
  (`capability_unavailable_on_transport`).
- **Rationale.** Keeps the capability honest per transport rather than
  pretending the proxy can do BR/EDR. Reuses the existing `bt_classic`
  observation kind, so no schema change beyond the capability id.
- **Alternatives.** (a) Drop BT Classic (owner rejected). (b) Pretend the proxy
  supports it (rejected — would fail silently on hardware).
- **Security.** BR/EDR inquiry is passive observation; any active BT verb
  (e.g. pairing/injection where a firmware offers it) is class `intrusive` and
  falls under ADR-P05/P15. Host BlueZ access over `host_dbus` is already granted
  (`host_dbus: true` in `addon/config.yaml`) and adds no rating penalty
  (verified).
- **Dependencies.** ADR-P03 (capability model), ADR-P04 (transport contract),
  ADR-P05/P15 (intrusive gating). **Owner decision D4.**
