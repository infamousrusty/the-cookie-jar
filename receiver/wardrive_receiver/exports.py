"""Filtered, privacy-transformed observation export serializers."""

from __future__ import annotations

import csv
import io
import json
import math

# ElementTree is used only to SERIALISE KML output (Element/SubElement/tostring),
# never to parse untrusted XML, so B405's parse-vulnerability warning is N/A here.
import xml.etree.ElementTree as ET  # nosec B405
from typing import Any

EXPORT_FIELDS = [
    "id",
    "upload_id",
    "source_row",
    "timestamp",
    "technology",
    "radio_type",
    "detection_category",
    "classification_confidence",
    "classification_rule_id",
    "vendor_name",
    "vendor_prefix",
    "vendor_registry",
    "bluetooth_company_name",
    "service_uuid_names",
    "mac",
    "ssid",
    "auth_mode",
    "channel",
    "frequency",
    "rssi",
    "latitude",
    "longitude",
    "altitude",
    "accuracy",
    "mcc",
    "mnc",
    "lac",
    "tac",
    "cell_id",
    "enodeb_id",
    "nci",
    "pci",
    "band",
    "network_generation",
    "rsrp",
    "rsrq",
    "sinr",
    "review_status",
    "note",
    "map_excluded",
]
NUMERIC_FIELDS = {
    "id",
    "source_row",
    "classification_confidence",
    "channel",
    "frequency",
    "rssi",
    "latitude",
    "longitude",
    "altitude",
    "accuracy",
    "pci",
    "rsrp",
    "rsrq",
    "sinr",
    "map_excluded",
}


# First characters that make a spreadsheet read a cell as a formula (OWASP
# "CSV injection"), with their full-width forms, which some spreadsheet
# input paths fold to the ASCII ones.
_FORMULA_STARTS = frozenset("=+-@\t\r\n\uff1d\uff0b\uff0d\uff20")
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


def _value(row: dict[str, Any], key: str) -> Any:
    value = row.get(key)
    if isinstance(value, str) and value[:1] in _FORMULA_STARTS:
        if key in NUMERIC_FIELDS:
            try:
                float(value)
            except (TypeError, ValueError, OverflowError):
                return "'" + value
        else:
            return "'" + value
    return value


def _xml_text(value: Any, limit: int = 200) -> str:
    return str(value).translate(_XML_INVALID)[:limit]


def _placemark_name(row: dict[str, Any]) -> str:
    """A network name, else an address, never a redaction marker."""
    for key in ("ssid", "mac"):
        value = row.get(key)
        if isinstance(value, str) and value and value != "REDACTED":
            return value
    return f"Observation {row.get('id', '')}"


def _kml(items: list[dict[str, Any]]) -> bytes:
    kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
    document = ET.SubElement(kml, "Document")
    ET.SubElement(document, "name").text = "Wardrive observations"
    emitted = 0
    for row in items:
        latitude = row.get("latitude")
        longitude = row.get("longitude")
        if (
            latitude is None
            or longitude is None
            or isinstance(latitude, bool)
            or isinstance(longitude, bool)
        ):
            continue
        try:
            lat = float(latitude)
            lon = float(longitude)
        except (TypeError, ValueError, OverflowError):
            continue
        if not (
            math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180
        ):
            continue
        placemark = ET.SubElement(document, "Placemark")
        ET.SubElement(placemark, "name").text = _xml_text(_placemark_name(row))
        details = [
            f"Observed: {row.get('timestamp') or 'unknown'}",
            f"Technology: {row.get('technology') or row.get('radio_type') or 'unknown'}",
            f"Detection: {row.get('detection_category') or 'unknown'}",
            f"Vendor: {row.get('vendor_name') or 'unknown'}",
            f"RSSI: {row.get('rssi') if row.get('rssi') is not None else 'unknown'}",
        ]
        ET.SubElement(placemark, "description").text = _xml_text("\n".join(details), 2000)
        point = ET.SubElement(placemark, "Point")
        try:
            altitude = float(row.get("altitude") or 0)
            if not math.isfinite(altitude):
                altitude = 0.0
        except (TypeError, ValueError, OverflowError):
            altitude = 0.0
        ET.SubElement(point, "coordinates").text = f"{lon:.8f},{lat:.8f},{altitude:.2f}"
        emitted += 1
    ET.SubElement(document, "ExtendedData")
    ET.SubElement(
        document, "description"
    ).text = f"{emitted} geolocated observations; export privacy settings have been applied."
    # ElementTree's tostring is typed as returning Any for a str encoding; it
    # returns bytes for any encoding other than "unicode".
    rendered: bytes = ET.tostring(kml, encoding="utf-8", xml_declaration=True)
    return rendered


def serialise_export(items: list[dict[str, Any]], fmt: str) -> tuple[bytes, str, str]:
    """Serialise an already filtered and privacy-transformed record collection."""
    fmt = fmt.lower()
    if fmt == "json":
        data = [{key: row.get(key) for key in EXPORT_FIELDS if key in row} for row in items]
        return (
            (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(
                "utf-8"
            ),
            "application/json",
            "json",
        )
    if fmt == "csv":
        output = io.StringIO(newline="")
        writer = csv.DictWriter(
            output, fieldnames=EXPORT_FIELDS, extrasaction="ignore", lineterminator="\r\n"
        )
        writer.writeheader()
        for row in items:
            writer.writerow({key: _value(row, key) for key in EXPORT_FIELDS})
        return output.getvalue().encode("utf-8-sig"), "text/csv", "csv"
    if fmt == "kml":
        return _kml(items), "application/vnd.google-earth.kml+xml", "kml"
    raise ValueError("unsupported_export_format")
