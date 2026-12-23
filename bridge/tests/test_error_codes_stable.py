"""Guard: no error code is ever renamed or removed (ADR-P14, PR-01 / DEV-00).

The committed snapshot ``docs/contracts/error-codes.v1.txt`` is the set of
codes that have shipped. Adding a code means adding a line; removing or
renaming one is a breaking change and fails here. To add codes, update
``ERROR_CODES`` and append to the snapshot (never rewrite existing lines).
"""

from __future__ import annotations

import pathlib

from biscuit_bridge.platform.errors import ERROR_CODES, is_error_code

REPO = pathlib.Path(__file__).resolve().parents[2]
SNAPSHOT = REPO / "docs" / "contracts" / "error-codes.v1.txt"


def _snapshot() -> set[str]:
    return {
        line.strip() for line in SNAPSHOT.read_text(encoding="utf-8").splitlines() if line.strip()
    }


def test_no_shipped_code_removed_or_renamed() -> None:
    shipped = _snapshot()
    missing = shipped - ERROR_CODES
    assert not missing, f"error codes removed/renamed (breaking): {sorted(missing)}"


def test_new_codes_are_recorded_in_the_snapshot() -> None:
    shipped = _snapshot()
    unrecorded = ERROR_CODES - shipped
    assert not unrecorded, (
        "new error codes not in the snapshot; append them to "
        f"error-codes.v1.txt: {sorted(unrecorded)}"
    )


def test_snapshot_codes_are_well_formed() -> None:
    for code in _snapshot():
        assert is_error_code(code), code
