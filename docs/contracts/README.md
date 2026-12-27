# Platform contracts (v1)

These are the frozen, versioned interfaces the recon platform is built on. The
single source of truth is the pure Python in `bridge/biscuit_bridge/platform/`;
the JSON Schemas and the capability export in this directory are **generated**
from that code by `scripts/export_schemas.py` and drift-tested in CI
(`bridge/tests/test_platform_schema_drift.py`).

| Artefact | Source module | Schema / export |
| --- | --- | --- |
| Device id, ULID | `platform/ids.py` | format pinned in the schemas below |
| Capability ids + classes | `platform/capabilities.py` | `capabilities.v1.json` |
| Event envelope | `platform/envelope.py` | `envelope.v1.schema.json` |
| Live observation | `platform/observation.py` | `live-observation.v1.schema.json` |
| What only one kind of observation has (`detail`) | `platform/details/` | in the schema of the live observation |
| Live batch | (receiver, PR-04) | `live-batch.v1.schema.json` |
| Device registry (`devices.json`) | `platform/registry.py` | `devices.v1.schema.json` |
| Error codes | `platform/errors.py` | `error-codes.v1.txt` |

## Versioning rules (ADR-0024)

- Contracts carry a version: `v` in payloads, `/v1/` in routes.
- Within v1, changes are **additive only**. Consumers must ignore unknown
  fields; producers must not send fields the schema does not declare.
- Error codes are **never renamed or reused** — new codes are appended to
  `error-codes.v1.txt` and `test_error_codes_stable` enforces it.
- A breaking change means a v2 published alongside v1 for at least one
  release, with owner approval.

## Regenerating

```bash
python scripts/export_schemas.py          # rewrite the artefacts
python scripts/export_schemas.py --check   # CI: fail if any is stale
```

The full freeze strategy and the contract register are in
[08-interface-contracts](../architecture/unified-recon-integration/08-interface-contracts.md).
