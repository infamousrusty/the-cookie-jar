---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0021. Adapter architecture and offensive-capability policy

## Context and problem statement

New firmwares are added as adapters. Adapters translate device dialects to the contracts, and intrusive (attack-class) capabilities must carry the same safety posture as the existing Biscuit catalogue.

## Decision outcome

Adapters are pure (no I/O, no clock, no logging of line content): identify, declare capabilities, encode and decode. Intrusive capabilities are absent from a device's offered set until the three interlocks pass, are audited, and are refused over MQTT — unchanged from ADR-0005. The adapter protocol is provisional until a second adapter exists (PR-05).

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p05](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/adapter.py`
