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

from typing import Any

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

# Candidate JSON keys that may carry the firmware version, in priority order.
FIRMWARE_KEY_CANDIDATES: tuple[str, ...] = (
    "firmware",
    "firmware_version",
    "firmwareversion",
    "fw",
    "fw_version",
    "fwversion",
    "version",
    "ver",
)

# The literal a Biscuit reports when it has no provisioned serial (DIY units,
# e.g. the Xiao Biscuit). It is a valid literal to enter/match, but it is NOT
# device-unique, so the firmware factor and/or an explicit claim-by-MAC carry
# the real assurance for such devices.
UNPROVISIONED_SERIAL = "Not provisioned"


def normalise_serial(value: str | None) -> str:
    """Canonical form for comparing serials: trimmed, inner whitespace removed,
    upper-cased. Returns '' for None/blank so blanks never compare equal."""
    if not value:
        return ""
    return "".join(str(value).split()).upper()


def serials_match(entered: str | None, device: str | None) -> bool:
    """True only if both serials are present and equal in canonical form."""
    a = normalise_serial(entered)
    b = normalise_serial(device)
    return bool(a) and a == b


def normalise_version(value: str | None) -> str:
    """Canonical form for firmware versions: trimmed, a leading 'v'/'V' dropped,
    inner whitespace removed, upper-cased. So 'v1.7.52' and '1.7.52' match."""
    if not value:
        return ""
    v = "".join(str(value).split())
    if v[:1] in ("v", "V"):
        v = v[1:]
    return v.upper()


def versions_match(entered: str | None, device: str | None) -> bool:
    """True only if both firmware versions are present and equal in canonical
    form (a leading 'v' and whitespace are ignored)."""
    a = normalise_version(entered)
    b = normalise_version(device)
    return bool(a) and a == b


def _extract_field(obj: Any, candidates: tuple[str, ...]) -> str | None:
    """Pull the first matching candidate key's scalar value out of a parsed JSON
    object, searching the top level then one level of nesting."""
    if not isinstance(obj, dict):
        return None
    lowered = {str(k).lower(): v for k, v in obj.items()}
    for key in candidates:
        if key in lowered:
            val = lowered[key]
            if isinstance(val, bool):
                continue
            if isinstance(val, (str, int, float)) and str(val).strip():
                return str(val).strip()
    for val in obj.values():
        if isinstance(val, dict):
            found = _extract_field(val, candidates)
            if found:
                return found
    return None


def extract_serial(obj: Any) -> str | None:
    """Pull a serial out of a parsed Status/Settings JSON object (or None)."""
    return _extract_field(obj, SERIAL_KEY_CANDIDATES)


def extract_firmware(obj: Any) -> str | None:
    """Pull a firmware version out of a parsed Status/Settings JSON object."""
    return _extract_field(obj, FIRMWARE_KEY_CANDIDATES)
