# 06 — Pull request programme

Thirteen major PRs (PR-13 is a spike-gated adapter track admitted by owner
decision D6). `PR-NN` are **programme identifiers**, not GitHub numbers.
All target `dev` (ADR-0009). Programme baseline **B0** = `dev` after GitHub PRs #81 to #88 merge (01-existing-architecture). PR-01 and PR-08 may start before B0
because they touch nothing those PRs change; every other PR starts from B0.

Common test commands (verified in `docs/testing.md` and `ci.yml`), referred to
below as **T-std**:

```bash
ruff check . && ruff format --check bridge custom_components scripts receiver tests
mypy                                   # project config in pyproject.toml
pytest --cov                           # bridge, gate 85 % on the pure core
pytest receiver/tests --cov=wardrive_receiver --cov-fail-under=83
pytest bridge/tests/test_core_sync.py
pytest -c tests/ha_integration/pytest.ini tests/ha_integration   # needs HA venv
bandit -c pyproject.toml -r bridge receiver custom_components
mkdocs build --strict
scripts/addon_smoke.sh                  # in home-assistant.yml, both arches
```

Paths marked *(proposed)* do not exist yet; unmarked paths were verified.

| PR | Title | Size | Priority |
| --- | --- | --- | --- |
| PR-01 | Platform contracts v1 and programme ADRs | M | P0 |
| PR-02 | Device registry and session supervisor | L | P0 |
| PR-03 | Capability registry, command dispatcher and Biscuit reference adapter | L | P0 |
| PR-04 | Live observation persistence through the receiver | L | P0 |
| PR-05 | Serial transport and ESP32 Marauder adapter | L | P1 |
| PR-06 | GhostESP serial adapter (conditional) | M | P2 |
| PR-07 | Static survey engine | L | P1 |
| PR-08 | Interchange formats: WiGLE 1.6 and GeoJSON export, import provenance | S–M | P1 |
| PR-09 | Location sources: HA home zone and device GNSS | M | P2 |
| PR-10 | Home Assistant entities for managed devices | M | P1 |
| PR-11 | App control views for managed devices and surveys | L | P1 |
| PR-12 | Resilience, backup consistency and production hardening | L | P1 |
| PR-13 | Further firmware adapters (Bruce, Evil-M5, Piglet, M5PORKCHOP) — spike-gated | L (per-WP) | P3 |

---

## PR-01: Platform contracts v1 and programme ADRs

1. **Objective.** Land the shared interface contracts as tested, pure Python
   types plus JSON Schemas, and the proposed ADRs P01–P16 as accepted records,
   so every later PR builds against one frozen definition.
2. **Rationale.** Five downstream PRs consume the same device id, capability
   ids, envelope, live observation and error codes. Defining them once,
   ahead of the code that uses them, is the interface-freeze strategy
   (08-interface-contracts). Distinct because it changes no runtime behaviour
   and can be reviewed purely as design.
3. **Existing implementation.** `receiver/wardrive_receiver/models.py`
   (`CanonicalObservation`), `bridge/biscuit_bridge/parser.py` (frame types),
   `catalogue.py` (`CommandSpec`, `ParamSpec` [B0]), `docs/architecture/decisions/`,
   `scripts/adr.py`.
4. **Scope.** `platform/ids.py`, `capabilities.py`, `envelope.py`,
   `observation.py`, `errors.py`, `adapter.py` (Protocol only); JSON Schemas
   generated from the dataclasses; schema-drift test; mapping tests from
   every existing parser frame type to `LiveObservation`/`Envelope`; ADR files
   0017–0032 (numbering by `scripts/adr.py`); this planning package landed under
   `docs/architecture/unified-recon-integration/` as part of this PR (owner
   decision D7, 2026-12-16).
5. **Out of scope.** Any runtime wiring; registry persistence (PR-02);
   adapters (PR-03+).
6. **Files.** New *(proposed)*: `bridge/biscuit_bridge/platform/__init__.py`,
   `ids.py`, `capabilities.py`, `envelope.py`, `observation.py`, `errors.py`,
   `adapter.py`; `docs/contracts/envelope.v1.schema.json`,
   `live-observation.v1.schema.json`, `live-batch.v1.schema.json`,
   `capabilities.v1.json`; `scripts/export_schemas.py`;
   `bridge/tests/test_platform_contracts.py`, `test_platform_schema_drift.py`;
   ADR files. Modified: `docs/architecture/decisions/README.md` (generated),
   `mkdocs.yml` (nav), `pyproject.toml` (coverage `source` includes
   `platform/`). Config/build: none.
7. **Technical plan.** Frozen dataclasses with `slots=True`; validation
   functions returning stable error codes (no exceptions leaking messages);
   `CapabilityId` as a closed registry (tuple of `CapabilitySpec(id, class,
   params, description)`); `DeviceId.new()` uses `secrets`; schemas generated
   deterministically (sorted keys) and committed; CI fails on drift like
   `test_core_sync.py`. Logging: none (pure).
8. **Dependencies.** Prerequisites: none (B0 not required except `ParamSpec`
   from GitHub #82 — merged before alpha.6). Downstream: PR-02, PR-03, PR-04,
   PR-05, PR-07, PR-10. ADRs: all P-series. External: none.
9. **Data and migration.** None. No `/data`, option or topic change.
10. **Security.** Contracts define the validation boundary for untrusted
    device data: max lengths, allowed characters for ids, `raw` cap 512 B,
    numeric ranges (RSSI −127..20, channel 1..233, lat/lon ranges). Device ids
    from `secrets`.
11. **Testing.** Unit: round-trip, invalid input per field, id entropy/format,
    schema drift. Regression: none affected (no runtime change). Fuzz:
    Hypothesis on validators. Commands: T-std.
12. **Acceptance criteria.** (a) Every frame type in `parser.py` maps to a
    valid `LiveObservation` or `Envelope` in a test; (b) committed schemas
    equal generated schemas; (c) coverage of `platform/` ≥ 95 %; (d) ADR
    index regenerated and `docs.yml` ADR validation green; (e) zero runtime
    import of `platform/` from existing modules.
13. **Documentation.** ADRs; `docs/contracts/README.md` *(proposed)* explaining
    versioning; `docs/architecture.md` §1 link to the target architecture.
14. **Risks.** Freezing too early (mitigation: only fields with a consumer in
    PR-02..05 are frozen; others marked `provisional` in schema `$comment`).
15. **Merge requirements.** All required checks green; owner accepts ADRs
    (they are decisions); D1–D7 answered 2026-12-16 (16-final-recommendations).
16. **Complexity.** M. Uncertainty low; rises if owner decisions change ADR
    scope.
17. **Definition of done.** ☐ contracts + schemas + drift test ☐ mapping tests
    ☐ ADRs accepted and indexed ☐ docs nav ☐ no runtime change (diff review)
    ☐ CHANGELOG "Internal" entry.

---

## PR-02: Device registry and session supervisor

1. **Objective.** Replace the single-connection model in `runner.py` with a
   persistent device registry and a supervisor of N device sessions, where the
   existing Biscuit BLE connection is session type `ble/biscuit` with
   unchanged behaviour.
2. **Rationale.** `runner.py` is the architectural bottleneck (01 §5.1). No
   second device type can be added while one object owns the connection,
   scan state, counts and time sync. Distinct from PR-03 so the refactor is
   provably behaviour-preserving before any adapter abstraction changes
   command handling.
3. **Existing implementation.** `runner.py` (`Runner`, `_discovery_loop`,
   `_command_loop`, `_execute`, `state_snapshot`), `ble_transport.py`,
   `uart_reader.py`, `webui.py`/`webui_app/server.py` (consume
   `state_snapshot`), `mqtt_publisher.py` (devices/connected/scan topics).
4. **Scope.** `platform/registry.py` (load/save `/data/devices.json` v1,
   atomic); `platform/sessions.py` (state machine of 04 §5.9, back-off with
   jitter 1–60 s, budgets of ADR-P04); `transports/base.py`; `transports/ble.py`
   wrapping `BiscuitBleClient`; `transports/uart_tap.py` wrapping
   `UartReader`; `platform/bus.py`; `Runner` reduced to composition: it keeps
   its public methods (`submit_command`, `state_snapshot`,
   `enqueue_threadsafe`) and their outputs; overview API gains an additive
   `sessions[]` array (ids, adapter, transport kind, state, counters; no
   locator).
5. **Out of scope.** Serial transport (PR-05), capability/dispatcher (PR-03),
   MQTT per-device topics (PR-10), UI (PR-11). The BLE Biscuit stays limited
   to one connection (Biscuit one-central rule + existing UX).
6. **Files.** New *(proposed)*: `bridge/biscuit_bridge/platform/registry.py`,
   `platform/sessions.py`, `platform/bus.py`, `transports/__init__.py`,
   `transports/base.py`, `transports/ble.py`, `transports/uart_tap.py`;
   tests `bridge/tests/test_registry.py`, `test_sessions.py`,
   `test_bus.py`, `test_runner_compat.py`. Modified: `runner.py` (major),
   `__main__.py`, `webui_app/server.py` (overview projection),
   `docs/architecture.md`, `docs/testing.md`. Refactoring: `runner.py` split.
   Config: none.
7. **Technical plan.** Registry: `{"version":1,"devices":[{device_id, label,
   adapter, endpoint{transport, locator, usb?}, created_at, enabled}]}`;
   unknown version → read-only mode + finding `REG-01`; corrupt file → moved
   to `devices.json.corrupt-<ts>` + empty registry + finding `REG-02` (never
   silently overwritten). The BLE Biscuit is **not** written to the registry
   in this PR (the current connect-by-address UX is preserved); it runs as an
   ephemeral session. Supervisor: one `asyncio.TaskGroup` per session;
   exceptions logged with device id only; session restart with back-off.
   Bus: per-sink `asyncio.Queue(maxsize)` with drop counter. Logging: one
   structured line per state transition (`session device=<id> from=… to=…
   reason=<code>`).
8. **Dependencies.** Prerequisite: PR-01, B0. Downstream: PR-03, PR-05,
   PR-10, PR-11. ADRs: P02, P04. Blocker: none.
9. **Data and migration.** New file `/data/devices.json` created on first
   write only. No option change. Downgrade: older versions ignore the file.
10. **Security.** Registry under `umask 077`; locator never logged at INFO;
    budgets prevent a flooding peer from starving the loop (DoS).
11. **Testing.** Unit: registry atomicity (kill between write and rename),
    version handling, corruption path; session state machine with a fake
    transport (time controlled); budget enforcement; bus back-pressure.
    Regression: RP-01, RP-05, RP-13, RP-14 unchanged;
    `test_runner_compat.py` replays the existing runner tests' scenarios
    through the new composition and asserts identical MQTT publishes
    (recorded publish list snapshot). Integration: broker tests
    (`test_mqtt_broker.py`) green. Image smoke unchanged. Commands: T-std.
12. **Acceptance.** (a) Existing bridge suite passes unmodified except
    imports; (b) MQTT publish snapshot identical for connect → scan → data →
    disconnect scenario; (c) a fake session raising on every line is marked
    `degraded`→`lost` within budget and the BLE session keeps publishing;
    (d) a fake peer at 10,000 lines/s leaves UI `/app/api/overview` p95 latency
    < 100 ms on CI hardware; (e) `runner.py` < 250 lines.
13. **Documentation.** `docs/architecture.md` (sessions), `docs/testing.md`
    rows, CHANGELOG.
14. **Risks.** Behavioural drift in the BLE path (mitigation: publish
    snapshot, owner HIL on a real Biscuit before merge); conflicts with
    in-flight work touching `runner.py` (mitigation: start from B0, short-lived
    branch, announce lane).
15. **Merge.** Required checks; owner HIL check RP-01 on hardware recorded in
    the PR; no open conflict with another lane's `runner.py` change.
16. **Complexity.** L. Increases if `runner.py` gains features in B0 beyond
    those inspected.
17. **DoD.** ☐ registry + sessions + bus + transports ☐ runner composition
    ☐ compat snapshot ☐ budgets tested ☐ HIL note ☐ docs.

---

## PR-03: Capability registry, command dispatcher and Biscuit reference adapter

1. **Objective.** Route every command through one dispatcher that resolves
   capability ids or catalogue keys, applies the existing interlocks, rate
   limits, timeouts and audit, and reaches the device through an adapter —
   with the Biscuit as the reference adapter.
2. **Rationale.** New adapters need a common command path; the Biscuit path
   must be shown byte-identical first.
3. **Existing.** `catalogue.py`, `commands.py` (`plan`, `CommandPlan`,
   interlocks), `runner._execute`, `runner._refused_over_mqtt`,
   `webui_app/server.py` command routes, [B0] `ha_devices.py`.
4. **Scope.** `platform/dispatcher.py`, `adapters/biscuit.py`
   (`identify` from DIS/`STATUS:`; `declared_capabilities` from catalogue;
   `encode` = `build_cmd`; `decode` = `parse_line` → envelopes), capability
   mapping table for Biscuit; correlation ids on `cmd/result`; per-device
   token bucket (default 2 commands/s, burst 4) and single in-flight; command
   timeout (default 5 s for write; ack optional per capability).
5. **Out of scope.** New firmware; MQTT per-device topics; UI changes beyond
   using the dispatcher.
6. **Files.** New *(proposed)*: `platform/dispatcher.py`, `adapters/__init__.py`,
   `adapters/biscuit.py`, tests `test_dispatcher.py`,
   `test_adapter_biscuit.py`, `test_command_golden.py` (+ fixture
   `bridge/tests/fixtures/biscuit_frames.v1.json`). Modified: `runner.py`,
   `webui_app/server.py` (local command route → dispatcher),
   `mqtt_publisher.py` (`cmd/result` gains optional `correlation_id`; additive).
   Not modified: `catalogue.py`, `commands.py` (vendored core stays untouched,
   RP-08).
7. **Technical plan.** Dispatcher input `CommandRequest(device_id, target:
   CapabilityId | CatalogueKey, args: str|dict, confirm: str, origin: ui|mqtt|ha,
   correlation_id)`; order: existence → state → offered → MQTT-origin class
   rule → adapter validation (Biscuit: `plan()`, which keeps the
   terms→switch→confirm order from #82) → rate limit → encode → write →
   audit → result. Errors from `platform/errors.py`. Audit: existing audit log
   format extended with `device_id` and `correlation_id`.
8. **Dependencies.** PR-01, PR-02. Downstream PR-05, PR-06, PR-10, PR-11.
   ADRs P03, P05.
9. **Migration.** `cmd/result` payload additive field; legacy consumers
   unaffected. Audit log lines gain fields (append-only file; readers tolerant).
10. **Security.** Single enforcement point for interlocks remains
    `commands.plan`; dispatcher adds rate limiting (abuse via MQTT flood) and
    keeps attack refusal over MQTT. Interlock matrix test across origins.
11. **Testing.** Golden: all catalogue keys × representative args → identical
    frames vs `build_cmd` at B0. Interlock matrix: {ui, mqtt, ha} × {passive,
    audited, attack} × {terms, switch, confirm} states. Rate limit and
    timeout with a fake transport. Regression RP-02, RP-03, RP-04.
12. **Acceptance.** (a) 100 % of catalogue keys golden-equal; (b) interlock
    matrix all expected outcomes, each attack attempt audited exactly once;
    (c) attack over MQTT refused with `attack_not_accepted_over_mqtt` (string
    unchanged); (d) 50 commands/s flood from MQTT results in ≤ 2/s reaching
    the transport and a `rate_limited` result for the rest.
13. **Docs.** `docs/command-catalogue.md` (capability ids column),
    `docs/mqtt-topics.md` (`correlation_id`).
14. **Risks.** Double-gating or gate bypass during refactor (mitigation:
    interlock matrix written first, must pass before and after).
15. **Merge.** Checks; reviewer confirms `commands.py`/`catalogue.py`
    unchanged in diff.
16. **Complexity.** L (logic M, but high-consequence).
17. **DoD.** ☐ dispatcher ☐ Biscuit adapter ☐ golden + matrix ☐ docs.

---

## PR-04: Live observation persistence through the receiver

1. **Objective.** Optionally persist live observations from every session
   into the receiver's store, through the admin socket, with the same
   archive-then-index, retention and quarantine guarantees as uploads.
2. **Rationale.** Today live scans vanish after MQTT; the data views [B0],
   exports and surveys can only show uploads. Independent of PR-02/03
   (consumes the existing `_on_line` output or the bus when present).
3. **Existing.** `runner._on_line`, `identity.pseudonymise`,
   `receiver/wardrive_receiver/service/admin.py`, `receiver.py` (`accept`),
   `archive.py`, `database.py` (v9), `addon/receiver.sh`, `addon/run.sh`,
   `addon/config.yaml`.
4. **Scope.** Receiver: `service/live.py` route `POST /v1/live/batch`
   (validate `live-batch.v1`, ≤1 MiB, ≤500 records), archive as
   `payload.jsonl` with `metadata.json{kind:"live", device_id, adapter,
   firmware}`, index via a `live-v1` extractor in `parser.py`; schema v10.
   Bridge: `live_sink.py` (batching, bounded 10k buffer, drop-oldest counter,
   back-off when socket absent). Add-on: option `persist_live_observations`
   (bool, default `false`); `receiver.sh` starts the service when either flag
   is on and starts the listener only when `receiver_enabled`.
5. **Out of scope.** Survey association (PR-07); new exports (PR-08).
6. **Files.** New *(proposed)*: `receiver/wardrive_receiver/service/live.py`,
   `bridge/biscuit_bridge/live_sink.py`, tests
   `receiver/tests/test_service_live.py`, `bridge/tests/test_live_sink.py`,
   contract test `receiver/tests/test_live_contract.py`. Modified:
   `receiver/.../parser.py` (live-v1 extractor), `database.py` (v10
   migration), `service/settings.py` (`[ingest] listener_enabled`),
   `service/server.py`, `addon/config.yaml`, `addon/run.sh`,
   `addon/receiver.sh`, `addon/translations/en.yaml`, `addon/README.md`,
   `bridge/biscuit_bridge/config.py`, `runner.py`.
7. **Technical plan.** Batch flush on 500 records or 5 s; receiver answers
   `{accepted, upload_id}`; idempotency via batch id (`idempotent_upload_id`
   exists). Time: each record carries `rx_ts` (bridge UTC) and optional
   `dev_ts`; receiver stores `timestamp = dev_ts if within ±300 s of rx_ts
   else rx_ts` and records `clock_skew_s`. Findings: `STO-01` receiver
   unavailable, `STO-02` buffer overflow (count), `STO-03` batch refused
   (code).
8. **Dependencies.** PR-01. Parallel with PR-02/PR-03. Downstream PR-07,
   PR-09, PR-12. ADRs P08, P09, P11.
9. **Data/migration.** DB v9→v10: `ALTER TABLE uploads ADD COLUMN kind TEXT
   NOT NULL DEFAULT 'upload'`, plus `source_device_id`, `adapter`, `firmware`
   (nullable); index `idx_upload_kind_device`. Resumable via
   `migration_state`. Options: new key with default; existing installs see no
   change. **Downgrade hazard (verified in `database.py` ~L1067–1100):** the
   current receiver does not refuse a newer schema; it rewrites
   `meta.schema_version` to 9 with `INSERT OR REPLACE`. A downgraded app
   would run on a v10 file and mark it v9, and the next upgrade would re-run
   the v10 step. So (1) every v10 step checks for the column before
   `ALTER TABLE` (idempotent), and (2) this PR adds a guard that refuses to
   open a DB whose `schema_version` is higher than the code's (finding
   `STO-05`), protecting every later downgrade. *Part (2) is done, ahead of
   this PR, for the index and the receiver's three state files: the receiver
   starts and says what is wrong instead of ending, and changes nothing
   ([details](../../../receiver/README.md#data-from-a-newer-release)). The new
   version raises `DB_SCHEMA_VERSION`, nothing else.* Downgrade to alpha.6 itself
   stays "restore the pre-upgrade backup" (documented).
10. **Security.** Admin socket only; the ingest port 404s `/v1/live/*`
    (test). Identifiers minimised in the bridge before sending. Storage
    growth bounded by retention and archive limit (existing).
11. **Testing.** Receiver: validation per field, size caps, idempotent replay,
    rollback on index failure, retention deletes live batches, migration
    v9→v10 on a populated fixture and resume after interruption. Bridge:
    batching, overflow, back-off, shutdown flush. Contract: bridge sink against
    real receiver on a Unix socket. Image smoke: enable option, run a fake
    Biscuit line source, assert rows. Commands: T-std.
12. **Acceptance.** (a) With option off, behaviour and file tree identical to
    B0 (snapshot of `/data` after smoke); (b) on: 10,000 observations
    produce 10,000 rows within 15 s on CI amd64; (c) receiver killed for 30 s
    during a 100 obs/s stream: no crash, `STO-01` shown, rows after recovery
    = sent − dropped counter, no duplicates; (d) retention deletes live
    batches older than N days; (e) `/v1/live/*` unreachable on 8443.
13. **Docs.** `addon/README.md` option, `receiver/README.md`,
    `docs/legal-compliance.md` (live persistence is new personal data
    processing; off by default), `docs/testing.md`.
14. **Risks.** SD-card wear (mitigation: batching, measure write rate in
    PR-12); option semantics confusion (mitigation: README matrix of the two
    flags).
15. **Merge.** Checks; owner decision D2 (default off) recorded.
16. **Complexity.** L. Increases if downgrade compatibility must be built.
17. **DoD.** ☐ route ☐ sink ☐ v10 migration ☐ option + launcher ☐ tests
    ☐ docs ☐ legal note.

---

## PR-05: Serial transport and ESP32 Marauder adapter

1. **Objective.** First new device family end to end: an operator binds a
   USB serial port to the Marauder adapter, the app identifies the firmware,
   offers passive capabilities, runs scans and receives observations.
2. **Rationale.** Proves the transport/adapter/capability design on real
   non-Biscuit hardware; combined with the transport because a transport with
   no adapter is not a testable user increment.
3. **Existing.** `uart_reader.py` (pyserial read loop), `stream.LineAssembler`,
   `addon/config.yaml` (`uart:` commented), `onboarding.py` (claim pattern).
4. **Scope.** `transports/serial.py` (exclusive open, write with timeout,
   thread reader, ENODEV/EIO handling, by-id watch by polling `/dev/serial/by-id`
   every 2 s); port enumerator (`/dev/serial/by-id`, `/dev/serial/by-path`,
   VID/PID/serial from sysfs `/sys/class/tty/*/device/..`); manifest
   `uart: true`, `udev: true`; `adapters/marauder.py`: identify via `info`
   and `protocolinfo --machine <tx>` when available (`@MARAUDER:` framing,
   protocol 1), declared capabilities per version range. **Two work packages,
   reviewed and mergeable in order (owner D1 = map attacks behind interlocks):**
   WP-A **passive** — `scanall`, `scansta`, `sniffbeacon`, `sniffprobe`,
   `sniffbt`/`btwardrive` (mapped to the `bt.classic.scan` capability, owner D4,
   ADR-P16), `stopscan`, `gpsdata`, `info`, `list -a|-s` (read-only); decoders;
   registry entries; minimal API `GET /app/api/control/ports`,
   `POST /app/api/control/managed` (add), `DELETE …/managed/{id}`,
   `POST …/managed/{id}/command` (via dispatcher). WP-B **intrusive** —
   `attack -t deauth|beacon|probe|rickroll|badmsg|sae|csa`, `evilportal`,
   `karma`, `blespam`, `join`, mapped as capability class `intrusive`, each a
   curated catalogue entry with an argument allow-list, gated by the three
   interlocks, audited, refused over MQTT. WP-B lands only after WP-A is proven
   and carries its own intrusive-verb transcripts and interlock-matrix test.
5. **Out of scope.** Rich UI (PR-11; this PR exposes the API and a minimal
   list in the Devices view), GNSS as a location source (PR-09), SD file
   fetch (`sdstream`) (later). Intrusive verbs are **in** scope (WP-B) but may
   be split into a follow-on PR-05c if WP-A review is already large.
6. **Files.** New *(proposed)*: `transports/serial.py`, `platform/ports.py`,
   `adapters/marauder.py`, `bridge/tests/transcripts/marauder/<version>/*.log`,
   tests `test_serial_transport.py` (PTY), `test_ports.py` (fake sysfs tree),
   `test_adapter_marauder.py`, `test_adapter_marauder_fuzz.py`. Modified:
   `addon/config.yaml`, `addon/README.md`, `scripts/addon_smoke.sh` (PTY
   device), `webui_app/server.py`, `webui_app/static/*` (minimal list),
   `bridge/tests/test_addon_packaging.py` (manifest keys), `docs/security.md`
   (trust boundary row), `docs/architecture.md`.
7. **Technical plan.** Identification never writes before the port is bound;
   first write is `info` (read-only). Version parsing tolerant
   (`v1.21.2`-style); unknown version → declared = intersection of known-safe
   verbs present in `help` output. Decode: line classifier per active scan
   mode; unknown lines counted not logged verbatim (privacy). Findings:
   `SER-01` port vanished, `SER-02` busy/exclusive lock failed, `SER-03`
   permission denied, `SER-04` identify failed / not Marauder, `SER-05`
   firmware older than minimum.
8. **Dependencies.** PR-02, PR-03 (PR-04 optional for persistence). External:
   **spike S1** (owner captures Marauder transcripts on C5 and ESP32 boards,
   incl. CYD/CH340), **spike S2** (confirm `/dev/serial/by-id` visible in the
   container with `uart`+`udev` on HAOS 17.x/current). ADRs P04, P05, P06, P13.
9. **Migration.** Manifest change (new privileges) → users see changed
   permissions on update; no data migration.
10. **Security.** Container gains tty access (ADR-P06 controls); exclusive
    lock; never touches unbound ports; frames composed only from allow-listed
    verbs + validated args; transcripts redacted before commit (Gitleaks + a
    test that rejects MAC-like strings outside the synthetic range
    `02:00:00:*`). WP-B intrusive verbs are absent from `offered` until the
    three interlocks pass, never reachable over MQTT, and audited — the same
    posture as the Biscuit catalogue (ADR-0005, ADR-P05). Default device
    posture is passive (`attacks_enabled` off per device).
11. **Testing.** PTY transport tests (open, exclusive conflict, unplug =
    close of master, write timeout); fake sysfs enumeration incl. no-serial
    CH340 duplicates; decoder corpus tests; Hypothesis fuzz on decoder;
    dispatcher refusal of any non-mapped verb; image smoke with `socat`-free
    PTY (Python helper) mapped as `/dev/ttyACM0`. **WP-B:** interlock matrix
    for every intrusive verb across {ui, mqtt} origins (attack over MQTT
    refused and audited; attack from UI refused+audited until all three
    interlocks pass), and a property test that no intrusive frame is produced
    while any interlock is open. HIL (manual, recorded): Marauder v8/Mini (C5)
    and one ESP32 board, identify + scanall + stop + unplug/replug; WP-B HIL
    (deauth against the operator's own test AP only, in an authorised,
    RF-isolated setting) is optional and recorded, never run in CI.
12. **Acceptance.** (a) All corpus lines decode or are classified unknown with
    zero exceptions; (b) port bound to another process → `SER-02`, nothing
    written; (c) unplug → `waiting_for_device` within 3 s, replug → `ready`
    within 10 s without operator action; (d) WP-A: no frame outside the
    allow-list can be produced (property test); WP-B: no intrusive frame while
    any interlock is open, and intrusive over MQTT refused+audited; (e) HIL
    record attached for two boards; (f) security rating unchanged (manifest
    diff reviewed against `rating_security`).
13. **Docs.** `addon/README.md` (serial devices, Zigbee coexistence warning),
    `docs/security.md`, `docs/command-catalogue.md` (Marauder intrusive verbs
    + gating, WP-B), `docs/legal-compliance.md` (authorised-testing posture
    covers the new adapter's attacks), new `docs/devices/marauder.md`
    *(proposed)*.
14. **Risks.** Marauder output drift between versions (R-03); by-id collisions
    (R-07); HAOS mapping differences (R-05); legal exposure of mapped attacks
    (R-23, now active).
15. **Merge.** Checks; S1 and S2 evidence linked; owner D3 (manifest
    privileges) approved. WP-B additionally: interlock matrix green and the
    legal-compliance note reviewed.
16. **Complexity.** L (WP-A), +M (WP-B). Increases with the number of firmware
    versions to support; cap v1 support to versions in the corpus.
17. **DoD.** ☐ transport ☐ enumerator ☐ adapter WP-A ☐ corpus ☐ API ☐ smoke
    ☐ HIL ☐ docs ☐ WP-B intrusive catalogue + interlock matrix + audit
    ☐ legal note.

---

## PR-06: GhostESP serial adapter (conditional)

1. **Objective.** Second serial firmware: passive capabilities (BLE device
   detection, wardrive streaming if `wdstream` output is machine-parsable)
   plus the intrusive verbs behind the three interlocks (owner D1), mirroring
   PR-05's WP-A/WP-B split.
2. **Rationale.** Validates that the adapter contract generalises beyond one
   CLI. Conditional: proceeds only after spike S3 (transcripts from GhostESP
   v2.2.x on C5 and one S3 board) shows stable, parseable output.
3. **Existing.** PR-05 transport/enumerator/dispatcher.
4. **Scope.** `adapters/ghostesp.py`; identify (version banner/`info`
   equivalent — **to confirm from S3**); WP-A passive verbs (Wi-Fi scan, BLE
   scan, `bledetect`, `gpsinfo`, `wdstream` if confirmed); WP-B intrusive
   verbs (deauth/evil-portal/beacon/BLE-spam as GhostESP exposes them),
   gated, audited, MQTT-refused; corpus (passive and intrusive); docs.
5. **Out of scope.** WebUI/HTTP transport, GhostLink, OTA.
6. **Files.** New *(proposed)*: `adapters/ghostesp.py`,
   `bridge/tests/transcripts/ghostesp/<version>/*.log`, tests. Modified:
   adapter registry list, docs.
7. **Plan.** As PR-05; command names and output grammar sourced from
   `main/core/commandline.c` at a pinned commit recorded in the adapter
   header.
8. **Dependencies.** PR-05; spike S3. ADR P05, P13.
9. **Migration.** None.
10. **Security.** As PR-05; GPL-3.0 firmware is an external device, no code
    is copied (adapter is clean-room from documented commands).
11. **Testing.** As PR-05; HIL on two boards.
12. **Acceptance.** As PR-05 (a)–(e) for GhostESP.
13. **Docs.** `docs/devices/ghostesp.md` *(proposed)*.
14. **Risks.** Pre-release churn (v2.2.x-pre); mitigate by supporting tagged
    releases only.
15. **Merge.** S3 evidence; checks.
16. **Complexity.** M; becomes L if `wdstream` needs a binary framing.
17. **DoD.** ☐ adapter ☐ corpus ☐ HIL ☐ docs.

---

## PR-07: Static survey engine

1. **Objective.** Fixed-location survey sessions that group observations from
   several devices (live and uploaded), survive restarts, deduplicate, and
   feed views and exports.
2. **Rationale.** Core new capability of the research; belongs in the receiver
   (owner of normalisation and storage).
3. **Existing.** `database.py` (`device_key`, first-seen index S2, map
   sessions `map_sessions_sync`), [B0] data views, saved searches.
4. **Scope.** `surveys.py` (pure: lifecycle, association rules, dedup key
   `(survey_id, technology, device_key, channel)`), schema v11 tables
   `surveys`, `survey_members`, `survey_gaps`, `survey_aggregates`; admin
   routes `/v1/surveys` (create, start, pause, resume, stop, delete, list,
   get); association at index time for live batches (`source_device_id` ∈
   members and `rx_ts` within an active interval) and by explicit operator
   attach for uploads; fixed location applied to rows without coordinates
   (`location_source='survey_fixed'`); bridge projection
   `/app/api/data/surveys/*` + audit; minimal survey list/detail view in
   `data.js`.
5. **Out of scope.** HA zone/GNSS (PR-09), HA switch entity (PR-10), rich
   control UI (PR-11).
6. **Files.** New *(proposed)*: `receiver/wardrive_receiver/surveys.py`,
   `service/surveys.py`, `bridge/biscuit_bridge/receiver_surveys.py`, tests
   `receiver/tests/test_surveys.py`, `test_service_surveys.py`,
   `bridge/tests/test_receiver_surveys.py`. Modified: `database.py` (v11),
   `service/admin.py` (routes), `webui_app/server.py`, `static/data.js`,
   `exports.py` (filter by survey), docs.
7. **Plan.** Restart: on start, every `active` survey gets a `survey_gaps` row
   `[last_write, now]`; aggregates updated in the same transaction as row
   insert; dedup produces aggregates (first/last seen, count, best RSSI,
   channel set), raw rows kept subject to retention.
8. **Dependencies.** PR-04 (live rows with device ids), PR-01. PR-02 for
   device ids in membership. ADR P11.
9. **Migration.** v10→v11 additive tables; no rewrite of existing rows.
10. **Security.** Survey names are operator text (length/charset caps, never
    rendered as HTML — existing safe DOM); location precision per ADR-P11;
    audit for create/stop/delete/export.
11. **Testing.** Pure lifecycle property tests; association edge cases
    (boundaries, overlapping surveys → a device can be in one active survey
    at a time); restart gap; dedup determinism; retention. Performance:
    aggregate update ≤ 1 ms/row median at 100k rows on CI.
12. **Acceptance.** (a) A survey resumes after app restart with a gap marker
    and zero duplicate aggregate rows; (b) two devices in one survey produce
    one aggregate per (device_key, channel); (c) deleting a survey removes its
    aggregates and membership, and rows per retention rule; (d) exports filter
    by survey.
13. **Docs.** `receiver/README.md`, `docs/unified-ui.md`, user guide
    `docs/surveys.md` *(proposed)*.
14. **Risks.** Aggregation write amplification (R-11); semantic confusion
    between "map sessions" and surveys (mitigation: glossary, UI naming).
15. **Merge.** Checks; migration tested on a copy of a real alpha DB (owner,
    optional).
16. **Complexity.** L.
17. **DoD.** ☐ engine ☐ v11 ☐ routes ☐ projection ☐ minimal view ☐ tests
    ☐ docs.

---

## PR-08: Interchange formats — WiGLE 1.6 and GeoJSON export, import provenance

*Status, December 2026: the two formats are built, not quite as planned here
([ADR-0044](../decisions/0044-an-export-says-what-it-is-and-can-be-read-again.md)): WiGLE's
CSV is an evidence export, and names that a spreadsheet would run are left out of it. What
WiGLE's first line says of the program is not kept on import yet.*

1. **Objective.** Export observations (or a survey) as WiGLE CSV 1.6 and
   GeoJSON; capture `appRelease`/`model`/`device` from WiGLE pre-headers on
   import; fixture corpus for Marauder/GhostESP/Piglet/Biscuit WiGLE files.
2. **Rationale.** Smallest useful increment, independent of the device work;
   gives Piglet/Evil-M5 users a supported path today.
3. **Existing.** `exports.py` (`serialise_export` json/csv/kml),
   `security.apply_export_privacy`, `parser.extract_csv_records`,
   [B0] export UI with privacy profiles (#87).
4. **Scope.** `fmt in {"wigle","geojson"}`; pre-header writer with
   `appRelease=TheCookieJar <version>`; GeoJSON FeatureCollection
   (RFC 7946, WGS84, coordinates `[lon, lat(, alt)]`); provenance capture into
   `uploads.source_metadata_json` for CSV.
5. **Out of scope.** WiGLE upload to the internet (deliberately none).
6. **Files.** Modified: `receiver/wardrive_receiver/exports.py`, `parser.py`,
   [B0] export route/UI enum; tests `receiver/tests/test_exports_wigle.py`,
   `test_import_provenance.py`; fixtures
   `receiver/tests/fixtures/wigle/*.csv` *(proposed, synthetic identifiers)*.
7. **Plan.** Column mapping from `CanonicalObservation`; `Type` WIFI/BLE/…;
   RFC 4180 escaping; share-safe transforms applied before serialisation
   (existing order).
8. **Dependencies.** None beyond B0 (#87 export UI). Downstream: PR-07 adds
   survey filter. Can start immediately after #87 merges.
9. **Migration.** None.
10. **Security.** CSV injection: the existing `exports._value` already
    neutralises cells starting with `= + - @ \t \r \n` (verified); the WiGLE
    writer must route every cell through it. Exports audited (existing).
11. **Testing.** Round-trip: export WiGLE → re-import → same rows (modulo
    privacy transform); GeoJSON validated against RFC 7946 rules in test;
    provenance captured.
12. **Acceptance.** (a) Exported file accepted by the receiver's own parser;
    (b) header line matches the WiGLE 1.6 specification text (checked against
    the spec page, cited in the PR — blocker R-20); (c) CSV-injection test.
13. **Docs.** `receiver/README.md` exports.
14. **Risks.** Spec mismatch (verify spec in PR).
15. **Merge.** Checks.
16. **Complexity.** S–M.
17. **DoD.** ☐ formats ☐ provenance ☐ fixtures ☐ tests ☐ docs.

---

## PR-09: Location sources — HA home zone and device GNSS

1. **Objective.** Offer the HA home location as the default fixed survey
   location (operator confirms), and accept GNSS fixes from devices that
   report them (Marauder `gpsdata`, GhostESP `gpsinfo` if verified) as
   per-observation location with provenance and accuracy.
2. **Rationale.** Removes manual coordinate entry; enables mobile collection
   with serial devices.
3. **Existing.** [B0] `homeassistant_api: true` and Core access (#84);
   PR-05 adapters.
4. **Scope.** Bridge reads `zone.home` (or `config` lat/lon) through the
   Supervisor Core proxy once on survey creation; adapter decoders emit
   `gps.position` envelopes; live observations take the latest fix ≤ 5 s old
   with `location_source='device_gnss'`, accuracy from HDOP if given; NMEA
   parsing for `$GPGGA/$GNGGA/$GPRMC` with checksum verification.
5. **Out of scope.** HA `device_tracker` following; external GNSS on host USB.
6. **Files.** New *(proposed)*: `platform/location.py`, `nmea.py`; tests.
   Modified: adapters, `live_sink.py`, survey create route, UI form.
7. **Plan.** Fix freshness window and accuracy thresholds configurable;
   invalid checksum lines dropped and counted.
8. **Dependencies.** PR-05, PR-07; #84 merged.
9. **Migration.** None (columns exist: latitude/longitude/altitude/accuracy;
   `location_source` added in v11).
10. **Security.** Location is personal data; HA home coordinates are read
    only on explicit operator action and never published over MQTT.
11. **Testing.** NMEA fuzz; freshness; HA API stand-in (as #84 tests do).
12. **Acceptance.** (a) Survey form pre-fills from HA with an explicit
    "use Home Assistant location" action; (b) stale fix never attached;
    (c) invalid NMEA never yields a coordinate.
13. **Docs.** surveys guide, legal-compliance (location).
14. **Risks.** Precision expectations; HA API availability (falls back to
    manual entry).
15. **Merge.** Checks.
16. **Complexity.** M.
17. **DoD.** ☐ HA location ☐ NMEA ☐ adapters wired ☐ tests ☐ docs.

---

## PR-10: Home Assistant entities for managed devices

1. **Objective.** Each managed device appears in HA as its own device (linked
   `via_device` to the node) with connectivity, firmware, transport, scan
   state, last-seen, observation counter, passive scan buttons and, when
   PR-07 is merged, a "survey active" switch.
2. **Rationale.** Dashboards and automations; keeps ADR-0011 (no integration
   change).
3. **Existing.** `mqtt_publisher.py` discovery, `receiver_entities.py`
   (second-device pattern, counts-only), `tests/ha_integration/test_mqtt_discovery.py`.
4. **Scope.** Discovery configs per device and entity; topic subtree
   (ADR-P07); retained state; removal; restatement on reconnect; MQTT command
   topic accepting passive capabilities only (ADR-0015 bounds generalised:
   no arguments, passive, not audited).
5. **Out of scope.** Integration changes; per-observation entities (never).
6. **Files.** New *(proposed)*: `bridge/biscuit_bridge/device_entities.py`;
   tests `bridge/tests/test_device_entities.py`,
   `tests/ha_integration/test_mqtt_discovery_devices.py`. Modified:
   `mqtt_publisher.py`, `docs/mqtt-topics.md`.
7. **Plan.** Unique ids `<node_id>_<device_id>_<entity>`; entity names
   translated keys; availability = bridge online AND session ready.
8. **Dependencies.** PR-02, PR-03; PR-07 optional (switch). ADR P01, P07.
9. **Migration.** Additive. Removing a device removes its entities (retained
   empty configs).
10. **Security.** No identifiers in names, ids or attributes; MQTT commands
    passive only; rate limited by dispatcher.
11. **Testing.** Unit discovery snapshot; real HA core test (existing harness)
    for create/update/remove; broker test for restatement.
12. **Acceptance.** (a) Add device → entities appear in a real HA core within
    one discovery cycle; (b) remove → entities gone; (c) legacy entity unique
    ids unchanged (RP-06); (d) attack key over a device `cmd` topic refused.
13. **Docs.** `docs/mqtt-topics.md`, `addon/README.md`.
14. **Risks.** Entity explosion (cap: ≤ 12 entities per device; observation
    data never as entities).
15. **Merge.** Checks incl. `home-assistant.yml`.
16. **Complexity.** M.
17. **DoD.** ☐ discovery ☐ commands ☐ removal ☐ tests ☐ docs.

---

## PR-11: App control views for managed devices and surveys

1. **Objective.** Operator UI to add/remove serial devices (port picker with
   by-id names and warnings), see identity and capability sets, run offered
   capabilities, and create/run/stop surveys with location.
2. **Rationale.** Unified UI stage 3 for the new device classes; one place to
   operate (ADR-0006/0011).
3. **Existing.** [B0] `webui_app/static/app.js` Devices view (#84),
   `ui.js`/`data.js` (#85), CSP/Trusted Types/safe DOM rules,
   `test_webui_unified.py` source guard.
4. **Scope.** Devices view: three sections (this host's Biscuit, Home
   Assistant Biscuits [B0], managed devices); add-device wizard (port →
   adapter → identify → confirm); capability buttons driven by `offered`; the
   gated attack area (shown only when the server reports a device armed,
   deliberate friction, two-step confirm sending `confirm=key`) reused for
   managed devices' intrusive verbs, exactly as the existing Biscuit attack
   surface (#84 pattern); survey views (create with HA location action,
   members, start/pause/stop, gaps, aggregates, export shortcut).
5. **Out of scope.** Map redesign. The attack area reuses the existing #84/#85
   gated-section component; it is wired to the new adapters, not rebuilt.
6. **Files.** New *(proposed)*: `webui_app/static/managed.js`,
   `surveys.js`; tests in `test_webui_unified.py`, a route-walk extension,
   Chromium smoke script under `bridge/tests/ui/` *(proposed)* if CI browser
   is adopted (else manual recorded check). Modified: `app.js`, `ui.js`,
   `server.py`, `docs/unified-ui.md`.
7. **Plan.** No new frontend dependency; ES modules; errors mapped through
   `ERRORS` in `ui.js`.
8. **Dependencies.** PR-03, PR-05, PR-07 (PR-09 optional). Coordinate with
   the lane that owns `#/control/*` [B0].
9. **Migration.** None.
10. **Security.** All routes behind admin check + cross-site guard; port
    names rendered as text; no raw console.
11. **Testing.** Server handler tests per route; source guard; route-walk;
    browser smoke (Playwright/Chromium is available in CI images? —
    **to decide**; today UI checks are manual rigs per project notes).
12. **Acceptance.** (a) Add, identify, scan, stop, remove a PTY-emulated
    Marauder through the UI against the real bridge in a test rig; (b) no CSP
    violation in console; (c) route-walk passes; (d) keyboard-only
    operation of the wizard (WCAG 2.2 AA spot check).
13. **Docs.** `docs/unified-ui.md`, quickstart.
14. **Risks.** UI lane conflicts (R-17).
15. **Merge.** Checks; recorded browser check.
16. **Complexity.** L.
17. **DoD.** ☐ views ☐ handlers ☐ guards ☐ checks ☐ docs.

---

## PR-12: Resilience, backup consistency and production hardening

1. **Objective.** Make the multi-device platform safe to run unattended:
   backup consistency, storage-exhaustion behaviour, chaos suite, performance
   budgets, diagnostics, and compliance documentation.
2. **Rationale.** Cross-cutting hardening is reviewed best once the moving
   parts exist; required before leaving alpha.
3. **Existing.** Retention/quarantine, diagnostics allow-lists, image smoke,
   `restore_archive_sync`, `docs/legal-compliance.md`, roadmap rows
   (AppArmor, data-subject rights — other lanes).
4. **Scope.** `backup_pre`/`backup_post` in `addon/config.yaml` calling a
   receiver CLI that checkpoints WAL and pauses writes (bounded 60 s);
   start-up `PRAGMA integrity_check` (quick_check for large DBs) with
   quarantine+rebuild path; disk-free floor (default 512 MiB) → stop live
   persistence, finding `STO-04`, keep uploads refused with 507 (*the backup hooks,
   the check at the start with the way to make the index anew, and the disk floor for
   uploads, 2 GiB, are done ahead of this PR:
   [ADR-0041](../decisions/0041-a-full-disk-a-damaged-index-and-a-backup.md)*); chaos tests
   (receiver kill, broker loss, USB unplug storm, HA restart stand-in, clock
   jump); performance test (sustained 500 obs/s from 4 sessions for 10 min on
   CI amd64: no unbounded memory, loop lag p99 < 250 ms); diagnostics: device
   registry summary (counts per adapter/transport/state, no locators);
   legal docs: DUAA 2025 / Information Commission references, live
   persistence and surveys in the DPIA template; coordinate AppArmor profile
   entries for serial.
5. **Out of scope.** Encryption at rest (speculative roadmap row), WORM
   ledger.
6. **Files.** Modified: `addon/config.yaml`, `receiver/.../service/cli.py`,
   `service/server.py`, `database.py`, `bridge/.../preflight.py` (findings
   registry), `scripts/addon_smoke.sh`, `docs/legal-compliance.md`,
   `docs/security.md`; new tests `receiver/tests/test_backup_hooks.py`,
   `bridge/tests/test_chaos_sessions.py`, `test_perf_budget.py` *(marked slow,
   nightly)*.
7. **Plan.** Backup hooks must never leave writes paused: post hook idempotent,
   pause auto-expires.
8. **Dependencies.** PR-04, PR-05, PR-07. AppArmor lane.
9. **Migration.** Manifest keys added; no data change.
10. **Security.** Availability and integrity controls; least privilege
    re-reviewed (manifest diff, rating).
11. **Testing.** As scope; backup/restore of a populated `/data` in the image
    smoke (tar of `/data` during writes → restore → integrity ok).
12. **Acceptance.** (a) 20 backups during 500 obs/s load restore with
    `integrity_check = ok`; (b) disk floor reached → persistence stops, UI and
    MQTT continue, finding shown, recovery automatic after space freed; (c)
    chaos suite green 10 consecutive nightly runs; (d) performance budget met.
13. **Docs.** Operations runbook `docs/operations.md` *(proposed)*: backup,
    restore, rebuild index, USB troubleshooting.
14. **Risks.** Supervisor hook semantics (verify `backup_pre`/`backup_post`
    behaviour on current Supervisor before relying on it — R-14).
15. **Merge.** Checks; nightly chaos evidence.
16. **Complexity.** L.
17. **DoD.** ☐ hooks ☐ integrity ☐ disk floor ☐ chaos ☐ perf ☐ docs.

---

## PR-13: Further firmware adapters (Bruce, Evil-M5, Piglet, M5PORKCHOP) — spike-gated

1. **Objective.** Admit every remaining firmware that exposes a usable machine
   interface as a managed adapter, so no device family is left import-only
   (owner decision D6, 2026-12-16). Delivered as **independent per-firmware work
   packages** (PR-13a Bruce, PR-13b Evil-M5, PR-13c Piglet, PR-13d M5PORKCHOP),
   each a separate GitHub PR, each mergeable alone.
2. **Rationale.** The owner rejected capability-based exclusion: "capability
   exists in other firmwares, an import-only design just hinders a certain
   subsection of devices." These firmwares differ from Marauder/GhostESP only
   in that their machine interface is **unverified today**, so they are gated
   behind a confirmation spike rather than excluded. Separated from PR-05/PR-06
   because each needs its own corpus, review and legal note, and because none
   can start until its spike passes.
3. **Existing.** The PR-05 serial transport, enumerator and dispatcher; the
   PR-03 capability/adapter contracts; the PR-08 import path (retained per
   firmware as an additional capability). The adapter `Protocol` (ADR-P01) and
   the transcript-corpus test architecture (ADR-P13) are reused unchanged.
4. **Scope (per WP).** `adapters/<firmware>.py` (pure module: `identify`,
   `declared_capabilities(version)`, `probe`, `encode`, `decode`); a redacted
   transcript corpus from real hardware; registry entry; WP-A passive verbs
   first; WP-B intrusive verbs (where the firmware offers them) mapped as class
   `intrusive` behind the three interlocks, audited, MQTT-refused (ADR-P05/P15);
   the **own-equipment attestation** surfaced before `attacks_enabled` can be
   armed (ADR-P15); per-adapter transport-safety additions (framing validation,
   control-character/length rejection, exclusive port lock); docs
   `docs/devices/<firmware>.md` and a `docs/legal-compliance.md` note.
5. **Out of scope.** Any adapter whose spike fails (stays import-only, PR-08);
   firmware flashing/OTA (ADR-P12); WebUI/HTTP or BLE-GATT control transports.
6. **Files (per WP).** New *(proposed)*: `adapters/<firmware>.py`,
   `bridge/tests/transcripts/<firmware>/<version>/*.log`,
   `test_adapter_<firmware>.py`, `test_adapter_<firmware>_fuzz.py`,
   `docs/devices/<firmware>.md`. Modified: adapter registry list,
   `docs/command-catalogue.md`, `docs/legal-compliance.md`,
   acceptance-ledger text (attestation, once, in PR-13a).
7. **Technical plan.** Clean-room from documented commands at a pinned upstream
   commit recorded in the adapter header (no firmware source copied; respects
   AGPL-3.0 for Bruce and the absence of a licence file for M5PORKCHOP — the
   adapter is our original code). Identification is read-only before any write;
   unknown version → declared capabilities = intersection of known-safe verbs
   present in the device's help/banner output.
8. **Dependencies.** PR-05 (transport), PR-03 (contracts), PR-08 (import).
   **Spike S4** per firmware: capture a stable machine-usable interface on real
   hardware and confirm a parseable output grammar; **licence review** for Bruce
   (AGPL-3.0) and an **owner licence/stability waiver (R-26)** for M5PORKCHOP.
   ADRs P05, P13, P15, P16. A WP does not start until its spike passes.
9. **Migration.** None beyond the one-time attestation ledger entry (PR-13a).
10. **Security.** Identical posture to PR-05: frames composed only from
    allow-listed, validated verbs; intrusive verbs absent from `offered` until
    all three interlocks pass and never over MQTT; transcripts redacted before
    commit (Gitleaks + synthetic-MAC test). M5PORKCHOP carries elevated risk
    (offensive-by-default, unstable) — its WP requires the owner waiver and a
    conservative declared-capability set.
11. **Testing.** Per PR-05/PR-06: decoder corpus, PTY transport, Hypothesis
    fuzz, dispatcher refusal of non-mapped verbs, and (WP-B) the interlock
    matrix across {ui, mqtt} origins. HIL manual and recorded per firmware;
    intrusive HIL only against the operator's own equipment in an authorised,
    RF-isolated setting, never in CI.
12. **Acceptance (per WP).** (a) corpus decodes or classifies unknown with zero
    exceptions; (b) no frame outside the allow-list can be produced; (c) WP-B:
    no intrusive frame while any interlock is open, intrusive over MQTT
    refused+audited, attestation required before arming; (d) HIL record
    attached; (e) security rating unchanged (manifest unchanged — reuses PR-05
    privileges).
13. **Docs.** `docs/devices/<firmware>.md`; `docs/command-catalogue.md` verbs +
    gating; `docs/legal-compliance.md` authorised-testing + own-equipment
    attestation posture covers the new adapters.
14. **Risks.** Interface never stabilises (WP stays import-only — acceptable
    fallback, R-27); licence constraints (R-26 — Bruce AGPL-3.0 / M5PORKCHOP no
    licence); M5PORKCHOP instability (R-28); legal exposure of mapped attacks
    (R-23) and attestation misuse (R-29); maintenance load (R-27 — cap supported
    versions to the corpus).
15. **Merge (per WP).** Spike S4 evidence linked; licence review / owner waiver
    where required; checks; WP-B additionally: interlock matrix green, legal
    note reviewed.
16. **Complexity.** L per WP; independent, so schedulable one at a time at P3
    (after the alpha.6/alpha.7 line is stable).
17. **DoD (per WP).** ☐ spike S4 evidence ☐ adapter WP-A ☐ corpus ☐ HIL
    ☐ WP-B intrusive catalogue + interlock matrix + attestation ☐ licence/waiver
    ☐ docs.
