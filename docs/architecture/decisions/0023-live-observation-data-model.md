---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0023. Live observation data model

## Context and problem statement

A normalised, minimised observation record is needed for the live path and must map onto the receiver's existing CanonicalObservation rather than introducing a second store.

## Decision outcome

`LiveObservation` v1 is the wire form, with bounded numeric ranges, bounded NFC text, a 512-byte raw cap, and an explicit id_mode recording the pseudonymisation applied. It maps onto CanonicalObservation for storage; the live-batch endpoint that carries it is frozen in PR-04.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p08](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/observation.py`
- `docs/contracts/live-observation.v1.schema.json`
