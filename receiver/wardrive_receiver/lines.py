"""Device lines: one JSON object a line, printed by our own boards, scripts and this app.

``docs/ingest/device-lines.md`` describes them for whoever writes a sender. The same lines
arrive as a file or one batch after the other while a device listens (``service/live.py``),
and mean the same either way.

What a line may have is listed here. A field that is not is left out, a kind of line that is
not is counted and left out, and a field with something else in it than it may have takes its
line with it. Names are written as the hexadecimal digits of their bytes, so that no name
can end a line or look like another field.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from math import isfinite
from typing import Any

SCHEMA = "cookiejar.lines"
VERSION = 1
FORMAT = "cookie_jar_lines"

#: Of one line, with everything in it.
MAX_LINE_BYTES = 1024

HELLO = "hello"
#: Written by the receiver behind the lines of a batch: it has all of them.
BATCH = "batch"

_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_LONG_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){7}")
# What this app calls a device whose address it may not keep, and what a sensor calls itself.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:/._ -]{0,63}")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+/() -]{0,63}")
_LABEL = re.compile(r"[A-Z][A-Z0-9_]{0,39}")
_HEX = re.compile(r"(?:[0-9A-Fa-f]{2})*")
_UUIDS = re.compile(r"[0-9A-Fa-f-]{4,36}(?:,[0-9A-Fa-f-]{4,36}){0,15}")
# 2020 and 2100, in milliseconds since 1970: a clock that was never set says something else.
FIRST_TIME, LAST_TIME = 1_577_836_800_000, 4_102_444_800_000


class BadLine(ValueError):
    """A line that is not taken. The text is a code that says why."""


Check = Callable[[Any], bool]


def _whole(least: int, most: int) -> Check:
    return lambda value: type(value) is int and least <= value <= most


def _real(least: float, most: float) -> Check:
    return lambda value: type(value) in (int, float) and isfinite(value) and least <= value <= most


def _like(pattern: re.Pattern[str]) -> Check:
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _hex(longest: int) -> Check:
    return lambda value: (
        isinstance(value, str) and len(value) <= 2 * longest and _HEX.fullmatch(value) is not None
    )


def _readings(value: Any) -> bool:
    """A short list of numbers with their names, such as ``{"temperature_c": 4.5}``."""
    return (
        isinstance(value, dict)
        and 0 < len(value) <= 16
        and all(_like(_WORD)(name) and _real(-1e12, 1e12)(number) for name, number in value.items())
    )


# In every kind that something was heard with.
_COMMON: dict[str, Check] = {
    "ms": _whole(0, 2**53),
    "ts": _whole(FIRST_TIME, LAST_TIME),
    "rssi": _whole(-150, 20),
    "n": _whole(1, 1_000_000),
    "lat": _real(-90.0, 90.0),
    "lon": _real(-180.0, 180.0),
    "acc": _real(0.0, 100_000.0),
}
_MOVING: dict[str, Check] = {
    "name_hex": _hex(64),
    "dbfs": _real(-200.0, 20.0),
    "khz": _whole(1, 6_000_000),
    "alt_ft": _whole(-2_000, 100_000),
    "knots": _real(0.0, 5_000.0),
    "track": _real(0.0, 360.0),
    "at_lat": _real(-90.0, 90.0),
    "at_lon": _real(-180.0, 180.0),
    "squawk": _like(re.compile(r"[0-7]{4}")),
}
_KINDS: dict[str, dict[str, Check]] = {
    "wifi": {
        "mac": _like(_ADDRESS),
        "ssid_hex": _hex(32),
        "ch": _whole(0, 255),
        "auth": _like(_WORD),
    },
    "ble": {
        "mac": _like(_ADDRESS),
        "id": _like(_ID),
        "name_hex": _hex(128),
        "addr_type": _like(_WORD),
        "classic": lambda value: isinstance(value, bool),
        "company": _whole(0, 0xFFFF),
        "uuids": _like(_UUIDS),
        "data_hex": _hex(255),
        "found": _like(_LABEL),
    },
    # Zigbee, Thread and Matter over it.
    "zigbee": {
        "mac": _like(_LONG_ADDRESS),
        "id": _like(_ID),
        "net": _like(_ID),
        "ch": _whole(11, 26),
        "encrypted": lambda value: isinstance(value, bool),
    },
    # What a scan was looking for. ``found`` is the category in the index.
    "find": {
        "mac": _like(_ADDRESS),
        "id": _like(_ID),
        "name_hex": _hex(128),
        "radio": lambda value: value in ("wifi", "ble"),
        "ch": _whole(0, 255),
        "found": _like(_LABEL),
        "how": _like(_WORD),
    },
    # A sensor on 433 or 868 MHz. Its id is often one that its maker gave many of them.
    "sensor": {
        "model": _like(_WORD),
        "id": _like(_ID),
        "ch": _whole(0, 255),
        "khz": _whole(1, 6_000_000),
        "dbfs": _real(-200.0, 20.0),
        "readings": _readings,
    },
    # What says itself where it is. That is not where it was heard, so it has other names.
    "aircraft": {"id": _like(re.compile(r"[0-9A-Fa-f]{6}")), **_MOVING},
    "ship": {"id": _like(re.compile(r"[0-9]{9}")), **_MOVING},
    # Of a radio amateur, and what it calls itself.
    "station": {"id": _like(re.compile(r"[A-Z0-9]{3,9}(?:-[A-Z0-9]{1,2})?")), **_MOVING},
}
_NEEDED: dict[str, tuple[str, ...]] = {
    "wifi": ("mac",),
    "ble": ("mac", "id"),
    "zigbee": ("mac", "id"),
    "find": ("mac", "id", "name_hex"),
    "sensor": ("model",),
    "aircraft": ("id",),
    "ship": ("id",),
    "station": ("id",),
}
KINDS = tuple(_KINDS)
_HELLO: dict[str, Check] = {
    "fw": _like(_WORD),
    "ver": _like(_WORD),
    "board": _like(_WORD),
    "ts": _COMMON["ts"],
    # How far the count of ``ms`` is now, of a device that has no clock and sends at once.
    "ms": _COMMON["ms"],
    # Who sent it, for a part of live data. The receiver writes this itself.
    "from_hex": _hex(128),
    "session": _like(re.compile(r"[A-Za-z0-9_-]{16,64}")),
}
#: What a device says of itself between what it hears.
_ABOUT_ITSELF = frozenset({"status", "error"})


def _no_twice(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise BadLine("repeated_name")
    return found


def _no_number(_: str) -> None:
    raise BadLine("invalid_json")


def load(line: str) -> dict[str, Any]:
    """One line as an object, however wrong what is in it may be."""
    if len(line) > MAX_LINE_BYTES or len(line.encode("utf-8", "surrogatepass")) > MAX_LINE_BYTES:
        raise BadLine("line_too_long")
    try:
        value = json.loads(line, object_pairs_hook=_no_twice, parse_constant=_no_number)
    except BadLine:
        raise
    except (ValueError, RecursionError):
        raise BadLine("invalid_json") from None
    if not isinstance(value, dict):
        raise BadLine("invalid_json")
    return value


def hello(line: Mapping[str, Any]) -> dict[str, Any]:
    """The first line, reduced to what it may have. It says which form the others have."""
    if line.get("t") != HELLO or line.get("schema") != SCHEMA:
        raise BadLine("no_hello")
    if type(line.get("v")) is not int or line["v"] != VERSION:
        raise BadLine("unsupported_lines_version")
    return {"schema": SCHEMA, "v": VERSION, "t": HELLO, **_checked(line, _HELLO)}


def _checked(line: Mapping[str, Any], fields: Mapping[str, Check]) -> dict[str, Any]:
    kept = {name: line[name] for name in fields if line.get(name) is not None}
    if not all(fields[name](value) for name, value in kept.items()):
        raise BadLine("invalid_line")
    return kept


def heard(line: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a line says was heard, reduced to what it may say, or ``None`` if it is no such line."""
    kind = line.get("t")
    if not isinstance(kind, str):
        raise BadLine("invalid_line")
    if kind in _ABOUT_ITSELF or kind in (HELLO, BATCH):
        return None
    fields = _KINDS.get(kind)
    if fields is None:
        raise BadLine("unknown_line")
    kept = _checked(line, _COMMON | fields)
    if not any(kept.get(name) for name in _NEEDED[kind]) or ("lat" in kept) != ("lon" in kept):
        raise BadLine("invalid_line")
    if "lat" in kept and "acc" not in kept:
        # How far off it may be decides what can be done with it, so it is not guessed.
        raise BadLine("position_without_accuracy")
    return {"t": kind, **kept}


def write(line: Mapping[str, Any]) -> str:
    return json.dumps(line, ensure_ascii=True, separators=(",", ":"))


def text(digits: Any) -> str | None:
    """A name from its digits. Bytes that are no text are replaced."""
    if not digits:
        return None
    name = bytes.fromhex(digits).decode("utf-8", "replace")
    return "".join(char if char.isprintable() else "\ufffd" for char in name).strip() or None


_RADIOS = {
    "zigbee": "ZIGBEE",
    "sensor": "ISM",
    "aircraft": "ADS_B",
    "ship": "AIS",
    "station": "APRS",
}


def radio(line: Mapping[str, Any]) -> str:
    """The technology that a line was heard with, as the index names it."""
    kind = line["t"]
    if kind == "wifi":
        return "WIFI"
    if kind == "find":
        return {"wifi": "WIFI", "ble": "BLE"}.get(str(line.get("radio")), "UNKNOWN")
    if kind == "ble":
        return "BLUETOOTH" if line.get("classic") else "BLE"
    return _RADIOS[kind]


def record(line: Mapping[str, Any], started: int | None) -> dict[str, Any]:
    """The line as a record that names its fields as the index knows them.

    ``started`` is when the device began to count its ``ms``, if anybody knows.
    """
    at = line.get("ts")
    if at is None and started is not None and "ms" in line:
        at = started + line["ms"]
    kind = line["t"]
    name = text(line.get("ssid_hex") or line.get("name_hex"))
    said = {
        "_source_format": FORMAT,
        "_source_collection": kind,
        "recordType": f"LINE:{kind.upper()}",
        "radioType": radio(line),
        "timestamp": at,
        "MAC": line.get("mac") or line.get("id"),
        "SSID": name or line.get("model"),
        "RSSI": line.get("rssi"),
        "Channel": line.get("ch"),
        "AuthMode": line.get("auth"),
        "addressType": line.get("addr_type"),
        "companyId": line.get("company"),
        "serviceUUIDs": line.get("uuids"),
        "manufacturerData": line.get("data_hex"),
        "detectionCategory": line.get("found"),
        "Method": line.get("how"),
        "Latitude": line.get("lat"),
        "Longitude": line.get("lon"),
        "Accuracy": line.get("acc"),
        "Frequency": line["khz"] // 1000 if "khz" in line else None,
        # Not columns of the index: they are read from the record itself.
        "timesHeard": line.get("n"),
        "network154": line.get("net"),
        "signalDbfs": line.get("dbfs"),
        "readings": line.get("readings"),
        "saysOfItself": {
            name: line[name]
            for name in ("alt_ft", "knots", "track", "at_lat", "at_lon", "squawk")
            if name in line
        }
        or None,
    }
    if kind == "sensor" and "id" in line:
        # Two makers can both have a sensor with the number 1.
        said["MAC"] = f"{line['model']}/{line['id']}"[:64]
    return {name: value for name, value in said.items() if value is not None}


def is_lines(first: str) -> bool:
    """Whether the first line of a file says that it is one of these."""
    if SCHEMA not in first or len(first) > MAX_LINE_BYTES:
        return False
    try:
        return load(first).get("schema") == SCHEMA
    except BadLine:
        return False


def read(text_lines: Iterator[str]) -> Iterator[dict[str, Any] | BadLine]:
    """For each line of a file with something in it, its record or why it has none.

    What a device says of itself is neither. The first line has to be right.
    """
    first = hello(load(next(text_lines, "").strip()))
    started = first.get("ts")
    for line in text_lines:
        if not (line := line.strip()):
            continue
        try:
            found = heard(load(line))
        except BadLine as why:
            yield why
            continue
        if found is not None:
            yield record(found, started)
