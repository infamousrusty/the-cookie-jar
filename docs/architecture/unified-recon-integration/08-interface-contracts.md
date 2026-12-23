# 08 — Interface contracts and freeze strategy

## 1. Strategy

- **One owner per contract**, one definition in code (`platform/` or the
  receiver for store-side contracts), JSON Schema generated from it and
  committed under `docs/contracts/`, drift-tested in CI (same pattern as
  `test_core_sync.py`).
- **Freeze in PR-01 only what has a consumer in the next three PRs.** Fields
  needed later are added additively under the same major version.
- **Versioning:** contracts carry `v` (payloads) or `/v1/` (routes). Within
  v1: additive fields only; consumers must ignore unknown fields; producers
  must not send fields the schema does not declare. Breaking change ⇒ v2
  alongside v1 for at least one release, owner approval (ADR-P14).
- **Contract tests** live with the consumer and import the producer's real
  code where both are in this repository (precedent:
  `receiver/tests/test_admin_ui_contract.py`).

## 2. Contract register

| Contract | Initial version | Owner (module) | Producers | Consumers | Compatibility rule | Stability point |
| --- | --- | --- | --- | --- | --- | --- |
| Device id | 1 | `platform/ids.py` | registry | sessions, dispatcher, MQTT, API, receiver | Format fixed for life | Frozen at PR-01 |
| Device record (`devices.json`) | 1 | `platform/registry.py` | registry | sessions, API, diagnostics | Additive; unknown version ⇒ read-only + `REG-01` | Frozen at PR-02 |
| Capability ids + classes | 1 | `platform/capabilities.py` | adapters | dispatcher, UI, MQTT buttons | New ids additive; class of an id never relaxed | Core set frozen at PR-01; extended by PR-05/06 |
| Adapter protocol | 1 | `platform/adapter.py` | adapters | sessions, dispatcher | Methods additive with defaults | Provisional at PR-01, frozen after PR-05 (two adapters exist) |
| Transport protocol | 1 | `transports/base.py` | transports | sessions | As adapter | Frozen after PR-05 |
| Event envelope | 1 | `platform/envelope.py` | adapters, sessions, dispatcher | bus sinks | Additive | Frozen at PR-01 |
| Live observation | 1 | `platform/observation.py` | adapters | live sink, MQTT projection | Additive | Frozen at PR-01 |
| Live batch (admin socket) | `/v1/live/batch` | `receiver/.../service/live.py` | `live_sink.py` | receiver | Additive; size caps may only tighten with a finding | Frozen at PR-04 |
| Survey API | `/v1/surveys/*` | `receiver/.../service/surveys.py` | receiver | `receiver_surveys.py`, UI | Additive | Frozen at PR-07 |
| Error codes | 1 | `platform/errors.py` | all | API, MQTT results, UI `ERRORS` | Codes never renamed or reused | Frozen at PR-01, extended additively |
| Findings codes | existing + `REG-*`, `SER-*`, `STO-*` | `preflight.py` pattern | bridge, receiver | log, overview, UI | As error codes | Per PR |
| MQTT device subtree | 1 | `mqtt_publisher.py` | bridge | HA, automations | Additive; legacy topics frozen | Frozen at PR-10 |
| Browser API `/app/api/control/managed/*` | implicit | `webui_app/server.py` | bridge | own UI only | Same artefact; may change with UI | Stabilises at PR-11 |
| Add-on options | existing + new | `addon/config.yaml` | operator | `run.sh`, `receiver.sh` | Names/meanings frozen; additive with defaults | Per PR |

## 3. Event envelope v1

```json
{
  "v": 1,
  "event_id": "01JF8Z6Q2V6Y9W3C1T7R0M4K5D",
  "type": "observation | telemetry | status | command_ack | error | position",
  "ts": "2026-12-16T12:00:00.123Z",
  "device_id": "d_7K3M9Q2W4E6R8T0Y1U3I5O7P9A",
  "adapter": "marauder",
  "transport": "serial",
  "correlation_id": null,
  "payload": {}
}
```

Rules: `ts` is the bridge receive time (UTC, ms). `event_id` is a ULID
(monotonic per process). `payload` schema is selected by `type`. Envelopes
are in-process objects; they are serialised only for the live batch and for
tests. They are **not** published as-is over MQTT (ADR-P07).

## 4. Live observation v1

```json
{
  "v": 1,
  "kind": "wifi_ap | wifi_sta | ble | bt_classic",
  "rx_ts": "2026-12-16T12:00:00.123Z",
  "dev_ts": null,
  "device_id": "d_…",
  "adapter": "biscuit",
  "firmware": "v1.7.52",
  "id": "pseudonymised per mac_mode",
  "id_mode": "raw | hashed | truncated",
  "ssid": "optional, ≤ 32 bytes",
  "name": "optional, ≤ 64 chars",
  "rssi": -67,
  "channel": 36,
  "frequency_mhz": 5180,
  "security": "optional, ≤ 64 chars",
  "ble_type": "optional",
  "lat": null, "lon": null, "alt_m": null, "accuracy_m": null,
  "location_source": "none | device_gnss | survey_fixed",
  "raw": "first 512 bytes of the source line, after minimisation"
}
```

Validation: `rssi` −127..20; `channel` 1..233; `lat` −90..90, `lon`
−180..180; text fields NFC, no control characters; `raw` has identifiers
replaced by the same pseudonymisation applied to `id` (no raw MAC in `raw`
unless `id_mode = raw`).

Mapping to `CanonicalObservation`: `kind`→`radio_type`/`technology`,
`id`→`mac` (as minimised), `rx_ts`/`dev_ts`→`timestamp` (+`clock_skew_s`),
`device_id`→`uploads.source_device_id`, whole record → `raw_json`.

## 5. Live batch v1

`POST /v1/live/batch` on `/run/wardrive-receiver/admin.sock`

```json
{ "v": 1, "batch_id": "01JF…", "device_id": "d_…", "adapter": "marauder",
  "firmware": "v1.21.2", "records": [ /* LiveObservation v1, ≤ 500 */ ] }
```

Responses: `200 {"accepted": n, "upload_id": "…", "duplicate": false}`; a
replayed `batch_id` returns `200` with `duplicate: true` and writes nothing
(same idempotency rule as `idempotent_upload_id`); `413` over 1 MiB;
`422 {"error": "<code>", "index": i}`; `503` store unavailable.

## 6. Command request / result

```json
{ "device_id": "d_…", "capability": "wifi.scan.all", "key": null,
  "args": {}, "confirm": "", "correlation_id": "c-01JF…" }
```

```json
{ "correlation_id": "c-01JF…", "status": "sent | refused | failed | timeout",
  "code": "ok | not_offered | attack_not_accepted_over_mqtt | rate_limited |
           device_not_ready | bad_value | …", "device_id": "d_…" }
```

For Biscuits, `key` (catalogue key) and string `args` remain accepted for
backward compatibility (GitHub #82 contract); exactly one of `capability`/`key`.

## 7. Adapter protocol (provisional until PR-05)

```python
class Adapter(Protocol):
    name: ClassVar[str]                      # "biscuit", "marauder", ...
    def identify_request(self) -> bytes | None: ...
    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None: ...
    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[CapabilityId]: ...
    def probe_request(self) -> bytes | None: ...
    def verified_capabilities(self, fw: FirmwareInfo,
                              probe: Sequence[str]) -> frozenset[CapabilityId]: ...
    def encode(self, cap: CapabilityId, args: Mapping[str, str]) -> bytes: ...
    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]: ...
```

Pure: no I/O, no clock reads (time comes in `DecodeContext`), no logging of
line content. `encode` raises `CommandError(code)` for anything not offered.

## 8. Error handling contract

- Codes are `[a-z_]{1,48}` (the same pattern GitHub #84 uses for refusal
  reasons), never free text from a device.
- API: 4xx with `{"error": code}`; 5xx `{"error": "internal"}` with the detail
  only in the log.
- MQTT `cmd/result`: `{"ok": false, "error": code, "correlation_id": …}`.

## 9. Contract test strategy

| Contract | Test | Where |
| --- | --- | --- |
| Schemas | generated == committed | `bridge/tests/test_platform_schema_drift.py` |
| Envelope / observation | every parser frame and adapter corpus line maps to a valid instance | adapter tests |
| Live batch | real `live_sink` → real receiver on a Unix socket; invalid batches rejected with the documented code | `receiver/tests/test_live_contract.py` |
| Survey API | real bridge projection ↔ real receiver | `receiver/tests/test_surveys_contract.py` |
| MQTT subtree | discovery and state snapshot; real HA core reads it | `tests/ha_integration/test_mqtt_discovery_devices.py` |
| Error codes | no code removed/renamed vs previous release (list snapshot) | `bridge/tests/test_error_codes_stable.py` |
