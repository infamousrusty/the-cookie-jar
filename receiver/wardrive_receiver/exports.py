"""The files that observations are exported as (``exchange.py`` has their columns).

CSV and JSON hold every column, and this project reads them again. KML and GeoJSON are for
maps and WiGLE's CSV for WiGLE and the programs that read its format, so these three hold
the observations with a position only, and the last one those that the app's own map shows.

Every writer takes rows that are filtered already, and for a share-safe file rounded and
hidden, and goes through them once. It stops before the file gets too large to be handed
on, and says how many rows it wrote.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re

# ElementTree is used only to SERIALISE KML output (Element/SubElement/tostring),
# never to parse untrusted XML, so B405's parse-vulnerability warning is N/A here.
import xml.etree.ElementTree as ET  # nosec B405
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .cells import write_cell
from .exchange import (
    COLUMNS,
    EVIDENCE,
    FORMAT,
    JSON_COLUMNS,
    PROFILE_COLUMN,
    REDACTED,
    SHARE_SAFE,
    VERSION,
    VERSION_COLUMN,
    as_json,
    can_be_run,
    guarded,
)
from .models import END_YEAR, FIRST_YEAR, as_device_address

# The bridge passes on no larger file (``MAX_EXPORT_BYTES`` there). What a device says of
# itself is in the files as well, so a few uploads could fill any number of them.
MAX_BYTES = 60 * 1024 * 1024

Row = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Stamp:
    """What a file says of itself."""

    profile: str
    decimals: int | None = None  # that positions keep, in a share-safe file

    def says(self) -> dict[str, Any]:
        said: dict[str, Any] = {"format": FORMAT, "version": VERSION, "profile": self.profile}
        if self.profile == SHARE_SAFE:
            said |= {"coordinate_decimals": self.decimals, "times": "to the hour"}
        return said


@dataclass(frozen=True, slots=True)
class Format:
    """One kind of file: how it is written, and which observations have a place in it."""

    write: Callable[[Iterable[Row], Stamp], tuple[bytes, int]]
    positions_only: bool = False
    profiles: tuple[str, ...] = (SHARE_SAFE, EVIDENCE)
    # Whether it is for a public map: then it has what the app's own map shows, and of that
    # what WiGLE's format has a place for.
    for_wigle: bool = False
    # What of an observation is in it. What is not is not read, and takes no room.
    columns: tuple[str, ...] = tuple(COLUMNS)


class _Body:
    """The bytes of a file, as long as there is room for more."""

    def __init__(self, head: str, tail: str = "") -> None:
        self._parts = [head.encode("utf-8")]
        self._tail = tail.encode("utf-8")
        self._room = MAX_BYTES - len(self._parts[0]) - len(self._tail)
        self.rows = 0

    def add(self, text: str) -> bool:
        """One more row, if it still fits."""
        part = text.encode("utf-8")
        if len(part) > self._room:
            return False
        self._room -= len(part)
        self._parts.append(part)
        self.rows += 1
        return True

    def whole(self) -> tuple[bytes, int]:
        return b"".join([*self._parts, self._tail]), self.rows


# -- every column --------------------------------------------------------------------


_THREE_DECIMALS = re.compile(r"-?\d+\.\d{3}")


def _csv_text(cells: Iterable[Any], end: str) -> str:
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator=end).writerow(cells)
    return text.getvalue()


def _cell(value: Any) -> Any:
    """What stands in a table for a value.

    Where a point separates the thousands, a spreadsheet takes 54.512 for 54512. A fourth
    decimal keeps it from that and changes nothing.
    """
    if isinstance(value, float) and _THREE_DECIMALS.fullmatch(text := repr(value)):
        return f"{text}0"
    return guarded(value)


def _csv(rows: Iterable[Row], stamp: Stamp) -> tuple[bytes, int]:
    names = [*COLUMNS, VERSION_COLUMN, PROFILE_COLUMN]
    # The mark at the beginning tells a spreadsheet that this is UTF-8.
    body = _Body("\ufeff" + _csv_text(names, "\r\n"))
    for row in rows:
        cells = [_cell(row.get(name)) for name in COLUMNS]
        if not body.add(_csv_text([*cells, VERSION, stamp.profile], "\r\n")):
            break
    return body.whole()


def _members(row: Row) -> dict[str, Any]:
    """What a row says as an object: a column in which there is nothing is left out."""
    said = {}
    for name in COLUMNS:
        value = row.get(name)
        if name in JSON_COLUMNS and value is not None:
            value = as_json(value)
        if value not in (None, "", [], {}) and _is_json(value):
            said[name] = value
    return said


def _is_json(value: Any) -> bool:
    return not isinstance(value, float) or math.isfinite(value)


def _as_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _document(
    head: dict[str, Any], records: str, rows: Iterable[dict[str, Any]]
) -> tuple[bytes, int]:
    """A JSON document with a list in it that has one record on each line."""
    body = _Body(f'{_as_text(head)[:-1]},"{records}":[', "\n]}\n")
    for row in rows:
        if not body.add(f"{',' if body.rows else ''}\n{_as_text(row)}"):
            break
    return body.whole()


def _json(rows: Iterable[Row], stamp: Stamp) -> tuple[bytes, int]:
    return _document(stamp.says(), "observations", map(_members, rows))


# -- maps ----------------------------------------------------------------------------


def _with_position(rows: Iterable[Row]) -> Iterator[tuple[Row, float, float]]:
    for row in rows:
        latitude, longitude = row.get("latitude"), row.get("longitude")
        if isinstance(latitude, bool) or isinstance(longitude, bool):
            continue
        try:
            lat, lon = float(latitude), float(longitude)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            continue
        # At exactly 0, 0 is a receiver that has no fix (``map_layers.py``).
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):  # and is a number
            yield row, lat, lon


def _altitude(row: Row) -> float | None:
    try:
        altitude = float(row.get("altitude"))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    return altitude if math.isfinite(altitude) else None


def _geojson(rows: Iterable[Row], stamp: Stamp) -> tuple[bytes, int]:
    """RFC 7946. What the file says of itself is a member that the RFC does not know."""

    def features() -> Iterator[dict[str, Any]]:
        for row, lat, lon in _with_position(rows):
            said = _members(row)
            altitude = _altitude(row)
            number = {"id": said.pop("id")} if "id" in said else {}
            yield {
                "type": "Feature",
                **number,
                "geometry": {
                    "type": "Point",
                    "coordinates": [lon, lat] if altitude is None else [lon, lat, altitude],
                },
                "properties": {
                    name: value
                    for name, value in said.items()
                    if name not in ("latitude", "longitude", "altitude")
                },
            }

    head = {"type": "FeatureCollection", "cookie_jar": stamp.says()}
    return _document(head, "features", features())


# Characters XML 1.0 cannot carry at all (a node writes SSIDs and names
# byte for byte); ElementTree would write them and produce a broken file.
# A translation table rather than a character class: the set is a list of code
# points from the XML 1.0 ``Char`` production, and reads as one.
_XML_INVALID = dict.fromkeys(
    [
        *range(0x00, 0x09),  # C0 controls before tab
        0x0B,  # vertical tab
        0x0C,  # form feed
        *range(0x0E, 0x20),  # the rest of C0, after carriage return
        *range(0xD800, 0xE000),  # lone surrogates
        0xFFFE,
        0xFFFF,
    ],
    "\ufffd",
)


def _xml_text(value: Any, limit: int = 200) -> str:
    return str(value).translate(_XML_INVALID)[:limit]


def _placemark_name(row: Row, place: int) -> str:
    """A network name, else an address, never a redaction marker; or else its number."""
    for key in ("ssid", "mac"):
        value = row.get(key)
        if isinstance(value, str) and value and value != REDACTED:
            return value
    return f"Observation {row.get('id') or place}"


def _placemark(row: Row, lat: float, lon: float, place: int) -> str:
    placemark = ET.Element("Placemark")
    ET.SubElement(placemark, "name").text = _xml_text(_placemark_name(row, place))
    details = [
        f"Observed: {row.get('timestamp') or 'unknown'}",
        f"Technology: {row.get('technology') or row.get('radio_type') or 'unknown'}",
        f"Detection: {row.get('detection_category') or 'unknown'}",
        f"Vendor: {row.get('vendor_name') or 'unknown'}",
        f"RSSI: {row.get('rssi') if row.get('rssi') is not None else 'unknown'}",
    ]
    ET.SubElement(placemark, "description").text = _xml_text("\n".join(details), 2000)
    point = ET.SubElement(placemark, "Point")
    altitude = _altitude(row) or 0.0
    ET.SubElement(point, "coordinates").text = f"{lon:.8f},{lat:.8f},{altitude:.2f}"
    return ET.tostring(placemark, encoding="unicode")


_ABOUT_PROFILE = {
    SHARE_SAFE: "share-safe: addresses and names are hidden, positions and times are rounded. "
    "This is still personal data.",
    EVIDENCE: "evidence: the data as it was received. This is personal data.",
}


def _kml(rows: Iterable[Row], stamp: Stamp) -> tuple[bytes, int]:
    """OGC KML 2.2, in which the order of the elements is given: the placemarks come last."""
    document = ET.Element("Document")
    ET.SubElement(document, "name").text = "Observations of The Cookie Jar"
    ET.SubElement(document, "description").text = (
        f"Profile {_ABOUT_PROFILE[stamp.profile]} A placemark has the time, the kind, the maker "
        "and the signal; everything else is in a JSON or CSV export."
    )
    extended = ET.SubElement(document, "ExtendedData")
    for name, value in stamp.says().items():
        ET.SubElement(ET.SubElement(extended, "Data", name=name), "value").text = str(value)
    head = ET.tostring(document, encoding="unicode").removesuffix("</Document>")
    body = _Body(
        "<?xml version='1.0' encoding='utf-8'?>\n"
        f'<kml xmlns="http://www.opengis.net/kml/2.2">{head}',
        "</Document></kml>\n",
    )
    for row, lat, lon in _with_position(rows):
        if not body.add(_placemark(row, lat, lon, body.rows + 1)):
            break
    return body.whole()


# -- WiGLE ---------------------------------------------------------------------------

_WIGLE_COLUMNS = (
    "MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type"
)
_WIGLE_TYPES = {"WIFI": "WIFI", "BLE": "BLE", "BLUETOOTH": "BT"}
_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")


def _wigle(rows: Iterable[Row], _stamp: Stamp) -> tuple[bytes, int]:
    """WiGLE's CSV 1.6, with the columns that its own app writes. No file is sent there.

    It has a place for networks, Bluetooth devices and the cells of mobile networks, each
    with an address or a key, a time and a position. A name that a spreadsheet would run
    cannot be marked in it as in the other table, since WiGLE would take the mark for a part
    of the name. So a row with one is left out, as are all others that have no place in it.
    Most of those are not among the rows: the index is not asked for them.
    """
    app = "the-cookie-jar"
    about = {
        "appRelease": VERSION,
        "model": app,
        "release": VERSION,
        "device": app,
        "display": app,
        "board": app,
        "brand": app,
        "star": "Sol",
        "body": 3,
        "subBody": 0,
    }
    first = ",".join(["WigleWifi-1.6", *(f"{name}={value}" for name, value in about.items())])
    body = _Body(f"{first}\n{_WIGLE_COLUMNS}\n")
    for row, lat, lon in _with_position(rows):
        cells = _wigle_cells(row, lat, lon)
        if cells is not None and not body.add(_csv_text(cells, "\n")):
            break
    return body.whole()


def _wigle_cells(row: Row, lat: float, lon: float) -> list[Any] | None:
    radio = str(row.get("radio_type"))
    kind, key = _WIGLE_TYPES.get(radio, ""), as_device_address(str(row.get("mac") or ""))
    if radio == "CELLULAR":
        kind, key = write_cell(row) or ("", "")
    elif not _ADDRESS.fullmatch(key):
        return None
    seen = _wigle_time(row.get("timestamp"))
    texts = (row.get("ssid"), row.get("auth_mode"), row.get("rcois"))
    if not kind or seen is None or any(map(can_be_run, texts)):
        return None
    name, security, roaming = texts
    return [
        key,
        name,
        security,
        seen,
        row.get("channel"),
        row.get("frequency"),
        _whole_if_it_is(row.get("rssi")),
        lat,
        lon,
        _whole_if_it_is(_altitude(row)),
        _whole_if_it_is(row.get("accuracy")),
        roaming,
        _maker(row) if kind in ("BLE", "BT") else None,
        kind,
    ]


def _wigle_time(value: Any) -> str | None:
    """In UTC. A time that says no zone stands as it is."""
    try:
        moment = datetime.fromisoformat(str(value))
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC)
    except (ValueError, OverflowError):  # the first hours of the calendar have no UTC form
        return None
    if not FIRST_YEAR <= moment.year < END_YEAR:  # an earlier release stored one
        return None
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _maker(row: Row) -> int | None:
    """The number of a Bluetooth company, which the index holds as hexadecimal digits."""
    digits = str(row.get("bluetooth_company_id") or "")
    return int(digits, 16) if re.fullmatch(r"[0-9A-F]{4}", digits) else None


def _whole_if_it_is(value: Any) -> Any:
    return int(value) if isinstance(value, float) and value.is_integer() else value


_OF_KML = (
    *("id", "timestamp", "technology", "radio_type", "detection_category", "vendor_name"),
    *("mac", "ssid", "rssi", "latitude", "longitude", "altitude"),
)
_OF_WIGLE = (
    *("timestamp", "radio_type", "mac", "ssid", "auth_mode", "channel", "frequency", "rssi"),
    *("latitude", "longitude", "altitude", "accuracy", "rcois", "bluetooth_company_id"),
    *("record_type", "network_generation", "mcc", "mnc", "lac", "tac", "cell_id", "nci"),
)

FORMATS = {
    "csv": Format(_csv),
    "json": Format(_json),
    "kml": Format(_kml, positions_only=True, columns=_OF_KML),
    "geojson": Format(_geojson, positions_only=True),
    # It is made of addresses and exact positions, so there is no share-safe form of it.
    "wigle": Format(
        _wigle, positions_only=True, profiles=(EVIDENCE,), for_wigle=True, columns=_OF_WIGLE
    ),
}


def write_export(rows: Iterable[Row], fmt: str, stamp: Stamp) -> tuple[bytes, int]:
    """The file, and how many rows are in it."""
    chosen = FORMATS[fmt]
    if stamp.profile not in chosen.profiles:
        raise ValueError("unsupported_export_profile")
    return chosen.write(rows, stamp)
