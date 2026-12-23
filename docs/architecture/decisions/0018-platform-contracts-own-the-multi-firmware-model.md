---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0018. Platform contracts own the multi-firmware device model

## Context and problem statement

The research proposed a single HA custom integration that owns devices, entities and a config flow for every firmware. ADR-0006 and ADR-0011 already fix the opposite split, and the programme must not relitigate it.

## Decision outcome

The app (add-on) remains the single runtime and operator surface for managed devices; the integration stays the Bluetooth-proxy transport only. The shared device, capability, event and observation model lives in `bridge/biscuit_bridge/platform/` as pure, versioned contracts that both sides build against.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p01](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/__init__.py`
