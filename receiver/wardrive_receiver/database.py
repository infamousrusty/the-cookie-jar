"""Local SQLite index for uploads and normalised wardrive observations.

The original uploaded file remains the authoritative evidence artefact. This database is
an expendable, rebuildable index plus user annotations and an audit trail.
"""

from __future__ import annotations

import asyncio
import csv
import dataclasses
import hashlib
import json
import logging
import os
import re
import sqlite3
import string
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache, wraps
from operator import itemgetter
from pathlib import Path
from threading import RLock
from typing import Any

from .classification import classify, load_rules, normalise_rules
from .enrichment import OfflineRegistry, get_default_registry
from .map_layers import (
    DRIVE_CANDIDATES,
    DRIVE_MIN_SPAN_DEG,
    MAPPABLE_SQL,
    MAX_ZOOM,
    OPTED_IN_SQL,
    Area,
    asks_not_to_be_mapped,
    build_track,
    enclosing,
    fold_counts,
    grid_for,
    merge_cells,
)
from .models import CanonicalObservation
from .parser import ARCHIVE_LIMITS, ARCHIVE_MAX_RECORDS, _stream_record, iter_records

_LOGGER = logging.getLogger(__name__)

DB_SCHEMA_VERSION = 9

# The form in which an address identifies a device: surrounding ASCII white
# space removed, letters lowered. It is written once because SQLite uses an
# index on an expression only for a query that repeats the expression. The
# stored address and the candidate are both put through it by SQLite, so the
# two sides of the comparison cannot disagree about what "lowered" means.
_KEY_SQL = "lower(trim({}, ' ' || char(9,10,11,12,13)))"
_DEVICE_KEY_SQL = _KEY_SQL.format("mac")
_CANDIDATE_KEY_SQL = _KEY_SQL.format("?")
_ASCII_WHITE_SPACE = " \t\n\x0b\x0c\r"
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _device_signal_sql(device: str, order: str) -> str:
    """Constant SQL: the newest (``DESC``) or oldest (``ASC``) signal of one device.

    ``device`` names a row with ``technology`` and ``device_key``. The index is
    named so that this is one probe for each device: without it every device
    of a page read every record of its technology.
    """
    return (
        "(SELECT one.rssi FROM observations AS one INDEXED BY idx_obs_address "  # nosec B608 - both arguments are constants of this module
        f"WHERE one.technology={device}.technology "
        f"AND {_KEY_SQL.format('one.mac')}={device}.device_key AND one.rssi IS NOT NULL "
        f"ORDER BY COALESCE(one.timestamp,'') {order},one.id {order} LIMIT 1)"
    )


def device_key(mac: str) -> str:
    """The address as it identifies a device, for use outside a query.

    Mirrors ``_DEVICE_KEY_SQL`` as SQLite is normally built: only ASCII is
    folded. An address is hexadecimal; anything else in the field is matched
    as it was received. It is used to tell two rows of one upload apart, never
    compared with a stored value: that comparison is made by SQLite alone.
    """
    return mac.strip(_ASCII_WHITE_SPACE).translate(_ASCII_LOWER)


def lookup_fingerprint(
    registry: OfflineRegistry, rules: list[dict[str, Any]]
) -> tuple[str, dict[str, int]]:
    """A digest of the lookup data in effect, and how much of each kind there is.

    Taken over what was loaded, not over the files it came from: two
    installs that would label the same observation the same way have the same
    digest whatever mix of packaged, local and cached lists got them there, and
    any change that could alter a label changes the digest (review finding
    S8). Rules are kept in order because they are evaluated in order.
    """
    effective = {
        "schema": 1,
        "oui": registry.oui,
        "company_ids": {str(key): value for key, value in registry.company_ids.items()},
        "service_uuids": registry.service_uuids,
        "rules": rules,
    }
    # No ``default=``: a value that is not plain JSON has no fixed form, and a
    # digest that changes from run to run is worse than a refusal to start.
    canonical = json.dumps(effective, sort_keys=True, separators=(",", ":"))
    counts = {
        "oui": len(registry.oui),
        "company_ids": len(registry.company_ids),
        "service_uuids": len(registry.service_uuids),
        "rules": len(rules),
    }
    return hashlib.sha256(canonical.encode()).hexdigest(), counts


# SQLite serialises writers itself, but Home Assistant can leave an executor-thread
# operation running briefly after an async setup task is cancelled. Use a process-wide
# lock per canonical DB path so multiple receiver instances cannot initialise, migrate,
# restore, or ingest against the same file concurrently. It is for writing only: a read
# takes no lock, and sees the index as it was when the read began (``_read``).
_DB_LOCKS: dict[str, RLock] = {}
_DB_LOCKS_GUARD = RLock()


class NewerIndexError(RuntimeError):
    """A newer release wrote the index. This one leaves the file as it is."""

    def __init__(self, found: int) -> None:
        super().__init__(f"the index has version {found}, newer than {DB_SCHEMA_VERSION}")
        self.found = found


def _version_of(path: Path, mode: str) -> int:
    """The version an index has, read over a connection that never creates one."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=15)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
            return 0
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row and str(row[0]).isdigit() else 0
    finally:
        db.close()


def _serialized_sync_operation(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._operation_lock:
            return method(self, *args, **kwargs)

    return wrapper


ALLOWED_REVIEW_STATES = {"new", "reviewed", "interesting", "ignored"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _utc_iso(value: Any) -> str:
    """Return a receipt time in one canonical form: UTC, ISO 8601, ``+00:00``.

    Retention compares ``uploads.received_at`` as text, against an index.
    That is only correct if every stored value has the same shape, and senders
    of the original integration wrote both ``Z`` and ``+00:00``. A value with
    no zone is taken as UTC; one that cannot be read is replaced by now, so an
    upload can never be given a receipt time that hides it from retention.
    """
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return _now()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    try:
        return parsed.astimezone(UTC).isoformat()
    except (OverflowError, ValueError):
        return _now()


_LONGEST_NAME_KEPT = 64


@lru_cache(maxsize=1024)
def _fold(name: str) -> str:
    """A column's name as names are compared: no case, no separators.

    Remembered, because the same names come again with every record.
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _key(name: str) -> str:
    """The same for a name that an upload chose.

    One longer than any in this file is not remembered: what is stays small, whatever
    an upload holds.
    """
    return _fold(name) if len(name) <= _LONGEST_NAME_KEPT else _fold.__wrapped__(name)


class _Fields:
    """What a source record says, by folded name. Of two names that are one, the later counts."""

    __slots__ = ("_said",)

    def __init__(self, row: dict[str, Any]) -> None:
        self._said = {_key(name): value for name, value in row.items()}

    def pick(self, *aliases: str) -> Any:
        """What the first of these names says that says anything."""
        for alias in aliases:
            value = self._said.get(_fold(alias))
            if value is not None and str(value).strip() != "":
                return value
        return None


def _float(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        result = float(str(value).strip())
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


# SQLite stores integers in at most eight signed bytes. Binding anything larger
# raises OverflowError inside the insert, which would turn one hostile field
# (``"Channel": 1e40``) into a failed upload. Out-of-range numbers are not
# meaningful radio values, so they are dropped like any other unusable field;
# the source record is still kept verbatim in ``raw_json``.
_SQLITE_INT_MIN = -(2**63)
_SQLITE_INT_MAX = 2**63 - 1


def _storable_int(number: int) -> int | None:
    return number if _SQLITE_INT_MIN <= number <= _SQLITE_INT_MAX else None


def _int(value: Any) -> int | None:
    number = _float(value)
    return _storable_int(int(number)) if number is not None else None


def _hex_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        raw = str(value).strip()
        return _storable_int(int(raw, 16) if re.fullmatch(r"[0-9a-fA-F]{1,4}", raw) else int(raw))
    except (TypeError, ValueError, OverflowError):
        return None


def _timestamp(value: Any) -> str | None:
    """Normalise ISO, common CSV dates, and Biscuit Unix epoch timestamps."""
    if value is None or str(value).strip() == "":
        return None
    raw = str(value).strip()
    try:
        numeric = float(raw)
        if numeric > 0:
            return datetime.fromtimestamp(numeric, UTC).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        # Times are compared as text, so one with an offset is stored in UTC.
        # The first and last hours of the calendar have no UTC form.
        return (parsed.astimezone(UTC) if parsed.tzinfo else parsed).isoformat()
    except (ValueError, OverflowError):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt).isoformat()
            except ValueError:
                continue
    return raw[:100]


def _clip(value: Any, length: int = 2048) -> str | None:
    if value is None:
        return None
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    )
    return text[:length]


RADIO_ALIASES = {
    "WIFI": "WIFI",
    "WI-FI": "WIFI",
    "WI FI": "WIFI",
    "WLAN": "WIFI",
    "802.11": "WIFI",
    "AP": "WIFI",
    "ACCESS POINT": "WIFI",
    "BLE": "BLE",
    "BLUETOOTH LE": "BLE",
    "BLUETOOTH_LE": "BLE",
    "BLUETOOTH LOW ENERGY": "BLE",
    "BT": "BLUETOOTH",
    "BLUETOOTH": "BLUETOOTH",
    "BLUETOOTH CLASSIC": "BLUETOOTH",
    "CLASSIC BLUETOOTH": "BLUETOOTH",
    "LTE": "CELLULAR",
    "GSM": "CELLULAR",
    "NR": "CELLULAR",
    "5G": "CELLULAR",
    "CELL": "CELLULAR",
    "CELLULAR": "CELLULAR",
    "ZIGBEE": "ZIGBEE",
    "IEEE 802.15.4": "ZIGBEE",
    "IEEE802.15.4": "ZIGBEE",
    "802.15.4": "ZIGBEE",
    "THREAD": "THREAD",
    "MATTER": "MATTER",
    "MESH": "MESH",
    "MESH NETWORK": "MESH",
    "MESH NETWORKS": "MESH",
    "MESHTASTIC": "MESH",
    "LORA MESH": "MESH",
    "LORAWAN": "LORA",
    "LORA": "LORA",
    "ADS-B": "ADS_B",
    "ADS B": "ADS_B",
    "ADSB": "ADS_B",
    "1090 MHZ ADS-B": "ADS_B",
    "UNKNOWN": "UNKNOWN",
    "NONE": "UNKNOWN",
    "": "UNKNOWN",
}

CATEGORY_ALIASES = {
    "AIRTAG": "AIRTAG",
    "AIRTAGS": "AIRTAG",
    "AIR TAG": "AIRTAG",
    "AIR TAGS": "AIRTAG",
    "APPLE AIRTAG": "AIRTAG",
    "APPLE AIRTAGS": "AIRTAG",
    "FMNA": "FMNA_TRACKER",
    "FNMA": "FMNA_TRACKER",
    "FMNA TRACKER": "FMNA_TRACKER",
    "FNMA TRACKER": "FMNA_TRACKER",
    "FIND MY NETWORK ACCESSORY": "FMNA_TRACKER",
    "FIND MY NETWORK ACCESSORIES": "FMNA_TRACKER",
    "DULT": "DULT_TRACKER",
    "DULT TRACKER": "DULT_TRACKER",
    "DULT TRACKERS": "DULT_TRACKER",
    "FLOCK": "FLOCK",
    "FLOCK SIGNATURE": "FLOCK_SIGNATURE",
    "FLOCK SAFETY": "FLOCK",
    "FLOCK CAMERA": "FLOCK",
    "FLOCK CAMERAS": "FLOCK",
    "ALPR": "FLOCK",
    "ANPR": "FLOCK",
    "DRONE": "DRONE_REMOTE_ID",
    "DRONES": "DRONE_REMOTE_ID",
    "REMOTE ID": "DRONE_REMOTE_ID",
    "DRONE REMOTE ID": "DRONE_REMOTE_ID",
    "DRONE DETECTION": "DRONE_REMOTE_ID",
    "UAS REMOTE ID": "DRONE_REMOTE_ID",
    "ADS-B": "ADS_B",
    "ADS B": "ADS_B",
    "ADSB": "ADS_B",
    "IBEACON": "IBEACON",
    "IBEACONS": "IBEACON",
    "I-BEACON": "IBEACON",
    "I-BEACONS": "IBEACON",
    "I BEACON": "IBEACON",
    "I BEACONS": "IBEACON",
    "APPLE IBEACON": "IBEACON",
    "SMARTTAG": "SMARTTAG",
    "SMARTTAGS": "SMARTTAG",
    "SMART TAG": "SMARTTAG",
    "SMART TAGS": "SMARTTAG",
    "SAMSUNG SMARTTAG": "SMARTTAG",
    "SAMSUNG SMARTTAGS": "SMARTTAG",
    "SAMSUNG SMART TAG": "SMARTTAG",
    "SAMSUNG SMART TAGS": "SMARTTAG",
    "FLIPPER ZERO": "FLIPPER_ZERO",
    "FLIPPERZERO": "FLIPPER_ZERO",
    "FLIPPER": "FLIPPER_ZERO",
    "SKIMMER": "SKIMMER_SUSPECT",
    "SKIMMER SUSPECT": "SKIMMER_SUSPECT",
    "CARD SKIMMER": "SKIMMER_SUSPECT",
    "SKIMMER DETECTION": "SKIMMER_SUSPECT",
    "BT SKIMMER": "SKIMMER_SUSPECT",
    "AXON": "AXON",
    "AXON CAMERA": "AXON",
    "AXON BODY CAMERA": "AXON",
    "TASER": "AXON",
    "BODY WORN CAMERA": "AXON",
    "META": "META_SMART_GLASSES",
    "META GLASSES": "META_SMART_GLASSES",
    "META SMART GLASSES": "META_SMART_GLASSES",
    "RAY-BAN META": "META_SMART_GLASSES",
    "RAY BAN META": "META_SMART_GLASSES",
    "NYANBOX": "NYANBOX",
    "NYAN BOX": "NYANBOX",
    "NYANBOX DEVICE": "NYANBOX",
    "BISCUIT": "BISCUIT",
    "OTHER BISCUITS": "BISCUIT",
    "BISCUIT DEVICE": "BISCUIT",
    "BISCUIT NODE": "BISCUIT",
    "MESHTASTIC": "MESHTASTIC",
    "MESHTASTIC RADIO": "MESHTASTIC",
    "MESHTASTIC RADIOS": "MESHTASTIC",
    "MESHTASTIC NODE": "MESHTASTIC",
    "UNCLASSIFIED": "UNCLASSIFIED",
    "UNKNOWN": "UNCLASSIFIED",
    "OTHER": "OTHER",
}


def _normalise_label(value: Any) -> str:
    if not value:  # most of the fields that are asked for are not there
        return ""
    return re.sub(r"\s+", " ", str(value).strip()).upper().replace("_", " ")


def _radio_type(fields: _Fields) -> str:
    """Resolve transport technology without mistaking target labels for radios."""
    explicit = fields.pick(
        "radioType",
        "radio_type",
        "radioSource",
        "radio",
        "transport",
        "bearer",
        "networkTechnology",
        "networkType",
        "technology",
        "protocol",
    )
    if explicit is not None:
        label = _normalise_label(explicit)
        if label in RADIO_ALIASES and RADIO_ALIASES[label] != "UNKNOWN":
            return RADIO_ALIASES[label]
        if label in CATEGORY_ALIASES and label not in {"UNKNOWN", "UNCLASSIFIED", "OTHER"}:
            return "UNKNOWN"
        if label not in {"UNKNOWN", "NONE", "UNCLASSIFIED", "OTHER", ""}:
            cleaned = re.sub(r"[^A-Z0-9_+-]", "_", label).strip("_")
            return (cleaned or "UNKNOWN")[:40]

    frame_type = str(fields.pick("_record_type", "type") or "").upper()
    if frame_type in {"DATA:BT", "DATA:NODEBT"}:
        return "BLE"
    collection = _normalise_label(
        fields.pick("_source_collection", "sourceCollection", "collection")
    )
    collection_aliases = {
        "WIFI": "WIFI",
        "WI FI": "WIFI",
        "ADSB": "ADS_B",
        "ADS B": "ADS_B",
        "BLUETOOTH": "BLUETOOTH",
        "BT": "BLUETOOTH",
        "CELLULAR": "CELLULAR",
        "LTE": "CELLULAR",
        "FLOCK": "UNKNOWN",
        "MESHTASTIC": "MESH",
        "LORA": "LORA",
        "ZIGBEE": "ZIGBEE",
        "THREAD": "THREAD",
        "MATTER": "MATTER",
        "META": "BLE",
        "AXON": "BLE",
    }
    if collection in collection_aliases:
        return collection_aliases[collection]

    raw_type = fields.pick("Type", "recordType", "type")
    label = _normalise_label(raw_type)
    if label in RADIO_ALIASES:
        return RADIO_ALIASES[label]
    if label in CATEGORY_ALIASES:
        return "UNKNOWN"
    return "UNKNOWN"


def _detection_category(fields: _Fields) -> str:
    # Explicit classification fields take precedence over device names. Names are
    # then used only for conservative, well-known Biscuit signature labels; a match
    # is an index label, not proof that the physical device is that product.
    for field in (
        "detectionCategory",
        "detection_category",
        "classification",
        "category",
        "detection",
        "notableType",
        "targetCategory",
        "deviceCategory",
        "deviceClass",
        "alertCategory",
        "alertType",
        "signatureCategory",
        "signatureType",
        "targetType",
        "detectedType",
        "deviceType",
        "protocolName",
        "protocol",
        "technology",
        "transport",
        "networkType",
        "radioType",
        "radio_type",
        "radio",
    ):
        value = fields.pick(field)
        label = _normalise_label(value)
        if label in CATEGORY_ALIASES and CATEGORY_ALIASES[label] != "UNCLASSIFIED":
            return CATEGORY_ALIASES[label]
    raw_type = _normalise_label(fields.pick("Type", "recordType", "type"))
    if raw_type in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[raw_type]
    # Also accept the explicit protocol tag used by Biscuit's documented stream.
    if raw_type in {"FLOCK", "DATA:FLOCK"}:
        return "FLOCK"
    if raw_type in {"FLOCKSIG", "FLOCK_SIGNATURE", "DATA:FLOCKSIG"}:
        return "FLOCK_SIGNATURE"
    # Some exports expose only the named signature/advertised name, not a separate
    # detection field. Match bounded tokens/prefixes and retain the original row.
    names = [
        _normalise_label(fields.pick(field))
        for field in (
            "detectionName",
            "signature",
            "signatureName",
            "ruleName",
            "deviceName",
            "deviceModel",
            "advertisedName",
            "localName",
            "name",
            "model",
            "SSID",
            "ssid",
            "serviceName",
        )
    ]
    candidates = (
        (r"\bAIRTAG\b", "AIRTAG"),
        (r"\bFMNA\b|FIND MY NETWORK", "FMNA_TRACKER"),
        (r"\bDULT\b", "DULT_TRACKER"),
        (r"\bFLOCK\b|PENGUIN-\d|PIGVISION|FS EXT BATTERY", "FLOCK"),
        (r"\bREMOTE ID\b|\bDRONE\b", "DRONE_REMOTE_ID"),
        (r"\bADS[- ]?B\b", "ADS_B"),
        (r"\bIBEACON\b", "IBEACON"),
        (r"\bSMART ?TAG\b", "SMARTTAG"),
        (r"\bFLIPPER ?ZERO\b", "FLIPPER_ZERO"),
        (r"\bSKIMMER\b", "SKIMMER_SUSPECT"),
        (r"\bAXON\b|\bTASER\b", "AXON"),
        (r"\bMETA GLASSES\b|RAY.BAN META", "META_SMART_GLASSES"),
        (r"\bNYAN ?BOX\b", "NYANBOX"),
        (r"\bBISCUIT\b|\bCRUMB\b|\bT.DONGLE\b", "BISCUIT"),
        (r"\bMESHTASTIC\b", "MESHTASTIC"),
    )
    for name in names:
        if not name:
            continue
        for pattern, category in candidates:
            if re.search(pattern, name):
                return category
    return "UNCLASSIFIED"


def _expand_biscuit_event(fields: _Fields, source_row: int) -> dict[str, Any] | None:
    """The record in an earlier JSON event wrapper such as {type: DATA:AP, data: ...}, if it is one."""
    event_type = str(fields.pick("type", "frame", "eventType") or "").upper()
    if not event_type.startswith("DATA:"):
        return None
    if fields.pick("MAC", "BSSID", "SSID", "Name") is not None:
        return None
    frame = event_type.split(":", 1)[1]
    data = fields.pick("data", "fields", "payload")
    if isinstance(data, dict):
        expanded = dict(data)
        expanded.setdefault("_record_type", event_type)
        expanded.setdefault(
            "_source_collection",
            {
                "AP": "wifi",
                "NODEAP": "wifi",
                "BT": "bluetooth",
                "NODEBT": "bluetooth",
                "FLOCK": "flock",
            }.get(frame, "unknown"),
        )
        expanded.setdefault("type", event_type)
        return expanded
    if isinstance(data, str) and frame in {"AP", "NODEAP", "BT", "NODEBT", "FLOCK"}:
        try:
            cells = next(csv.reader([data], strict=True))
            expanded = _stream_record(frame, cells, source_row, strict_protocol=False)
            expanded["_event_wrapper"] = True
            return expanded
        except (ValueError, csv.Error, StopIteration):
            return None
    return None


def normalise_record(
    row: dict[str, Any],
    upload_id: str,
    source_row: int,
    registry: OfflineRegistry | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Map a supported source row into the canonical observation model."""
    raw_json = json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str)
    fields = _Fields(row)
    if (expanded := _expand_biscuit_event(fields, source_row)) is not None:
        row, fields = expanded, _Fields(expanded)
    mac = fields.pick(
        "MAC",
        "BSSID",
        "macAddress",
        "address",
        "deviceAddress",
        "bluetoothAddress",
        "btAddress",
    )
    ssid = fields.pick(
        "SSID",
        "name",
        "Name",
        "localName",
        "deviceName",
        "advertisedName",
        "bluetoothName",
        "serviceName",
    )
    radio_text = _radio_type(fields)
    base_category = _detection_category(fields)
    registry = registry or get_default_registry()
    classification = classify(row, radio_text, base_category, rules)
    category = classification.category
    vendor = registry.lookup_vendor(mac)
    company_raw = fields.pick(
        "companyId",
        "company_id",
        "bluetoothCompanyId",
        "MfgrId",
        "manufacturerId",
        "manufacturer_id",
    )
    company_name, company_id = registry.lookup_company(company_raw)
    service_names = registry.lookup_services(
        fields.pick(
            "serviceUUIDs",
            "serviceUUID",
            "serviceUuids",
            "advertisedServiceUUIDs",
            "serviceUUIDList",
            "uuids",
            "service_uuids",
        )
    )
    lat = _float(
        fields.pick(
            "CurrentLatitude", "Latitude", "lat", "gpsLatitude", "gps_lat", "latitudeDegrees"
        )
    )
    lon = _float(
        fields.pick(
            "CurrentLongitude",
            "Longitude",
            "lon",
            "lng",
            "gpsLongitude",
            "gps_lon",
            "longitudeDegrees",
        )
    )
    if lat is not None and not -90 <= lat <= 90:
        lat = None
    if lon is not None and not -180 <= lon <= 180:
        lon = None
    if lat is None or lon is None:
        lat = lon = None
    source_collection = fields.pick("_source_collection", "sourceCollection", "collection")
    record_type = fields.pick("_record_type", "recordType", "Type", "type")
    if not record_type and source_collection:
        record_type = str(source_collection).upper()

    record = CanonicalObservation(
        upload_id=upload_id,
        source_row=source_row,
        timestamp=_timestamp(
            fields.pick(
                "FirstSeen", "LastSeen", "timestamp", "time", "observedAt", "createdAt", "date"
            )
        ),
        radio_type=radio_text,
        detection_category=category,
        technology=classification.technology,
        classification_confidence=classification.confidence,
        classification_rule_id=classification.rule_id,
        classification_evidence=json.dumps(
            list(classification.evidence), ensure_ascii=False, separators=(",", ":")
        ),
        vendor_name=vendor["vendor_name"],
        vendor_prefix=vendor["vendor_prefix"],
        vendor_registry=vendor["vendor_registry"],
        address_flags=vendor["address_flags"],
        bluetooth_company_id=company_id,
        bluetooth_company_name=company_name,
        service_uuid_names=service_names,
        mcc=_clip(fields.pick("MCC", "mcc", "mobileCountryCode"), 8),
        mnc=_clip(fields.pick("MNC", "mnc", "mobileNetworkCode"), 8),
        lac=_clip(fields.pick("LAC", "lac", "locationAreaCode"), 32),
        tac=_clip(fields.pick("TAC", "tac", "trackingAreaCode"), 32),
        cell_id=_clip(fields.pick("CellID", "cellId", "cell_id", "CID", "cid", "eci"), 64),
        enodeb_id=_clip(fields.pick("eNodeB", "enodeb", "enodebId", "eNBID"), 32),
        nci=_clip(fields.pick("NCI", "nci", "nrCellIdentity"), 64),
        pci=_int(fields.pick("PCI", "pci", "physicalCellId")),
        band=_clip(fields.pick("Band", "band", "frequencyBand", "lteBand", "nrBand"), 32),
        network_generation=_clip(
            fields.pick(
                "NetworkGeneration",
                "networkGeneration",
                "radioTechnology",
                "generation",
                "RAT",
            ),
            32,
        ),
        rsrp=_float(fields.pick("RSRP", "rsrp", "rsrpDbm")),
        rsrq=_float(fields.pick("RSRQ", "rsrq", "rsrqDb")),
        sinr=_float(fields.pick("SINR", "sinr", "snr")),
        mac=_clip(mac, 200),
        ssid=_clip(ssid, 512),
        auth_mode=_clip(
            fields.pick("AuthMode", "authMode", "security", "Security", "authentication"), 200
        ),
        channel=_int(fields.pick("Channel", "channelNumber")),
        frequency=_int(fields.pick("Frequency", "frequencyMHz", "frequencyMhz")),
        rssi=_float(fields.pick("RSSI", "rssi", "signal", "signalStrength", "dbm")),
        latitude=lat,
        longitude=lon,
        altitude=_float(fields.pick("AltitudeMeters", "Altitude", "altitude", "altitudeM")),
        accuracy=_float(
            fields.pick("AccuracyMeters", "Accuracy", "accuracy", "horizontalAccuracy")
        ),
        rcois=_clip(fields.pick("RCOIs", "rcoi"), 2000),
        manufacturer_id=_clip(
            fields.pick(
                "MfgrId",
                "manufacturerId",
                "manufacturer_id",
                "companyId",
                "manufacturer",
                "vendor",
            ),
            200,
        ),
        service_uuids=_clip(
            fields.pick(
                "serviceUUIDs",
                "serviceUUID",
                "serviceUuids",
                "advertisedServiceUUIDs",
                "serviceUUIDList",
                "uuids",
                "service_uuids",
            ),
            2000,
        ),
        manufacturer_data=_clip(
            fields.pick(
                "manufacturerData",
                "manufacturerDataHex",
                "manufacturerSpecificData",
                "manufacturerSpecificBytes",
                "companyData",
                "mfgData",
                "Payload",
            ),
            4000,
        ),
        service_data=_clip(
            fields.pick(
                "serviceData",
                "serviceDataHex",
                "serviceSpecificData",
                "servicePayload",
                "service_data",
            ),
            4000,
        ),
        advertising_data=_clip(
            fields.pick(
                "advertisingData",
                "advertisingDataHex",
                "advertisingPayload",
                "advertisementData",
                "rawAdvertisingData",
                "advData",
                "advertisement",
                "broadcastData",
            ),
            8000,
        ),
        address_type=_clip(fields.pick("addressType", "macType", "bleAddressType"), 100),
        source_collection=_clip(source_collection, 80),
        node_mac=_clip(fields.pick("NodeMAC", "nodeMac", "node_mac"), 200),
        serial=_clip(fields.pick("Serial", "serial", "deviceSerial"), 200),
        method=_clip(
            fields.pick("Method", "method", "detectionMethodCode", "detectionMethod"), 100
        ),
        signature_code=_clip(fields.pick("SignatureCode", "signatureCode", "signature_code"), 100),
        signature_profile=_clip(
            fields.pick("SignatureProfile", "signatureProfile", "signature_profile"), 100
        ),
        sf_flags=_hex_int(fields.pick("SF", "sf", "sfFlags", "signatureFlags", "familyFlags")),
        spam_hint=_int(fields.pick("spamHint", "spam_hint")),
        record_type=_clip(record_type, 100),
        raw_json=raw_json,
    )
    return record.as_storage_dict()


# The columns the observation list and the export read, never raw_json.
_OBSERVATION_COLUMNS = (
    "id,upload_id,source_row,timestamp,radio_type,detection_category,mac,ssid,auth_mode,"
    "channel,frequency,rssi,latitude,longitude,altitude,accuracy,rcois,manufacturer_id,"
    "service_uuids,manufacturer_data,service_data,advertising_data,address_type,"
    "source_collection,node_mac,serial,method,signature_code,signature_profile,sf_flags,"
    "spam_hint,record_type,technology,classification_confidence,classification_rule_id,"
    "classification_evidence,vendor_name,vendor_prefix,vendor_registry,"
    "bluetooth_company_id,bluetooth_company_name,service_uuid_names,mcc,mnc,lac,tac,"
    "cell_id,enodeb_id,nci,pci,band,network_generation,rsrp,rsrq,sinr,review_status,note,"
    "map_excluded"
)


_MAP_INDEXES = (
    (
        "idx_obs_map_area",
        "latitude,longitude,radio_type,timestamp,detection_category,rssi,review_status",
    ),
    ("idx_obs_map_drive", "upload_id,timestamp,latitude,longitude,radio_type"),
)
# The index is named and not left to the planner. Without statistics it takes
# the index of whichever filter is an equality, such as the technology, and
# then reads the wide row of every match in the collection to find its position.
_ON_MAP_BY_AREA = "observations INDEXED BY idx_obs_map_area"
_ON_MAP_BY_DRIVE = "observations INDEXED BY idx_obs_map_drive"

# A network asks not to be mapped by its name, and not every record of it has
# the name: a hidden or cut-off one, or one from before its owner renamed it.
# So the rule covers each record of an address that has such a name anywhere in
# the index, whatever technology a record was labelled with. It is worked out
# when it is asked for, through two indexes, and never stored: deleting the
# upload that held the name takes the name with it.
_IS_OPTED_OUT_SQL = f"NOT ({OPTED_IN_SQL})"
_NETWORK_OPTED_IN_SQL = (
    f"id NOT IN (SELECT other.id FROM (SELECT DISTINCT {_DEVICE_KEY_SQL} AS its_key "  # nosec B608 - constants only
    f"FROM observations INDEXED BY idx_obs_opted_out "
    f"WHERE {_IS_OPTED_OUT_SQL} AND {_DEVICE_KEY_SQL}<>'') "
    "CROSS JOIN observations AS other INDEXED BY idx_obs_address "
    f"ON {_KEY_SQL.format('other.mac')}=its_key)"
)
# What a map layer, and a share-safe file, may show of an observation.
_ON_MAP = (MAPPABLE_SQL, _NETWORK_OPTED_IN_SQL)
_SHAREABLE = (OPTED_IN_SQL, _NETWORK_OPTED_IN_SQL)


def _map_source(filters: dict[str, Any], area: Area | None = None) -> tuple[str, str, list[Any]]:
    """What a map question reads from, and its WHERE clause with the bound values.

    One upload is a short range of its own index. A text search has to read the
    records themselves: for those the area only chooses which, because reading
    them in the order of their latitude is several times slower than in the
    order they are stored in.
    """
    where, args = _observation_where(always=_ON_MAP, **filters)
    within, box = area.where() if area else ("", [])
    if filters.get("upload_id"):
        source = _ON_MAP_BY_DRIVE
    elif filters.get("query", "").strip():
        source = "observations NOT INDEXED"
        if area:
            within = f"id IN (SELECT id FROM {_ON_MAP_BY_AREA} WHERE {MAPPABLE_SQL} AND {within})"  # nosec B608 - constant fragments; every value is bound
    else:
        source = _ON_MAP_BY_AREA
    return source, f"{where} AND {within}" if within else where, [*args, *box]


_SEARCHED_COLUMNS = (
    "mac",
    "ssid",
    "manufacturer_id",
    "service_uuids",
    "manufacturer_data",
    "service_data",
    "advertising_data",
    "rcois",
    "address_type",
    "node_mac",
    "serial",
    "method",
    "record_type",
    "raw_json",
)


def _like_any(*columns: str) -> str:
    """Constant SQL: one of ``columns`` contains the bound text, taken literally."""
    return "(" + " OR ".join(rf"{column} LIKE ? ESCAPE '\'" for column in columns) + ")"


_SEARCH_SQL = _like_any(*_SEARCHED_COLUMNS)


def _contains(text: str) -> str:
    """A LIKE pattern for ``text`` anywhere in a value.

    ``%`` and ``_`` are what the operator typed, not wildcards: a search for
    ``_nomap`` finds that and not every name with ``nomap`` after some letter.
    """
    return "%" + re.sub(r"([\\%_])", r"\\\1", text.strip()[:100]) + "%"


def _observation_where(
    *,
    query: str = "",
    radio_type: str = "",
    detection_category: str = "",
    upload_id: str = "",
    min_rssi: float | None = None,
    max_rssi: float | None = None,
    has_gps: bool = False,
    review_status: str = "",
    since: str = "",
    until: str = "",
    always: tuple[str, ...] = (),
) -> tuple[str, list[Any]]:
    """The WHERE clause shared by the observation list, the map and the export.

    Only fixed SQL fragments are joined; every value is a bound parameter.
    ``always`` holds further constant conditions that take no value.
    """
    clauses: list[str] = list(always)
    args: list[Any] = []
    if query.strip():
        clauses.append(_SEARCH_SQL)
        args.extend([_contains(query)] * len(_SEARCHED_COLUMNS))
    if radio_type and radio_type.lower() != "all":
        clauses.append("radio_type=?")
        args.append(radio_type.upper())
    if detection_category and detection_category.lower() != "all":
        clauses.append("detection_category=?")
        args.append(detection_category.upper())
    if upload_id:
        clauses.append("upload_id=?")
        args.append(upload_id)
    if min_rssi is not None:
        clauses.append("rssi>=?")
        args.append(float(min_rssi))
    if max_rssi is not None:
        clauses.append("rssi<=?")
        args.append(float(max_rssi))
    if has_gps:
        clauses.append("latitude IS NOT NULL AND longitude IS NOT NULL")
    if review_status and review_status != "all":
        clauses.append("review_status=?")
        args.append(review_status)
    if since:
        clauses.append("timestamp>=?")
        args.append(since[:10] + "T00:00:00" if len(since) == 10 else since[:40])
    if until:
        clauses.append("timestamp<=?")
        args.append(until[:10] + "T23:59:59.999999" if len(until) == 10 else until[:40])
    return ("WHERE " + " AND ".join(clauses) if clauses else ""), args


# The columns that ``normalise_record`` fills, in the order in which rows are stored.
_OBSERVED = tuple(field.name for field in dataclasses.fields(CanonicalObservation))
_in_order = itemgetter(*_OBSERVED)
_INSERT_OBSERVATION = (
    f"INSERT INTO observations ({','.join(_OBSERVED)},lookup_set_id) "  # nosec B608 - constants only
    f"VALUES ({','.join('?' * (len(_OBSERVED) + 1))})"
)
# How many rows are made, and stored, at a time: so many, or fewer if they are long.
BLOCK_ROWS = 1000
BLOCK_CHARACTERS = 1024 * 1024


class _Rows:
    """The rows of one upload, made out of its records.

    They come in blocks, each of them compressed JSON text. A row as Python's objects
    takes a kilobyte and a half, there can be a hundred thousand that wait to be stored,
    and most of what is in one is in the others too.
    """

    def __init__(
        self,
        records: Iterable[dict[str, Any]],
        upload_id: str,
        registry: OfflineRegistry,
        rules: list[dict[str, Any]],
    ) -> None:
        # What there has been so far.
        self.count = 0
        self.opted_out: set[str] = set()  # addresses with a name that asks not to be mapped
        self._made = self._make(records, upload_id, registry, rules)

    def _make(
        self,
        records: Iterable[dict[str, Any]],
        upload_id: str,
        registry: OfflineRegistry,
        rules: list[dict[str, Any]],
    ) -> Iterator[str]:
        for self.count, record in enumerate(records, start=1):
            row = normalise_record(record, upload_id, self.count, registry, rules)
            if asks_not_to_be_mapped(row["ssid"]):
                self.opted_out.add(device_key(str(row["mac"] or "")))
            yield json.dumps(_in_order(row))

    def blocks(self) -> Iterator[bytes]:
        for first in self._made:
            rows, size = [first], len(first)
            while size < BLOCK_CHARACTERS and len(rows) < BLOCK_ROWS:
                if (row := next(self._made, None)) is None:
                    break
                rows.append(row)
                size += len(row)
            yield zlib.compress(f"[{','.join(rows)}]".encode("ascii"), 1)


# As many new devices are described as one upload may ever make events for.
MAX_NEW_DEVICES = 100


class NewDevices(list[dict[str, Any]]):
    """New devices of an upload, up to :data:`MAX_NEW_DEVICES`. ``more`` is the rest."""

    more = 0


class _NewDevices:
    """The devices of an upload that the index does not know yet."""

    # Each candidate is one probe of ``idx_obs_address``, so the cost follows the size
    # of the upload and not of the index (review finding S2). ``INDEXED BY`` makes that
    # a condition of the statement: if the index could not answer it, it would fail
    # instead of quietly reading the table. A device whose observations have all been
    # purged is new again: nothing here outlives retention.
    # Both interpolated expressions are constants of this module; every value is a bound
    # parameter.
    _KNOWN = (
        "SELECT 1 FROM observations INDEXED BY idx_obs_address "  # nosec B608
        f"WHERE technology=? AND {_DEVICE_KEY_SQL}={_CANDIDATE_KEY_SQL} LIMIT 1"
    )
    # A network that asks not to be mapped makes no event, not even for a record of it
    # that came without the name or under another technology, now or in an earlier upload.
    _ASKED_BEFORE = (
        "SELECT 1 FROM observations INDEXED BY idx_obs_opted_out "  # nosec B608
        f"WHERE {_DEVICE_KEY_SQL}={_CANDIDATE_KEY_SQL} AND {_IS_OPTED_OUT_SQL} LIMIT 1"
    )

    def __init__(self, opted_out: set[str], received_at: Any) -> None:
        self.found = NewDevices()
        self._opted_out = opted_out
        self._received_at = received_at
        self._seen: set[tuple[str, str]] = set()

    def look_for(self, db: sqlite3.Connection, rows: list[list[Any]]) -> None:
        """Take in the next rows of the upload. To be asked before they are stored.

        Only the first record of a device is looked up, so rows of this upload that are
        stored already do not make it known.
        """
        for row in rows:
            item = dict(zip(_OBSERVED, row, strict=True))
            # The address exactly as it is about to be stored, so a later upload of
            # the same text finds this one.
            stored = str(item["mac"] or "")
            key = device_key(stored)
            if not key or key in self._opted_out:
                continue
            identity = (str(item["technology"] or "UNKNOWN").upper(), key)
            if identity in self._seen:
                continue
            self._seen.add(identity)
            if db.execute(self._KNOWN, (identity[0], stored)).fetchone():  # nosemgrep
                continue
            if db.execute(self._ASKED_BEFORE, (stored,)).fetchone():  # nosemgrep
                continue
            if len(self.found) == MAX_NEW_DEVICES:
                self.found.more += 1
                continue
            self.found.append(
                {
                    "mac": stored.strip(),
                    "technology": identity[0],
                    "radio_type": item["radio_type"],
                    "detection_category": item["detection_category"],
                    "vendor_name": item["vendor_name"],
                    "timestamp": item["timestamp"] or self._received_at,
                    "rssi": item["rssi"],
                    "ssid": item["ssid"],
                }
            )


class WardriveDatabase:
    """Synchronous sqlite layer; callers run methods in Home Assistant's executor."""

    def __init__(
        self,
        path: Path,
        registry_dir: Path | None = None,
        lookup_lists: list[dict[str, Any]] | None = None,
    ) -> None:
        # Fail fast if a future caller accidentally constructs this object on
        # Home Assistant's event loop: registry/rule loading below is blocking I/O.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError(
                "WardriveDatabase construction performs blocking I/O; "
                "use async_create_database() from Home Assistant"
            )
        self.path = Path(path)
        self.registry_dir = Path(registry_dir) if registry_dir else None
        self.lookup_lists = [dict(item) for item in lookup_lists or [] if isinstance(item, dict)]
        self._reload_lookup_data_sync()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_key = str(self.path.resolve())
        with _DB_LOCKS_GUARD:
            self._operation_lock = _DB_LOCKS.setdefault(lock_key, RLock())
        # Whether the write-ahead log still holds something: :meth:`empty_log_sync`.
        self.log_is_left = False
        try:
            os.chmod(self.path.parent, 0o700)  # nosemgrep
        except OSError:
            pass

    def _reload_lookup_data_sync(self) -> None:
        """Reload cached enrichment lists; this never performs network I/O."""
        self.registry = OfflineRegistry.load(
            custom_directory=self.registry_dir,
            extra_lists=self.lookup_lists,
        )
        default_rules = Path(__file__).parent / "data" / "classification_rules.json"
        custom_rules = (
            (self.registry_dir / "classification_rules.json") if self.registry_dir else None
        )
        remote_rules = [
            entry
            for source in self.lookup_lists
            if source.get("enabled", True) and source.get("kind") == "classification_rules"
            for entry in normalise_rules({"schema_version": 1, "rules": source.get("entries", [])})
        ]
        # A locally installed rules file remains the explicit offline override used
        # by earlier releases. Otherwise, administrator-approved cached lists are
        # evaluated before conservative shipped defaults.
        self.rules = (
            load_rules(custom_rules)
            if custom_rules and custom_rules.is_file()
            else [*remote_rules, *load_rules(default_rules)]
        )
        self.lookup_sha256, self.lookup_counts = lookup_fingerprint(self.registry, self.rules)

    @staticmethod
    def _lookup_set_id(db: sqlite3.Connection, sha256: str, counts: dict[str, int]) -> int:
        """The row for the lookup data in effect, made on first use.

        Called inside the transaction that writes the observations, so a set
        is recorded only if something was classified with it.
        """
        db.execute(
            "INSERT OR IGNORE INTO lookup_sets(sha256,first_used_at,summary_json) VALUES(?,?,?)",
            (sha256, _now(), json.dumps(counts, sort_keys=True, separators=(",", ":"))),
        )
        return int(db.execute("SELECT id FROM lookup_sets WHERE sha256=?", (sha256,)).fetchone()[0])

    @_serialized_sync_operation
    def reload_lookup_lists_sync(self, lookup_lists: list[dict[str, Any]]) -> None:
        """Atomically replace in-memory cached enrichment sources.

        Existing indexed observations are deliberately left unchanged; callers
        must make an explicit historical re-enrichment decision.
        """
        self.lookup_lists = [dict(item) for item in lookup_lists if isinstance(item, dict)]
        self._reload_lookup_data_sync()

    @_serialized_sync_operation
    def audit_action_sync(
        self, action: str, target_type: str, target_id: str, details: dict[str, Any]
    ) -> None:
        """Record a non-sensitive administrator action without retaining secret material."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO audit_log(created_at,action,target_type,target_id,details_json) VALUES(?,?,?,?,?)",
                (
                    _now(),
                    action[:80],
                    target_type[:80],
                    target_id[:128],
                    json.dumps(details, separators=(",", ":")),
                ),
            )

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        """Open the index for one look at it. No writer waits for that, or is waited for.

        Everything that is asked inside sees the index at one moment, the
        beginning, whatever is written meanwhile: that is what the write-ahead
        log gives a transaction.
        """
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("BEGIN")
            conn.execute("SELECT 1 FROM sqlite_master").fetchone()
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open one configured SQLite connection for writing and always close it.

        sqlite3.Connection's native context manager commits or rolls back but
        does not close the connection. This wrapper preserves that transaction
        behaviour while guaranteeing deterministic resource release.

        Each one ends with what :meth:`empty_log_sync` does, if nobody reads.
        """
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA temp_store=MEMORY")
            # Overwrite deleted rows with zeros. Without it a purged or erased
            # observation stays readable in the file's free pages until SQLite
            # happens to reuse them. Costs extra writes on delete only.
            conn.execute("PRAGMA secure_delete=ON")
            with conn:
                yield conn
            self._empty_log(conn, 0)
        finally:
            conn.close()

    def _empty_log(self, conn: sqlite3.Connection, wait: float) -> None:
        """Put the write-ahead log into the file, and wait so many seconds for readers.

        What is written, or overwritten, is in the log and not yet in the file while
        somebody reads what was there before. SQLite sees to that when the last
        connection closes, but not if that one only reads.
        """
        try:
            conn.execute(f"PRAGMA busy_timeout={int(wait * 1000)}")
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        except sqlite3.Error as err:
            # What was to be done is done, and stands.
            _LOGGER.warning(
                "the index could not be tidied up, and is asked again: error=%s",
                type(err).__name__,
            )
            busy = 1
        self.log_is_left = bool(busy)

    @_serialized_sync_operation
    def empty_log_sync(self, wait: float = 1.0) -> bool:
        """See to it that what was deleted or replaced is not on the disk any more.

        For after a change during which somebody was reading (``log_is_left``). Gives
        whether that is done now.
        """
        if self.log_is_left:
            try:
                conn = sqlite3.connect(self.path)
            except sqlite3.Error:
                return False
            try:
                self._empty_log(conn, wait)
            finally:
                conn.close()
        return not self.log_is_left

    def _stored_version_sync(self) -> int:
        """The version the index has now; 0 for a new one. Changes nothing in it.

        Opened read-only, because closing an ordinary connection moves what the
        write-ahead log still holds into the file.
        """
        if not self.path.exists():
            return 0
        try:
            return _version_of(self.path, "ro")
        except sqlite3.OperationalError as err:
            # A crash can leave half a transaction with its rollback journal, from
            # before the write-ahead log was on. SQLite undoes it before anything
            # else, and for that it has to write.
            if err.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            return _version_of(self.path, "rw")

    @_serialized_sync_operation
    def initialize_sync(self) -> None:
        """Create the index, or bring it up to date.

        An index with a higher version than this release knows is not touched:
        :class:`NewerIndexError`.
        """
        previous_version = self._stored_version_sync()
        if previous_version > DB_SCHEMA_VERSION:
            raise NewerIndexError(previous_version)
        with self._connect() as db:
            # Changing journal mode requires a stronger lock than ordinary reads. Only
            # request WAL when the database is not already in WAL mode.
            journal_mode = str(db.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            if journal_mode != "wal":
                resulting_mode = str(db.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
                if resulting_mode != "wal":
                    raise sqlite3.OperationalError("unable_to_enable_wal")
            db.execute("PRAGMA wal_autocheckpoint=1000")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS uploads (
                upload_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, format TEXT NOT NULL,
                content_type TEXT NOT NULL, sha256 TEXT NOT NULL, integrity_status TEXT NOT NULL DEFAULT 'verified', payload_bytes INTEGER NOT NULL,
                record_count INTEGER NOT NULL DEFAULT 0, archive_relative_path TEXT NOT NULL,
                indexed_at TEXT NOT NULL, source_metadata_json TEXT NOT NULL DEFAULT '{}',
                source_id TEXT, source_name TEXT
            );
            CREATE TABLE IF NOT EXISTS observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, upload_id TEXT NOT NULL REFERENCES uploads(upload_id) ON DELETE CASCADE,
                source_row INTEGER NOT NULL, timestamp TEXT, radio_type TEXT NOT NULL DEFAULT 'UNKNOWN', detection_category TEXT NOT NULL DEFAULT 'UNCLASSIFIED', mac TEXT, ssid TEXT,
                auth_mode TEXT, channel INTEGER, frequency INTEGER, rssi REAL, latitude REAL, longitude REAL,
                altitude REAL, accuracy REAL, rcois TEXT, manufacturer_id TEXT, service_uuids TEXT,
                manufacturer_data TEXT, service_data TEXT, address_type TEXT, source_collection TEXT, node_mac TEXT, serial TEXT, method TEXT,
                signature_code TEXT, signature_profile TEXT, sf_flags INTEGER, spam_hint INTEGER, record_type TEXT, raw_json TEXT NOT NULL,
                technology TEXT NOT NULL DEFAULT 'UNKNOWN', classification_confidence REAL NOT NULL DEFAULT 0,
                classification_rule_id TEXT NOT NULL DEFAULT 'builtin.no-match', classification_evidence TEXT NOT NULL DEFAULT '[]',
                vendor_name TEXT, vendor_prefix TEXT, vendor_registry TEXT, address_flags TEXT NOT NULL DEFAULT '{}',
                bluetooth_company_id TEXT, bluetooth_company_name TEXT, service_uuid_names TEXT NOT NULL DEFAULT '[]',
                mcc TEXT, mnc TEXT, lac TEXT, tac TEXT, cell_id TEXT, enodeb_id TEXT, nci TEXT,
                pci INTEGER, band TEXT, network_generation TEXT, rsrp REAL, rsrq REAL, sinr REAL,
                review_status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '', map_excluded INTEGER NOT NULL DEFAULT 0,
                UNIQUE(upload_id, source_row)
            );
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, action TEXT NOT NULL,
                target_type TEXT NOT NULL, target_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS migration_state (
                migration_key TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'pending',
                cursor INTEGER NOT NULL DEFAULT 0, rows_processed INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS lookup_sets (
                id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT NOT NULL UNIQUE,
                first_used_at TEXT NOT NULL, summary_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_obs_upload ON observations(upload_id, source_row);
            CREATE INDEX IF NOT EXISTS idx_obs_mac ON observations(mac);
            CREATE INDEX IF NOT EXISTS idx_obs_ssid ON observations(ssid);
            CREATE INDEX IF NOT EXISTS idx_obs_timestamp ON observations(timestamp);
            CREATE INDEX IF NOT EXISTS idx_obs_geo ON observations(latitude, longitude);
            CREATE INDEX IF NOT EXISTS idx_obs_type_rssi ON observations(radio_type, rssi);
            CREATE INDEX IF NOT EXISTS idx_upload_date ON uploads(received_at);
            """)
            upload_columns = {row[1] for row in db.execute("PRAGMA table_info(uploads)")}
            if "integrity_status" not in upload_columns:
                db.execute(
                    "ALTER TABLE uploads ADD COLUMN integrity_status TEXT NOT NULL DEFAULT 'verified'"
                )
            if "source_id" not in upload_columns:
                db.execute("ALTER TABLE uploads ADD COLUMN source_id TEXT")
            if "source_name" not in upload_columns:
                db.execute("ALTER TABLE uploads ADD COLUMN source_name TEXT")
            observation_columns = {row[1] for row in db.execute("PRAGMA table_info(observations)")}
            sprint3_columns = {
                "technology": "TEXT NOT NULL DEFAULT 'UNKNOWN'",
                "classification_confidence": "REAL NOT NULL DEFAULT 0",
                "classification_rule_id": "TEXT NOT NULL DEFAULT 'builtin.no-match'",
                "classification_evidence": "TEXT NOT NULL DEFAULT '[]'",
                "vendor_name": "TEXT",
                "vendor_prefix": "TEXT",
                "vendor_registry": "TEXT",
                "address_flags": "TEXT NOT NULL DEFAULT '{}'",
                "bluetooth_company_id": "TEXT",
                "bluetooth_company_name": "TEXT",
                "service_uuid_names": "TEXT NOT NULL DEFAULT '[]'",
                "mcc": "TEXT",
                "mnc": "TEXT",
                "lac": "TEXT",
                "tac": "TEXT",
                "cell_id": "TEXT",
                "enodeb_id": "TEXT",
                "nci": "TEXT",
                "pci": "INTEGER",
                "band": "TEXT",
                "network_generation": "TEXT",
                "rsrp": "REAL",
                "rsrq": "REAL",
                "sinr": "REAL",
            }
            for column, sql_type in sprint3_columns.items():
                if column not in observation_columns:
                    db.execute(  # nosemgrep
                        f"ALTER TABLE observations ADD COLUMN {column} {sql_type}"
                    )
            if "advertising_data" not in observation_columns:
                db.execute("ALTER TABLE observations ADD COLUMN advertising_data TEXT")
            for column, sql_type in (
                ("source_collection", "TEXT"),
                ("node_mac", "TEXT"),
                ("serial", "TEXT"),
                ("method", "TEXT"),
                ("signature_code", "TEXT"),
                ("signature_profile", "TEXT"),
                ("sf_flags", "INTEGER"),
                ("spam_hint", "INTEGER"),
            ):
                if column not in observation_columns:
                    db.execute(  # nosemgrep
                        f"ALTER TABLE observations ADD COLUMN {column} {sql_type}"
                    )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_obs_collection ON observations(source_collection)"
            )
            if "detection_category" not in observation_columns:
                # Keep bootstrap bounded: older databases may contain many observations.
                # Defer source-row classification to resumable batches after setup completes.
                db.execute(
                    "ALTER TABLE observations ADD COLUMN detection_category TEXT NOT NULL DEFAULT 'UNCLASSIFIED'"
                )
                db.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES('category_backfill_pending','1')"
                )
                db.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES('category_backfill_cursor','0')"
                )
            # Recover safely if an earlier release added the column but was interrupted
            # before completing its old synchronous backfill.
            pending_row = db.execute(
                "SELECT value FROM meta WHERE key='category_backfill_pending'"
            ).fetchone()
            if not pending_row:
                legacy_types = (
                    "AIRTAG",
                    "FMNA",
                    "FMNA_TRACKER",
                    "DULT_TRACKER",
                    "IBEACON",
                    "SMARTTAG",
                    "FLIPPER_ZERO",
                    "SKIMMER",
                    "AXON",
                    "META",
                    "META_SMART_GLASSES",
                    "NYANBOX",
                    "BISCUIT",
                    "MESHTASTIC",
                    "FLOCK",
                    "DRONE",
                    "DRONE_REMOTE_ID",
                    "ADS-B",
                    "ADS_B",
                )
                placeholders = ",".join("?" for _ in legacy_types)
                legacy = db.execute(  # nosemgrep
                    f"SELECT 1 FROM observations WHERE UPPER(radio_type) IN ({placeholders}) LIMIT 1",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                    legacy_types,
                ).fetchone()
                if legacy:
                    db.execute(
                        "INSERT OR REPLACE INTO meta(key,value) VALUES('category_backfill_pending','1')"
                    )
                    db.execute(
                        "INSERT OR REPLACE INTO meta(key,value) VALUES('category_backfill_cursor','0')"
                    )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_obs_category ON observations(detection_category)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_obs_device ON observations(technology,mac)")
            # First-seen lookups: one probe per candidate device instead of a
            # read of every device ever indexed (review finding S2). The
            # expression is a constant of this module, never input. Not a
            # partial index: SQLite then needs "mac IS NOT NULL" in the query
            # to use it, and with that term it prefers a range scan of
            # idx_obs_device over every address of the technology.
            db.execute(  # nosemgrep
                "CREATE INDEX IF NOT EXISTS idx_obs_address ON observations"
                f"({_DEVICE_KEY_SQL}, technology)"
            )
            # The same two in the other order, from before a question was asked
            # about an address alone. An older version makes it again.
            db.execute("DROP INDEX IF EXISTS idx_obs_device_key")
            if "lookup_set_id" not in observation_columns:
                # Which lookup data labelled the row. NULL means it was
                # labelled before this was recorded; it is never guessed.
                db.execute("ALTER TABLE observations ADD COLUMN lookup_set_id INTEGER")
            db.execute("CREATE INDEX IF NOT EXISTS idx_obs_vendor ON observations(vendor_name)")
            # The map: what it may show, in the order each question is asked,
            # with the columns its common filters need, so that counting a
            # city or following a drive never reads the wide rows themselves.
            # The condition is a constant of map_layers.py, never input.
            for name, columns in _MAP_INDEXES:
                db.execute(  # nosemgrep
                    f"CREATE INDEX IF NOT EXISTS {name} ON observations({columns}) "
                    f"WHERE {MAPPABLE_SQL}"
                )
            db.execute(  # nosemgrep
                "CREATE INDEX IF NOT EXISTS idx_obs_opted_out ON observations"
                f"({_DEVICE_KEY_SQL}) WHERE {_IS_OPTED_OUT_SQL}"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_obs_cell ON observations(mcc,mnc,cell_id)")
            has_observations = (
                db.execute("SELECT 1 FROM observations LIMIT 1").fetchone() is not None
            )
            now = _now()
            if has_observations and previous_version < 5:
                # The v2 pass rebuilds all canonical projections, including the v6 columns.
                db.execute(
                    """INSERT OR IGNORE INTO migration_state
                    (migration_key,state,cursor,rows_processed,started_at,updated_at,completed_at)
                    VALUES('canonical_reclassification_v2','pending',0,0,?,?,NULL)""",
                    (now, now),
                )
            elif has_observations and previous_version < 6:
                # Existing v5 data only needs the newly introduced signature projection.
                db.execute(
                    """INSERT OR IGNORE INTO migration_state
                    (migration_key,state,cursor,rows_processed,started_at,updated_at,completed_at)
                    VALUES('canonical_reclassification_v3','pending',0,0,?,?,NULL)""",
                    (now, now),
                )
            if has_observations and previous_version < 8:
                db.execute(
                    """INSERT OR IGNORE INTO migration_state
                    (migration_key,state,cursor,rows_processed,started_at,updated_at,completed_at)
                    VALUES('sprint3_enrichment_v1','pending',0,0,?,?,NULL)""",
                    (now, now),
                )
            if previous_version != DB_SCHEMA_VERSION:
                db.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
                    (str(DB_SCHEMA_VERSION),),
                )
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @_serialized_sync_operation
    def backfill_category_batch_sync(self, batch_size: int = 250) -> dict[str, int | bool]:
        """Resume canonical reclassification in bounded, commit-per-batch transactions."""
        batch_size = max(1, min(int(batch_size), 2000))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            migration = db.execute(
                """SELECT * FROM migration_state
                   WHERE migration_key LIKE 'canonical_reclassification_%' AND state!='completed'
                   ORDER BY started_at,migration_key LIMIT 1"""
            ).fetchone()
            migration_key = migration["migration_key"] if migration else None
            if not migration:
                db.commit()
                return {"done": True, "updated": 0, "last_id": 0, "errors": 0}
            cursor = int(migration["cursor"])
            rows = db.execute(
                "SELECT id,upload_id,source_row,raw_json FROM observations "
                "WHERE id>? ORDER BY id LIMIT ?",
                (cursor, batch_size),
            ).fetchall()
            updated = 0
            errors = 0
            derived_columns = (
                "timestamp",
                "radio_type",
                "detection_category",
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
                "rcois",
                "manufacturer_id",
                "service_uuids",
                "manufacturer_data",
                "service_data",
                "advertising_data",
                "address_type",
                "source_collection",
                "node_mac",
                "serial",
                "method",
                "signature_code",
                "signature_profile",
                "sf_flags",
                "spam_hint",
                "record_type",
                "raw_json",
            )
            set_clause = ",".join(f"{column}=?" for column in derived_columns)
            for old in rows:
                try:
                    original = json.loads(old["raw_json"] or "{}")
                    if not isinstance(original, dict):
                        original = {"value": original}
                    canonical = normalise_record(original, old["upload_id"], old["source_row"])
                    values = [canonical.get(column) for column in derived_columns]
                    db.execute(  # nosemgrep
                        # Relabelled here with the packaged data alone, which
                        # is not necessarily what is in effect: not recorded.
                        f"UPDATE observations SET {set_clause},lookup_set_id=NULL WHERE id=?",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                        (*values, old["id"]),
                    )
                    updated += 1
                except (ValueError, TypeError, RecursionError, OverflowError):
                    errors += 1
            last_id = int(rows[-1]["id"]) if rows else cursor
            done = len(rows) < batch_size
            now = _now()
            db.execute(
                """UPDATE migration_state SET cursor=?,rows_processed=rows_processed+?,
                   state=?,updated_at=?,completed_at=? WHERE migration_key=?""",
                (
                    last_id,
                    updated,
                    "completed" if done else "pending",
                    now,
                    now if done else None,
                    migration_key,
                ),
            )
            more_pending = db.execute(
                """SELECT 1 FROM migration_state
                   WHERE migration_key LIKE 'canonical_reclassification_%' AND state!='completed'
                   LIMIT 1"""
            ).fetchone()
            all_done = done and not more_pending
            db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('canonical_backfill_cursor',?)",
                (str(last_id),),
            )
            db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('canonical_backfill_pending',?)",
                ("0" if all_done else "1",),
            )
            db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('category_backfill_cursor',?)",
                (str(last_id),),
            )
            db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('category_backfill_pending',?)",
                ("0" if all_done else "1",),
            )
            db.commit()
            return {"done": all_done, "updated": updated, "last_id": last_id, "errors": errors}

    @_serialized_sync_operation
    def backfill_sprint3_batch_sync(self, batch_size: int = 250) -> dict[str, int | bool]:
        """Populate Sprint 3 derived fields in resumable batches without touching annotations."""
        batch_size = max(1, min(int(batch_size), 2000))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            migration = db.execute(
                "SELECT * FROM migration_state WHERE migration_key='sprint3_enrichment_v1' AND state!='completed'"
            ).fetchone()
            if not migration:
                db.commit()
                return {"done": True, "updated": 0, "last_id": 0, "errors": 0}
            cursor = int(migration["cursor"])
            rows = db.execute(
                "SELECT id,upload_id,source_row,raw_json FROM observations WHERE id>? ORDER BY id LIMIT ?",
                (cursor, batch_size),
            ).fetchall()
            derived_columns = (
                "timestamp",
                "radio_type",
                "detection_category",
                "technology",
                "classification_confidence",
                "classification_rule_id",
                "classification_evidence",
                "vendor_name",
                "vendor_prefix",
                "vendor_registry",
                "address_flags",
                "bluetooth_company_id",
                "bluetooth_company_name",
                "service_uuid_names",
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
            )
            set_clause = ",".join(f"{column}=?" for column in derived_columns)
            updated = errors = 0
            lookup_set_id = (
                self._lookup_set_id(db, self.lookup_sha256, self.lookup_counts) if rows else None
            )
            for old in rows:
                try:
                    original = json.loads(old["raw_json"] or "{}")
                    if not isinstance(original, dict):
                        original = {"value": original}
                    canonical = normalise_record(
                        original, old["upload_id"], old["source_row"], self.registry, self.rules
                    )
                    values = [canonical.get(column) for column in derived_columns]
                    db.execute(  # nosemgrep
                        f"UPDATE observations SET {set_clause},lookup_set_id=? WHERE id=?",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                        (*values, lookup_set_id, old["id"]),
                    )
                    updated += 1
                except (ValueError, TypeError, RecursionError, OverflowError):
                    errors += 1
            last_id = int(rows[-1]["id"]) if rows else cursor
            done = len(rows) < batch_size
            now = _now()
            db.execute(
                """UPDATE migration_state SET cursor=?,rows_processed=rows_processed+?,
                   state=?,updated_at=?,completed_at=? WHERE migration_key='sprint3_enrichment_v1'""",
                (last_id, updated, "completed" if done else "pending", now, now if done else None),
            )
            db.commit()
            return {"done": done, "updated": updated, "last_id": last_id, "errors": errors}

    def device_profiles_sync(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        query: str = "",
        technology: str = "",
        detection_category: str = "all",
        since: str = "",
        until: str = "",
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = min(max(1, page_size), 200)
        offset = (page - 1) * page_size
        clauses = ["mac IS NOT NULL", "TRIM(mac)!=''"]
        args: list[Any] = []
        if technology and technology.lower() != "all":
            clauses.append("technology=?")
            args.append(technology.upper())
        if detection_category and detection_category.lower() != "all":
            if detection_category.upper() == "FLOCK_FAMILY":
                clauses.append("detection_category IN (?,?)")
                args.extend(["FLOCK", "FLOCK_SIGNATURE"])
            else:
                clauses.append("detection_category=?")
                args.append(detection_category.upper())
        if query.strip():
            clauses.append(_like_any("mac", "vendor_name", "ssid"))
            args.extend([_contains(query)] * 3)
        if since:
            clauses.append("timestamp>=?")
            args.append(since[:10] + "T00:00:00" if len(since) == 10 else since[:40])
        if until:
            clauses.append("timestamp<=?")
            args.append(until[:10] + "T23:59:59.999999" if len(until) == 10 else until[:40])
        where = "WHERE " + " AND ".join(clauses)
        with self._read() as db:
            total = db.execute(  # nosemgrep
                f"SELECT COUNT(*) FROM (SELECT 1 FROM observations {where} GROUP BY technology,{_DEVICE_KEY_SQL})",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                args,
            ).fetchone()[0]
            # The page of devices first, then two probes for each device on it.
            rows = db.execute(  # nosemgrep
                f"""SELECT technology,mac,vendor_name,detection_categories,observations,
                    first_seen,last_seen,average_rssi,min_rssi,max_rssi,
                    {_device_signal_sql("page", "DESC")} AS latest_rssi,
                    {_device_signal_sql("page", "ASC")} AS first_rssi,sessions
                    FROM (SELECT technology,mac,{_DEVICE_KEY_SQL} AS device_key,
                        MAX(vendor_name) AS vendor_name,
                        GROUP_CONCAT(DISTINCT detection_category) AS detection_categories,
                        COUNT(*) AS observations,MIN(timestamp) AS first_seen,
                        MAX(timestamp) AS last_seen,AVG(rssi) AS average_rssi,
                        MIN(rssi) AS min_rssi,MAX(rssi) AS max_rssi,
                        COUNT(DISTINCT upload_id) AS sessions
                        FROM observations {where} GROUP BY technology,device_key
                        ORDER BY COALESCE(MAX(timestamp),'') DESC,device_key LIMIT ? OFFSET ?
                    ) AS page ORDER BY COALESCE(last_seen,'') DESC,device_key""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                [*args, page_size, offset],
            ).fetchall()
        items = [dict(row) for row in rows]
        for item in items:
            first, last = item.get("first_rssi"), item.get("latest_rssi")
            item["rssi_trend"] = (
                round(float(last) - float(first), 1)
                if first is not None and last is not None
                else None
            )
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        }

    def device_profile_sync(self, mac: str, technology: str = "") -> dict[str, Any] | None:
        address = str(mac or "").strip()[:200]
        if not address:
            return None
        with self._read() as db:
            clauses = [f"{_DEVICE_KEY_SQL}={_CANDIDATE_KEY_SQL}"]
            args: list[Any] = [address]
            if technology:
                clauses.append("technology=?")
                args.append(technology.upper())
            where = " AND ".join(clauses)
            summary = db.execute(  # nosemgrep
                f"""SELECT technology,mac,vendor_name,observations,first_seen,last_seen,
                    average_rssi,min_rssi,max_rssi,
                    {_device_signal_sql("device", "ASC")} AS first_rssi,
                    {_device_signal_sql("device", "DESC")} AS latest_rssi,sessions
                    FROM (SELECT technology,mac,{_DEVICE_KEY_SQL} AS device_key,
                        MAX(vendor_name) AS vendor_name,COUNT(*) AS observations,
                        MIN(timestamp) AS first_seen,MAX(timestamp) AS last_seen,
                        AVG(rssi) AS average_rssi,MIN(rssi) AS min_rssi,MAX(rssi) AS max_rssi,
                        COUNT(DISTINCT upload_id) AS sessions
                        FROM observations WHERE {where} GROUP BY technology,device_key LIMIT 1
                    ) AS device""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                args,
            ).fetchone()
            if not summary:
                return None
            history = db.execute(  # nosemgrep
                f"""SELECT id,upload_id,timestamp,radio_type,detection_category,ssid,rssi,
                    latitude,longitude,vendor_name,review_status FROM observations
                    WHERE {where} ORDER BY COALESCE(timestamp,'') DESC,id DESC LIMIT 250""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                args,
            ).fetchall()
        summary_dict = dict(summary)
        first, last = summary_dict.get("first_rssi"), summary_dict.get("latest_rssi")
        summary_dict["rssi_trend"] = (
            round(float(last) - float(first), 1) if first is not None and last is not None else None
        )
        return {"summary": summary_dict, "history": [dict(row) for row in history]}

    def map_sessions_sync(self, *, limit: int = 100) -> dict[str, Any]:
        """The newest uploads, and what the map can show of each."""
        limit = min(max(1, int(limit)), 500)
        with self._read() as db:
            rows = db.execute(  # nosemgrep
                f"""SELECT u.upload_id,u.received_at,u.format,u.record_count,
                    m.first_observed,m.last_observed,COALESCE(m.mapped,0) AS mapped_observations
                    FROM uploads u LEFT JOIN (
                        SELECT upload_id,COUNT(*) AS mapped,
                            MIN(timestamp) AS first_observed,MAX(timestamp) AS last_observed
                        FROM {_ON_MAP_BY_DRIVE} WHERE {" AND ".join(_ON_MAP)} GROUP BY upload_id
                    ) m ON m.upload_id=u.upload_id
                    ORDER BY u.received_at DESC LIMIT ?""",  # nosec B608 - a constant condition; the value is bound
                (limit,),
            ).fetchall()
        return {"items": [dict(row) for row in rows], "total": len(rows)}

    def migration_status_sync(self) -> dict[str, Any]:
        with self._read() as db:
            row = db.execute(
                """SELECT * FROM migration_state
                   WHERE migration_key LIKE 'canonical_reclassification_%' AND state!='completed'
                   ORDER BY started_at,migration_key LIMIT 1"""
            ).fetchone()
            if row is None:
                row = db.execute(
                    """SELECT * FROM migration_state
                       WHERE migration_key LIKE 'canonical_reclassification_%'
                       ORDER BY COALESCE(completed_at,updated_at) DESC,migration_key DESC LIMIT 1"""
                ).fetchone()
        return (
            dict(row)
            if row
            else {"migration_key": "canonical_reclassification_v1", "state": "not_required"}
        )

    def upload_exists_sync(self, upload_id: str) -> bool:
        with self._read() as db:
            return (
                db.execute("SELECT 1 FROM uploads WHERE upload_id=?", (upload_id,)).fetchone()
                is not None
            )

    def migration_statuses_sync(self) -> list[dict[str, Any]]:
        """Return bounded metadata for every resumable schema/data migration."""
        with self._read() as db:
            rows = db.execute(
                """SELECT migration_key,state,cursor,rows_processed,started_at,updated_at,completed_at
                   FROM migration_state ORDER BY started_at,migration_key"""
            ).fetchall()
        return [dict(row) for row in rows]

    def ingest_upload_sync(
        self,
        payload: bytes,
        metadata: dict[str, Any],
        archive_relative_path: str,
        *,
        include_new_devices: bool = False,
        records: Iterable[dict[str, Any]] | None = None,
        row_by_row: bool = False,
    ) -> int | tuple[int, NewDevices]:
        """Index one archived upload in a single transaction.

        Gives how many rows it has, and with ``include_new_devices`` also the devices
        that the index did not know.

        ``records`` is for a caller that has already checked the payload (the
        ingest listener, via ``parser.parse_upload``). Without it the payload
        is read here under the limits for what was accepted once, which is what
        archive recovery relies on.

        Most of the work is to make the rows out of the records. That happens
        first, so that another write waits only while they are stored. With
        ``row_by_row`` it happens while they are stored, for when nobody waits: then
        it does not matter how much memory all of them would take.
        """
        upload_id = str(metadata["submission_id"])
        fmt = str(metadata["format"])
        if records is None:
            records = iter_records(payload, fmt, ARCHIVE_LIMITS)
        with self._operation_lock:
            # Together: lookup lists can be replaced while the rows are made.
            registry, rules = self.registry, self.rules
            lookup_sha256, lookup_counts = self.lookup_sha256, self.lookup_counts
        rows = _Rows(records, upload_id, registry, rules)
        blocks: Iterable[bytes] = rows.blocks()
        if include_new_devices or not row_by_row:
            blocks = list(blocks)
        actual_sha256 = hashlib.sha256(payload).hexdigest()
        expected_sha256 = str(metadata.get("payload_sha256") or "")
        integrity_status = (
            "verified"
            if not expected_sha256 or expected_sha256 == actual_sha256
            else "hash_mismatch"
        )
        with self._operation_lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT sha256,record_count FROM uploads WHERE upload_id=?", (upload_id,)
            ).fetchone()
            if existing:
                if str(existing["sha256"]) != actual_sha256:
                    db.rollback()
                    raise ValueError("submission_id_conflict")
                # Exact replay is idempotent and must not erase analyst annotations.
                db.rollback()
                return int(existing["record_count"])
            db.execute(
                """INSERT INTO uploads
                (upload_id,received_at,format,content_type,sha256,integrity_status,payload_bytes,record_count,archive_relative_path,indexed_at,source_metadata_json,source_id,source_name)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    upload_id,
                    _utc_iso(metadata.get("received_at")),
                    fmt,
                    str(metadata.get("content_type", "")),
                    actual_sha256,
                    integrity_status,
                    len(payload),
                    0,  # until they are there
                    archive_relative_path,
                    _now(),
                    json.dumps(
                        metadata.get("source_metadata", {}),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    metadata.get("source_id"),
                    metadata.get("source_name"),
                ),
            )
            lookup_set_id = self._lookup_set_id(db, lookup_sha256, lookup_counts)
            new_devices = _NewDevices(rows.opted_out, metadata.get("received_at"))
            for block in blocks:
                some = json.loads(zlib.decompress(block))
                if include_new_devices:
                    new_devices.look_for(db, some)
                db.executemany(_INSERT_OBSERVATION, ((*row, lookup_set_id) for row in some))
            db.execute(
                "UPDATE uploads SET record_count=? WHERE upload_id=?", (rows.count, upload_id)
            )
        return (rows.count, new_devices.found) if include_new_devices else rows.count

    @_serialized_sync_operation
    def restore_archive_sync(
        self,
        archive_root: Path,
        verify: bool = False,
        failures: dict[str, str] | None = None,
    ) -> dict[str, int]:
        """Index missing archives; optionally re-hash every retained source to verify integrity.

        ``failures``, when given, is filled with one entry per archive that
        could not be indexed: its directory relative to ``archive_root`` mapped
        to ``"storage"`` (the disk or the database failed; the same archive may
        index next time) or ``"content"`` (the archive itself cannot be indexed
        and never will be). The caller decides what to do with each kind.
        """
        indexed = 0
        failed = 0
        verified = 0
        mismatched = 0
        present: set[str] = set()
        for metadata_path in archive_root.glob("incoming/*/*/metadata.json"):
            relative = str(metadata_path.parent.relative_to(archive_root)).replace(os.sep, "/")
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                upload_id = str(metadata["submission_id"])
                if not re.fullmatch(r"[a-fA-F0-9]{32}", upload_id):
                    continue
                present.add(upload_id)
                payload_files = list(metadata_path.parent.glob("payload.*"))
                exists = self.upload_exists_sync(upload_id)
                if len(payload_files) != 1:
                    failed += 1
                    if failures is not None:
                        failures[relative] = "content"
                    if exists:
                        status = "payload_missing" if not payload_files else "payload_ambiguous"
                        with self._connect() as db:
                            db.execute(
                                "UPDATE uploads SET integrity_status=? WHERE upload_id=?",
                                (status, upload_id),
                            )
                    continue
                if exists and not verify:
                    continue
                payload = payload_files[0].read_bytes()
                if exists and verify:
                    actual_hash = hashlib.sha256(payload).hexdigest()
                    stored = self.get_upload_sync(upload_id) or {}
                    expected_hash = str(metadata.get("payload_sha256") or "")
                    stored_hash = str(stored.get("sha256") or "")
                    integrity = (
                        "verified"
                        if actual_hash == stored_hash
                        and (not expected_hash or actual_hash == expected_hash)
                        else "hash_mismatch"
                    )
                    with self._connect() as db:
                        db.execute(
                            "UPDATE uploads SET integrity_status=? WHERE upload_id=?",
                            (integrity, upload_id),
                        )
                    if integrity == "verified":
                        verified += 1
                    else:
                        mismatched += 1
                    continue
                fmt = str(metadata.get("format", payload_files[0].suffix.lstrip("."))).lower()
                if fmt not in {"csv", "json", "biscuit_stream"}:
                    suffix = payload_files[0].suffix.lower()
                    fmt = (
                        "json"
                        if suffix == ".json"
                        else ("biscuit_stream" if suffix in {".txt", ".stream"} else "csv")
                    )
                metadata["format"] = fmt
                metadata["content_type"] = str(metadata.get("content_type", ""))
                metadata["payload_sha256"] = str(
                    metadata.get("payload_sha256") or hashlib.sha256(payload).hexdigest()
                )
                self.ingest_upload_sync(payload, metadata, relative, row_by_row=True)
                indexed += 1
            except (OSError, sqlite3.Error):
                failed += 1
                if failures is not None:
                    failures[relative] = "storage"
            except Exception:
                # Deliberately broad. One archive that cannot be indexed, for a
                # reason nobody listed in advance, must not stop every other
                # archive from being recovered or the process from starting.
                failed += 1
                if failures is not None:
                    failures[relative] = "content"
        # Never delete indexed observations automatically during recovery. The archive may
        # be on a temporarily unavailable or manually restored filesystem. Mark missing
        # originals so the administrator can investigate; explicit UI deletion is audited.
        missing = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = [r[0] for r in db.execute("SELECT upload_id FROM uploads")]
            for upload_id in existing:
                if upload_id not in present:
                    db.execute(
                        "UPDATE uploads SET integrity_status='archive_missing' WHERE upload_id=?",
                        (upload_id,),
                    )
                    missing += 1
        if verify:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO audit_log(created_at,action,target_type,target_id,details_json) VALUES(?,?,?,?,?)",
                    (
                        _now(),
                        "integrity_check",
                        "archive",
                        "all",
                        json.dumps(
                            {
                                "indexed": indexed,
                                "failed": failed,
                                "verified": verified,
                                "mismatched": mismatched,
                                "missing": missing,
                            },
                            separators=(",", ":"),
                        ),
                    ),
                )
        return {
            "indexed": indexed,
            "failed": failed,
            "verified": verified,
            "mismatched": mismatched,
            "missing": missing,
        }

    def integrity_check_sync(self, full: bool = True) -> dict[str, Any]:
        """Run SQLite integrity and foreign-key checks without modifying the DB."""
        pragma = "integrity_check" if full else "quick_check"
        with self._read() as db:
            pragma_rows = db.execute(f"PRAGMA {pragma}").fetchall()  # nosemgrep
            results = [str(row[0]) for row in pragma_rows]
            violations = [dict(row) for row in db.execute("PRAGMA foreign_key_check").fetchall()]
            schema = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = int(schema["value"]) if schema and str(schema["value"]).isdigit() else None
        return {
            "ok": results == ["ok"] and not violations,
            "check": pragma,
            "results": results,
            "foreign_key_violations": violations,
            "schema_version": version,
        }

    def backup_sync(self, destination: Path) -> dict[str, Any]:
        """Create a consistent online backup via sqlite3.Connection.backup()."""
        import uuid

        destination = Path(destination).expanduser().resolve()
        live_paths = {
            self.path.resolve(),
            Path(str(self.path) + "-wal").resolve(),
            Path(str(self.path) + "-shm").resolve(),
        }
        if destination in live_paths:
            raise ValueError("backup_destination_is_live_database_file")
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(destination.parent, 0o700)  # nosemgrep
        except OSError:
            pass
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
        try:
            with self._read() as source:
                target = sqlite3.connect(temporary)
                try:
                    source.backup(target, pages=256, sleep=0.01)
                    check = [
                        str(row[0]) for row in target.execute("PRAGMA integrity_check").fetchall()
                    ]
                    if check != ["ok"]:
                        raise sqlite3.DatabaseError("backup_integrity_check_failed")
                    target.execute("PRAGMA journal_mode=DELETE")
                    target.commit()
                finally:
                    target.close()
            os.chmod(temporary, 0o600)
            with temporary.open("rb") as handle:
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
            try:
                dir_fd = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        return {
            "path": str(destination),
            "sha256": digest,
            "bytes": destination.stat().st_size,
            "integrity": "ok",
        }

    @_serialized_sync_operation
    def restore_backup_sync(
        self, backup_path: Path, safety_backup_path: Path | None = None
    ) -> dict[str, Any]:
        """Validate and atomically restore a SQLite backup.

        A caller may request a safety snapshot of the current DB before replacement.
        Nothing else may have the DB open during restore: not another process, and
        no read of this one, because reads take no lock.
        """
        import uuid

        backup_path = Path(backup_path).expanduser().resolve()
        safety_path = (
            Path(safety_backup_path).expanduser().resolve()
            if safety_backup_path is not None
            else None
        )
        live_paths = {
            self.path.resolve(),
            Path(str(self.path) + "-wal").resolve(),
            Path(str(self.path) + "-shm").resolve(),
        }
        if backup_path in live_paths or not backup_path.is_file():
            raise ValueError("invalid_backup_path")
        if safety_path in live_paths | {backup_path}:
            raise ValueError("invalid_safety_backup_path")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.restore")
        source_uri = f"file:{backup_path.as_posix()}?mode=ro"
        source = sqlite3.connect(source_uri, uri=True, timeout=15)
        try:
            source_check = [
                str(row[0]) for row in source.execute("PRAGMA integrity_check").fetchall()
            ]
            if source_check != ["ok"]:
                raise sqlite3.DatabaseError("restore_source_integrity_check_failed")
            if self.path.exists() and safety_path is not None:
                self.backup_sync(safety_path)
            target = sqlite3.connect(temporary)
            try:
                source.backup(target, pages=256, sleep=0.01)
                target_check = [
                    str(row[0]) for row in target.execute("PRAGMA integrity_check").fetchall()
                ]
                if target_check != ["ok"]:
                    raise sqlite3.DatabaseError("restored_copy_integrity_check_failed")
                target.execute("PRAGMA journal_mode=DELETE")
                target.commit()
            finally:
                target.close()
        finally:
            source.close()
        try:
            os.chmod(temporary, 0o600)
            if self.path.exists():
                with self._connect() as current:
                    checkpoint = current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    if checkpoint and int(checkpoint[0]) != 0:
                        raise sqlite3.OperationalError("database_wal_checkpoint_busy")
            os.replace(temporary, self.path)
            for suffix in ("-wal", "-shm"):
                Path(str(self.path) + suffix).unlink(missing_ok=True)
            self.initialize_sync()
            try:
                dir_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        integrity = self.integrity_check_sync()
        if not integrity["ok"]:
            raise sqlite3.DatabaseError("restored_database_integrity_check_failed")
        return {
            "restored_from": str(backup_path),
            "safety_backup": str(safety_backup_path) if safety_backup_path else None,
            "integrity": integrity,
        }

    def stats_sync(self, archive_bytes: int = 0) -> dict[str, Any]:
        with self._read() as db:
            uploads = db.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]
            observations = db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
            gps = db.execute(  # nosemgrep
                f"SELECT COUNT(*) FROM {_ON_MAP_BY_AREA} WHERE {' AND '.join(_ON_MAP)}"  # nosec B608 - a constant condition
            ).fetchone()[0]
            recent = db.execute(
                "SELECT received_at,upload_id,record_count,format FROM uploads ORDER BY received_at DESC LIMIT 1"
            ).fetchone()
            types = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT radio_type,COUNT(*) FROM observations GROUP BY radio_type ORDER BY COUNT(*) DESC"
                )
            }
            categories = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT detection_category,COUNT(*) FROM observations GROUP BY detection_category ORDER BY COUNT(*) DESC"
                )
            }
            integrity_warnings = db.execute(
                "SELECT COUNT(*) FROM uploads WHERE integrity_status!='verified'"
            ).fetchone()[0]
        return {
            "uploads": uploads,
            "observations": observations,
            "mapped_observations": gps,
            "archive_bytes": archive_bytes,
            "integrity_warnings": integrity_warnings,
            "latest_upload": dict(recent) if recent else None,
            # A label is whatever a node sent; a hundred are more than a list can use.
            "radio_types": fold_counts(types, 100),
            "detection_categories": fold_counts(categories, 100),
        }

    def lookup_sets_sync(self) -> list[dict[str, Any]]:
        """Every set of lookup data that has labelled an observation, oldest first.

        ``current`` marks the one in effect now. A set stays listed after its
        last observation is purged: it holds a digest and four counts, nothing
        from a capture.
        """
        with self._read() as db:
            rows = db.execute(
                "SELECT id,sha256,first_used_at,summary_json FROM lookup_sets ORDER BY id"
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "sha256": str(row["sha256"]),
                "first_used_at": str(row["first_used_at"]),
                "entries": json.loads(row["summary_json"]),
                "current": row["sha256"] == self.lookup_sha256,
            }
            for row in rows
        ]

    def list_uploads_sync(
        self, page: int = 1, page_size: int = 25, query: str = ""
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = min(max(1, page_size), 100)
        offset = (page - 1) * page_size
        where = ""
        args: list[Any] = []
        if query.strip():
            where = "WHERE " + _like_any(
                "upload_id", "format", "sha256", "COALESCE(source_name,'')"
            )
            args = [_contains(query)] * 4
        with self._read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM uploads {where}", args).fetchone()[0]  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters nosemgrep
            rows = db.execute(  # nosemgrep
                f"SELECT upload_id,received_at,format,content_type,sha256,integrity_status,payload_bytes,record_count,indexed_at,archive_relative_path,source_id,source_name FROM uploads {where} ORDER BY received_at DESC LIMIT ? OFFSET ?",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                [*args, page_size, offset],
            ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        }

    def get_upload_sync(self, upload_id: str) -> dict[str, Any] | None:
        with self._read() as db:
            row = db.execute("SELECT * FROM uploads WHERE upload_id=?", (upload_id,)).fetchone()
        if not row:
            return None
        out = dict(row)
        try:
            out["source_metadata"] = json.loads(out.pop("source_metadata_json", "{}"))
        except (ValueError, TypeError):
            out["source_metadata"] = {}
        return out

    def list_observations_sync(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        query: str = "",
        radio_type: str = "",
        detection_category: str = "",
        upload_id: str = "",
        min_rssi: float | None = None,
        max_rssi: float | None = None,
        has_gps: bool = False,
        review_status: str = "",
        since: str = "",
        until: str = "",
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = min(max(1, page_size), 200)
        offset = (page - 1) * page_size
        where, args = _observation_where(
            query=query,
            radio_type=radio_type,
            detection_category=detection_category,
            upload_id=upload_id,
            min_rssi=min_rssi,
            max_rssi=max_rssi,
            has_gps=has_gps,
            review_status=review_status,
            since=since,
            until=until,
        )
        with self._read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM observations {where}", args).fetchone()[0]  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters nosemgrep
            rows = db.execute(  # nosemgrep
                f"""SELECT {_OBSERVATION_COLUMNS} FROM observations {where}
                ORDER BY COALESCE(timestamp,'') DESC,id DESC LIMIT ? OFFSET ?""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                [*args, page_size, offset],
            ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        }

    def map_summary_sync(self, **filters: Any) -> dict[str, Any]:
        """How many observations the map can show for these filters, and where they are."""
        source, where, args = _map_source(filters)
        with self._read() as db:
            total, *extremes = db.execute(  # nosemgrep
                "SELECT COUNT(*),MIN(latitude),MIN(longitude),MAX(latitude),MAX(longitude),"  # nosec B608 - constant fragments; every value is bound
                "MIN(CASE WHEN longitude>=0 THEN longitude END),"
                "MAX(CASE WHEN longitude<0 THEN longitude END) "
                f"FROM {source} {where}",
                args,
            ).fetchone()
        return {"total": total, "bounds": enclosing(*extremes) if total else None}

    def map_view_sync(self, area: Area, zoom: int, *, limit: int, **filters: Any) -> dict[str, Any]:
        """What to draw for one view: single observations, or counts where there are more.

        ``limit`` decides between the two. Counts always cover everything in
        view. At the closest zoom there is nothing left to zoom into, so the
        newest ``limit`` observations are given and ``truncated`` says so.
        """
        source, where, args = _map_source(filters, area)
        with self._read() as db:
            few = db.execute(  # nosemgrep
                f"SELECT COUNT(*) FROM (SELECT 1 FROM {source} {where} LIMIT ?)",  # nosec B608 - constant fragments; every value is bound
                [*args, limit + 1],
            ).fetchone()[0]
            if few > limit and zoom < MAX_ZOOM:
                grid = grid_for(area, zoom)
                counted = db.execute(  # nosemgrep
                    "SELECT CAST((latitude+90)/? AS INTEGER) AS y,CAST((longitude+180)/? AS INTEGER) AS x,"  # nosec B608 - constant fragments; every value is bound
                    "radio_type,COUNT(*),AVG(latitude),AVG(longitude) "
                    f"FROM {source} {where} GROUP BY y,x,radio_type",
                    [grid.lat_step, grid.lon_step, *args],
                ).fetchall()
                cells = merge_cells(counted)
                return {"cells": cells, "in_view": sum(cell["count"] for cell in cells)}
            total = few
            if few > limit:
                total = db.execute(f"SELECT COUNT(*) FROM {source} {where}", args).fetchone()[0]  # nosec B608 - constant fragments; every value is bound nosemgrep
            rows = db.execute(  # nosemgrep
                "SELECT id,substr(timestamp,1,40) AS timestamp,radio_type,detection_category,"  # nosec B608 - constant fragments; every value is bound
                "substr(mac,1,64) AS mac,substr(ssid,1,64) AS ssid,rssi,latitude,longitude,"
                f"review_status FROM {source} {where} ORDER BY id DESC LIMIT ?",
                [*args, limit],
            ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "in_view": total,
            "truncated": total > len(rows),
        }

    def map_tracks_sync(self, area: Area, *, limit: int, **filters: Any) -> dict[str, Any]:
        """The newest drives with a matching observation in view, each drawn whole.

        The filters and the area decide which drives; a drive's line follows
        every position the map may show of it. To work the lines out takes one of
        the receiver's two workers for reading, so its route lets one such
        question in at a time. An upload that is deleted meanwhile has no line.

        An upload can move by its positions and still leave no line: one stray
        position while parked, or records without a time. It must not take the
        place of a drive, so more uploads are looked at than are asked for.
        """
        candidates, more = self._drives_in_sync(area, limit * DRIVE_CANDIDATES, filters)
        drives: list[dict[str, Any]] = []
        for candidate in candidates:
            track = build_track(self._drive_fixes_sync(candidate["upload_id"]))
            if not track["segments"]:
                continue
            if len(drives) == limit:
                more = True
                break
            drives.append({**candidate, **track})
        return {"items": drives, "more": more}

    def _drives_in_sync(
        self, area: Area, limit: int, filters: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], bool]:
        within, box = area.where()
        where, args = _observation_where(always=_ON_MAP, **filters)
        with self._read() as db:
            # Upload by upload, newest first, until there are enough. A wide
            # view finds them at once; a close one passes over the other
            # uploads' positions in the index, and over those that never left
            # one place.
            rows = db.execute(  # nosemgrep
                "SELECT upload_id,received_at FROM uploads AS drive WHERE EXISTS "  # nosec B608 - constant fragments; every value is bound
                f"(SELECT 1 FROM {_ON_MAP_BY_DRIVE} {where} AND {within} "
                "AND observations.upload_id=drive.upload_id) AND "
                "(SELECT MAX(latitude)-MIN(latitude)>? OR MAX(longitude)-MIN(longitude)>? "
                f"FROM {_ON_MAP_BY_DRIVE} WHERE {MAPPABLE_SQL} "
                "AND observations.upload_id=drive.upload_id) "
                "ORDER BY received_at DESC,upload_id LIMIT ?",
                [*args, *box, DRIVE_MIN_SPAN_DEG, DRIVE_MIN_SPAN_DEG, limit + 1],
            ).fetchall()
        return [dict(row) for row in rows[:limit]], len(rows) > limit

    def _drive_fixes_sync(self, upload_id: str) -> list[tuple[Any, float, float]]:
        """One position for each moment of a drive: many records share a second.

        It is the position of one record, the one furthest south, and no
        average: on both sides of the 180th meridian the average longitude is
        somewhere else in the world. SQLite takes the other columns of a query
        with a single ``MIN`` from the row that has it. No upload holds more
        moments than records, so the limit cuts nothing off.
        """
        with self._read() as db:
            rows = db.execute(  # nosemgrep
                f"SELECT timestamp,MIN(latitude),longitude FROM {_ON_MAP_BY_DRIVE} "  # nosec B608 - a constant condition; the values are bound
                f"WHERE {' AND '.join(_ON_MAP)} AND upload_id=? AND timestamp IS NOT NULL "
                "GROUP BY timestamp ORDER BY timestamp LIMIT ?",
                (upload_id, ARCHIVE_MAX_RECORDS),
            ).fetchall()
        return [tuple(row) for row in rows]

    def get_observation_sync(self, observation_id: int) -> dict[str, Any] | None:
        with self._read() as db:
            row = db.execute("SELECT * FROM observations WHERE id=?", (observation_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        try:
            result["raw"] = json.loads(result.pop("raw_json"))
        except (ValueError, TypeError):
            result["raw"] = {}
        return result

    @_serialized_sync_operation
    def update_observation_sync(
        self,
        observation_id: int,
        *,
        note: str,
        review_status: str,
        map_excluded: bool,
        actor: str | None = None,
    ) -> bool:
        """Set an observation's analyst annotations. The original row is untouched.

        ``actor`` is the operator's pseudonymous account id, when known; it is
        recorded in the audit row, never the note's text.
        """
        if review_status not in ALLOWED_REVIEW_STATES:
            raise ValueError("invalid_review_status")
        note = note[:2000]
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM observations WHERE id=?", (observation_id,)).fetchone()
            if not row:
                return False
            db.execute(
                "UPDATE observations SET note=?,review_status=?,map_excluded=? WHERE id=?",
                (note, review_status, int(map_excluded), observation_id),
            )
            db.execute(
                "INSERT INTO audit_log(created_at,action,target_type,target_id,details_json) VALUES(?,?,?,?,?)",
                (
                    _now(),
                    "update_observation",
                    "observation",
                    str(observation_id),
                    json.dumps(
                        {
                            "review_status": review_status,
                            "map_excluded": map_excluded,
                            **({"actor": actor} if actor else {}),
                        },
                        separators=(",", ":"),
                    ),
                ),
            )
        return True

    @_serialized_sync_operation
    def delete_upload_sync(
        self, upload_id: str, action: str = "delete_upload", actor: str | None = None
    ) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT upload_id,sha256,record_count FROM uploads WHERE upload_id=?", (upload_id,)
            ).fetchone()
            if not row:
                return False
            details = {"sha256": row["sha256"], "record_count": row["record_count"]}
            if actor:
                details["actor"] = actor
            db.execute(
                "INSERT INTO audit_log(created_at,action,target_type,target_id,details_json) VALUES(?,?,?,?,?)",
                (_now(), action, "upload", upload_id, json.dumps(details, separators=(",", ":"))),
            )
            db.execute("DELETE FROM uploads WHERE upload_id=?", (upload_id,))
        return True

    @_serialized_sync_operation
    def canonicalise_receipt_times_sync(self) -> int:
        """Rewrite receipt times stored in any other form. Return how many changed.

        Rows written before ``_utc_iso`` existed may carry ``Z``, another
        offset, no zone or text that is not a time at all. Retention compares
        the column as text, so such a row could outlive its retention period,
        in the worst case for ever. Run once at start; it is a no-op on a
        database this version wrote.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT upload_id,received_at FROM uploads WHERE received_at NOT LIKE '%+00:00'"
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE uploads SET received_at=? WHERE upload_id=?",
                    (_utc_iso(row["received_at"]), row["upload_id"]),
                )
        return len(rows)

    @_serialized_sync_operation
    def canonicalise_observation_times_sync(self) -> int:
        """Rewrite observation times stored with an offset. Return how many changed.

        An older version kept the offset a time came with, and the filters
        compare the column as text. Run at each start: what to change is read
        from the index of the column alone, and is nothing on a database this
        version wrote.
        """
        with self._connect() as db:
            db.create_function("in_utc", 1, _timestamp, deterministic=True)
            changed = db.execute(
                """UPDATE observations SET timestamp=in_utc(timestamp) WHERE id IN (
                     SELECT id FROM observations INDEXED BY idx_obs_timestamp
                     WHERE timestamp LIKE '%__:__' AND timestamp NOT LIKE '%+00:00'
                       AND substr(timestamp,-6,1) IN ('+','-')
                       AND in_utc(timestamp)<>timestamp)"""
            )
        return changed.rowcount

    def upload_ids_sync(self) -> set[str]:
        """Return the id of every indexed upload, in one query."""
        with self._read() as db:
            return {str(row[0]) for row in db.execute("SELECT upload_id FROM uploads")}

    def uploads_received_before_sync(
        self, cutoff: datetime, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Return the oldest uploads received before ``cutoff``, for retention.

        Uses the ``received_at`` index; relies on ``_utc_iso`` having stored
        every receipt time in one canonical form.
        """
        if cutoff.tzinfo is None:
            raise ValueError("cutoff must be timezone-aware")
        limit = min(max(1, int(limit)), 1000)
        with self._read() as db:
            rows = db.execute(
                """SELECT upload_id,received_at,archive_relative_path FROM uploads
                   WHERE received_at < ? ORDER BY received_at LIMIT ?""",
                (cutoff.astimezone(UTC).isoformat(), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def audit_log_sync(self, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        page = max(1, page)
        page_size = min(max(1, page_size), 100)
        offset = (page - 1) * page_size
        with self._read() as db:
            total = db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
            rows = db.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ? OFFSET ?", (page_size, offset)
            ).fetchall()
        return {
            "items": [{**dict(r), "details": json.loads(r["details_json"] or "{}")} for r in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        }

    def export_observations_sync(
        self,
        *,
        limit: int = 5000,
        query: str = "",
        radio_type: str = "",
        detection_category: str = "",
        upload_id: str = "",
        min_rssi: float | None = None,
        max_rssi: float | None = None,
        has_gps: bool = False,
        since: str = "",
        until: str = "",
        review_status: str = "all",
        honour_opt_out: bool = False,
    ) -> dict[str, Any]:
        """Up to ``limit`` matching observations, newest first, and how many matched.

        ``honour_opt_out`` leaves out networks whose name asks not to be mapped
        (``map_layers.py``), for a file that is meant to be handed on.

        The rows and the count describe the same moment: an upload indexed
        meanwhile can neither repeat nor drop a row, as paging would.
        """
        limit = min(max(1, limit), 10000)
        where, args = _observation_where(
            query=query,
            radio_type=radio_type,
            detection_category=detection_category,
            upload_id=upload_id,
            min_rssi=min_rssi,
            max_rssi=max_rssi,
            has_gps=has_gps,
            review_status=review_status,
            since=since,
            until=until,
            always=_SHAREABLE if honour_opt_out else (),
        )
        with self._read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM observations {where}", args).fetchone()[0]  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters nosemgrep
            rows = db.execute(  # nosemgrep
                f"""SELECT {_OBSERVATION_COLUMNS} FROM observations {where}
                ORDER BY COALESCE(timestamp,'') DESC,id DESC LIMIT ?""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                [*args, limit],
            ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "truncated": total > limit}
