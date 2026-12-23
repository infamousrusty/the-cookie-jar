---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0025. Bluetooth Classic observation is a distinct capability

## Context and problem statement

HA/ESPHome BLE proxies are BLE-only and cannot carry BR/EDR; Bluetooth Classic observation therefore cannot ride the proxy transport and needs its own capability so the dispatcher can refuse it on transports that cannot serve it.

## Decision outcome

`bt.classic.scan` is a distinct passive capability sourced via serial adapters (and, optionally, a host Bluetooth adapter), never via the proxy transport. A transport that cannot serve a capability refuses it with `capability_unavailable_on_transport`.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p16](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/capabilities.py`
