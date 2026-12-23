"""Guard: the committed contract artefacts match the code (PR-01 / DEV-00).

Same pattern as ``test_core_sync``: the JSON Schemas and the capability export
under ``docs/contracts/`` are generated from ``platform/``. If a contract
changes without re-running the exporter, this fails. Re-sync with
``python scripts/export_schemas.py``.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "docs" / "contracts"
_EXPORT = REPO / "scripts" / "export_schemas.py"

_spec = importlib.util.spec_from_file_location("_export_schemas", _EXPORT)
assert _spec and _spec.loader
export_schemas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export_schemas)


def test_committed_artefacts_match_code() -> None:
    assert export_schemas.main(["--check"]) == 0, (
        "docs/contracts is stale; run python scripts/export_schemas.py"
    )


def test_every_artefact_is_valid_json() -> None:
    files = sorted(CONTRACTS.glob("*.json"))
    assert files, "no contract artefacts committed"
    for path in files:
        json.loads(path.read_text(encoding="utf-8"))


def test_capabilities_export_covers_the_registry() -> None:
    from biscuit_bridge.platform import CAPABILITIES

    data = json.loads((CONTRACTS / "capabilities.v1.json").read_text())
    exported = {c["id"] for c in data["capabilities"]}
    assert exported == {c.id for c in CAPABILITIES}
    assert data["version"] == 1
