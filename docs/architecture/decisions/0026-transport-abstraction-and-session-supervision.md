---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0026. Transport abstraction and session supervision

## Context and problem statement

`runner.py` owns exactly one BLE connection and all of its state. Managed serial firmwares add N concurrent byte streams of untrusted input to the same event loop, and the platform must run many device sessions without one faulty or slow stream degrading the others, the UI or the MQTT projection.

## Decision drivers

- One stalled or flooding device must not apply back-pressure to the others or to the broker.
- Untrusted device bytes stay bounded and contained per line.
- The existing Biscuit BLE behaviour is preserved byte-for-byte.

## Considered options

- One OS process per device (an s6 service each).
- One asyncio task tree per session inside the bridge, with per-session budgets.
- Threads per session.

## Decision outcome

Chosen option: "one asyncio task tree per session, with budgets", because the measured parsing cost is per-line and bounded, so in-process isolation with budgets suffices and avoids an IPC hop for every command.

Two mechanisms land with this decision:

- **Event bus** (`platform/bus.py`): sessions publish `Envelope` objects to an in-process fan-out. Each sink (the MQTT projection, the live sink, the UI snapshot) holds its own bounded queue; on overflow the oldest event is dropped and counted, so a slow consumer degrades only itself and never the device streams or the other sinks.
- **Transport contract** (`transports/base.py`, implemented in the serial slice): `open()`, `close()`, `write_line(data, timeout)`, `lines()` (an async iterator over `stream.LineAssembler` output) and `health()`. Blocking serial reads run in a dedicated thread per port feeding a bounded queue, mirroring the existing `uart_reader.py`.

Each session carries a line budget (token bucket, default 200 lines/s, excess dropped and counted), a decode-error budget (≥20 errors/min → `degraded`; ≥100 → `lost` and back-off), per-line exception containment, and one in-flight command.

### Consequences

- Good: a faulty device stream is contained; sinks are independent and observable through drop counters.
- Trade-off: `runner.py` is split and the Biscuit path becomes session type `ble/biscuit`; the transport contract stays provisional until the serial adapter exercises it over a PTY pair (ADR-P13), frozen thereafter.
- Security impact: bounded framing (`stream.LineAssembler`) stays mandatory on every transport, and no envelope is ever published to MQTT as-is (see [0022](0022-normalise-events-no-raw-mqtt.md)).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p04](../unified-recon-integration/05-architecture-decisions.md)
- Code:
- `bridge/biscuit_bridge/platform/bus.py`
