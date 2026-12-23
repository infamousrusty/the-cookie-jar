---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0022. Normalise events; never publish raw envelopes over MQTT

## Context and problem statement

In-process events carry a device locator and internal shape that must not reach the broker; HA entities come from a deliberate projection, not from dumping envelopes.

## Decision outcome

Adapters, sessions and the dispatcher pass `Envelope` objects to in-process bus sinks only. Envelopes are serialised for the live batch and tests, never published as-is over MQTT; the MQTT device subtree (PR-10) is a separate, additive projection.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p07](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/envelope.py`
