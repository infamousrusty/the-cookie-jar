"""Checks and projections for the admin UI's wardrive data views.

The UI reaches the receiver's indexed data through the receiver's admin
socket (``wardrive_receiver.service.data_api``). This module is the bridge's
half of that boundary and follows the rules of :mod:`receiver_admin`:

* **Browser input is rebuilt, never forwarded.** Every query parameter and
  body field is checked against a fixed type and range here, and only the
  checked values are sent on. The receiver checks them again; it is the
  authority, this is the first line.
* **Answers are projected through allow-lists.** A field the receiver starts
  returning does not reach a browser until it is named here. Values must be
  plain JSON scalars of bounded size; anything else is dropped.

The limits mirror the receiver's. A contract test
(``receiver/tests/test_admin_ui_contract.py``) keeps the two equal.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from .receiver_errors import NOT_ENOUGH_DISK_SPACE, ReceiverError, ReceiverUnavailable

MAX_QUERY_LENGTH = 100
MAX_NOTE_LENGTH = 2000
MAX_ADDRESS_LENGTH = 64
MAX_OBSERVATION_ID = 2**63 - 1
MIN_RSSI = -200.0
MAX_RSSI = 50.0
MAX_PAGE = 1_000_000
MAX_SESSIONS = 500
# One view of the map: at most this many single observations, else counts.
MAX_MAP_POINTS = 2000
MAX_MAP_CELLS = 4000
MAX_MAP_TRACKS = 20
MAX_TRACK_VERTICES = 2000
MIN_ZOOM = 1
MAX_ZOOM = 19
MAX_SAVED_SEARCHES = 50
MAX_SEARCH_NAME = 64
PAGE_SIZE = {"uploads": 100, "observations": 100, "devices": 100, "audit": 100, "findings": 100}
# What everything heard is sorted into (the receiver's ``categories.py``).
GROUPS = (
    "trackers",
    "cameras",
    "tools",
    "trouble",
    "air_and_sea",
    "mesh",
    "home",
    "personal",
    "networks",
    "unknown",
)
REVIEW_STATES = frozenset({"new", "reviewed", "interesting", "ignored"})
# The payload formats the receiver archives, and the extension each is saved as.
PAYLOAD_EXTENSIONS = {
    "json": "json",
    "csv": "csv",
    "biscuit_stream": "txt",
    "cookie_jar_lines": "jsonl",
}

# Longest text value passed to a browser from one field. Advertising and
# manufacturer data are hex and can be long; nothing legitimate is longer.
_MAX_TEXT = 4096
# Bounds on the "original row fields" of one observation.
_MAX_RAW_FIELDS = 200
_MAX_RAW_KEY = 128

_UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
# As ``wardrive_receiver/models.py`` has it.
_LABEL = re.compile(r"[A-Z0-9_+-]{1,40}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ACTOR = re.compile(r"[0-9a-f]{32}")
_SEARCH_ID = re.compile(r"[0-9a-f]{32}")
_LOOKUP_ID = re.compile(r"[0-9a-f]{32}")
_FINDING = re.compile(r"[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")

# Export: formats, profiles, and the decimal places a share-safe export may
# keep (two is about 1.1 km of latitude). The receiver enforces the same.
EXPORT_FORMATS = ("csv", "json", "kml", "geojson", "wigle")
EXPORT_PROFILES = ("share_safe", "evidence")
SHARE_SAFE_DECIMALS = (0, 1, 2)
MAX_EXPORT_ROWS = 10_000
# WiGLE's format is made of addresses and exact positions.
EVIDENCE_ONLY_FORMATS = frozenset({"wigle"})
EXPORT_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
    "kml": "application/vnd.google-earth.kml+xml",
    "geojson": "application/geo+json",
    "wigle": "text/csv; charset=utf-8",
}

# Lookup lists: what the receiver accepts, mirrored so a bad value is refused
# before it crosses the socket.
LOOKUP_KINDS = (
    "ieee_oui",
    "bluetooth_company_ids",
    "bluetooth_service_uuids",
    "classification_rules",
)
MAX_LOOKUP_LISTS = 16
MAX_LOOKUP_NAME = 64
MAX_LOOKUP_URL = 2048
MAX_SIGNATURES_SHOWN = 500
RULE_OPERATORS = frozenset({"equals", "contains", "prefix", "present"})

UPLOAD_FIELDS = (
    "upload_id",
    "received_at",
    "format",
    "content_type",
    "sha256",
    "integrity_status",
    "payload_bytes",
    "record_count",
    "indexed_at",
    "source_id",
    "source_name",
)

OBSERVATION_FIELDS = (
    "id",
    "upload_id",
    "source_row",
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
    "technology",
    "classification_confidence",
    "classification_rule_id",
    "classification_evidence",
    "vendor_name",
    "vendor_prefix",
    "vendor_registry",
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
    "review_status",
    "note",
    "map_excluded",
)

# The orders of the list of devices, as the receiver knows them.
DEVICE_ORDERS = (
    *("last", "first", "name", "address", "maker", "product"),
    *("kind", "technology", "often", "signal"),
)
MAX_MAKER_LENGTH = 200

DEVICE_FIELDS = (
    "technology",
    "mac",
    "name",
    "vendor_name",
    "brand",
    "model",
    "detection_category",
    "detection_categories",
    "group",
    "level",
    "observations",
    "first_seen",
    "last_seen",
    "average_rssi",
    "min_rssi",
    "max_rssi",
    "first_rssi",
    "latest_rssi",
    "rssi_trend",
    "sessions",
    "is_lasting",
)

DEVICE_SOURCE_FIELDS = ("name", "observations", "first_seen", "last_seen")

DEVICE_HISTORY_FIELDS = (
    "id",
    "upload_id",
    "timestamp",
    "radio_type",
    "detection_category",
    "ssid",
    "rssi",
    "latitude",
    "longitude",
    "vendor_name",
    "review_status",
)

# Who sends live data now, and what was heard last (``GET /v1/live``).
LIVE_SENDER_FIELDS = (
    "source_id",
    "name",
    "is_connected",
    "since_age",
    "last_age",
    "kept",
    "thinned",
    "skipped",
)
LIVE_ITEM_FIELDS = (
    "ref",
    "from",
    "source_id",
    "kind",
    "group",
    "what",
    "id",
    "name",
    "detail",
    "channel",
    "rssi",
    "best",
    "seen",
    "first_age",
    "last_age",
    "radio",
    "maker",
    "product",
    "latitude",
    "longitude",
)
MAX_LIVE_SENDERS = 200
MAX_LIVE_ITEMS = 1000
# The line of one sender, as the receiver limits it.
MAX_LIVE_PLACES = 1000

SESSION_FIELDS = (
    "upload_id",
    "received_at",
    "format",
    "record_count",
    "first_observed",
    "last_observed",
    "mapped_observations",
)

# What a map point carries: where, what, when, and enough to name it.
MAP_FIELDS = (
    "id",
    "timestamp",
    "radio_type",
    "detection_category",
    "mac",
    "ssid",
    "rssi",
    "latitude",
    "longitude",
    "review_status",
)

# What the receiver's detection modules find (its ``detection`` package).
FINDING_STATUSES = frozenset(
    {"new", "acknowledged", "escalated", "dismissed", "false_positive", "trusted"}
)
FINDING_MODULES = frozenset({"wifi", "bluetooth", "reports"})
GRADES = frozenset({"low", "medium", "high"})
#: Severity, impact, quality, confidence, how often and by how many stay values of their own.
FINDING_FIELDS = (
    *("key", "rule", "title", "module", "technology", "verdict", "severity", "impact"),
    *("quality", "confidence", "first_at", "last_at", "times", "uploads", "senders", "said"),
    "status",
)
FINDING_SAID_FIELDS = (
    *("upload_id", "source_id", "source_name", "received_at", "first_at", "last_at"),
    *("times", "begins", "confidence", "said"),
)
MODULE_FIELDS = (*("name", "title", "needs", "state", "uploads", "found", "failed", "error"),)
RULE_FIELDS = ("id", "title", "verdict", "severity", "impact", "quality", "sure")

AUDIT_FIELDS = ("id", "created_at", "action", "target_type", "target_id")

REINDEX_FIELDS = ("indexed", "missing", "quarantined", "deferred")
# An index that is made anew: the counts that each state has.
_REBUILD_ROOM = ("needed_bytes", "free_bytes")
REBUILD_FIELDS: dict[str, tuple[str, ...]] = {
    "none": (),
    "running": ("uploads", "done"),
    "done": (
        "uploads",
        "failed",
        "unreadable",
        "annotations",
        "audit_rows",
        "not_taken_over",
        "observations_unread",
        "parts_unread",
        "uploads_lost",
    ),
    "failed": (),
}

LOOKUP_FIELDS = (
    "id",
    "name",
    "kind",
    "origin",
    "enabled",
    "url",
    "expected_sha256",
    "pinned",
    "sha256",
    "refreshed_at",
    "entry_count",
    "status",
)
LOOKUP_COUNT_KEYS = ("oui", "company_ids", "service_uuids", "rules")


# -- checking browser input ----------------------------------------------------


def _refuse(code: str) -> ReceiverError:
    return ReceiverError(400, code)


def valid_upload_id(value: object) -> str:
    """Return ``value`` if it is an upload id, else refuse.

    What keeps browser input out of the admin socket's URL space.
    """
    if not isinstance(value, str) or not _UPLOAD_ID.fullmatch(value):
        raise ReceiverError(404, "upload_not_found")
    return value


def valid_observation_id(value: object) -> int:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[1-9]\d{0,18}", value)
        or int(value) > MAX_OBSERVATION_ID
    ):
        raise ReceiverError(404, "observation_not_found")
    return int(value)


def actor_from(value: str | None) -> str | None:
    """The operator's Home Assistant account id, as ingress names it, or ``None``.

    The Supervisor sets ``X-Remote-User-Id`` itself, after discarding any copy
    the browser sent, and only ingress can reach the UI; so the id is the
    authenticated user's. Anything not shaped like an id is ignored, not
    forwarded.
    """
    if value is not None and _ACTOR.fullmatch(value):
        return value
    return None


def _single(params: Mapping[str, str], allowed: frozenset[str]) -> dict[str, str]:
    keys = [key for key, _value in params.items()]
    if len(keys) != len(set(keys)):
        raise _refuse("invalid_filter")
    if set(keys) - allowed:
        raise _refuse("unknown_filter")
    return {key: params[key] for key in keys}


def _int(params: dict[str, str], key: str, low: int, high: int) -> str | None:
    raw = params.get(key)
    if raw is None or raw == "":
        return None
    if not re.fullmatch(r"\d{1,19}", raw) or not low <= int(raw) <= high:
        raise _refuse(f"invalid_{key}")
    return str(int(raw))


def _rssi(params: dict[str, str], key: str) -> str | None:
    raw = params.get(key)
    if raw is None or raw == "":
        return None
    if not re.fullmatch(r"-?\d{1,3}(\.\d{1,2})?", raw) or not MIN_RSSI <= float(raw) <= MAX_RSSI:
        raise _refuse("invalid_rssi")
    return raw


def _degrees(params: dict[str, str], key: str, limit: int) -> str:
    raw = params.get(key, "")
    if not re.fullmatch(r"-?\d{1,3}(\.\d{1,6})?", raw) or not -limit <= float(raw) <= limit:
        raise _refuse("invalid_area")
    return raw


def _area(params: dict[str, str]) -> dict[str, str]:
    """The view's rectangle. ``west`` above ``east`` crosses the 180th meridian."""
    area = {
        "south": _degrees(params, "south", 90),
        "west": _degrees(params, "west", 180),
        "north": _degrees(params, "north", 90),
        "east": _degrees(params, "east", 180),
    }
    if float(area["south"]) >= float(area["north"]) or float(area["west"]) == float(area["east"]):
        raise _refuse("invalid_area")
    return area


def _text(params: dict[str, str], key: str, limit: int = MAX_QUERY_LENGTH) -> str | None:
    value = params.get(key, "")
    if len(value) > limit or not value.isprintable():
        raise _refuse(f"invalid_{key}")
    return value.strip() or None


def _label(params: dict[str, str], key: str, extra: frozenset[str] = frozenset()) -> str | None:
    value = params.get(key, "")
    if value in ("", "all"):
        return None
    if value in extra or _LABEL.fullmatch(value):
        return value
    raise _refuse(f"invalid_{key}")


def _when(params: dict[str, str], key: str) -> str | None:
    value = params.get(key, "")
    if value == "":
        return None
    if len(value) > 40:
        raise _refuse(f"invalid_{key}")
    try:
        if _DATE.fullmatch(value):
            datetime.strptime(value, "%Y-%m-%d")
        else:
            datetime.fromisoformat(value)
    except ValueError:
        raise _refuse(f"invalid_{key}") from None
    return value


def _keep(**values: str | None) -> dict[str, str]:
    return {key: value for key, value in values.items() if value is not None}


def page_filters(params: Mapping[str, str], kind: str) -> dict[str, str]:
    """Paging alone (uploads take a search too; see :func:`upload_filters`)."""
    checked = _single(params, frozenset({"page", "page_size"}))
    return _keep(
        page=_int(checked, "page", 1, MAX_PAGE),
        page_size=_int(checked, "page_size", 1, PAGE_SIZE[kind]),
    )


def upload_filters(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(params, frozenset({"page", "page_size", "query"}))
    return _keep(
        page=_int(checked, "page", 1, MAX_PAGE),
        page_size=_int(checked, "page_size", 1, PAGE_SIZE["uploads"]),
        query=_text(checked, "query"),
    )


_SHARED_FILTERS = frozenset(
    {
        "query",
        "radio_type",
        "detection_category",
        "group",
        "upload_id",
        "min_rssi",
        "max_rssi",
        "review_status",
        "since",
        "until",
    }
)
# The filters a saved search may hold: those of the observations view, less paging.
SAVED_FILTER_KEYS = _SHARED_FILTERS | {"has_gps"}


def _shared(checked: dict[str, str]) -> dict[str, str | None]:
    """The filters the observations list, the map and saved searches share."""
    upload = checked.get("upload_id", "")
    if upload and not _UPLOAD_ID.fullmatch(upload):
        raise _refuse("invalid_upload_id")
    review = checked.get("review_status", "") or "all"
    if review != "all" and review not in REVIEW_STATES:
        raise _refuse("invalid_review_status")
    low, high = _rssi(checked, "min_rssi"), _rssi(checked, "max_rssi")
    if low is not None and high is not None and float(low) > float(high):
        raise _refuse("invalid_rssi")
    return {
        "query": _text(checked, "query"),
        "radio_type": _label(checked, "radio_type"),
        "detection_category": _label(checked, "detection_category"),
        "group": _group(checked),
        "upload_id": upload or None,
        "min_rssi": low,
        "max_rssi": high,
        "review_status": review if review != "all" else None,
        "since": _when(checked, "since"),
        "until": _when(checked, "until"),
    }


def _group(checked: dict[str, str]) -> str | None:
    group = checked.get("group", "")
    if group and group not in GROUPS:
        raise _refuse("invalid_group")
    return group or None


def _gps(checked: dict[str, str]) -> str | None:
    gps = checked.get("has_gps", "")
    if gps not in ("", "0", "1", "true", "false"):
        raise _refuse("invalid_has_gps")
    return "1" if gps in ("1", "true") else None


def observation_filters(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(params, SAVED_FILTER_KEYS | {"page", "page_size"})
    return _keep(
        page=_int(checked, "page", 1, MAX_PAGE),
        page_size=_int(checked, "page_size", 1, PAGE_SIZE["observations"]),
        has_gps=_gps(checked),
        **_shared(checked),
    )


_AREA_FILTERS = frozenset({"south", "west", "north", "east"})


def map_summary_filters(params: Mapping[str, str]) -> dict[str, str]:
    """The map's filters: the shared ones, since a position is implied."""
    return _keep(**_shared(_single(params, _SHARED_FILTERS)))


def map_view_filters(params: Mapping[str, str]) -> dict[str, str]:
    """One view: its rectangle, its zoom and how many single observations to take."""
    checked = _single(params, _SHARED_FILTERS | _AREA_FILTERS | {"zoom", "limit"})
    zoom = _int(checked, "zoom", MIN_ZOOM, MAX_ZOOM)
    if zoom is None:
        raise _refuse("invalid_zoom")
    return _keep(
        **_area(checked),
        zoom=zoom,
        limit=_int(checked, "limit", 1, MAX_MAP_POINTS),
        **_shared(checked),
    )


def map_track_filters(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(params, _SHARED_FILTERS | _AREA_FILTERS | {"limit"})
    return _keep(
        **_area(checked), limit=_int(checked, "limit", 1, MAX_MAP_TRACKS), **_shared(checked)
    )


def saved_filters(raw: object) -> dict[str, str]:
    """A saved search's filters: text values under known keys, checked as a live request."""
    if not isinstance(raw, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in raw.items()
    ):
        raise _refuse("invalid_filters")
    if set(raw) - SAVED_FILTER_KEYS:
        raise _refuse("invalid_filters")
    checked = dict(raw)
    return _keep(has_gps=_gps(checked), **_shared(checked))


def valid_search_id(value: object) -> str:
    """Return ``value`` if it is a saved search id, else refuse (keeps the URL space closed)."""
    if not isinstance(value, str) or not _SEARCH_ID.fullmatch(value):
        raise ReceiverError(404, "search_not_found")
    return value


def clean_search(body: Mapping[str, Any]) -> dict[str, Any]:
    """A saved search as the receiver takes it: a name and checked filters."""
    if set(body) != {"name", "filters"}:
        raise _refuse("missing_field")
    name = body["name"]
    if not isinstance(name, str):
        raise _refuse("invalid_name")
    name = name.strip()
    if not 1 <= len(name) <= MAX_SEARCH_NAME or not name.isprintable():
        raise _refuse("invalid_name")
    return {"name": name, "filters": saved_filters(body["filters"])}


def device_filters(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(
        params,
        frozenset(
            {
                "page",
                "page_size",
                "query",
                "technology",
                "detection_category",
                "group",
                "maker",
                "since",
                "until",
                "order",
            }
        ),
    )
    order = checked.get("order", "")
    if order and order not in DEVICE_ORDERS:
        raise _refuse("invalid_order")
    return _keep(
        order=order or None,
        maker=_text(checked, "maker", MAX_MAKER_LENGTH),
        page=_int(checked, "page", 1, MAX_PAGE),
        page_size=_int(checked, "page_size", 1, PAGE_SIZE["devices"]),
        query=_text(checked, "query"),
        technology=_label(checked, "technology"),
        detection_category=_label(checked, "detection_category", extra=frozenset({"FLOCK_FAMILY"})),
        group=_group(checked),
        since=_when(checked, "since"),
        until=_when(checked, "until"),
    )


def device_key(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(params, frozenset({"technology", "address"}))
    technology = _label(checked, "technology")
    if technology is None:
        raise _refuse("invalid_technology")
    address = checked.get("address", "")
    if not 1 <= len(address) <= MAX_ADDRESS_LENGTH or not address.isprintable():
        raise _refuse("invalid_address")
    return {"technology": technology, "address": address}


def session_filters(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(params, frozenset({"limit"}))
    return _keep(limit=_int(checked, "limit", 1, MAX_SESSIONS))


def _one_of(params: dict[str, str], key: str, those: frozenset[str]) -> str | None:
    value = params.get(key) or None
    if value is not None and value not in those:
        raise _refuse(f"invalid_{key}")
    return value


def finding_filters(params: Mapping[str, str]) -> dict[str, str]:
    checked = _single(params, frozenset({"page", "page_size", "status", "module", "severity"}))
    return _keep(
        page=_int(checked, "page", 1, MAX_PAGE),
        page_size=_int(checked, "page_size", 1, PAGE_SIZE["findings"]),
        status=_one_of(checked, "status", FINDING_STATUSES | {"open", "all"}),
        module=_one_of(checked, "module", FINDING_MODULES),
        severity=_one_of(checked, "severity", GRADES),
    )


def valid_finding_key(value: object) -> str:
    if not isinstance(value, str) or not _FINDING.fullmatch(value):
        raise _refuse("finding_not_found")
    return value


def _checked_note(note: object) -> str:
    if (
        not isinstance(note, str)
        or len(note) > MAX_NOTE_LENGTH
        or not all(char.isprintable() or char in "\n\t" for char in note)
    ):
        raise _refuse("invalid_note")
    return note


def clean_decision(body: Mapping[str, Any]) -> dict[str, Any]:
    """What somebody says of a finding: a status, a note, or both."""
    if not body or not set(body) <= {"status", "note"}:
        raise _refuse("missing_field")
    if "status" in body and body["status"] not in list(FINDING_STATUSES):
        raise _refuse("invalid_status")
    if "note" in body:
        _checked_note(body["note"])
    return dict(body)


def clean_annotation(body: Mapping[str, Any]) -> dict[str, Any]:
    """An annotation as the receiver takes it: all fields, checked.

    ``upload_id`` and ``source_row`` say which observation the page shows. When the index is
    made anew, its number becomes that of another one.
    """
    if set(body) != {"note", "review_status", "map_excluded", "upload_id", "source_row"}:
        raise _refuse("missing_field")
    upload_id, row = body["upload_id"], body["source_row"]
    if not isinstance(upload_id, str) or not _UPLOAD_ID.fullmatch(upload_id):
        raise _refuse("invalid_upload_id")
    if type(row) is not int or not 0 < row < 2**63:
        raise _refuse("invalid_source_row")
    note = _checked_note(body["note"])
    review = body["review_status"]
    if not isinstance(review, str) or review not in REVIEW_STATES:
        raise _refuse("invalid_review_status")
    excluded = body["map_excluded"]
    if not isinstance(excluded, bool):
        raise _refuse("invalid_map_excluded")
    return {
        "note": note,
        "review_status": review,
        "map_excluded": excluded,
        "upload_id": upload_id,
        "source_row": row,
    }


# -- projecting answers --------------------------------------------------------


def scalar(value: object, limit: int = _MAX_TEXT) -> str | int | float | bool | None:
    """A plain JSON scalar of bounded size, or ``None``.

    Text is cut at ``limit`` characters; a number must be finite; anything
    else (a list, an object) is dropped rather than passed on.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:limit]
    return None


def project_row(raw: object, fields: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    return {field: scalar(raw.get(field)) for field in fields}


def project_mapping(raw: object, *, keys: int = _MAX_RAW_FIELDS) -> dict[str, Any]:
    """A flat mapping of text keys to scalars: original row fields, metadata.

    A list or an object in it, such as the drive that an upload says it is of, is passed on
    as the text that it has as JSON.
    """
    if not isinstance(raw, Mapping):
        return {}
    projected: dict[str, Any] = {}
    for key, value in raw.items():
        if len(projected) >= keys:
            break
        if not isinstance(key, str) or not 1 <= len(key) <= _MAX_RAW_KEY:
            continue
        if not key.isprintable():
            continue
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        projected[key] = scalar(value)
    return projected


def _whole(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReceiverUnavailable("receiver_bad_response")
    return value


def project_page(
    raw: Mapping[str, Any], item: Callable[[object], dict[str, Any]]
) -> dict[str, Any]:
    items = raw.get("items")
    if not isinstance(items, list):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "items": [item(entry) for entry in items],
        "page": _whole(raw.get("page")),
        "page_size": _whole(raw.get("page_size")),
        "total": _whole(raw.get("total")),
        "pages": _whole(raw.get("pages")),
    }


def _counts(raw: object, longest: int = 40) -> dict[str, int]:
    """A label -> count mapping (technologies, categories)."""
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(key)[:longest]: value
        for key, value in list(raw.items())[:100]
        if isinstance(value, int) and not isinstance(value, bool)
    }


def project_stats(raw: Mapping[str, Any]) -> dict[str, Any]:
    latest = raw.get("latest_upload")
    return {
        **{
            key: _whole(raw.get(key))
            for key in (
                "uploads",
                "observations",
                "mapped_observations",
                "archive_bytes",
                "index_bytes",
                "max_archive_bytes",
                "integrity_warnings",
                "retention_days",
                "remember_devices_days",
                "devices",
            )
        },
        "latest_upload": (
            project_row(latest, ("upload_id", "received_at", "record_count", "format"))
            if isinstance(latest, Mapping)
            else None
        ),
        "radio_types": _counts(raw.get("radio_types")),
        "detection_categories": _counts(raw.get("detection_categories")),
        "groups": _counts(raw.get("groups")),
        "makers": _counts(raw.get("makers"), MAX_MAKER_LENGTH),
        "open_findings": _counts(raw.get("open_findings")),
    }


def project_added(raw: Mapping[str, Any]) -> dict[str, Any]:
    """What came of a file that was added in the interface."""
    upload_id, status = raw.get("upload_id"), raw.get("status")
    records, skipped = raw.get("records"), raw.get("skipped")
    if (
        status not in ("accepted", "duplicate")
        or type(records) is not int
        or type(skipped) is not int
    ):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "upload_id": valid_upload_id(upload_id),
        "status": status,
        "records": records,
        "skipped": skipped,
    }


def project_upload_detail(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **project_row(raw, UPLOAD_FIELDS),
        "source_metadata": project_mapping(raw.get("source_metadata"), keys=50),
    }


def project_observation(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {**project_row(raw, OBSERVATION_FIELDS), "raw": project_mapping(raw.get("raw"))}


def project_device(raw: Mapping[str, Any]) -> dict[str, Any]:
    history, sources = raw.get("history"), raw.get("sources")
    if not isinstance(history, list) or not isinstance(sources, list):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "summary": project_row(raw.get("summary"), DEVICE_FIELDS),
        "sources": [project_row(entry, DEVICE_SOURCE_FIELDS) for entry in sources[:50]],
        "history": [project_row(entry, DEVICE_HISTORY_FIELDS) for entry in history[:250]],
    }


def live_since(params: Mapping[str, str]) -> dict[str, str]:
    """Up to where a page knows what has arrived."""
    run, number = params.get("run", ""), params.get("number", "0")
    if not (re.fullmatch(r"[0-9a-f]{0,64}", run) and re.fullmatch(r"[0-9]{1,15}", number)):
        raise ReceiverError(400, "invalid_filter")
    return {"run": run, "number": number}


def project_live(raw: Mapping[str, Any]) -> dict[str, Any]:
    senders, items, ways = raw.get("sessions"), raw.get("items"), raw.get("ways")
    if not (isinstance(senders, list) and isinstance(items, list) and isinstance(ways, list)):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        **project_row(raw, ("run", "number", "more")),
        "ways": [_project_way(one) for one in ways[:MAX_LIVE_SENDERS]],
        "senders": [project_row(one, LIVE_SENDER_FIELDS) for one in senders[:MAX_LIVE_SENDERS]],
        "items": [project_row(one, LIVE_ITEM_FIELDS) for one in items[:MAX_LIVE_ITEMS]],
        "keep_seconds": _whole(raw.get("keep_seconds")),
        "waiting_parts": _whole(raw.get("waiting_parts")),
    }


def _project_way(raw: object) -> dict[str, Any]:
    """Where a sender went, with nothing in it but places."""
    if not isinstance(raw, Mapping) or not _position(raw):
        raise ReceiverUnavailable("receiver_bad_response")
    lines = raw.get("segments")
    if not isinstance(lines, list) or len(lines) > MAX_LIVE_PLACES:
        raise ReceiverUnavailable("receiver_bad_response")
    segments = [_segment(line) for line in lines]
    if sum(map(len, segments)) > MAX_LIVE_PLACES:
        raise ReceiverUnavailable("receiver_bad_response")
    return {**project_row(raw, ("source_id", "latitude", "longitude")), "segments": segments}


def project_sessions(raw: Mapping[str, Any]) -> dict[str, Any]:
    items = raw.get("items")
    if not isinstance(items, list):
        raise ReceiverUnavailable("receiver_bad_response")
    rows = [project_row(entry, SESSION_FIELDS) for entry in items[:MAX_SESSIONS]]
    return {"items": rows, "total": len(rows)}


def _position(point: Mapping[str, Any]) -> bool:
    lat, lon = point.get("latitude"), point.get("longitude")
    return (
        isinstance(lat, (int, float))
        and isinstance(lon, (int, float))
        and not isinstance(lat, bool)
        and not isinstance(lon, bool)
        and math.isfinite(lat)
        and math.isfinite(lon)
        and -90 <= lat <= 90
        and -180 <= lon <= 180
    )


def project_map_view(raw: Mapping[str, Any]) -> dict[str, Any]:
    """One view of the map: single observations or counts, never both.

    Single observations carry the drawn fields only. Anything without a real
    position is left out, so the page never has to place it. An answer with
    more than a view can hold is refused whole: cut short, it would show less
    than ``in_view`` says without a word.
    """
    cells, items = raw.get("cells"), raw.get("items")
    in_view = _whole(raw.get("in_view"))
    if isinstance(cells, list) and items is None:
        if len(cells) > MAX_MAP_CELLS:
            raise ReceiverUnavailable("receiver_bad_response")
        return {
            "cells": [
                {
                    "latitude": cell["latitude"],
                    "longitude": cell["longitude"],
                    "count": _whole(cell.get("count")),
                    "radio_types": _counts(cell.get("radio_types")),
                }
                for cell in cells
                if isinstance(cell, Mapping) and _position(cell)
            ],
            "in_view": in_view,
        }
    if not isinstance(items, list) or cells is not None or len(items) > MAX_MAP_POINTS:
        raise ReceiverUnavailable("receiver_bad_response")
    if not isinstance(raw.get("truncated"), bool):
        raise ReceiverUnavailable("receiver_bad_response")
    points = [project_row(entry, MAP_FIELDS) for entry in items]
    return {
        "items": [point for point in points if _position(point)],
        "in_view": in_view,
        "truncated": raw["truncated"],
    }


def project_map_summary(raw: Mapping[str, Any]) -> dict[str, Any]:
    """How much the map can show, and the rectangle to fit it in."""
    total, bounds = _whole(raw.get("total")), raw.get("bounds")
    if bounds is None:
        return {"total": total, "bounds": None}
    if not isinstance(bounds, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    corners = [
        {"latitude": bounds.get(lat), "longitude": bounds.get(lon)}
        for lat, lon in (("south", "west"), ("north", "east"))
    ]
    if not all(_position(corner) for corner in corners):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "total": total,
        "bounds": {key: bounds[key] for key in ("south", "west", "north", "east")},
    }


def _segment(raw: object) -> list[list[float]]:
    if not isinstance(raw, list):
        raise ReceiverUnavailable("receiver_bad_response")
    vertices = []
    for vertex in raw:
        if not isinstance(vertex, list) or len(vertex) != 2:
            raise ReceiverUnavailable("receiver_bad_response")
        if not _position({"latitude": vertex[0], "longitude": vertex[1]}):
            raise ReceiverUnavailable("receiver_bad_response")
        vertices.append([vertex[0], vertex[1]])
    return vertices


def project_map_tracks(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Drives as lines: which upload, when it arrived, how far, and the line itself."""
    items = raw.get("items")
    if not isinstance(items, list) or not isinstance(raw.get("more"), bool):
        raise ReceiverUnavailable("receiver_bad_response")
    if len(items) > MAX_MAP_TRACKS:
        raise ReceiverUnavailable("receiver_bad_response")
    drives = []
    for entry in items:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("segments"), list):
            raise ReceiverUnavailable("receiver_bad_response")
        upload_id = entry.get("upload_id")
        if not isinstance(upload_id, str) or not _UPLOAD_ID.fullmatch(upload_id):
            raise ReceiverUnavailable("receiver_bad_response")
        segments = [_segment(segment) for segment in entry["segments"][:MAX_TRACK_VERTICES]]
        if sum(len(segment) for segment in segments) > MAX_TRACK_VERTICES:
            raise ReceiverUnavailable("receiver_bad_response")
        drives.append(
            {
                "upload_id": upload_id,
                "received_at": scalar(entry.get("received_at"), 40),
                "distance_m": _whole(entry.get("distance_m")),
                "segments": segments,
            }
        )
    return {"items": drives, "more": raw["more"]}


def project_search(raw: object) -> dict[str, Any]:
    """One saved search. A malformed one means the receiver is not answering as it should."""
    if not isinstance(raw, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    search_id, name, updated = raw.get("id"), raw.get("name"), raw.get("updated_at")
    if not isinstance(search_id, str) or not _SEARCH_ID.fullmatch(search_id):
        raise ReceiverUnavailable("receiver_bad_response")
    if not isinstance(name, str) or not 1 <= len(name) <= MAX_SEARCH_NAME:
        raise ReceiverUnavailable("receiver_bad_response")
    try:
        filters = saved_filters(raw.get("filters"))
    except ReceiverError:
        raise ReceiverUnavailable("receiver_bad_response") from None
    return {
        "id": search_id,
        "name": name,
        "filters": filters,
        "updated_at": scalar(updated, 40),
    }


def project_searches(raw: Mapping[str, Any]) -> dict[str, Any]:
    items = raw.get("items")
    if not isinstance(items, list):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "items": [project_search(entry) for entry in items[:MAX_SAVED_SEARCHES]],
        "limit": MAX_SAVED_SEARCHES,
    }


def project_audit_entry(raw: object) -> dict[str, Any]:
    row = project_row(raw, AUDIT_FIELDS)
    row["details"] = project_mapping(
        raw.get("details") if isinstance(raw, Mapping) else None, keys=20
    )
    return row


def _items(raw: object, item: Callable[[object], Any], most: int) -> list[Any]:
    return [item(entry) for entry in raw[:most]] if isinstance(raw, list) else []


def _line(value: object) -> str:
    return value[:_MAX_TEXT] if isinstance(value, str) else ""


def _facts(raw: object) -> dict[str, Any]:
    """The figures of a finding. A list of names becomes one text."""
    if not isinstance(raw, Mapping):
        return {}
    joined = {
        key: ", ".join(_line(one) for one in value) if isinstance(value, list) else value
        for key, value in raw.items()
    }
    return project_mapping(joined, keys=20)


def _said_by(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        **project_row(raw, FINDING_SAID_FIELDS),
        "reasons": _items(raw.get("reasons"), lambda one: project_row(one, ("text", "effect")), 20),
        "facts": _facts(raw.get("facts")),
        "observations": [
            one for one in _items(raw.get("observations"), scalar, 40) if type(one) is int
        ],
    }


def project_findings(raw: Mapping[str, Any]) -> dict[str, Any]:
    counts = raw.get("counts")
    counts = counts if isinstance(counts, Mapping) else {}
    return {
        **project_page(raw, lambda row: project_row(row, FINDING_FIELDS)),
        "counts": {
            **{name: _counts(counts.get(name)) for name in ("statuses", "severities", "modules")},
            "waiting": _whole(counts.get("waiting", 0)),
        },
    }


def project_finding(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **project_row(raw, (*FINDING_FIELDS, "decided_at", "uploads_held")),
        "could_be": _items(raw.get("could_be"), _line, 20),
        "missing": _items(raw.get("missing"), _line, 20),
        "said_by": _items(raw.get("said_by"), _said_by, 200),
        "notes": _items(
            raw.get("notes"), lambda one: project_row(one, ("at", "actor", "text")), 200
        ),
    }


def _module(raw: object) -> dict[str, Any]:
    row = project_row(raw, MODULE_FIELDS)
    rules = raw.get("rules") if isinstance(raw, Mapping) else None
    return {**row, "rules": _items(rules, lambda one: project_row(one, RULE_FIELDS), 100)}


def project_detection(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The detection modules, and how each does."""
    return {
        "modules": _items(raw.get("modules"), _module, 50),
        "last_run": scalar(raw.get("last_run"), 40),
        "waiting": _whole(raw.get("waiting", 0)),
        "decisions_readable": raw.get("decisions_readable") is True,
    }


def project_health(raw: Mapping[str, Any]) -> dict[str, Any]:
    integrity = raw.get("integrity")
    if not isinstance(integrity, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    results = integrity.get("results")
    return {
        "integrity": {
            "ok": integrity.get("ok") is True,
            "check": scalar(integrity.get("check"), 20),
            "results": [str(line)[:200] for line in results[:20]]
            if isinstance(results, list)
            else [],
            "foreign_key_violations": scalar(integrity.get("foreign_key_violations")),
            "schema_version": scalar(integrity.get("schema_version")),
        },
    }


def project_reindex(raw: Mapping[str, Any]) -> dict[str, int]:
    return {key: _whole(raw.get(key)) for key in REINDEX_FIELDS}


def project_rebuild(raw: Mapping[str, Any]) -> dict[str, Any]:
    """An index that is being made anew: the state, and the counts or the error of it."""
    state = raw.get("state")
    if not isinstance(state, str) or state not in REBUILD_FIELDS:
        raise ReceiverUnavailable("receiver_bad_response")
    projected: dict[str, Any] = {"state": state}
    if state == "failed":
        is_known = raw.get("error") == NOT_ENOUGH_DISK_SPACE
        projected["error"] = NOT_ENOUGH_DISK_SPACE if is_known else "rebuild_failed"
    # Without the old index there is nothing to say of what was taken over.
    if state in ("done", "failed"):
        projected["finished_at"] = scalar(raw.get("finished_at"), 40)
    # What the answer to the start of one leaves out is not made up here.
    fields = (*REBUILD_FIELDS[state], *(key for key in _REBUILD_ROOM if key in raw))
    projected.update((key, _whole(raw.get(key, 0))) for key in fields)
    return projected


def download_name(upload_id: str, payload_format: str) -> str:
    """The file name an original is offered under. Built from checked values only."""
    extension = PAYLOAD_EXTENSIONS.get(payload_format)
    if extension is None:
        raise ReceiverUnavailable("receiver_bad_response")
    return f"wardrive-upload-{valid_upload_id(upload_id)}.{extension}"


# -- export --------------------------------------------------------------------


def clean_export(body: Mapping[str, Any]) -> dict[str, Any]:
    """An export request as the receiver takes it, rebuilt from checked values.

    The evidence profile (the data as indexed) must be named twice: as the
    profile and as ``"confirm": "evidence"``. A share-safe export keeps 0 to 2
    decimal places of position and never carries a confirmation.
    """
    if set(body) - {"format", "profile", "coordinate_decimals", "filters", "confirm"}:
        raise _refuse("unknown_field")
    fmt, profile = body.get("format"), body.get("profile")
    if fmt not in EXPORT_FORMATS:
        raise _refuse("invalid_format")
    if profile not in EXPORT_PROFILES:
        raise _refuse("invalid_profile")
    if fmt in EVIDENCE_ONLY_FORMATS and profile != "evidence":
        raise _refuse("evidence_only")
    clean: dict[str, Any] = {
        "format": fmt,
        "profile": profile,
        "filters": saved_filters(body.get("filters", {})),
    }
    if profile == "evidence":
        if body.get("confirm") != "evidence":
            raise _refuse("confirmation_required")
        if "coordinate_decimals" in body:
            raise _refuse("invalid_coordinate_decimals")
        clean["confirm"] = "evidence"
    else:
        if "confirm" in body:
            raise _refuse("unknown_field")
        decimals = body.get("coordinate_decimals", 2)
        if isinstance(decimals, bool) or decimals not in SHARE_SAFE_DECIMALS:
            raise _refuse("invalid_coordinate_decimals")
        clean["coordinate_decimals"] = decimals
    return clean


def export_name(fmt: str, profile: str, when: datetime) -> str:
    """The file name an export is offered under. Built from checked values only."""
    if fmt not in EXPORT_FORMATS or profile not in EXPORT_PROFILES:
        raise ReceiverUnavailable("receiver_bad_response")
    label = "evidence" if profile == "evidence" else "share-safe"
    ending = fmt
    if fmt == "wigle":
        label, ending = "evidence-wigle", "csv"
    return f"cookie-jar-{label}-{when.strftime('%Y%m%dT%H%M%SZ')}.{ending}"


# -- lookup lists and detection signatures -----------------------------------------


def valid_lookup_id(value: object) -> str:
    """Return ``value`` if it is a remote list id, else refuse (keeps the URL space closed)."""
    if not isinstance(value, str) or not _LOOKUP_ID.fullmatch(value):
        raise ReceiverError(404, "lookup_not_found")
    return value


def clean_pin(value: object) -> str:
    if not isinstance(value, str):
        raise _refuse("invalid_lookup_sha256")
    pin = value.strip().lower()
    if not pin:
        raise _refuse("lookup_pin_required")
    if not _SHA256.fullmatch(pin):
        raise _refuse("invalid_lookup_sha256")
    return pin


def clean_lookup(body: Mapping[str, Any]) -> dict[str, str]:
    """A new remote list: name, kind, HTTPS address and the document's SHA-256.

    The receiver holds the address to its fixed hosts; this refuses what is
    plainly not an HTTPS address so it never crosses the socket.
    """
    if set(body) != {"name", "kind", "url", "expected_sha256"}:
        raise _refuse("missing_field")
    name, kind, url = body["name"], body["kind"], body["url"]
    if not isinstance(name, str):
        raise _refuse("invalid_name")
    name = name.strip()
    if not 1 <= len(name) <= MAX_LOOKUP_NAME or not name.isprintable():
        raise _refuse("invalid_name")
    if kind not in LOOKUP_KINDS:
        raise _refuse("invalid_lookup_kind")
    if not isinstance(url, str):
        raise _refuse("invalid_lookup_url")
    url = url.strip()
    if (
        not url.startswith("https://")
        or len(url) > MAX_LOOKUP_URL
        or not url.isprintable()
        or any(char.isspace() for char in url)
    ):
        raise _refuse("invalid_lookup_url")
    return {
        "name": name,
        "kind": kind,
        "url": url,
        "expected_sha256": clean_pin(body["expected_sha256"]),
    }


def project_lookup(raw: object) -> dict[str, Any]:
    row = project_row(raw, LOOKUP_FIELDS)
    origin = row["origin"]
    if row["kind"] not in LOOKUP_KINDS or origin not in ("built_in", "remote"):
        raise ReceiverUnavailable("receiver_bad_response")
    if origin == "remote" and not (isinstance(row["id"], str) and _LOOKUP_ID.fullmatch(row["id"])):
        raise ReceiverUnavailable("receiver_bad_response")
    if not isinstance(row["id"], str) or not isinstance(row["name"], str):
        raise ReceiverUnavailable("receiver_bad_response")
    row["name"] = row["name"][:MAX_LOOKUP_NAME]
    for key in ("sha256", "expected_sha256"):
        value = row[key]
        row[key] = value if isinstance(value, str) and _SHA256.fullmatch(value) else ""
    return row


def project_lookups(raw: Mapping[str, Any]) -> dict[str, Any]:
    items = raw.get("items")
    if not isinstance(items, list):
        raise ReceiverUnavailable("receiver_bad_response")
    # Four built-in lists and at most sixteen remote ones.
    return {
        "items": [project_lookup(entry) for entry in items[: MAX_LOOKUP_LISTS + 4]],
        "limit": MAX_LOOKUP_LISTS,
    }


def _lookup_counts(raw: object) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    return {key: _whole(raw.get(key)) for key in LOOKUP_COUNT_KEYS}


def _rule(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    matches = raw.get("match")
    if not isinstance(matches, list):
        raise ReceiverUnavailable("receiver_bad_response")
    conditions = []
    for match in matches[:20]:
        if not isinstance(match, Mapping) or match.get("operator") not in RULE_OPERATORS:
            raise ReceiverUnavailable("receiver_bad_response")
        condition = {"field": scalar(match.get("field"), 80), "operator": match["operator"]}
        if "value" in match:
            condition["value"] = scalar(match.get("value"), 256)
        conditions.append(condition)
    confidence = scalar(raw.get("confidence"))
    return {
        "id": scalar(raw.get("id"), 80),
        "technology": scalar(raw.get("technology"), 40),
        "category": scalar(raw.get("category"), 80),
        "confidence": confidence if isinstance(confidence, (int, float)) else None,
        "match": conditions,
        "origin": scalar(raw.get("origin"), MAX_LOOKUP_NAME),
    }


def _lookup_set(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ReceiverUnavailable("receiver_bad_response")
    digest = raw.get("sha256")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "id": _whole(raw.get("id")),
        "sha256": digest,
        "first_used_at": scalar(raw.get("first_used_at"), 40),
        "entries": _lookup_counts(raw.get("entries")),
        "current": raw.get("current") is True,
    }


def project_signatures(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The detection rules in effect and the record of lookup data used."""
    digest, rules, sets = raw.get("lookup_sha256"), raw.get("rules"), raw.get("lookup_sets")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ReceiverUnavailable("receiver_bad_response")
    if not isinstance(rules, list) or not isinstance(sets, list):
        raise ReceiverUnavailable("receiver_bad_response")
    return {
        "lookup_sha256": digest,
        "entries": _lookup_counts(raw.get("entries")),
        "rules": [_rule(entry) for entry in rules[:MAX_SIGNATURES_SHOWN]],
        "rules_total": _whole(raw.get("rules_total")),
        # Newest last, as the receiver lists them; a long history is cut from the front.
        "lookup_sets": [_lookup_set(entry) for entry in sets[-200:]],
    }
