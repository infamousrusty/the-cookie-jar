---
status: accepted
date: 2026-12-23
deciders: infamousrusty
---

# 0024. Contract versioning and backward compatibility

## Context and problem statement

Several PRs consume the same contracts; they must evolve without breaking shipped consumers, and changes must be caught mechanically.

## Decision outcome

Contracts carry a version (`v` in payloads, `/v1/` in routes). Within v1, changes are additive only; consumers ignore unknown fields and producers send only declared ones. JSON Schemas are generated from the code and drift-tested in CI (`test_platform_schema_drift`); error codes are never renamed or reused (`test_error_codes_stable`). A breaking change means v2 alongside v1 with owner approval.

### Consequences

- Good: one versioned definition per contract, drift-tested in CI, shared by the app and the integration.
- Trade-off: contracts must be frozen before the code that consumes them, so only fields with a consumer in the next PRs are frozen now.
- Security impact: the contracts are the validation boundary for untrusted device data (bounded ids, text, numeric ranges, and the intrusive-capability gating posture).

## More information

- Full decision: [../unified-recon-integration/05-architecture-decisions.md#adr-p14](../unified-recon-integration/05-architecture-decisions.md)
- Contract source:
- `scripts/export_schemas.py`
- `docs/contracts/error-codes.v1.txt`
