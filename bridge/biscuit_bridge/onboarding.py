"""Pure-logic helpers for claim-based device onboarding (serial verification).

Option-2 onboarding (the owner's chosen, defence-in-depth path) requires the
user to enter a Biscuit's SERIAL number; the integration then connects, reads
the serial the device exposes over GATT, and verifies the two match before
completing setup. The BLE MAC is always visible and is used as the stable
per-endpoint identifier (HA unique_id); the serial is the *claim secret* that
stops a user adding just any in-range Biscuit.

This module holds only the pure parts — serial normalisation, matching, and
extracting a serial from a parsed Status/Settings JSON object — so they are
shared by both runtimes and unit-tested. The GATT read itself is I/O and lives
in the runtime layer.

NOTE ON THE SERIAL SOURCE: the public Biscuit protocol (docs/biscuit-ble-
protocol.md) documents a Status characteristic (read, "JSON health") and a
Settings characteristic (read, "JSON config") but does NOT fix the field that
carries the serial. The candidate keys below are a best effort pending
confirmation against real hardware; see docs/onboarding.md. Matching is
case-insensitive and whitespace-insensitive; verification fails **closed** (no
readable serial ⇒ no match ⇒ setup refused).
"""

from __future__ import annotations

from typing import Any, Optional

# Candidate JSON keys that may carry the serial, in priority order. Matched
# case-insensitively. Kept in one place so the owner can pin it once confirmed.
SERIAL_KEY_CANDIDATES: tuple[str, ...] = (
    "serial",
    "serial_number",
    "serialnumber",
    "sn",
    "serial_no",
    "device_serial",
    "deviceid",
    "device_id",
)


def normalise_serial(value: Optional[str]) -> str:
    """Canonical form for comparing serials: trimmed, inner whitespace removed,
    upper-cased. Returns '' for None/blank so blanks never compare equal."""
    if not value:
        return ""
    return "".join(str(value).split()).upper()


def serials_match(entered: Optional[str], device: Optional[str]) -> bool:
    """True only if both serials are present and equal in canonical form."""
    a = normalise_serial(entered)
    b = normalise_serial(device)
    return bool(a) and a == b


def extract_serial(obj: Any) -> Optional[str]:
    """Pull a serial out of a parsed Status/Settings JSON object.

    Searches the known candidate keys (case-insensitive) at the top level and
    one level of nesting. Returns the first non-empty string/number value, or
    None if nothing plausible is found.
    """
    if not isinstance(obj, dict):
        return None
    lowered = {str(k).lower(): v for k, v in obj.items()}
    for key in SERIAL_KEY_CANDIDATES:
        if key in lowered:
            val = lowered[key]
            if isinstance(val, (str, int)) and str(val).strip():
                return str(val).strip()
    # one level of nesting (e.g. {"device": {"serial": ...}})
    for val in obj.values():
        if isinstance(val, dict):
            found = extract_serial(val)
            if found:
                return found
    return None
