# Wardrive receiver

The `wardrive_receiver` package is the central ingest-and-index service for
wardriving uploads produced by Biscuit nodes. It is being folded into this
repository's single Home Assistant **add-on**, The Cookie Jar, alongside the
bridge (ingress admin UI, a separate bearer-token ingest port for nodes,
entities via MQTT discovery), under one engineering, CI and release standard.
See ADR-0006 and ADR-0007 under `docs/architecture/decisions/`.

## Provenance and licence

The core modules here were imported from
[`infamousrusty/wardrive-manager_haos`](https://github.com/infamousrusty/wardrive-manager_haos)
at commit `9fd9604` (integration v2.6.1) and are maintained here going forward.
The upstream repository shipped without a `LICENSE`; as part of this repository
the code is licensed under this repo's root **Apache-2.0** licence
(`../LICENSE`), resolving the review's licensing finding.

## What is here now (PR 1)

The Home-Assistant-independent, pure-logic core — importable and testable with
no HA runtime:

| Module | Responsibility |
| --- | --- |
| `parser.py` | Strict, resource-bounded parsing of CSV / JSON / Biscuit DATA streams |
| `database.py` | SQLite schema, normalisation, migrations, queries, backup/restore |
| `security.py` | Hashed per-node token registry, rolling-hour quotas, export privacy |
| `classification.py` | Explainable, offline rule-based classification |
| `enrichment.py` | Offline IEEE OUI / Bluetooth SIG lookups |
| `lookup_lists.py` | Validation of administrator-managed enrichment lists |
| `exports.py` | CSV / JSON / KML serialisation with formula-injection mitigation |
| `events.py` | Pseudonymous first-seen device-event payloads (HMAC-keyed) |
| `models.py`, `saved_searches.py` | Canonical records and bounded saved-search filters |

## Patches applied during the import

Review findings fixed in the pure-logic layer (see `../docs/` for the full
cross-repo plan):

- **S1** — `parser.py` now enforces record-count, line-length and JSON
  nesting-depth limits (`ParserLimits`), bounding work on untrusted payloads.
- **S4** — device-event keys are HMAC-SHA256 under a per-install secret
  (`events.derive_device_key`), not a reversible plain digest.
- **S9** — `security.share_safe_export_privacy` adds SSID suppression and
  note-dropping to the existing MAC-redaction / coordinate-rounding profile.

## Still to come (PR 2+)

The HA-coupled adapter layer is re-platformed onto the add-on runtime in a
follow-up: the aiohttp bearer ingest server (with the parse-once half of S1 and
the S6/S7 token hardening), the ingress-served admin API, MQTT-discovery
entities, and the orchestrator (archive/quota/retention). Findings S2, S6, S7,
S8 and S10 are fixed there, where their enforcement points live. The `const.py`
and `diagnostic_tools.py` modules, and the `async_create_database` executor
helper, land with that adapter.

## Coverage

The core tests run under this repo's CI with a dedicated coverage gate
(`--cov=wardrive_receiver`). The floor starts below the bridge's 85% and
ratchets up as `database.py` and `enrichment.py` gain unit tests.
