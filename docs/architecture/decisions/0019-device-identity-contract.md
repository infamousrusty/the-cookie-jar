---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0019. Device identity is an opaque 128-bit id

## Context and problem statement

Managed devices need a stable identity that is not a MAC, serial or locator (which are privacy-sensitive and can change), and that is safe to put in MQTT topics, the API and the audit log.

## Decision outcome

A device id is `d_` followed by 26 Crockford base32 characters encoding 128 bits from `secrets`. The format is frozen for the life of v1. The on-disk device registry record that uses it is defined later (PR-02); only the id contract is frozen here.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p02](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `bridge/biscuit_bridge/platform/ids.py`
