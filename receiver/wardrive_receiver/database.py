"""Local SQLite index for uploads and normalised wardrive observations.

The original uploaded file remains the authoritative evidence artefact, and what people
wrote on its observations stands in a file beside it (``notes.py``). This database is
an expendable, rebuildable index of both, plus an audit trail.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import zlib
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from functools import wraps
from operator import itemgetter
from pathlib import Path
from threading import RLock
from typing import Any

from . import exchange, json_text, lines, notes, phone
from .categories import BY_RADIO, GROUP_OF, count_groups, group_of, level
from .categories import UNKNOWN as UNKNOWN_GROUP
from .cells import TECHNOLOGIES, read_cell
from .classification import (
    SHIPPED_RULES,
    Classification,
    classify,
    load_rules,
    normalise_rules,
)
from .detection import store as findings
from .detection.decisions import Decisions, put_into_index
from .detection.engine import Looked, look
from .detection.model import Found, Upload, View
from .devices import (
    OBSERVED,
    PAST,
    Devices,
    forget_past,
    forget_upload,
    heard_in,
    make_anew,
    remember,
)
from .enrichment import OfflineRegistry, get_default_registry
from .fields import (
    ADDRESS,
    AREA,
    BASE_STATION,
    CELL_ID,
    LATITUDE,
    LONGITUDE,
    NAME,
    NR_CELL_ID,
    TIME,
    TRACKING_AREA,
    Fields,
    read_event,
)
from .files import leftovers
from .map_layers import (
    DRIVE_CANDIDATES,
    DRIVE_MIN_SPAN_DEG,
    HAS_PLACE_SQL,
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
from .models import (
    END_YEAR,
    FIRST_YEAR,
    LABEL,
    CanonicalObservation,
    as_address,
    as_device_address,
    as_label,
)
from .notes import REVIEW_STATES
from .parser import ARCHIVE_LIMITS, ARCHIVE_MAX_RECORDS, iter_records
from .salvage import AUDIT_DELETED, take_over
from .schema import (
    DB_SCHEMA_VERSION,
    DEVICE_KEY_SQL,
    IS_OPTED_OUT_SQL,
    KEY_SQL,
    device_key,
    prepare,
)

_LOGGER = logging.getLogger(__name__)

_CANDIDATE_KEY_SQL = KEY_SQL.format("?")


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


def is_damage(err: BaseException) -> bool:
    """Whether SQLite says that the file is not, or not any more, a sound index."""
    code = getattr(err, "sqlite_errorcode", None)
    return code is not None and code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


@contextmanager
def _text_is_damage() -> Iterator[None]:
    """Say of text that is none what SQLite says of the rest: that the index is damaged.

    Python meets it where SQLite quotes the definition of a table in an error.
    """
    try:
        yield
    except UnicodeDecodeError as err:
        damage = sqlite3.DatabaseError("a text in the index is damaged")
        damage.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        raise damage from err


def _text(value: bytes) -> str:
    """One broken letter in the index does not take the rest of the text with it."""
    return value.decode("utf-8", "replace")


def version_of(path: Path, how: str = "mode=ro&immutable=1") -> int:
    """The version an index has, read over a connection that never creates one.

    0 for none. As it is by default this needs no room on the disk, and leaves out what
    is still in the write-ahead log.
    """
    with (
        _text_is_damage(),
        closing(sqlite3.connect(f"{path.resolve().as_uri()}?{how}", uri=True, timeout=15)) as db,
    ):
        db.text_factory = _text
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
            return 0
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row and str(row[0]).isdigit() else 0


def _serialized_sync_operation(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._operation_lock:
            return method(self, *args, **kwargs)

    return wrapper


@dataclasses.dataclass(frozen=True, slots=True)
class _Archived:
    """What the index says of an upload's file."""

    relative: str
    sha256: str
    status: str


def _compare(payload: Path, sha256: str, metadata: object) -> str:
    """Whether a stored file is the one that arrived, as ``integrity_status`` says it."""
    with payload.open("rb") as handle:
        found = hashlib.file_digest(handle, "sha256").hexdigest()
    expected = str(metadata.get("payload_sha256") or "") if isinstance(metadata, dict) else ""
    return "verified" if found == sha256 and expected in ("", found) else "hash_mismatch"


# Observations that are deleted in one transaction. Where the index holds half a million
# of them, that takes about 80 ms.
DELETE_BLOCK = 250


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _audit(
    db: sqlite3.Connection, action: str, target_type: str, target_id: str, details: dict[str, Any]
) -> None:
    """Write an entry of the audit log, in the transaction that ``db`` is in."""
    db.execute(
        "INSERT INTO audit_log(created_at,action,target_type,target_id,details_json) "
        "VALUES(?,?,?,?,?)",
        (_now(), action, target_type, target_id, json.dumps(details, separators=(",", ":"))),
    )


def _written_on(folder: Path) -> list[notes.Annotation] | None:
    """What people wrote on an upload, by the file in its folder; ``None`` if nobody can say."""
    try:
        return notes.read(folder)
    except notes.AnnotationsUnreadable as err:
        _LOGGER.error(
            "what was written on the observations of an upload cannot be read from its file, "
            "which is moved aside: upload_id=%s name=%s error=%s",
            folder.name,
            err.moved_to,
            err,
        )
        return None


class ObservationChanged(Exception):
    """The number of an observation is that of another one now: the index was made anew."""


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


def _whole(value: Any) -> int | None:
    """A whole number that the index held, which can have more digits than a float keeps."""
    text = str(value).strip()
    return _storable_int(int(text)) if re.fullmatch(r"-?[0-9]{1,19}", text) else _int(value)


def _hex_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        raw = str(value).strip()
        return _storable_int(int(raw, 16) if re.fullmatch(r"[0-9a-fA-F]{1,4}", raw) else int(raw))
    except (TypeError, ValueError, OverflowError):
        return None


_FIRST_SECOND = datetime(FIRST_YEAR, 1, 1, tzinfo=UTC).timestamp()
_END_SECOND = datetime(END_YEAR, 1, 1, tzinfo=UTC).timestamp()
_LONGEST_TIME = 64  # characters


def _timestamp(value: Any) -> str | None:
    """A time as the index holds it: ISO 8601, so that text sorts as time does.

    Read are seconds, milliseconds and smaller parts since 1970, ISO 8601 with or without
    separators, and the forms that CSV exports have. One with an offset is stored in UTC.
    What cannot be read is no time: it stays in the source record only.
    """
    raw = str(value).strip() if value is not None else ""
    if not raw or len(raw) > _LONGEST_TIME:
        return None
    parsed = None
    if (seconds := _float(raw)) is not None:
        while seconds > 1e11:  # after the year 5100 as seconds, 1973 as milliseconds
            seconds /= 1000
        if _FIRST_SECOND <= seconds < _END_SECOND:
            parsed = datetime.fromtimestamp(seconds, UTC)
    if parsed is None:
        parsed = _calendar_time(raw)
    if parsed is None or not FIRST_YEAR <= parsed.year < END_YEAR:
        return None
    return parsed.isoformat()


def _calendar_time(raw: str) -> datetime | None:
    raw = re.sub(r"\s*(?:Z|UTC|GMT)$", "+00:00", raw, flags=re.IGNORECASE)
    # Python takes the ninth digit of a row of them for what stands between date and time.
    if not raw.isdecimal() or len(raw) == 8:
        try:
            parsed = datetime.fromisoformat(raw)
            # The first and last hours of the calendar have no UTC form.
            return parsed.astimezone(UTC) if parsed.tzinfo else parsed
        except (ValueError, OverflowError):
            pass
    elif len(raw) != 14:
        return None
    for form in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y/%m/%d %H:%M:%S",
        "%Y%m%d%H%M%S",
    ):
        try:
            return datetime.strptime(raw, form)
        except ValueError:
            continue
    return None


def _clip(value: Any, length: int = 2048) -> str | None:
    if value is None:
        return None
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    )
    return text[:length]


def _address(value: Any) -> str | None:
    text = _clip(value)
    return None if text is None else as_device_address(text)


def _cell_key(value: Any) -> str | None:
    """What stands where an address does, for a cell of a mobile network."""
    text = _clip(value)
    return None if text is None else as_address(text)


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
    **dict.fromkeys(TECHNOLOGIES, "CELLULAR"),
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
    "NFC": "NFC",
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


_RADIO = (
    "radioType",
    "radioSource",
    "radio",
    "transport",
    "bearer",
    "networkTechnology",
    "networkType",
    "technology",
    "protocol",
)
_KIND = ("Type", "recordType")


def _radio_type(fields: Fields) -> str:
    """Resolve transport technology without mistaking target labels for radios."""
    explicit = fields.pick(*_RADIO)
    if explicit is not None:
        label = _normalise_label(explicit)
        if label in RADIO_ALIASES and RADIO_ALIASES[label] != "UNKNOWN":
            return RADIO_ALIASES[label]
        if label in CATEGORY_ALIASES and label not in {"UNKNOWN", "UNCLASSIFIED", "OTHER"}:
            return "UNKNOWN"
        if label not in {"UNKNOWN", "NONE", "UNCLASSIFIED", "OTHER", ""}:
            return as_label(label, "UNKNOWN")

    frame_type = str(fields.pick("_record_type", "type") or "").upper()
    if frame_type in {"DATA:BT", "DATA:NODEBT"}:
        return "BLUETOOTH" if _normalise_label(fields.pick("Type")) == "CLASSIC" else "BLE"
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

    label = _normalise_label(fields.pick(*_KIND))
    if label in RADIO_ALIASES:
        return RADIO_ALIASES[label]
    if label in CATEGORY_ALIASES:
        return "UNKNOWN"
    return "UNKNOWN"


def _cell_technology(fields: Fields) -> str:
    """What a mobile network's cell calls its technology, where it says which it is."""
    labels = (_normalise_label(fields.pick(name)) for name in (*_RADIO, *_KIND))
    return next((label for label in labels if label in TECHNOLOGIES), "")


def _detection_category(fields: Fields) -> str:
    # A category by the very name that it has here, as our own devices say it.
    for field in ("detectionCategory", "detection_category"):
        named = _normalise_label(fields.pick(field)).replace(" ", "_")
        if named in GROUP_OF and named not in BY_RADIO:
            return named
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
    raw_type = _normalise_label(fields.pick(*_KIND))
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


def _position(latitude: Any, longitude: Any) -> tuple[float, float] | tuple[None, None]:
    lat, lon = _float(latitude), _float(longitude)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    return lat, lon


def _reread(column: exchange.Column, value: Any) -> Any:
    if value is None:
        return None
    if column.kind is exchange.Kind.TEXT:
        return _clip(value, column.length)
    return _READERS[column.kind](value)


def _label(value: Any) -> str:
    """A label that an index had, and nothing where it is none."""
    text = str(value or "")
    return text if LABEL.fullmatch(text) else as_label(text, "")


_READERS: dict[exchange.Kind, Callable[[Any], Any]] = {
    exchange.Kind.ADDRESS: _address,
    exchange.Kind.LABEL: _label,
    exchange.Kind.TIME: _timestamp,
    exchange.Kind.REAL: _float,
    exchange.Kind.WHOLE: _whole,
}


def _read_again(
    row: dict[str, Any],
    raw_json: str,
    upload_id: str,
    source_row: int,
    registry: OfflineRegistry | None,
    rules: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """A record of a file that this project wrote, as it was in the index that it came from.

    What was heard is taken as it stands, and so is what the record was classified as: the
    other index may have had a rule or a field for it that is not here. The names of makers
    and services are looked up in this install's lists. The address stands in a share-safe
    file as hidden, so what the file says of the maker is all that is known.
    """
    said = {
        name: _reread(exchange.COLUMNS[name], value) for name, value in exchange.heard(row).items()
    }
    said["latitude"], said["longitude"] = _position(said["latitude"], said["longitude"])
    radio = said["radio_type"] = said["radio_type"] or "UNKNOWN"
    is_cell = radio == "CELLULAR"
    if is_cell and said["mac"]:
        said["mac"] = _cell_key(row["mac"])
    registry = registry or get_default_registry()
    is_hidden = row.get(exchange.PROFILE_COLUMN) == exchange.SHARE_SAFE
    company, said["bluetooth_company_id"] = registry.lookup_company(
        f"0x{said['bluetooth_company_id']}" if said["bluetooth_company_id"] else None
    )
    found = _stated(row, radio, is_hidden) or classify(
        row, radio, _detection_category(Fields(row)), rules
    )
    return CanonicalObservation(
        **said,
        **(
            _stated_maker(row)
            if is_hidden
            else registry.lookup_vendor(None if is_cell else said["mac"])
        ),
        upload_id=upload_id,
        source_row=source_row,
        technology=found.technology,
        detection_category=found.category,
        classification_confidence=found.confidence,
        classification_rule_id=found.rule_id,
        classification_evidence=json_text.write(found.evidence),
        bluetooth_company_name=company,
        service_uuid_names=registry.lookup_services(_stated_services(row) or said["service_uuids"]),
        raw_json=raw_json,
    ).as_storage_dict()


def _stated(row: dict[str, Any], radio: str, is_hidden: bool) -> Classification | None:
    """What the index that a record comes from had made of it, if that can be read."""
    category = _label(row.get("detection_category"))
    confidence = _float(row.get("classification_confidence"))
    rule = _clip(row.get("classification_rule_id"), 80)
    if not category or confidence is None or not 0 <= confidence <= 1 or not rule:
        return None
    if is_hidden and rule == exchange.REDACTED:
        return None
    reasons = [text for text in _stated_list(row, "classification_evidence") if type(text) is str]
    return Classification(
        radio, category, confidence, rule, tuple(reason[:200] for reason in reasons[:20])
    )


def _stated_list(row: dict[str, Any], column: str) -> list[Any]:
    """A column with a list in it: in a JSON file that is one, and in a table its text."""
    said = row.get(column)
    if isinstance(said, str):
        said = json_text.read(said)
    return said if isinstance(said, list) else []


def _stated_services(row: dict[str, Any]) -> list[Any]:
    """The services of a record. The column that has only their numbers can be cut or hidden."""
    services = _stated_list(row, "service_uuid_names")
    return [service.get("uuid") or "" for service in services if isinstance(service, dict)]


def _stated_maker(row: dict[str, Any]) -> dict[str, Any]:
    said = row.get("address_flags")
    if isinstance(said, str):
        said = json_text.read(said)
    flags = said if isinstance(said, dict) else {}
    return {
        "vendor_name": _clip(row.get("vendor_name") or None, 200),
        "vendor_prefix": None,
        "vendor_registry": _clip(row.get("vendor_registry") or None, 200),
        "address_flags": json.dumps(
            {name: flags.get(name) is True for name in ("locally_administered", "multicast")}
        ),
    }


def normalise_record(
    row: dict[str, Any],
    upload_id: str,
    source_row: int,
    registry: OfflineRegistry | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Map a supported source row into the canonical observation model."""
    raw_json = json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str)
    if row.get("_source_format") == exchange.FORMAT:
        return _read_again(row, raw_json, upload_id, source_row, registry, rules)
    fields = Fields(row)
    if (expanded := read_event(fields)) is not None:
        row, fields = expanded, Fields(expanded)
    mac = fields.pick(*ADDRESS)
    ssid = fields.pick(*NAME)
    radio_text = _radio_type(fields)
    registry = registry or get_default_registry()
    # What a detector on a phone says is a claim. No name in it makes more of it than that.
    classification = (
        phone.classify(row, radio_text)
        if row.get("_source_format") == phone.FORMAT
        else classify(row, radio_text, _detection_category(fields), rules)
    )
    category = classification.category
    # The key of a mobile network's cell stands where an address does, and is not one.
    is_cell = radio_text == "CELLULAR"
    vendor = registry.lookup_vendor(None if is_cell else mac)
    cell = read_cell(_cell_technology(fields), mac) if is_cell else {}

    def of_cell(column: str, *aliases: str) -> Any:
        value = fields.pick(*aliases)
        return cell.get(column) if value is None else value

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
    lat, lon = _position(fields.pick(*LATITUDE), fields.pick(*LONGITUDE))
    source_collection = fields.pick("_source_collection", "sourceCollection", "collection")
    record_type = fields.pick("_record_type", "recordType", "Type", "type")
    if not record_type and source_collection:
        record_type = str(source_collection).upper()

    record = CanonicalObservation(
        upload_id=upload_id,
        source_row=source_row,
        timestamp=next(filter(None, map(_timestamp, fields.each(*TIME))), None),
        radio_type=radio_text,
        detection_category=category,
        technology=classification.technology,
        classification_confidence=classification.confidence,
        classification_rule_id=classification.rule_id,
        classification_evidence=json_text.write(classification.evidence),
        vendor_name=vendor["vendor_name"],
        vendor_prefix=vendor["vendor_prefix"],
        vendor_registry=vendor["vendor_registry"],
        address_flags=vendor["address_flags"],
        bluetooth_company_id=company_id,
        bluetooth_company_name=company_name,
        service_uuid_names=service_names,
        mcc=_clip(of_cell("mcc", "MCC", "mobileCountryCode"), 8),
        mnc=_clip(of_cell("mnc", "MNC", "mobileNetworkCode"), 8),
        lac=_clip(of_cell("lac", *AREA), 32),
        tac=_clip(of_cell("tac", *TRACKING_AREA), 32),
        cell_id=_clip(of_cell("cell_id", *CELL_ID), 64),
        enodeb_id=_clip(fields.pick(*BASE_STATION), 32),
        nci=_clip(of_cell("nci", *NR_CELL_ID), 64),
        pci=_int(fields.pick("PCI", "pci", "physicalCellId")),
        band=_clip(fields.pick("Band", "band", "frequencyBand", "lteBand", "nrBand"), 32),
        network_generation=_clip(
            of_cell(
                "network_generation", "networkGeneration", "radioTechnology", "generation", "RAT"
            ),
            32,
        ),
        rsrp=_float(fields.pick("RSRP", "rsrp", "rsrpDbm")),
        rsrq=_float(fields.pick("RSRQ", "rsrq", "rsrqDb")),
        sinr=_float(fields.pick("SINR", "sinr", "snr")),
        mac=_cell_key(mac) if is_cell else _address(mac),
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
        node_mac=_address(fields.pick("NodeMAC", "nodeMac", "node_mac")),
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


# So many characters are read for one export. Ten thousand ordinary rows have an eighth of it.
MAX_EXPORT_TEXT = 32 * 1024 * 1024

# The columns the observation list reads, never raw_json.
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
_NETWORK_OPTED_IN_SQL = (
    f"id NOT IN (SELECT other.id FROM (SELECT DISTINCT {DEVICE_KEY_SQL} AS its_key "  # nosec B608 - constants only
    f"FROM observations INDEXED BY idx_obs_key_opted_out "
    f"WHERE {IS_OPTED_OUT_SQL} AND {DEVICE_KEY_SQL}<>'') "
    "CROSS JOIN observations AS other INDEXED BY idx_obs_key "
    f"ON {KEY_SQL.format('other.mac')}=its_key)"
)
# What a map layer, and a share-safe file, may show of an observation.
_ON_MAP = (MAPPABLE_SQL, _NETWORK_OPTED_IN_SQL)
_SHAREABLE = (OPTED_IN_SQL, _NETWORK_OPTED_IN_SQL)
# What a file for a public map may have: what the app's own map has, and of that the kinds
# that WiGLE knows, at a time. So the most rows of a file are counted among those. The plus
# keeps SQLite from looking up each kind and sorting them all: they are read by their time.
_FOR_WIGLE = (
    *_ON_MAP,
    "+radio_type IN ('WIFI','BLE','BLUETOOTH','CELLULAR') AND timestamp IS NOT NULL",
)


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


# As the database indexes hold them (``schema.py``), so that a page is read and not sorted.
_NEWEST_FIRST = "ORDER BY timestamp DESC,id DESC"


def _in_group(column: str, group: str) -> tuple[str, list[str]]:
    """The condition for one of ``categories.GROUPS``. What is in none is unknown."""
    names = [name for name, its in GROUP_OF.items() if its == group or group == UNKNOWN_GROUP]
    word = "NOT IN" if group == UNKNOWN_GROUP else "IN"
    return f"{column} {word} ({','.join('?' * len(names))})", names


#: The orders in which devices can be asked for. What is not known comes last.
DEVICE_ORDERS = {
    "last": "last_heard DESC",
    "first": "first_heard DESC",
    "name": "name IS NULL,name COLLATE NOCASE",
    "address": "address_key",
    "maker": "vendor IS NULL,vendor COLLATE NOCASE,address_key",
    "product": "product IS NULL,product COLLATE NOCASE,address_key",
    "kind": "category,last_heard DESC",
    "technology": "technology,last_heard DESC",
    "often": "times DESC",
    "signal": "rssi_max IS NULL,rssi_max DESC",
}
# What the rules in use say of brand and model, by the rule that named a device.
_WITH_PRODUCTS = """devices LEFT JOIN (
    SELECT json_extract(value,'$[0]') AS its_rule,json_extract(value,'$[1]') AS product
    FROM json_each(?)) ON its_rule=rule"""


def _device(
    row: sqlite3.Row, products: Mapping[str, tuple[str | None, str | None]]
) -> dict[str, Any]:
    """A record of ``devices``, as it is handed out."""
    brand, model = products.get(row["rule"] or "", (None, None))
    first, last = row["first_rssi"], row["last_rssi"]
    return {
        "technology": row["technology"],
        "mac": row["address"],
        "name": row["name"],
        "vendor_name": row["vendor"],
        "brand": brand,
        "model": model,
        "detection_category": row["category"],
        "detection_categories": row["categories"],
        "group": group_of(row["category"]),
        "level": level(row["confidence"]),
        "observations": row["times"],
        "sessions": row["uploads"],
        "first_seen": row["first_heard"],
        "last_seen": row["last_heard"],
        "average_rssi": row["rssi_sum"] / row["rssi_times"] if row["rssi_times"] else None,
        "min_rssi": row["rssi_min"],
        "max_rssi": row["rssi_max"],
        "first_rssi": first,
        "latest_rssi": last,
        "rssi_trend": None if first is None or last is None else round(last - first, 1),
        "is_lasting": row["lasting"] > 0,
    }


def _observation_where(
    *,
    query: str = "",
    radio_type: str = "",
    detection_category: str = "",
    group: str = "",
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
    if group:
        condition, names = _in_group("detection_category", group)
        clauses.append(condition)
        args.extend(names)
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
_of_its_device = itemgetter(*(_OBSERVED.index(name) for name in OBSERVED))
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

    # Each candidate is one probe, so the cost follows the size of the upload and not of
    # the index (review finding S2). A device that is forgotten is new again.
    _KNOWN = "SELECT 1 FROM devices WHERE technology=? AND address_key=?"
    # A network that asks not to be mapped makes no event, not even for a record of it
    # that came without the name or under another technology, now or in an earlier upload.
    _ASKED_BEFORE = (
        "SELECT 1 FROM observations INDEXED BY idx_obs_key_opted_out "  # nosec B608
        f"WHERE {DEVICE_KEY_SQL}={_CANDIDATE_KEY_SQL} AND {IS_OPTED_OUT_SQL} LIMIT 1"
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
            if db.execute(self._KNOWN, identity).fetchone():  # nosemgrep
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


@dataclasses.dataclass(slots=True)
class InIndex:
    """What the index has of a sender (:meth:`WardriveDatabase.senders_sync`)."""

    last_data: str = ""
    open_findings: int = 0
    #: Devices of each group in what came lately.
    heard: dict[str, int] = dataclasses.field(default_factory=dict)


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
        self._files_have_all = False
        # Whether the write-ahead log still holds something: :meth:`empty_log_sync`.
        self.log_is_left = False
        self._kept_open: sqlite3.Connection | None = None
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
            else [*remote_rules, *load_rules(SHIPPED_RULES)]
        )
        self.lookup_sha256, self.lookup_counts = lookup_fingerprint(self.registry, self.rules)
        # As with the rules, the first one with a name counts.
        self.products = {
            rule["id"]: (rule.get("brand"), rule.get("model"))
            for rule in reversed(self.rules)
            if rule.get("brand") or rule.get("model")
        }

    def describe(self, line: Mapping[str, Any]) -> dict[str, str]:
        """What the lists say of a line that a device has just sent: as in the index later."""
        said = normalise_record(lines.record(line, None), "", 0, self.registry, self.rules)
        category = said["detection_category"]
        product = self.products.get(said["classification_rule_id"], ())
        return {
            "group": group_of(category),
            "what": "" if category in BY_RADIO else category,
            "maker": said["vendor_name"] or said["bluetooth_company_name"] or "",
            "product": " ".join(filter(None, product)),
        }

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
            _audit(db, action[:80], target_type[:80], target_id[:128], details)

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        """Open the index for one look at it. No writer waits for that, or is waited for.

        Everything that is asked inside sees the index at one moment, the
        beginning, whatever is written meanwhile: that is what the write-ahead
        log gives a transaction.
        """
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=15)
        conn.row_factory, conn.text_factory = sqlite3.Row, _text
        try:
            with _text_is_damage():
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
        conn.row_factory, conn.text_factory = sqlite3.Row, _text
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA temp_store=MEMORY")
            # Overwrite deleted rows with zeros. Without it a purged or erased
            # observation stays readable in the file's free pages until SQLite
            # happens to reuse them. Costs extra writes on delete only.
            conn.execute("PRAGMA secure_delete=ON")
            with _text_is_damage(), conn:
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
            conn.execute(f"PRAGMA busy_timeout={int(wait * 1000)}")  # nosemgrep - a number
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
    def keep_open_sync(self) -> None:
        """Keep the files beside the index there, until :meth:`close_sync`.

        SQLite makes them for the first connection and deletes them with the last one, and
        needs them to read as well. So on a disk that has become full since, not even
        what is due could be looked up.
        """
        self.close_sync()
        self._kept_open = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        self._kept_open.execute("SELECT count(*) FROM sqlite_master").fetchall()

    def close_sync(self) -> None:
        if self._kept_open is not None:
            self._kept_open.close()
            self._kept_open = None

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
            return version_of(self.path, "mode=ro")
        except sqlite3.OperationalError as err:
            # A crash can leave half a transaction with its rollback journal, from
            # before the write-ahead log was on. SQLite undoes it before anything
            # else, and for that it has to write.
            if err.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            return version_of(self.path, "mode=rw")

    @_serialized_sync_operation
    def initialize_sync(self) -> None:
        """Create the index, or bring it up to date.

        An index with a higher version than this release knows is not touched:
        :class:`NewerIndexError`. What an older one needs is done whole or not at all
        (``schema.py``).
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
            prepare(db, previous_version)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def device_profiles_sync(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        query: str = "",
        technology: str = "",
        detection_category: str = "all",
        group: str = "",
        maker: str = "",
        since: str = "",
        until: str = "",
        order: str = "last",
    ) -> dict[str, Any]:
        """The records of the devices (``devices.py``), in one of ``DEVICE_ORDERS``.

        ``since`` and ``until`` leave out those that were not heard any more, or not yet.
        """
        page = max(1, page)
        page_size = min(max(1, page_size), 200)
        clauses: list[str] = []
        args: list[Any] = []
        if technology and technology.lower() != "all":
            clauses.append("technology=?")
            args.append(technology.upper())
        if detection_category and detection_category.lower() != "all":
            wanted = detection_category.upper()
            names = ["FLOCK", "FLOCK_SIGNATURE"] if wanted == "FLOCK_FAMILY" else [wanted]
            is_one = "instr(','||categories||',',','||?||',')"
            clauses.append(f"({' OR '.join([is_one] * len(names))})")
            args.extend(names)
        if group:
            condition, names = _in_group("category", group)
            clauses.append(condition)
            args.extend(names)
        if maker:
            clauses.append("vendor=?")
            args.append(maker)
        source = "devices"
        if order == "product" or (query.strip() and self.products):
            source = _WITH_PRODUCTS
            said = [[rule, " ".join(filter(None, both))] for rule, both in self.products.items()]
            args.insert(0, json.dumps(said))
        if query.strip():
            searched = ("address", "vendor", "name", "product")[: 4 if source != "devices" else 3]
            clauses.append(_like_any(*searched))
            args.extend([_contains(query)] * len(searched))
        if since:
            clauses.append("last_heard>=?")
            args.append(since[:10] + "T00:00:00" if len(since) == 10 else since[:40])
        if until:
            clauses.append("first_heard<=?")
            args.append(until[:10] + "T23:59:59.999999" if len(until) == 10 else until[:40])
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        with self._read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM {source} {where}", args).fetchone()[0]  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters nosemgrep
            rows = db.execute(  # nosemgrep
                f"""SELECT devices.* FROM {source} {where}
                    ORDER BY {DEVICE_ORDERS[order]},id DESC LIMIT ? OFFSET ?""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                [*args, page_size, (page - 1) * page_size],
            ).fetchall()
        return {
            "items": [_device(row, self.products) for row in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        }

    def device_profile_sync(self, mac: str, technology: str) -> dict[str, Any] | None:
        """One device: its record, who heard it, and the latest of what was observed of it."""
        key = device_key(str(mac or ""))[:200]
        with self._read() as db:
            row = db.execute(
                "SELECT * FROM devices WHERE technology=? AND address_key=?",
                (technology.upper(), key),
            ).fetchone()
            if row is None:
                return None
            sources = db.execute(
                """SELECT source_name AS name,SUM(times) AS observations,
                    MIN(first_heard) AS first_seen,MAX(last_heard) AS last_seen
                    FROM heard LEFT JOIN uploads USING(upload_id) WHERE device_id=?
                    GROUP BY source_id,source_name ORDER BY MAX(last_heard) DESC LIMIT 50""",
                (row["id"],),
            ).fetchall()
            history = db.execute(  # nosemgrep
                f"""SELECT id,upload_id,timestamp,radio_type,detection_category,ssid,rssi,
                    latitude,longitude,vendor_name,review_status FROM observations
                    WHERE {DEVICE_KEY_SQL}=? AND technology=?
                    ORDER BY COALESCE(timestamp,'') DESC,id DESC LIMIT 250""",  # nosec B608 - a constant expression; all user values are bound parameters
                (key, technology.upper()),
            ).fetchall()
        return {
            "summary": _device(row, self.products),
            "sources": [dict(source) for source in sources],
            "history": [dict(one) for one in history],
        }

    # -- findings (``detection/``) --------------------------------------------

    def look_for_findings_sync(self) -> Looked | None:
        """Have the next upload looked at, or ``None`` if all were. Nothing is written."""
        with self._read() as db:
            upload = findings.next_upload(db)
            if upload is None:
                return None
            return look(View(db, upload))

    @_serialized_sync_operation
    def store_findings_sync(
        self, upload: Upload, found: Iterable[Found], decisions: Decisions
    ) -> set[str]:
        """Store what was found in an upload, with what people have decided about it."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            keys = findings.put(db, upload, found)
            for key in keys:
                decisions.hold_sync(key, upload.id)
            put_into_index(db, decisions, keys)
        return keys

    def new_findings_sync(self, keys: Collection[str]) -> list[dict[str, Any]]:
        with self._read() as db:
            return findings.new_ones(db, keys)

    def senders_sync(self, since: datetime) -> dict[str, InIndex]:
        """What each sender has here: its last data, its findings, what it heard ``since``."""
        with self._read() as db:
            senders = {
                str(row[0]): InIndex(row[1])
                for row in db.execute(
                    "SELECT source_id,max(received_at) FROM uploads GROUP BY source_id"
                )
            }
            for source_id, count in findings.count_by_sender(db).items():
                senders.setdefault(source_id, InIndex()).open_findings = count
            counts = db.execute(
                """SELECT source_id,category,count(DISTINCT device_id) FROM uploads
                   CROSS JOIN heard USING(upload_id) WHERE uploads.received_at>=?
                   GROUP BY source_id,category""",
                (_utc_iso(since.isoformat()),),
            )
            for source_id, category, count in counts:
                heard, group = senders[str(source_id)].heard, group_of(category)
                heard[group] = heard.get(group, 0) + count
        return senders

    def findings_sync(self, **filters: Any) -> dict[str, Any]:
        with self._read() as db:
            return {**findings.page(db, **filters), "counts": findings.counts(db)}

    def finding_sync(self, key: str) -> dict[str, Any] | None:
        with self._read() as db:
            return findings.one(db, key)

    def finding_keys_sync(self) -> set[str]:
        with self._read() as db:
            return {str(row[0]) for row in db.execute("SELECT key FROM findings")}

    def count_waiting_sync(self) -> int:
        """How many uploads the detection modules have not looked at."""
        with self._read() as db:
            return findings.count_waiting(db)

    @_serialized_sync_operation
    def decide_sync(
        self,
        key: str,
        decisions: Decisions,
        *,
        status: str | None,
        note: str,
        actor: str,
    ) -> bool:
        """Write down what somebody decided about a finding. Return whether there is one.

        The file is written first. If the index then cannot be, the next start puts it right.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM findings WHERE key=?", (key,)).fetchone()
            if row is None:
                return False
            uploads = db.execute(
                "SELECT upload_id FROM finding_said WHERE finding_id=? ORDER BY last_at DESC",
                (row["id"],),
            ).fetchall()
            decisions.decide_sync(
                key,
                at=_now(),
                actor=actor,
                status=status,
                note=note,
                uploads=(str(upload[0]) for upload in uploads),
            )
            put_into_index(db, decisions, (key,))
            details = {"status": status, "has_note": bool(note), "actor": actor or None}
            _audit(
                db,
                "finding_decided",
                "finding",
                key,
                {name: value for name, value in details.items() if value is not None},
            )
        return True

    @_serialized_sync_operation
    def put_decisions_sync(self, decisions: Decisions) -> None:
        """Give every finding the status that the file has for it."""
        with self._connect() as db:
            keys = [str(row[0]) for row in db.execute("SELECT key FROM findings")]
            put_into_index(db, decisions, keys)

    @_serialized_sync_operation
    def forget_devices_sync(self, cutoff: datetime | None, until: float) -> bool:
        """Forget devices that are only remembered (``devices.PAST``), until ``time.monotonic()``.

        Those last heard in an upload from before ``cutoff``, or all. Gives whether that is done.
        """
        before = None if cutoff is None else _utc_iso(cutoff.isoformat())
        while True:
            with self._connect() as db:
                if forget_past(db, before, DELETE_BLOCK) < DELETE_BLOCK:
                    return True
            if time.monotonic() >= until:
                return False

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

    def upload_exists_sync(self, upload_id: str) -> bool:
        with self._read() as db:
            return (
                db.execute("SELECT 1 FROM uploads WHERE upload_id=?", (upload_id,)).fetchone()
                is not None
            )

    def ingest_upload_sync(
        self,
        payload: bytes,
        metadata: dict[str, Any],
        archive_relative_path: str,
        *,
        include_new_devices: bool = False,
        records: Iterable[dict[str, Any]] | None = None,
        row_by_row: bool = False,
        and_then: Callable[[sqlite3.Connection], None] | None = None,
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

        ``and_then`` is called in the same transaction, when all of them are stored.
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
            heard = Devices(db, upload_id, _utc_iso(metadata.get("received_at")))
            for block in blocks:
                some = json.loads(zlib.decompress(block))
                if include_new_devices:
                    new_devices.look_for(db, some)
                db.executemany(_INSERT_OBSERVATION, ((*row, lookup_set_id) for row in some))
                for row in some:
                    observed = _of_its_device(row)
                    heard.hear(device_key(str(observed[1] or "")), observed)
            heard.settle()
            db.execute(
                "UPDATE uploads SET record_count=? WHERE upload_id=?", (rows.count, upload_id)
            )
            if and_then is not None:
                and_then(db)
        return (rows.count, new_devices.found) if include_new_devices else rows.count

    @_serialized_sync_operation
    def restore_archive_sync(
        self, archive_root: Path, failures: dict[str, str] | None = None
    ) -> dict[str, int]:
        """Make the index agree with the archive: index what it lacks, say what is missing.

        What people wrote on an upload goes into the index with it, if there is a file that
        says so. ``unplaced`` in the answer is how much of that fits no observation.

        An upload whose file is where the index says, and was so before, is not read
        again; :meth:`check_archive_sync` does that. One that was missing, or lies
        elsewhere now, is compared with its digest, and the index says so.

        ``failures``, when given, is filled with one entry per archive that
        could not be indexed: its directory relative to ``archive_root`` mapped
        to ``"storage"`` (the disk or the database failed; the same archive may
        index next time), ``"content"`` (the archive itself cannot be indexed
        and never will be) or ``"duplicate"`` (the index has this upload from
        another place). The caller decides what to do with each kind.
        """
        indexed = 0
        failed = 0
        unplaced = 0
        known = self._archived_sync()
        present: set[str] = set()
        changes: list[tuple[str, str, str]] = []
        entries = sorted(archive_root.glob("incoming/*/*/metadata.json"))
        # Of two entries of one upload, the one that people wrote on.
        for metadata_path in sorted(entries, key=lambda path: not notes.is_written_on(path.parent)):
            folder = metadata_path.parent
            relative = str(folder.relative_to(archive_root)).replace(os.sep, "/")
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                upload_id = str(metadata["submission_id"])
                if not re.fullmatch(r"[a-fA-F0-9]{32}", upload_id):
                    continue
                stored = known.get(upload_id)
                if (
                    stored is not None
                    and stored.relative != relative
                    and (archive_root / stored.relative / "metadata.json").is_file()
                ):
                    failed += 1
                    if failures is not None:
                        failures[relative] = "duplicate"
                    continue
                present.add(upload_id)
                payload_files = list(folder.glob("payload.*"))
                if len(payload_files) != 1:
                    failed += 1
                    if failures is not None:
                        failures[relative] = "content"
                    if stored is not None:
                        status = "payload_missing" if not payload_files else "payload_ambiguous"
                        changes.append((status, relative, upload_id))
                    continue
                if stored is not None:
                    if stored.status != "verified" or stored.relative != relative:
                        status = _compare(payload_files[0], stored.sha256, metadata)
                        changes.append((status, relative, upload_id))
                    continue
                sha256, left = self._index_archived(payload_files[0], metadata, relative)
                known[upload_id] = _Archived(relative, sha256, "verified")
                indexed += 1
                unplaced += left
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
        missing = [upload_id for upload_id in known if upload_id not in present]
        changes += [
            ("archive_missing", known[upload_id].relative, upload_id)
            for upload_id in missing
            if known[upload_id].status != "archive_missing"
        ]
        self._say_of_archive_sync(changes)
        return {
            "indexed": indexed,
            "failed": failed,
            "missing": len(missing),
            "unplaced": unplaced,
        }

    def _index_archived(
        self, path: Path, metadata: dict[str, Any], relative: str
    ) -> tuple[str, int]:
        """Index the file of an archived upload, with what people wrote on it.

        Return its digest, and how much of what they wrote fits no observation.
        """
        payload = path.read_bytes()
        fmt = str(metadata.get("format", path.suffix.lstrip("."))).lower()
        if fmt not in {"csv", "json", "biscuit_stream", lines.FORMAT}:
            suffix = path.suffix.lower()
            fmt = (
                "json"
                if suffix == ".json"
                else ("biscuit_stream" if suffix in {".txt", ".stream"} else "csv")
            )
        metadata["format"] = fmt
        metadata["content_type"] = str(metadata.get("content_type", ""))
        sha256 = hashlib.sha256(payload).hexdigest()
        metadata["payload_sha256"] = str(metadata.get("payload_sha256") or sha256)
        upload_id = str(metadata["submission_id"])
        written = _written_on(path.parent) or []
        left: list[notes.Annotation] = []

        def put_back(db: sqlite3.Connection) -> None:
            left.extend(notes.put_back(db, upload_id, written)[1])

        self.ingest_upload_sync(
            payload, metadata, relative, row_by_row=True, and_then=put_back if written else None
        )
        return sha256, len(left)

    def index_entry_sync(self, archive_root: Path, entry: Path) -> int | None:
        """Index one entry of the archive, with what people wrote on it.

        Return how much of what they wrote fits no observation, or ``None`` if the entry
        never can be indexed. ``OSError`` for one that cannot be read, and an error of
        SQLite where it is the index that fails.
        """
        relative = str(entry.relative_to(archive_root)).replace(os.sep, "/")
        try:
            metadata = json.loads((entry / "metadata.json").read_text(encoding="utf-8"))
            (path,) = entry.glob("payload.*")
            _, unplaced = self._index_archived(path, metadata, relative)
        except (OSError, sqlite3.Error):
            raise
        except Exception:
            # Deliberately broad, as in ``restore_archive_sync``.
            return None
        return unplaced

    def keep_annotations_sync(self, folder_of: Callable[[str], Path | None]) -> Counter[str]:
        """See to it that the index and the files say the same of what people wrote.

        What only one of them has is given to the other: an index from an earlier release
        has all of it, and there are no files; and a file is written before the index says
        so. Where the two differ, the file counts for the same reason, but for what was
        written while only the index could take it (:func:`notes.ahead`). ``folder_of``
        gives the folder of an upload in the archive, by the place that the index says.

        Return for how many observations something was ``put_back`` into the index, how
        many uploads ``failed``, because the disk did, and how many with something written on
        them are ``away``. Those are tried at the next start.
        """
        counts: Counter[str] = Counter()
        with self._read() as db:
            query = f"SELECT DISTINCT upload_id FROM observations INDEXED BY idx_obs_annotated WHERE {notes.ANNOTATED_SQL}"  # nosec B608 - a constant
            annotated = {row[0] for row in db.execute(query)}  # nosemgrep
            ahead = notes.ahead(db)
        for upload_id, archived in self._archived_sync().items():
            folder = folder_of(archived.relative)
            if folder is None:
                counts["away"] += upload_id in annotated
                continue
            path = folder / notes.FILE
            try:
                self._drop_leftovers(path)
                if upload_id in annotated or os.path.lexists(path):
                    counts["put_back"] += self._keep_annotations_of(upload_id, folder, ahead)
            except OSError:
                counts["failed"] += 1
        self._files_have_all = not counts["failed"] and not counts["away"]
        if not self._files_have_all:
            self._say_all_filed(False)
        return counts

    @_serialized_sync_operation
    def _drop_leftovers(self, path: Path) -> None:
        """Delete what a crash left of a file. Not beside somebody who is writing it."""
        for leftover in leftovers(path):
            leftover.unlink(missing_ok=True)

    @_serialized_sync_operation
    def say_all_filed_sync(self) -> None:
        """Keep in the index that the files have all that it has, if that is so.

        For after the whole file was looked over, and is sound: what is in a page that
        cannot be read was in no file, and nobody saw it.
        """
        if self._files_have_all:
            self._say_all_filed(True)

    @_serialized_sync_operation
    def _say_all_filed(self, is_so: bool) -> None:
        with self._read() as db:
            if notes.are_all_filed(db) == is_so:
                return
        with self._connect() as db:
            notes.say_all_filed(db, is_so)

    @_serialized_sync_operation
    def _keep_annotations_of(self, upload_id: str, folder: Path, ahead: Collection[int]) -> int:
        written = _written_on(folder)
        if written is None:
            # The next one is made from the index, which nobody has looked over yet.
            self._say_all_filed(False)
            written = []
        with self._read() as db:
            if set(notes.of_upload(db, upload_id)) == set(written):
                return 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed, _ = notes.put_back(db, upload_id, written, ahead)
            notes.keep(db, upload_id, folder, written)
            if changed:
                _audit(db, "annotations_put_back", "upload", upload_id, {"observations": changed})
        return changed

    @_serialized_sync_operation
    def take_over_sync(
        self,
        other: Path,
        cutoff: datetime,
        filed: Collection[str] = (),
        in_doubt: Collection[str] = (),
    ) -> dict[str, int]:
        """Take over from another index what is not in the archive, as far as it can be read.

        That is the audit log, and what people wrote on the observations of uploads that
        are not among ``filed``, those with a file that says so. Those ``in_doubt`` have one
        that cannot be read. ``other`` may be damaged, and nothing is written to it. What is
        counted, and how, is in :func:`salvage.take_over`.
        """
        uri = f"{other.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, self._connect() as db:
            return take_over(source, db, cutoff, REVIEW_STATES, filed, in_doubt)

    @_serialized_sync_operation
    def remember_devices_sync(self, other: Path, cutoff: datetime) -> bool:
        """Take over what another index knows of devices from uploads that are gone.

        Also from those whose time was up before ``cutoff``, if this one does not have them.
        Return whether all of it could be read.
        """
        uri = f"{other.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, self._connect() as db:
            held = {row[0] for row in db.execute("SELECT upload_id FROM uploads")}
            try:
                if not source.execute("SELECT 1 FROM sqlite_master WHERE name='heard'").fetchone():
                    return True
                expired = source.execute(
                    "SELECT upload_id FROM uploads WHERE received_at<?",
                    (_utc_iso(cutoff.isoformat()),),
                ).fetchall()
                for upload_id in (PAST, *(row[0] for row in expired if row[0] not in held)):
                    remember(db, heard_in(source, upload_id))
            except (sqlite3.DatabaseError, UnicodeDecodeError, ValueError, TypeError):
                return False
        return True

    def annotated_sync(self) -> int:
        """On how many observations something is written."""
        with self._read() as db:
            return notes.how_many(db)

    def look_over_sync(self, full: bool = False, stop: Callable[[], bool] = bool) -> str:
        """Look the whole file over. Return the first thing that is wrong, or ``"ok"``.

        ``full`` also compares each index with its table, which takes several times as
        long. ``stop`` is asked now and then, and ends the look: then it is ``""``.
        """
        try:
            with self._read() as db:
                db.set_progress_handler(stop, 100_000)
                pragma = "integrity_check" if full else "quick_check"
                found = str(db.execute(f"PRAGMA {pragma}(1)").fetchone()[0])  # nosemgrep
        except sqlite3.Error as err:
            if is_damage(err):
                return str(err)
            if getattr(err, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                return ""
            raise
        return found

    def size_sync(self) -> int:
        """Bytes of the disk that the index has in use, its write-ahead log included.

        The file never gets smaller by itself. The pages that a deletion left empty are
        used again before it grows, so they are not counted.
        """
        with self._read() as db:
            pages, empty, page_bytes = (
                int(db.execute(f"PRAGMA {name}").fetchone()[0])  # nosemgrep
                for name in ("page_count", "freelist_count", "page_size")
            )
        try:
            log = self.path.with_name(self.path.name + "-wal").stat().st_size
        except FileNotFoundError:
            log = 0
        return (pages - empty) * page_bytes + log

    def _archived_sync(self, after: str = "", limit: int = -1) -> dict[str, _Archived]:
        """What the index says of the archive, by the upload's id and in its order."""
        with self._read() as db:
            return {
                row["upload_id"]: _Archived(
                    row["archive_relative_path"], row["sha256"], row["integrity_status"]
                )
                for row in db.execute(
                    """SELECT upload_id,archive_relative_path,sha256,integrity_status
                       FROM uploads WHERE upload_id>? ORDER BY upload_id LIMIT ?""",
                    (after, limit),
                )
            }

    @_serialized_sync_operation
    def _say_of_archive_sync(self, changes: list[tuple[str, str, str]]) -> None:
        """Keep the status and the place of uploads: (status, place, upload id)."""
        if changes:
            with self._connect() as db:
                db.executemany(
                    "UPDATE uploads SET integrity_status=?,archive_relative_path=? "
                    "WHERE upload_id=?",
                    changes,
                )

    def check_archive_sync(
        self, archive_root: Path, after: str = "", seconds: float | None = None
    ) -> dict[str, Any]:
        """Compare the stored files with the digests they arrived with.

        In the order of the ids, from behind ``after``, and for so many ``seconds``;
        ``next`` in the answer is where to go on, ``None`` at the end. Files are read
        without holding anybody up.
        """
        some = -1 if seconds is None else 500
        until = None if seconds is None else time.monotonic() + seconds
        counts = {"verified": 0, "mismatched": 0, "missing": 0}
        changes = []
        known = self._archived_sync(after, some)
        last = after
        for upload_id, stored in known.items():
            if until is not None and last != after and time.monotonic() >= until:
                break
            last = upload_id
            folder = archive_root / stored.relative
            try:
                metadata = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
                (payload,) = folder.glob("payload.*")
                status = _compare(payload, stored.sha256, metadata)
            except (OSError, ValueError):
                status = "archive_missing"
            name = {"verified": "verified", "hash_mismatch": "mismatched"}.get(status, "missing")
            counts[name] += 1
            if status != stored.status and (name != "missing" or stored.status == "verified"):
                changes.append((status, stored.relative, upload_id))
        self._say_of_archive_sync(changes)
        is_all = len(known) != some and sum(counts.values()) == len(known)
        return {**counts, "next": None if is_all else last}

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
            devices = db.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            makers = dict(
                db.execute(
                    "SELECT vendor,COUNT(*) FROM devices WHERE vendor IS NOT NULL "
                    "GROUP BY vendor ORDER BY COUNT(*) DESC,vendor LIMIT 20"
                ).fetchall()
            )
            integrity_warnings = db.execute(
                "SELECT COUNT(*) FROM uploads WHERE integrity_status!='verified'"
            ).fetchone()[0]
            open_findings = findings.count_open(db)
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
            "groups": count_groups(categories),
            "devices": devices,
            "makers": makers,
            "open_findings": open_findings,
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
        group: str = "",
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
            group=group,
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
                {_NEWEST_FIRST} LIMIT ? OFFSET ?""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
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
        folder_of: Callable[[str], Path | None],
        place: tuple[str, int] | None = None,
        actor: str | None = None,
    ) -> int | None:
        """Set an observation's analyst annotations. The original row is untouched.

        ``actor`` is the operator's pseudonymous account id, when known; it is
        recorded in the audit row, never the note's text. ``place`` is the upload that the
        observation is meant to be of, and its place there. An index that was made anew has
        given its number to another one, perhaps: :class:`ObservationChanged`.

        They are written into the folder of the upload first, and then into the index, so
        that whoever is told that they are kept can rely on both. ``folder_of`` gives that
        folder, by the place that the index says, or ``None`` if there is none any more.
        Return by how many bytes it grew, or ``None`` if there is no such observation.
        """
        if review_status not in REVIEW_STATES:
            raise ValueError("invalid_review_status")
        folder: Path | None = None
        written: list[notes.Annotation] | None = None
        grown = 0
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    """SELECT upload_id,source_row,archive_relative_path FROM observations
                       JOIN uploads USING(upload_id) WHERE id=?""",
                    (observation_id,),
                ).fetchone()
                if not row:
                    return None
                upload_id = row["upload_id"]
                if place is not None and place != (upload_id, row["source_row"]):
                    raise ObservationChanged
                folder = folder_of(row["archive_relative_path"])
                if folder is None:
                    # It may be there again, with the file as it was.
                    self._files_have_all = False
                    notes.say_all_filed(db, False)
                else:
                    written = _written_on(folder)
                    if written is None:
                        notes.say_all_filed(db, False)
                        written = []
                    if set(notes.of_upload(db, upload_id)) != set(written):
                        # What only the file has is not lost with this change.
                        notes.put_back(db, upload_id, written, notes.ahead(db))
                notes.mark(db, observation_id, review_status, note[:2000], map_excluded)
                details = {"review_status": review_status, "map_excluded": map_excluded}
                if actor:
                    details["actor"] = actor
                _audit(db, notes.WRITTEN, "observation", str(observation_id), details)
                if folder is not None and written is not None:
                    grown = notes.keep(db, upload_id, folder, written, observation_id)
        except (OSError, sqlite3.Error):
            # The file may say already what the index does not.
            if folder is not None and written is not None:
                with suppress(OSError):
                    notes.write(folder, written)
            raise
        return grown

    @_serialized_sync_operation
    def delete_rows_sync(
        self, upload_id: str, until: float, *, is_remembered: bool = False
    ) -> bool:
        """Delete an upload's observations, a block at a time, until ``time.monotonic()``.

        What it said of its devices goes too, or with ``is_remembered`` to what is
        remembered of them (:func:`devices.forget_upload`).

        Gives whether all are gone. For an upload that is going to be deleted: many rows
        take seconds, and in between somebody else can write. The upload itself stays, so
        that what is left is found again.

        A deletion is written to the log before it is made, so on a disk that is all but
        full each block is one of its own, and small.
        """
        block = DELETE_BLOCK
        is_tight = False
        while True:
            try:
                with self._connect() as db:
                    while True:
                        findings.forget_upload(db, upload_id)
                        is_forgotten = forget_upload(
                            db, upload_id, block, is_remembered=is_remembered
                        )
                        deleted = db.execute(
                            """DELETE FROM observations WHERE id IN
                               (SELECT id FROM observations WHERE upload_id=? LIMIT ?)""",
                            (upload_id, block),
                        ).rowcount
                        if deleted < block and is_forgotten:
                            return True
                        if time.monotonic() >= until:
                            return False
                        if is_tight:
                            break
            except sqlite3.OperationalError as err:
                if err.sqlite_errorcode != sqlite3.SQLITE_FULL or block == 1:
                    raise
                block = max(1, block // 10)
                is_tight = True

    @_serialized_sync_operation
    def delete_upload_sync(
        self, upload_id: str, action: str = "delete_upload", actor: str | None = None
    ) -> bool:
        """Delete an upload with what is left of its observations, and record that."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT upload_id,sha256,record_count FROM uploads WHERE upload_id=?", (upload_id,)
            ).fetchone()
            if not row:
                return False
            findings.forget_upload(db, upload_id)
            while not forget_upload(db, upload_id, DELETE_BLOCK):
                pass
            details = {"sha256": row["sha256"], "record_count": row["record_count"]}
            if actor:
                details["actor"] = actor
            _audit(db, action, "upload", upload_id, details)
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
            if rows:
                make_anew(db, device_key)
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
            if changed.rowcount:
                make_anew(db, device_key)
        return changed.rowcount

    def upload_ids_sync(self) -> set[str]:
        """Return the id of every indexed upload, in one query."""
        with self._read() as db:
            return {str(row[0]) for row in db.execute("SELECT upload_id FROM uploads")}

    def oldest_upload_sync(
        self, fmt: str, but_not_from: str, held: Collection[str] = ()
    ) -> str | None:
        """The upload of this format that was received first, of those that nobody works on."""
        with self._read() as db:
            row = db.execute(
                "SELECT upload_id FROM uploads INDEXED BY idx_upload_date "
                "WHERE format=? AND source_id IS NOT ? "
                "AND upload_id NOT IN (SELECT value FROM json_each(?)) "
                "ORDER BY received_at LIMIT 1",
                (fmt, but_not_from, json.dumps(sorted(held))),
            ).fetchone()
        return None if row is None else str(row[0])

    def uploads_received_before_sync(
        self, cutoff: datetime, limit: int = 100, held: Collection[str] = ()
    ) -> list[dict[str, Any]]:
        """Return the oldest uploads received before ``cutoff``, for retention.

        Those in ``held`` are left out: somebody works on a finding that rests on them.

        Uses the ``received_at`` index; relies on ``_utc_iso`` having stored
        every receipt time in one canonical form.
        """
        if cutoff.tzinfo is None:
            raise ValueError("cutoff must be timezone-aware")
        limit = min(max(1, int(limit)), 1000)
        with self._read() as db:
            rows = db.execute(
                """SELECT upload_id,received_at,archive_relative_path FROM uploads
                   WHERE received_at < ? AND upload_id NOT IN (SELECT value FROM json_each(?))
                   ORDER BY received_at LIMIT ?""",
                (cutoff.astimezone(UTC).isoformat(), json.dumps(sorted(held)), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    @_serialized_sync_operation
    def forget_audit_sync(self, cutoff: datetime) -> int:
        """Delete the entries of the audit log from before ``cutoff``. Return how many.

        One with a time that is still to come, or with none, was written by a clock that
        was wrong, or is damaged. It goes with the first one after it.
        """
        due = cutoff.astimezone(UTC).isoformat()
        to_come = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            forgotten = db.execute(
                """DELETE FROM audit_log WHERE created_at<:due OR (created_at>:to_come
                   AND id<(SELECT MAX(id) FROM audit_log WHERE created_at<:due))""",
                {"due": due, "to_come": to_come},
            ).rowcount
            if forgotten:
                # Whoever takes the log over from a damaged index can tell what is missing.
                db.execute(
                    """INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key)
                       DO UPDATE SET value=CAST(value AS INTEGER)+CAST(excluded.value AS INTEGER)""",
                    (AUDIT_DELETED, str(forgotten)),
                )
        return forgotten

    @_serialized_sync_operation
    def rewrite_searches_sync(self, rewrite: Callable[[str], str]) -> int:
        """Put the filters of exports through ``rewrite`` where they hold a searched text.

        Earlier releases kept that as it was typed. Return how many entries there were.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                # Not only the exports: in a damaged entry the action may be what is wrong.
                "SELECT id,details_json FROM audit_log WHERE details_json LIKE '%query=%' "
                "AND action NOT LIKE 'lookup_list_%'"
            ).fetchall()
            for row in rows:
                try:
                    details = json.loads(row["details_json"])
                    details["filters"] = rewrite(details["filters"])
                except (ValueError, TypeError, KeyError, AttributeError):
                    details = {}  # From a damaged index: there is no telling what is in it.
                db.execute(
                    "UPDATE audit_log SET details_json=? WHERE id=?",
                    (json.dumps(details, separators=(",", ":")), row["id"]),
                )
        return len(rows)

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
        group: str = "",
        upload_id: str = "",
        min_rssi: float | None = None,
        max_rssi: float | None = None,
        has_gps: bool = False,
        since: str = "",
        until: str = "",
        review_status: str = "all",
        honour_opt_out: bool = False,
        with_place: bool = False,
        for_wigle: bool = False,
        columns: tuple[str, ...] = tuple(exchange.COLUMNS),
    ) -> dict[str, Any]:
        """Up to ``limit`` matching observations, newest first, and how many matched.

        ``honour_opt_out`` leaves out networks whose name asks not to be mapped
        (``map_layers.py``), for a file that is meant to be handed on. ``with_place`` takes
        only those that were heard somewhere, and ``for_wigle`` those that WiGLE's format has
        a place for and the app's own map shows.

        The rows and the count describe the same moment: an upload indexed
        meanwhile can neither repeat nor drop a row, as paging would. There are fewer
        rows where what devices say of themselves would take too much memory.
        """
        limit = min(max(1, limit), 10000)
        if unknown := set(columns) - set(exchange.COLUMNS):
            raise ValueError(f"no such columns: {sorted(unknown)}")
        always = _FOR_WIGLE if for_wigle else _SHAREABLE if honour_opt_out else ()
        where, args = _observation_where(
            query=query,
            radio_type=radio_type,
            detection_category=detection_category,
            group=group,
            upload_id=upload_id,
            min_rssi=min_rssi,
            max_rssi=max_rssi,
            has_gps=has_gps,
            review_status=review_status,
            since=since,
            until=until,
            always=(*always, HAS_PLACE_SQL) if with_place else always,
        )
        with self._read() as db:
            total = db.execute(f"SELECT COUNT(*) FROM observations {where}", args).fetchone()[0]  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters nosemgrep
            found = db.execute(  # nosemgrep
                f"""SELECT {",".join(columns)} FROM observations {where}
                {_NEWEST_FIRST} LIMIT ?""",  # nosec B608 - SQL text interpolates only internally-built WHERE/column/placeholder fragments; all user values are bound parameters
                [*args, limit],
            )
            rows: list[dict[str, Any]] = []
            room = MAX_EXPORT_TEXT
            for row in map(dict, found):
                room -= sum(len(value) for value in row.values() if isinstance(value, str))
                if room < 0:
                    break
                rows.append(row)
        return {"items": rows, "total": total, "truncated": total > len(rows)}
