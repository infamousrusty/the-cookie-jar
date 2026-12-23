---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0020. Capabilities are dotted ids in three risk classes

## Context and problem statement

Commands must be expressed independently of any firmware's own verb spelling, and the gating system must key off a capability's risk, not its name.

## Decision outcome

Each capability is a dotted machine id (e.g. `wifi.scan.all`) with one of three classes — passive, active, intrusive. A capability id's class is never relaxed; new ids are additive. The core set is frozen at PR-01 and extended by the firmware PRs.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p03](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/capabilities.py`
- `docs/contracts/capabilities.v1.json`
