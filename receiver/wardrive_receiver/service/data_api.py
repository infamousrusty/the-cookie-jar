"""The indexed wardrive data, for the add-on's administration UI.

Served on the receiver's admin Unix socket beside the node routes in
``admin.py``, so it shares that boundary: no network path reaches it, and the
one client is the add-on's UI, after Home Assistant has authenticated the
operator through ingress. That client checks every value before it crosses
the socket; this module checks them all again, because it is the authority.

Rules every handler here follows:

* **Typed, bounded input.** Query parameters are parsed into fixed types with
  fixed ranges. An unknown parameter, or a known one out of range, is refused
  with a fixed error code; nothing is clamped silently, nothing is echoed.
* **Bounded output.** Pages are capped well below the UI client's response
  limit. Internal fields (the archive path) never leave the receiver.
* **Audited changes.** Annotation, deletion, original-file hand-out, export,
  lookup-list changes and re-indexing each write an audit row naming the
  operator's pseudonymous Home Assistant account id when the UI supplied one
  (``X-Cookie-Jar-Actor``).
"""

from __future__ import annotations

import asyncio
import functools
import json
import math
import re
from collections.abc import Collection
from datetime import datetime
from typing import Any

from aiohttp import web

from ..categories import GROUPS
from ..database import DEVICE_ORDERS
from ..detection.model import GRADES
from ..detection.store import MODULES, STATUSES
from ..exchange import PROFILES
from ..exports import FORMATS
from ..map_layers import MAX_ZOOM, MIN_ZOOM, Area
from ..models import LABEL
from ..notes import REVIEW_STATES
from .errors import AdminError
from .lookups import valid_id as valid_lookup_id
from .receiver import IngestRejected, Receiver
from .searches import MAX_SAVED_SEARCHES, SavedSearches
from .searches import valid_id as valid_search_id

# The receiver behind the admin application. Defined here, where the most
# handlers use it; ``admin`` imports it.
RECEIVER: web.AppKey[Receiver] = web.AppKey("receiver", Receiver)

SEARCHES: web.AppKey[SavedSearches] = web.AppKey("saved_searches", SavedSearches)

# Held while drives are worked out. The receiver has two workers for reading: a
# second question of this kind waits here and not on the last of them.
DRIVES: web.AppKey[asyncio.Semaphore] = web.AppKey("drives", asyncio.Semaphore)

ACTOR_HEADER = "X-Cookie-Jar-Actor"

# Home Assistant user ids are 32 lower-case hex digits (uuid4().hex).
_ACTOR = re.compile(r"[0-9a-f]{32}")
_UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
_FINDING = re.compile(r"[0-9a-f]{32}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

MAX_QUERY_LENGTH = 100
MAX_NOTE_LENGTH = 2000
MAX_ADDRESS_LENGTH = 64
MAX_OBSERVATION_ID = 2**63 - 1
# RSSI is a dBm figure; anything outside this is a typing error, not a filter.
MIN_RSSI = -200.0
MAX_RSSI = 50.0

# Page sizes are capped below the database's own caps so that one page of the
# widest rows (observations with long advertising data) stays well inside the
# UI client's response limit.
#: A maker is asked for by its whole name (``enrichment.py``).
MAX_MAKER_LENGTH = 200
PAGE_SIZE = {"uploads": 100, "observations": 100, "devices": 100, "audit": 100, "findings": 100}
MAX_PAGE = 1_000_000
MAX_SESSIONS = 500
# One view of the map holds at most this many single observations; a view with
# more is answered with counts, which leave nothing out.
MAX_MAP_POINTS = 2000
# The drives drawn at once: the newest with something in view.
MAX_MAP_TRACKS = 20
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
# Integrity results are one line per problem; a badly damaged file can have
# thousands. The first few say enough.
MAX_INTEGRITY_LINES = 20

REVIEW_FILTERS = frozenset({"all", *REVIEW_STATES})

# Upload fields that may leave the receiver. Notably not the archive path.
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

_FILTERS_OBSERVATIONS = frozenset(
    {
        "page",
        "page_size",
        "query",
        "radio_type",
        "detection_category",
        "group",
        "upload_id",
        "min_rssi",
        "max_rssi",
        "has_gps",
        "review_status",
        "since",
        "until",
    }
)
# The filters a saved search may hold: those of the observations view, less paging.
SAVED_FILTER_KEYS = _FILTERS_OBSERVATIONS - {"page", "page_size"}
_FILTERS_MAP = _FILTERS_OBSERVATIONS - {"page", "page_size", "has_gps"}
_AREA = frozenset({"south", "west", "north", "east"})
_FILTERS_DEVICES = frozenset(
    {
        *("page", "page_size", "query", "technology", "detection_category", "group"),
        *("maker", "since", "until", "order"),
    }
)


def _receiver(request: web.Request) -> Receiver:
    return request.app[RECEIVER]


def _actor(request: web.Request) -> str | None:
    value = request.headers.get(ACTOR_HEADER)
    if value is None:
        return None
    if not _ACTOR.fullmatch(value):
        raise AdminError(400, "invalid_actor")
    return value


def _only(request: web.Request, allowed: frozenset[str]) -> dict[str, str]:
    """The query string as a plain mapping, refusing unknown or repeated keys."""
    query = request.rel_url.query
    keys = [key for key, _value in query.items()]
    if len(keys) != len(set(keys)):
        raise AdminError(400, "invalid_filter")
    if set(keys) - allowed:
        raise AdminError(400, "unknown_filter")
    return {key: query[key] for key in keys}


def parse_int(params: dict[str, str], key: str, default: int, low: int, high: int) -> int:
    raw = params.get(key)
    if raw is None:
        return default
    if not re.fullmatch(r"\d{1,19}", raw):
        raise AdminError(400, f"invalid_{key}")
    value = int(raw)
    if not low <= value <= high:
        raise AdminError(400, f"invalid_{key}")
    return value


def parse_rssi(params: dict[str, str], key: str) -> float | None:
    raw = params.get(key)
    if raw is None or raw == "":
        return None
    if not re.fullmatch(r"-?\d{1,3}(\.\d{1,2})?", raw):
        raise AdminError(400, "invalid_rssi")
    value = float(raw)
    if not (math.isfinite(value) and MIN_RSSI <= value <= MAX_RSSI):
        raise AdminError(400, "invalid_rssi")
    return value


def parse_degrees(params: dict[str, str], key: str, limit: int) -> float:
    raw = params.get(key, "")
    if not re.fullmatch(r"-?\d{1,3}(\.\d{1,6})?", raw) or not -limit <= float(raw) <= limit:
        raise AdminError(400, "invalid_area")
    return float(raw)


def parse_area(params: dict[str, str]) -> Area:
    """The view's rectangle. All four sides are required; ``west`` may exceed ``east``."""
    area = Area(
        south=parse_degrees(params, "south", 90),
        west=parse_degrees(params, "west", 180),
        north=parse_degrees(params, "north", 90),
        east=parse_degrees(params, "east", 180),
    )
    if area.south >= area.north or area.west == area.east:
        raise AdminError(400, "invalid_area")
    return area


def parse_text(params: dict[str, str], key: str, limit: int = MAX_QUERY_LENGTH) -> str:
    value = params.get(key, "")
    if len(value) > limit or not value.isprintable():
        raise AdminError(400, f"invalid_{key}")
    return value.strip()


def parse_label(params: dict[str, str], key: str, *, extra: frozenset[str] = frozenset()) -> str:
    """A technology or category filter: empty / ``all`` for none, else a label."""
    value = params.get(key, "")
    if value in ("", "all"):
        return ""
    if value in extra or LABEL.fullmatch(value):
        return value
    raise AdminError(400, f"invalid_{key}")


def parse_group(params: dict[str, str]) -> str:
    """One of the groups that everything heard is sorted into (``categories.py``)."""
    value = params.get("group", "")
    if value and value not in GROUPS:
        raise AdminError(400, "invalid_group")
    return value


def parse_order(params: dict[str, str]) -> str:
    value = params.get("order") or "last"
    if value not in DEVICE_ORDERS:
        raise AdminError(400, "invalid_order")
    return value


def parse_one_of(params: dict[str, str], key: str, those: Collection[str], default: str) -> str:
    value = params.get(key) or default
    if value != default and value not in those:
        raise AdminError(400, f"invalid_{key}")
    return value


def parse_when(params: dict[str, str], key: str) -> str:
    """A date (``YYYY-MM-DD``) or an ISO 8601 date-time, as the index compares them."""
    value = params.get(key, "")
    if value == "":
        return ""
    if len(value) > 40:
        raise AdminError(400, f"invalid_{key}")
    try:
        if _DATE.fullmatch(value):
            datetime.strptime(value, "%Y-%m-%d")
        else:
            datetime.fromisoformat(value)
    except ValueError:
        raise AdminError(400, f"invalid_{key}") from None
    return value


def parse_review(params: dict[str, str]) -> str:
    value = params.get("review_status", "all") or "all"
    if value not in REVIEW_FILTERS:
        raise AdminError(400, "invalid_review_status")
    return value


def parse_upload_filter(params: dict[str, str]) -> str:
    value = params.get("upload_id", "")
    if value and not _UPLOAD_ID.fullmatch(value):
        raise AdminError(400, "invalid_upload_id")
    return value


def parse_bool(params: dict[str, str], key: str) -> bool:
    value = params.get(key, "")
    if value in ("", "0", "false"):
        return False
    if value in ("1", "true"):
        return True
    raise AdminError(400, f"invalid_{key}")


def _upload_id(request: web.Request) -> str:
    value = request.match_info["upload_id"]
    if not _UPLOAD_ID.fullmatch(value):
        raise AdminError(404, "upload_not_found")
    return value


def _observation_id(request: web.Request) -> int:
    value = request.match_info["observation_id"]
    if not re.fullmatch(r"[1-9]\d{0,18}", value) or int(value) > MAX_OBSERVATION_ID:
        raise AdminError(404, "observation_not_found")
    return int(value)


def _upload_public(row: dict[str, Any]) -> dict[str, Any]:
    return {field: row.get(field) for field in UPLOAD_FIELDS}


def _no_store(data: dict[str, Any], status: int = 200) -> web.Response:
    # Every answer here carries personal data (addresses, names, positions).
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def _map_answer(data: dict[str, Any]) -> web.Response:
    """As ``_no_store``, with names as they are and not as ``\\u`` escapes.

    A view holds two thousand names. Escaped, a character can take twelve
    bytes, and the answer could pass the size the UI's client accepts.
    """
    return web.json_response(
        data,
        headers={"Cache-Control": "no-store"},
        dumps=functools.partial(json.dumps, ensure_ascii=False, separators=(",", ":")),
    )


async def json_body(request: web.Request, allowed: frozenset[str]) -> dict[str, Any]:
    """The JSON object a request has, with no other fields than ``allowed``."""
    try:
        data = json.loads(await request.read() or b"{}")
    except (ValueError, RecursionError):  # no text, no JSON, a number of very many digits
        raise AdminError(400, "invalid_json") from None
    if not isinstance(data, dict):
        raise AdminError(400, "invalid_json")
    if set(data) - allowed:
        raise AdminError(400, "unknown_field")
    return data


# -- handlers -----------------------------------------------------------------


async def get_stats(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    _only(request, frozenset())
    stats = await receiver.read(receiver.database.stats_sync, archive_bytes=receiver.archive_bytes)
    latest = stats.get("latest_upload")
    return _no_store(
        {
            "uploads": stats["uploads"],
            "observations": stats["observations"],
            "mapped_observations": stats["mapped_observations"],
            "archive_bytes": stats["archive_bytes"],
            "index_bytes": await receiver.read(receiver.database.size_sync),
            "max_archive_bytes": receiver.config.storage.max_archive_bytes,
            "integrity_warnings": stats["integrity_warnings"],
            "latest_upload": (
                {
                    key: latest.get(key)
                    for key in ("upload_id", "received_at", "record_count", "format")
                }
                if isinstance(latest, dict)
                else None
            ),
            "radio_types": stats["radio_types"],
            "detection_categories": stats["detection_categories"],
            "groups": stats["groups"],
            "devices": stats["devices"],
            "makers": stats["makers"],
            "open_findings": stats["open_findings"],
            "retention_days": receiver.config.storage.retention_days,
            "remember_devices_days": receiver.config.storage.remember_devices_days,
        }
    )


async def list_uploads(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    params = _only(request, frozenset({"page", "page_size", "query"}))
    result = await receiver.read(
        receiver.database.list_uploads_sync,
        page=parse_int(params, "page", 1, 1, MAX_PAGE),
        page_size=parse_int(params, "page_size", 25, 1, PAGE_SIZE["uploads"]),
        query=parse_text(params, "query"),
    )
    result["items"] = [_upload_public(item) for item in result["items"]]
    return _no_store(result)


async def add_upload(request: web.Request) -> web.Response:
    """A file that somebody chose on the app's own page: the body is the file."""
    receiver = _receiver(request)
    if (refusal := receiver.refusal) is not None:
        # Said before anything is read, as at the port.
        raise AdminError(refusal.status, refusal.code)
    limit = receiver.config.ingest.max_payload_bytes
    body = bytearray()
    async for chunk in request.content.iter_chunked(64 * 1024):
        body.extend(chunk)
        if len(body) > limit:
            raise AdminError(413, "payload_too_large")
    if not body:
        raise AdminError(400, "empty_payload")
    try:
        result = await receiver.add_file(bytes(body), actor=_actor(request))
    except IngestRejected as refused:
        # Its status is meant for a node, its code for everybody.
        status = refused.status if refused.status >= 500 else 400
        raise AdminError(status, refused.code) from None
    return _no_store(
        {
            "status": result.status,
            "upload_id": result.upload_id,
            "records": result.records,
            "skipped": result.skipped,
            "format": result.payload_format,
        },
        status=201 if result.status == "accepted" else 200,
    )


async def get_upload(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    upload_id = _upload_id(request)
    row = await receiver.read(receiver.database.get_upload_sync, upload_id=upload_id)
    if row is None:
        raise AdminError(404, "upload_not_found")
    metadata = row.get("source_metadata")
    return _no_store(
        {
            **_upload_public(row),
            "source_metadata": metadata if isinstance(metadata, dict) else {},
        }
    )


async def download_original(request: web.Request) -> web.StreamResponse:
    receiver = _receiver(request)
    upload_id = _upload_id(request)
    found = await receiver.original(upload_id, actor=_actor(request))
    # Served as opaque bytes. The payload was written by a node, so it must
    # never be given a type a browser would render; the UI passes it on as an
    # attachment for the same reason.
    return web.FileResponse(
        found.path,
        headers={
            "Content-Type": "application/octet-stream",
            "Cache-Control": "no-store",
            "X-Upload-Format": found.payload_format,
            "X-Upload-Sha256": found.sha256,
        },
    )


async def delete_upload(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    upload_id = _upload_id(request)
    data = await json_body(request, frozenset({"confirm"}))
    # The operator types or confirms the id: a stray request for the wrong
    # upload, or a replayed one, deletes nothing.
    if data.get("confirm") != upload_id:
        raise AdminError(400, "confirmation_required")
    if not await receiver.delete_upload(upload_id, actor=_actor(request)):
        raise AdminError(404, "upload_not_found")
    return _no_store({"upload_id": upload_id, "deleted": True})


def observation_filter_args(params: dict[str, str]) -> dict[str, Any]:
    """The filters shared by the observation list, the map and saved searches."""
    min_rssi = parse_rssi(params, "min_rssi")
    max_rssi = parse_rssi(params, "max_rssi")
    if min_rssi is not None and max_rssi is not None and min_rssi > max_rssi:
        raise AdminError(400, "invalid_rssi")
    return {
        "query": parse_text(params, "query"),
        "radio_type": parse_label(params, "radio_type"),
        "detection_category": parse_label(params, "detection_category"),
        "group": parse_group(params),
        "upload_id": parse_upload_filter(params),
        "min_rssi": min_rssi,
        "max_rssi": max_rssi,
        "review_status": parse_review(params),
        "since": parse_when(params, "since"),
        "until": parse_when(params, "until"),
    }


def canonical_filters(raw: dict[str, str]) -> dict[str, str]:
    """A saved search's filters, checked as a live request and kept as text.

    Only the keys the observations and map views share, each value as the
    views send it, empty values left out. Anything else is refused.
    """
    if not isinstance(raw, dict) or set(raw) - SAVED_FILTER_KEYS:
        raise AdminError(400, "invalid_filters")
    if not all(isinstance(value, str) for value in raw.values()):
        raise AdminError(400, "invalid_filters")
    args = observation_filter_args(raw)
    has_gps = parse_bool(raw, "has_gps")
    out: dict[str, str] = {}
    for key in (
        "query",
        "radio_type",
        "detection_category",
        "group",
        "upload_id",
        "since",
        "until",
    ):
        if args[key]:
            out[key] = args[key]
    for key in ("min_rssi", "max_rssi"):
        if args[key] is not None:
            out[key] = format(args[key], "g")
    if args["review_status"] != "all":
        out["review_status"] = args["review_status"]
    if has_gps:
        out["has_gps"] = "1"
    return out


async def list_observations(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    params = _only(request, _FILTERS_OBSERVATIONS)
    result = await receiver.read(
        receiver.database.list_observations_sync,
        page=parse_int(params, "page", 1, 1, MAX_PAGE),
        page_size=parse_int(params, "page_size", 50, 1, PAGE_SIZE["observations"]),
        has_gps=parse_bool(params, "has_gps"),
        **observation_filter_args(params),
    )
    return _no_store(result)


async def map_summary(request: web.Request) -> web.Response:
    """How much the map can show for these filters, and the rectangle it lies in."""
    receiver = _receiver(request)
    params = _only(request, _FILTERS_MAP)
    return _no_store(
        await receiver.read(receiver.database.map_summary_sync, **observation_filter_args(params))
    )


async def map_view(request: web.Request) -> web.Response:
    """What to draw for one view of the map.

    ``items`` (single observations, the drawn fields and nothing else) where
    the view holds at most ``limit``; ``cells`` (counts by area) where it holds
    more. ``in_view`` is always everything that matches. Observations marked
    "leave off the map", those without a position and networks whose name asks
    not to be mapped are in neither.
    """
    receiver = _receiver(request)
    params = _only(request, _FILTERS_MAP | _AREA | {"zoom", "limit"})
    if "zoom" not in params:
        raise AdminError(400, "invalid_zoom")
    result = await receiver.read(
        receiver.database.map_view_sync,
        area=parse_area(params),
        zoom=parse_int(params, "zoom", MIN_ZOOM, MIN_ZOOM, MAX_ZOOM),
        limit=parse_int(params, "limit", MAX_MAP_POINTS, 1, MAX_MAP_POINTS),
        **observation_filter_args(params),
    )
    if "items" in result:
        result["items"] = [{key: item.get(key) for key in MAP_FIELDS} for item in result["items"]]
    return _map_answer(result)


async def map_tracks(request: web.Request) -> web.Response:
    """The newest drives with something in view, each as a line and a distance."""
    receiver = _receiver(request)
    params = _only(request, _FILTERS_MAP | _AREA | {"limit"})
    asked = {
        "area": parse_area(params),
        "limit": parse_int(params, "limit", 10, 1, MAX_MAP_TRACKS),
        **observation_filter_args(params),
    }
    async with request.app[DRIVES]:
        if request.transport is None or request.transport.is_closing():
            # Whoever asked gave up while this waited its turn: nobody reads this.
            return web.Response(status=503)
        return _map_answer(await receiver.read(receiver.database.map_tracks_sync, **asked))


async def get_observation(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    observation_id = _observation_id(request)
    row = await receiver.read(receiver.database.get_observation_sync, observation_id=observation_id)
    if row is None:
        raise AdminError(404, "observation_not_found")
    return _no_store(row)


def clean_note(value: object) -> str:
    """An analyst note: text, at most 2,000 characters, line breaks allowed."""
    if not isinstance(value, str) or len(value) > MAX_NOTE_LENGTH:
        raise AdminError(400, "invalid_note")
    if not all(char.isprintable() or char in "\n\t" for char in value):
        raise AdminError(400, "invalid_note")
    return value


async def update_observation(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    observation_id = _observation_id(request)
    place = {"upload_id", "source_row"}
    data = await json_body(request, frozenset({"note", "review_status", "map_excluded", *place}))
    if (
        set(data) - place != {"note", "review_status", "map_excluded"}
        or len(place & set(data)) == 1
    ):
        raise AdminError(400, "missing_field")
    review = data["review_status"]
    if not isinstance(review, str) or review not in REVIEW_STATES:
        raise AdminError(400, "invalid_review_status")
    excluded = data["map_excluded"]
    if not isinstance(excluded, bool):
        raise AdminError(400, "invalid_map_excluded")
    updated = await receiver.annotate(
        observation_id,
        note=clean_note(data["note"]),
        review_status=review,
        map_excluded=excluded,
        place=(data["upload_id"], data["source_row"]) if place <= set(data) else None,
        actor=_actor(request),
    )
    if not updated:
        raise AdminError(404, "observation_not_found")
    return _no_store({"id": observation_id, "updated": True})


async def list_devices(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    params = _only(request, _FILTERS_DEVICES)
    result = await receiver.read(
        receiver.database.device_profiles_sync,
        page=parse_int(params, "page", 1, 1, MAX_PAGE),
        page_size=parse_int(params, "page_size", 50, 1, PAGE_SIZE["devices"]),
        query=parse_text(params, "query"),
        technology=parse_label(params, "technology"),
        detection_category=parse_label(
            params, "detection_category", extra=frozenset({"FLOCK_FAMILY"})
        ),
        group=parse_group(params),
        maker=parse_text(params, "maker", MAX_MAKER_LENGTH),
        since=parse_when(params, "since"),
        until=parse_when(params, "until"),
        order=parse_order(params),
    )
    return _no_store(result)


async def list_findings(request: web.Request) -> web.Response:
    """What the detection modules found. ``open`` is what nobody has settled."""
    receiver = _receiver(request)
    params = _only(request, frozenset({"page", "page_size", "status", "module", "severity"}))
    result = await receiver.read(
        receiver.database.findings_sync,
        page=parse_int(params, "page", 1, 1, MAX_PAGE),
        page_size=parse_int(params, "page_size", 50, 1, PAGE_SIZE["findings"]),
        status=parse_one_of(params, "status", {*STATUSES, "all"}, "open"),
        module=parse_one_of(params, "module", {module.name for module in MODULES}, ""),
        severity=parse_one_of(params, "severity", GRADES, ""),
    )
    return _no_store(result)


def _finding_key(request: web.Request) -> str:
    key = request.match_info["key"]
    if not _FINDING.fullmatch(key):
        raise AdminError(404, "finding_not_found")
    return key


async def get_finding(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    _only(request, frozenset())
    found = await receiver.finding(_finding_key(request))
    if found is None:
        raise AdminError(404, "finding_not_found")
    return _no_store(found)


async def decide_finding(request: web.Request) -> web.Response:
    """Say what a finding is, or write a note on it."""
    receiver = _receiver(request)
    key = _finding_key(request)
    data = await json_body(request, frozenset({"status", "note"}))
    status = data.get("status")
    if status is not None and status not in STATUSES:
        raise AdminError(400, "invalid_status")
    note = clean_note(data.get("note", ""))
    if status is None and not note.strip():
        raise AdminError(400, "missing_field")
    if not await receiver.decide(key, status=status, note=note.strip(), actor=_actor(request)):
        raise AdminError(404, "finding_not_found")
    return _no_store({"key": key, "updated": True})


async def get_detection(request: web.Request) -> web.Response:
    """The detection modules: what they need, what they look for, and how they do."""
    _only(request, frozenset())
    return _no_store(await _receiver(request).detection())


def clean_address(value: str) -> str:
    """A device address as the index groups it (MAC, BSSID or similar)."""
    if not 1 <= len(value) <= MAX_ADDRESS_LENGTH or not value.isprintable():
        raise AdminError(400, "invalid_address")
    return value


async def get_device(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    params = _only(request, frozenset({"technology", "address"}))
    technology = parse_label(params, "technology")
    if not technology:
        raise AdminError(400, "invalid_technology")
    profile = await receiver.read(
        receiver.database.device_profile_sync,
        mac=clean_address(params.get("address", "")),
        technology=technology,
    )
    if profile is None:
        raise AdminError(404, "device_not_found")
    return _no_store(profile)


async def list_sessions(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    params = _only(request, frozenset({"limit"}))
    return _no_store(
        await receiver.read(
            receiver.database.map_sessions_sync,
            limit=parse_int(params, "limit", 100, 1, MAX_SESSIONS),
        )
    )


async def list_audit(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    params = _only(request, frozenset({"page", "page_size"}))
    result = await receiver.read(
        receiver.database.audit_log_sync,
        page=parse_int(params, "page", 1, 1, MAX_PAGE),
        page_size=parse_int(params, "page_size", 50, 1, PAGE_SIZE["audit"]),
    )
    result["items"] = [
        {
            key: item.get(key)
            for key in ("id", "created_at", "action", "target_type", "target_id", "details")
        }
        for item in result["items"]
    ]
    return _no_store(result)


async def get_health(request: web.Request) -> web.Response:
    """Index health: a quick integrity check, and the version of the schema."""
    receiver = _receiver(request)
    _only(request, frozenset())
    integrity = await receiver.look_over(receiver.database.integrity_check_sync, full=False)
    if not integrity["ok"]:
        receiver.look_again()
    return _no_store(
        {
            "integrity": {
                "ok": bool(integrity["ok"]),
                "check": integrity["check"],
                "results": integrity["results"][:MAX_INTEGRITY_LINES],
                "foreign_key_violations": len(integrity["foreign_key_violations"]),
                "schema_version": integrity["schema_version"],
            },
        }
    )


async def run_reindex(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    return _no_store(await receiver.reindex(actor=_actor(request)))


async def run_rebuild(request: web.Request) -> web.Response:
    """Begin to make the index anew. Asks to be confirmed: not all of it comes back."""
    data = await json_body(request, frozenset({"confirm"}))
    if data.get("confirm") != "rebuild":
        raise AdminError(400, "confirmation_required")
    return _no_store(await _receiver(request).rebuild(actor=_actor(request)), status=202)


async def get_rebuild(request: web.Request) -> web.Response:
    _only(request, frozenset())
    return _no_store(await _receiver(request).about_rebuild())


def _searches(request: web.Request) -> SavedSearches:
    return request.app[SEARCHES]


def _search_id(request: web.Request) -> str:
    value = request.match_info["search_id"]
    if not valid_search_id(value):
        raise AdminError(404, "search_not_found")
    return value


def _search_body(data: dict[str, Any]) -> tuple[object, dict[str, str]]:
    if set(data) != {"name", "filters"}:
        raise AdminError(400, "missing_field")
    filters = data["filters"]
    if not isinstance(filters, dict):
        raise AdminError(400, "invalid_filters")
    return data["name"], filters


async def list_searches(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    _only(request, frozenset())
    items = await receiver.read(_searches(request).list_sync)
    return _no_store({"items": items, "limit": MAX_SAVED_SEARCHES})


async def create_search(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    name, filters = _search_body(await json_body(request, frozenset({"name", "filters"})))
    item = await receiver.change(_searches(request).save_sync, name=name, filters=filters)
    return _no_store(item, status=201)


async def update_search(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    search_id = _search_id(request)
    name, filters = _search_body(await json_body(request, frozenset({"name", "filters"})))
    item = await receiver.change(
        _searches(request).save_sync, name=name, filters=filters, search_id=search_id
    )
    return _no_store(item)


async def delete_search(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    search_id = _search_id(request)
    if not await receiver.change(_searches(request).delete_sync, search_id=search_id):
        raise AdminError(404, "search_not_found")
    return _no_store({"id": search_id, "deleted": True})


# -- export ---------------------------------------------------------------------

EXPORT_FORMATS = tuple(FORMATS)
# Decimal places a share-safe export may keep: two is about 1.1 km of
# latitude. More would make "share-safe" a position again.
SHARE_SAFE_DECIMALS = range(0, 3)
_EXPORT_FIELDS = frozenset({"format", "profile", "coordinate_decimals", "filters", "confirm"})


async def export_observations(request: web.Request) -> web.Response:
    """The matching observations as a file, under a privacy profile.

    ``share_safe`` (the default the interface offers) hides addresses, names, the
    identities of mobile cells and what a device says of itself, drops notes and
    altitude, and keeps 0 to 2 decimal places of a position and the hour of a time
    (``exchange.py``). ``evidence`` is the data as indexed; it must be asked for by name
    (``"confirm": "evidence"``) and is audited as an evidence export.
    """
    receiver = _receiver(request)
    data = await json_body(request, _EXPORT_FIELDS)
    fmt = data.get("format")
    if fmt not in EXPORT_FORMATS:
        raise AdminError(400, "invalid_format")
    profile = data.get("profile")
    if profile not in PROFILES:
        raise AdminError(400, "invalid_profile")
    if profile not in FORMATS[fmt].profiles:
        raise AdminError(400, "evidence_only")
    decimals = data.get("coordinate_decimals", max(SHARE_SAFE_DECIMALS))
    if profile == "evidence":
        if data.get("confirm") != "evidence":
            raise AdminError(400, "confirmation_required")
        if "coordinate_decimals" in data:
            raise AdminError(400, "invalid_coordinate_decimals")
    else:
        if "confirm" in data:
            raise AdminError(400, "unknown_field")
        if isinstance(decimals, bool) or decimals not in SHARE_SAFE_DECIMALS:
            raise AdminError(400, "invalid_coordinate_decimals")
    raw_filters = data.get("filters", {})
    described = canonical_filters(raw_filters)
    document = await receiver.export(
        fmt=str(fmt),
        profile=str(profile),
        precision=int(decimals),
        filters={**observation_filter_args(described), "has_gps": parse_bool(described, "has_gps")},
        described=described,
        actor=_actor(request),
    )
    # Opaque bytes to the bridge, which names the file and sets its type.
    return web.Response(
        body=document.body,
        headers={
            "Content-Type": "application/octet-stream",
            "Cache-Control": "no-store",
            "X-Export-Format": document.format,
            "X-Export-Profile": str(profile),
            "X-Export-Rows": str(document.rows),
            "X-Export-Matched": str(document.total),
            "X-Export-Sha256": document.sha256,
        },
    )


# -- lookup lists and detection signatures -----------------------------------------


def _lookup_id(request: web.Request) -> str:
    value = request.match_info["list_id"]
    if not valid_lookup_id(value):
        raise AdminError(404, "lookup_not_found")
    return value


async def list_lookups(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    _only(request, frozenset())
    return _no_store({"items": await receiver.lookup_lists()})


async def add_lookup(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    fields = frozenset({"name", "kind", "url", "expected_sha256"})
    data = await json_body(request, fields)
    if set(data) != fields:
        raise AdminError(400, "missing_field")
    item = await receiver.add_lookup_list(
        data["name"], data["kind"], data["url"], data["expected_sha256"], actor=_actor(request)
    )
    return _no_store(item, status=201)


async def update_lookup(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    list_id = _lookup_id(request)
    data = await json_body(request, frozenset({"expected_sha256"}))
    if "expected_sha256" not in data:
        raise AdminError(400, "missing_field")
    item = await receiver.update_lookup_list(
        list_id, data["expected_sha256"], actor=_actor(request)
    )
    return _no_store(item)


async def remove_lookup(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    list_id = _lookup_id(request)
    data = await json_body(request, frozenset({"confirm"}))
    if data.get("confirm") != list_id:
        raise AdminError(400, "confirmation_required")
    await receiver.remove_lookup_list(list_id, actor=_actor(request))
    return _no_store({"id": list_id, "deleted": True})


async def get_signatures(request: web.Request) -> web.Response:
    receiver = _receiver(request)
    _only(request, frozenset())
    return _no_store(await receiver.signatures())


def add_data_routes(app: web.Application) -> None:
    """Register the data routes on the admin application.

    The receiver must already be set on ``app`` (``RECEIVER``): the saved
    searches live in its data directory.
    """
    app[SEARCHES] = SavedSearches(app[RECEIVER].saved_searches_path, canonical_filters)
    app[DRIVES] = asyncio.Semaphore(1)
    app.router.add_get("/v1/data/stats", get_stats)
    app.router.add_get("/v1/data/health", get_health)
    app.router.add_post("/v1/data/reindex", run_reindex)
    app.router.add_get("/v1/data/rebuild", get_rebuild)
    app.router.add_post("/v1/data/rebuild", run_rebuild)
    app.router.add_get("/v1/data/uploads", list_uploads)
    app.router.add_post("/v1/data/uploads", add_upload)
    app.router.add_get("/v1/data/uploads/{upload_id}", get_upload)
    app.router.add_post("/v1/data/uploads/{upload_id}/original", download_original)
    app.router.add_delete("/v1/data/uploads/{upload_id}", delete_upload)
    app.router.add_get("/v1/data/observations", list_observations)
    app.router.add_get("/v1/data/observations/{observation_id}", get_observation)
    app.router.add_patch("/v1/data/observations/{observation_id}", update_observation)
    app.router.add_get("/v1/data/devices", list_devices)
    app.router.add_get("/v1/data/devices/profile", get_device)
    app.router.add_get("/v1/data/findings", list_findings)
    app.router.add_get("/v1/data/findings/{key}", get_finding)
    app.router.add_patch("/v1/data/findings/{key}", decide_finding)
    app.router.add_get("/v1/data/detection", get_detection)
    app.router.add_get("/v1/data/sessions", list_sessions)
    app.router.add_get("/v1/data/audit", list_audit)
    app.router.add_get("/v1/data/map/summary", map_summary)
    app.router.add_get("/v1/data/map/view", map_view)
    app.router.add_get("/v1/data/map/tracks", map_tracks)
    app.router.add_get("/v1/data/searches", list_searches)
    app.router.add_post("/v1/data/searches", create_search)
    app.router.add_put("/v1/data/searches/{search_id}", update_search)
    app.router.add_delete("/v1/data/searches/{search_id}", delete_search)
    app.router.add_post("/v1/data/export", export_observations)
    app.router.add_get("/v1/data/lookups", list_lookups)
    app.router.add_post("/v1/data/lookups", add_lookup)
    app.router.add_put("/v1/data/lookups/{list_id}", update_lookup)
    app.router.add_delete("/v1/data/lookups/{list_id}", remove_lookup)
    app.router.add_get("/v1/data/signatures", get_signatures)
