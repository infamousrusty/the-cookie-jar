"""Parser for the Biscuit WROOM->C5 UART line protocol.

Scope and provenance
---------------------
This parser targets the *observed* text records the WROOM emits over the
inter-MCU UART bridge, as documented in the project's firmware analysis:

    DATA:BT:<name>,<mac>,<rssi>,<type>

plus the JSON status/telemetry frames (``{"v":1,...}``) that share the link.

VERIFIED (from static firmware analysis):
  * ``DATA:BT:`` records exist and carry ``name,mac,rssi,type``.
  * ``type`` tokens seen include ``BLE``, ``Classic``, ``MESHTASTIC``, ``AXON``.
  * JSON frames use a ``{"v":1,...}`` envelope; an error frame looks like
    ``{"v":1,"event":"error","error":"invalid_frame"}``; telemetry carries
    ``c5Connected``, ``wroomHeap``, ``c5Heap``, ``temperatureC`` etc.

INFERRED / NOT YET CONFIRMED ON HARDWARE:
  * Exact field order inside a record beyond the four documented columns.
  * Whether device names are escaped. We assume they are NOT and may contain
    commas, so we split the fixed trailing fields from the right.
  * Line terminator. We accept both LF and CRLF and tolerate partial lines.

Treat all parsed content as UNTRUSTED input from an external radio: a device
name is attacker-controllable. Never eval, format into a shell, or interpolate
a name into a topic without sanitising (see ``mqtt_publisher.slugify``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Union

# A MAC we are willing to treat as valid: six hex octets, colon-separated.
_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

# Device types we recognise. Anything else is preserved verbatim under "other".
KNOWN_BT_TYPES = {"BLE", "CLASSIC", "MESHTASTIC", "AXON", "IBEACON"}

# Hard cap on a single line we will attempt to parse, to bound memory when the
# UART desyncs and produces a run of garbage without a terminator.
MAX_LINE_LEN = 512


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class BTObservation:
    """A single Bluetooth observation reported by the WROOM."""

    mac: str
    rssi: int
    dev_type: str
    name: str = ""
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def is_known_type(self) -> bool:
        return self.dev_type.upper() in KNOWN_BT_TYPES


@dataclass(frozen=True)
class Telemetry:
    """A node/link health frame carrying both MCUs' counters."""

    raw: dict
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def c5_connected(self) -> Optional[bool]:
        v = self.raw.get("c5Connected")
        return bool(v) if v is not None else None


@dataclass(frozen=True)
class ErrorFrame:
    """A structured error reported by the firmware (e.g. invalid_frame)."""

    error: str
    raw: dict
    observed_at: str = field(default_factory=_utcnow_iso)


@dataclass(frozen=True)
class Unknown:
    """A line we could not classify. Kept so callers can log/meter it."""

    line: str
    reason: str
    observed_at: str = field(default_factory=_utcnow_iso)


ParseResult = Union[BTObservation, Telemetry, ErrorFrame, Unknown]


def parse_line(line: str) -> ParseResult:
    """Classify and parse a single logical line from the UART stream.

    The function never raises on malformed input; it returns ``Unknown`` with a
    reason instead, so a desynced or hostile stream cannot crash the bridge.
    """
    if line is None:
        return Unknown(line="", reason="none")

    # Normalise terminators/whitespace without discarding internal content.
    text = line.strip("\r\n").strip()
    if not text:
        return Unknown(line="", reason="empty")
    if len(text) > MAX_LINE_LEN:
        return Unknown(line=text[:64] + "...", reason="oversize")

    if text.startswith("{"):
        return _parse_json_frame(text)

    if text.startswith("DATA:BT:"):
        return _parse_bt_record(text[len("DATA:BT:"):])

    return Unknown(line=text, reason="unrecognised_prefix")


def _parse_json_frame(text: str) -> ParseResult:
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return Unknown(line=text, reason="bad_json")
    if not isinstance(obj, dict):
        return Unknown(line=text, reason="json_not_object")

    if obj.get("event") == "error":
        return ErrorFrame(error=str(obj.get("error", "unknown")), raw=obj)

    return Telemetry(raw=obj)


def _parse_bt_record(payload: str) -> ParseResult:
    # name may legitimately contain commas; the final three fields are fixed, so
    # split them off the right-hand side.
    parts = payload.rsplit(",", 3)
    if len(parts) != 4:
        return Unknown(line="DATA:BT:" + payload, reason="too_few_fields")

    name, mac, rssi_s, dev_type = (p.strip() for p in parts)

    if not _MAC_RE.match(mac):
        return Unknown(line="DATA:BT:" + payload, reason="bad_mac")

    try:
        rssi = int(rssi_s)
    except ValueError:
        return Unknown(line="DATA:BT:" + payload, reason="bad_rssi")
    # Plausible BLE/Wi-Fi RSSI range; reject obviously corrupt values.
    if not (-120 <= rssi <= 0):
        return Unknown(line="DATA:BT:" + payload, reason="rssi_out_of_range")

    if not dev_type:
        return Unknown(line="DATA:BT:" + payload, reason="empty_type")

    return BTObservation(
        mac=mac.upper(),
        rssi=rssi,
        dev_type=dev_type.upper(),
        name=name,
    )
