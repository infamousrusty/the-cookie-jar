"""Version-aware, strict parsers for Biscuit and compatible wardrive exports.

Supported input families:
* WiGLE CSV exports (including the Biscuit/WiGLE metadata preamble)
* Biscuit ``biscuit-observations`` JSON export v1
* Generic JSON arrays/envelopes used by earlier integration versions
* Biscuit live ``DATA:AP/BT/FLOCK/FLOCKSIG`` text streams, including NODE/SF variants
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import partial
from itertools import chain, repeat
from typing import Any


class PayloadError(ValueError):
    """Raised when an uploaded payload cannot be parsed safely."""


# Defence-in-depth limits on untrusted payloads (CWE-400 resource exhaustion,
# CWE-674 uncontrolled recursion). The HTTP ingest layer separately caps the raw
# body size; these bound the work the parser itself does, which matters because
# the parser is reused on the executor path and during startup recovery, so a
# single hostile upload must not be able to stall the process (review finding
# S1). Defaults are generous for legitimate uploads and overridable per install.
MAX_RECORDS = 100_000
MAX_COLUMNS = 256
MAX_CELLS = 2_000_000
MAX_LINE_BYTES = 65_536
MAX_JSON_DEPTH = 64
MAX_REPEATED_NAMES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ParserLimits:
    """Caps applied to a single payload. Inject to tighten per deployment.

    ``max_columns`` is also the most fields that any object in a JSON document may have.
    ``max_cells`` is for the whole payload: the cells of a CSV file, or the values of
    a JSON document, where a list counts as two and an object as four.
    ``max_line_bytes`` is also the most that one CSV record may have, on however many
    lines it is.
    ``max_repeated_names`` is for a CSV file. Each record is kept with the names of its
    columns, which the file has only once: so many characters may that make together.
    """

    max_records: int = MAX_RECORDS
    max_line_bytes: int = MAX_LINE_BYTES
    max_json_depth: int = MAX_JSON_DEPTH
    max_columns: int = MAX_COLUMNS
    max_cells: int = MAX_CELLS
    max_repeated_names: int = MAX_REPEATED_NAMES


DEFAULT_LIMITS = ParserLimits()

# For an upload that was accepted once and is read from the archive again. The limits
# have been wider, and an upload must not be lost because they are not any more.
ARCHIVE_MAX_RECORDS = 250_000
_NO_LIMIT = 2**31 - 1  # what a C ``long`` holds everywhere
ARCHIVE_LIMITS = ParserLimits(
    max_records=ARCHIVE_MAX_RECORDS,
    max_line_bytes=_NO_LIMIT,
    max_columns=_NO_LIMIT,
    max_cells=_NO_LIMIT,
    max_repeated_names=2**63,
)

# What gives a JSON document its shape. A string is taken whole, so that nothing in it
# counts; one that never ends takes the rest.
_JSON_SHAPE = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|([\[{\]},])', re.DOTALL)
# A comma stands before every value but the first of each list or object, so it counts
# as a value. A list takes twice the memory of a value, and an object four times.
_JSON_CELLS = {",": 1, "[": 2, "{": 4}


def _check_json_shape(text: str, limits: ParserLimits) -> None:
    """Reject JSON that is nested too deeply or holds too much, before it is built.

    CPython's JSON scanner recurses per nesting level, so very deep input can
    exhaust the C stack (an unreliable, interpreter-dependent failure). And an
    empty list takes two bytes to write and sixty to hold.
    """
    cells = 0
    room: list[int] = []  # for each list and object that is open: the commas it may have
    for match in _JSON_SHAPE.finditer(text):
        mark = match[1]
        if mark is None:
            continue
        if mark in "}]":
            if not room:
                raise PayloadError("invalid_json")
            room.pop()
            continue
        cells += _JSON_CELLS[mark]
        if cells > limits.max_cells:
            raise PayloadError("too_many_cells")
        if mark != ",":
            room.append(limits.max_columns - 1 if mark == "{" else _NO_LIMIT)
            if len(room) > limits.max_json_depth:
                raise PayloadError("json_nesting_too_deep")
        elif room:
            room[-1] -= 1
            if room[-1] < 0:
                raise PayloadError("too_many_columns")


JSON_TYPES = {"application/json", "text/json"}
CSV_TYPES = {"text/csv", "application/csv", "application/vnd.ms-excel"}
SNIFF_TYPES = {
    "",
    "text/plain",
    "application/octet-stream",
    "binary/octet-stream",
    "application/binary",
}
RECORD_KEYS = (
    "observations",
    "records",
    "results",
    "rows",
    "items",
    "networks",
    "access_points",
    "devices",
    "wardrive",
    "data",
    "detections",
)
# Known v1 collection names. Unknown future collection arrays are also accepted
# when every item is a mapping, excluding known metadata arrays such as ``includes``.
BISCUIT_COLLECTIONS = {
    "adsb",
    "bluetooth",
    "wifi",
    "cellular",
    "flock",
    "meshtastic",
    "meta",
    "axon",
    "lora",
    "zigbee",
    "thread",
    "matter",
}
MAC_RE = re.compile(r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
# A line as ``str.splitlines`` cuts it, which would make a list of all of them.
_LINE_ENDS = "\n\r\v\f\x1c-\x1e\x85\u2028\u2029"
_LINE = re.compile(f"([^{_LINE_ENDS}]*)(?:\r\n|[{_LINE_ENDS}]|$)")


def _lines(text: str) -> Iterator[str]:
    return (match[1] for match in _LINE.finditer(text))


def detect_format(payload: bytes, content_type: str | None) -> str:
    """Detect JSON, CSV, or a Biscuit DATA stream.

    Explicit JSON/CSV media types take precedence. Unknown app media types are
    accepted only when the bytes have a recognisable textual structure.
    """
    if not payload or payload.isspace():
        raise PayloadError("empty_payload")
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    if media_type in JSON_TYPES or media_type.endswith("+json"):
        return "json"
    if media_type in CSV_TYPES:
        return "csv"
    if media_type.startswith("multipart/"):
        raise PayloadError("multipart_not_supported_by_single_payload_parser")
    try:
        text = payload.decode("utf-8-sig", errors="strict").lstrip()
    except UnicodeDecodeError as err:
        if media_type in SNIFF_TYPES:
            raise PayloadError("invalid_text_encoding") from err
        raise PayloadError("unsupported_content_type") from err

    if text.startswith(("{", "[")):
        return "json"

    def nonempty() -> Iterator[str]:
        return filter(None, map(str.strip, _lines(text)))

    first_line = next(nonempty(), "")
    if first_line and all(line.startswith(("DATA:", "STATUS:", "RSP:")) for line in nonempty()):
        if any(line.startswith("DATA:") for line in nonempty()):
            return "biscuit_stream"
        raise PayloadError("no_supported_records")
    if "," in first_line or "\t" in first_line or ";" in first_line:
        return "csv"
    if media_type not in SNIFF_TYPES:
        raise PayloadError("unsupported_content_type")
    raise PayloadError("unable_to_detect_payload_format")


def parse_payload(
    payload: bytes, content_type: str | None, limits: ParserLimits | None = None
) -> tuple[str, int]:
    """Return (format, observation count) after syntax and record validation."""
    parsed = parse_upload(payload, content_type, limits)
    return parsed.format, parsed.count


@dataclass(frozen=True, slots=True)
class _Reread:
    """Records that are read from the payload each time they are gone through."""

    read: Callable[[], Iterator[dict[str, Any]]]

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self.read()


@dataclass(frozen=True, slots=True)
class ParsedUpload:
    """One upload that has been read to its end and has nothing wrong with it.

    ``records`` can be gone through more than once. For all but JSON they are made as
    they are asked for: a record takes ten times the memory that its line does, so no
    more of them exist at one time than whoever asks keeps.
    """

    format: str
    count: int
    records: Iterable[dict[str, Any]]
    source_metadata: dict[str, Any]


def parse_upload(
    payload: bytes, content_type: str | None, limits: ParserLimits | None = None
) -> ParsedUpload:
    """Detect the format and check the whole payload (review finding S1).

    A JSON body is loaded once, for its records and for the metadata of its
    envelope. CPU-bound: call it from a worker thread, never from an event loop.
    """
    limits = limits or DEFAULT_LIMITS
    fmt = detect_format(payload, content_type)
    if fmt == "json":
        value = _load_json(payload, limits)
        records = _json_records(value, limits)
        return ParsedUpload(fmt, len(records), records, _source_metadata_from_json(value))
    if fmt == "csv":
        # Whether a row is good does not need the record that is made of it.
        count = sum(1 for _ in _csv_table(payload, limits)[2])
    else:
        count = sum(1 for _ in iter_records(payload, fmt, limits))
    return ParsedUpload(fmt, count, _Reread(partial(iter_records, payload, fmt, limits)), {})


def iter_records(
    payload: bytes, payload_format: str, limits: ParserLimits | None = None
) -> Iterator[dict[str, Any]]:
    """Read a payload's records one by one, without dropping source fields.

    What is wrong with a payload is raised where it is found, so records before it
    have been given by then.
    """
    limits = limits or DEFAULT_LIMITS
    if payload_format == "json":
        return iter(_json_records(_load_json(payload, limits), limits))
    if payload_format == "csv":
        return _csv_records(payload, limits)
    if payload_format == "biscuit_stream":
        return _stream_records(payload, limits)
    raise PayloadError("unsupported_payload_format")


def extract_records(
    payload: bytes, payload_format: str, limits: ParserLimits | None = None
) -> list[dict[str, Any]]:
    """All the records of a payload."""
    return list(iter_records(payload, payload_format, limits))


def _open_text(payload: bytes) -> io.TextIOWrapper:
    """The payload as text, decoded as it is read. A line keeps the end it came with."""
    return io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8-sig", newline="")


def _enforce_record_cap(count: int, limits: ParserLimits) -> None:
    if count > limits.max_records:
        raise PayloadError("too_many_records")


def _load_json(payload: bytes, limits: ParserLimits) -> Any:
    """Decode and load a JSON payload once, after the nesting-depth pre-scan."""
    try:
        text = payload.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as err:
        raise PayloadError("invalid_json") from err
    _check_json_shape(text, limits)
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as err:  # also a number of very many digits
        raise PayloadError("invalid_json") from err


def _json_records(value: Any, limits: ParserLimits) -> list[dict[str, Any]]:
    try:
        if isinstance(value, list):
            _enforce_record_cap(len(value), limits)
            return [_as_record(v) for v in value]
        if not isinstance(value, dict):
            raise PayloadError("json_root_must_be_object_or_array")

        if value.get("format") == "biscuit-observations":
            version = value.get("version")
            if version != 1:
                raise PayloadError("unsupported_biscuit_observations_version")
            return _extract_biscuit_observations_v1(value, limits)

        rows = _find_record_list(value)
        if rows is not None:
            _enforce_record_cap(len(rows), limits)
            return [_as_record(v) for v in rows]
        # Single-object JSON envelopes remain supported for senders that post one
        # detection per request.
        return [value]
    except RecursionError as err:
        raise PayloadError("invalid_json_nesting") from err


# As much of a collection's name as each of its records is kept with.
MAX_COLLECTION_NAME = 80


def _extract_biscuit_observations_v1(
    value: dict[str, Any], limits: ParserLimits | None = None
) -> list[dict[str, Any]]:
    """Flatten the documented Biscuit v1 category arrays to canonical source rows."""
    limits = limits or DEFAULT_LIMITS
    records: list[dict[str, Any]] = []
    # Keep ordering stable: the input's source collection order is retained.
    for collection, candidate in value.items():
        key = str(collection).casefold()
        if key in {"drive", "includes", "format", "version"}:
            continue
        if not isinstance(candidate, list):
            continue
        # An empty or non-record list is metadata, not an observation collection.
        if not candidate or not all(isinstance(item, dict) for item in candidate):
            continue
        for item in candidate:
            row = dict(item)
            row.setdefault("_source_collection", key[:MAX_COLLECTION_NAME])
            row.setdefault("_source_format", "biscuit-observations-v1")
            records.append(row)
            _enforce_record_cap(len(records), limits)
    if not records and any(isinstance(v, list) for k, v in value.items() if k not in {"includes"}):
        return []
    if not records:
        raise PayloadError("biscuit_observations_has_no_record_collections")
    return records


def extract_source_metadata(payload: bytes, payload_format: str) -> dict[str, Any]:
    """Extract non-observation envelope metadata without polluting observation rows."""
    if payload_format != "json":
        return {}
    try:
        value = json.loads(payload.decode("utf-8-sig", errors="strict"))
    except (ValueError, RecursionError):
        return {}
    return _source_metadata_from_json(value)


# What an envelope says about itself is kept beside the payload, and in the index once
# more. A part of it that takes more than this as text is in the payload alone.
MAX_METADATA_PART = 64 * 1024


def _source_metadata_from_json(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("format") != "biscuit-observations":
        return {}
    metadata: dict[str, Any] = {
        "source_format": "biscuit-observations",
        "source_version": value.get("version"),
    }
    parts: dict[str, Any] = {}
    drive = value.get("drive")
    if isinstance(drive, dict):
        parts["drive"] = drive
    includes = value.get("includes")
    if isinstance(includes, list) and all(isinstance(item, str) for item in includes):
        parts["includes"] = includes
    for name, part in parts.items():
        if len(json.dumps(part)) <= MAX_METADATA_PART:
            metadata[name] = part
        else:
            metadata.setdefault("too_long_to_keep_here", []).append(name)
    return metadata


def _find_record_list(value: dict[str, Any]) -> list[Any] | None:
    for key, candidate in value.items():
        if key.lower() in RECORD_KEYS and isinstance(candidate, list):
            return candidate
    # Each once, or the work doubles with each level: first those with a known name.
    within = [(key, candidate) for key, candidate in value.items() if isinstance(candidate, dict)]
    for _, candidate in sorted(within, key=lambda item: item[0].lower() not in RECORD_KEYS):
        nested = _find_record_list(candidate)
        if nested is not None:
            return nested
    return None


def _as_record(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {"value": value}


_CSV_COLUMNS = {
    "mac",
    "ssid",
    "authmode",
    "firstseen",
    "channel",
    "frequency",
    "rssi",
    "currentlatitude",
    "currentlongitude",
    "type",
    "bssid",
    "latitude",
    "longitude",
}


class _CsvLines:
    """The lines of a CSV file, and no more of them for one record than it may have.

    The reader keeps asking for lines while a quoted cell is open, so ``taken`` is what
    the record that is being read has so far. Whoever gets the record sets it back.
    """

    def __init__(self, payload: bytes, limit: int) -> None:
        self._text = _open_text(payload)
        self._limit = limit
        self.taken = 0

    def __iter__(self) -> _CsvLines:
        return self

    def __next__(self) -> str:
        line = self._text.readline(self._limit - self.taken + 1)
        if not line:
            raise StopIteration
        self.taken += len(line)
        if self.taken > self._limit:
            raise PayloadError("csv_record_too_long")
        return line


def _csv_rows(payload: bytes, limits: ParserLimits) -> Iterator[list[str]]:
    """The rows in which there is something, the header among them."""
    # Bound a single CSV field's size (CWE-400); csv's default 128 KiB is reset
    # explicitly so the cap is a documented, deterministic value per deployment.
    csv.field_size_limit(limits.max_line_bytes)
    lines = _CsvLines(payload, limits.max_line_bytes)
    try:
        for row in csv.reader(lines, strict=True):
            lines.taken = 0
            if not any(map(str.strip, row)):
                continue
            if len(row) > limits.max_columns:
                raise PayloadError("too_many_columns")
            yield row
    except UnicodeDecodeError as err:
        raise PayloadError("invalid_csv_encoding") from err
    except csv.Error as err:
        raise PayloadError("invalid_csv") from err


def _csv_table(payload: bytes, limits: ParserLimits) -> tuple[list[str], int, Iterator[list[str]]]:
    """The names of the columns, the number of the first row below them, and the rows."""
    rows = _csv_rows(payload, limits)
    header = next(rows, None)
    if header is None:
        raise PayloadError("csv_header_missing")
    number = 2
    if header[0].strip().lower().startswith("wiglewifi-"):
        # WiGLE's own line about the app and the device comes before the names.
        second = next(rows, None)
        if second is not None:
            if {re.sub(r"[^a-z0-9]", "", cell.lower()) for cell in second} & _CSV_COLUMNS:
                header, number = second, 3
            else:
                rows = chain([second], rows)

    headers = [cell.strip() for cell in header]
    if any("\x00" in h for h in headers):
        raise PayloadError("csv_header_missing")
    if len({h.casefold() for h in headers if h}) != len([h for h in headers if h]):
        raise PayloadError("csv_duplicate_headers")
    return headers, number, _capped(headers, rows, limits)


def _capped(
    headers: list[str], rows: Iterable[list[str]], limits: ParserLimits
) -> Iterator[list[str]]:
    """The rows, as long as the records that are made of them are within the limits."""
    names = sum(map(len, headers))
    cells = 0
    for count, row in enumerate(chain([headers], rows)):
        _enforce_record_cap(count, limits)
        cells += max(len(row), len(headers))
        if cells > limits.max_cells:
            raise PayloadError("too_many_cells")
        if count * names > limits.max_repeated_names:
            raise PayloadError("column_names_too_long")
        if count:
            yield row


def _csv_records(payload: bytes, limits: ParserLimits) -> Iterator[dict[str, Any]]:
    """One record for each row. A row that ends early has nothing in the rest."""
    headers, first, rows = _csv_table(payload, limits)
    for number, row in enumerate(rows, start=first):
        record: dict[str, Any] = {
            header: cell
            for header, cell in zip(headers, chain(row, repeat("")), strict=False)
            if header
        }
        if len(row) > len(headers):
            record["_extra_columns"] = row[len(headers) :]
        record.setdefault("_source_format", "csv")
        record.setdefault("_source_row_number", number)
        yield record


def _stream_records(payload: bytes, limits: ParserLimits) -> Iterator[dict[str, Any]]:
    """Read the line-oriented Biscuit DATA notification stream.

    STATUS/RSP records are transport control messages; DATA:STATS is telemetry,
    not a device observation, and is excluded. DATA:FLOCKSIG is retained as its
    own category and is never merged with conventional DATA:FLOCK sightings.
    """
    try:
        text = payload.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as err:
        raise PayloadError("invalid_stream_encoding") from err
    count = 0
    for line_number, line in enumerate(_lines(text), start=1):
        if len(line) > limits.max_line_bytes:
            raise PayloadError(f"stream_line_too_long_{line_number}")
        line = line.strip()
        if not line or line.startswith(("STATUS:", "RSP:")):
            continue
        if not line.startswith("DATA:"):
            raise PayloadError(f"invalid_stream_line_{line_number}")
        try:
            _, frame, body = line.split(":", 2)
        except ValueError as err:
            raise PayloadError(f"invalid_stream_frame_{line_number}") from err
        frame = frame.upper()
        if frame == "STATS":
            # The raw upload is retained in the archive; statistics are not observations.
            continue
        if frame not in {"AP", "NODEAP", "BT", "NODEBT", "FLOCK", "FLOCKSIG"}:
            raise PayloadError(f"unsupported_biscuit_frame_{frame.lower()}")
        try:
            fields = next(csv.reader([body], strict=True))
        except (csv.Error, StopIteration) as err:
            raise PayloadError(f"invalid_stream_fields_{line_number}") from err
        count += 1
        _enforce_record_cap(count, limits)
        yield _stream_record(frame, fields, line_number)
    if not count:
        raise PayloadError("no_supported_records")


def _stream_record(
    frame: str, fields: list[str], line_number: int, *, strict_protocol: bool = True
) -> dict[str, Any]:
    """Validate and map one Biscuit frame while retaining its original field values."""
    fields = [field.strip() for field in fields]
    if frame in {"AP", "NODEAP"}:
        expected_fields = 5 if frame == "AP" else 6
        if len(fields) != expected_fields:
            raise PayloadError(f"invalid_{frame.lower()}_field_count")
        ssid, bssid, channel_text, rssi_text = fields[:4]
        if not MAC_RE.fullmatch(bssid):
            raise PayloadError("invalid_bssid")
        try:
            channel, rssi = int(channel_text), int(rssi_text)
        except ValueError as err:
            raise PayloadError("invalid_ap_numeric_field") from err
        valid_channels = (
            set(range(1, 15))
            | set(range(36, 65, 4))
            | set(range(100, 145, 4))
            | set(range(149, 178, 4))
        )
        if channel not in valid_channels:
            raise PayloadError("invalid_wifi_channel")
        if not -128 <= rssi <= 127:
            raise PayloadError("invalid_rssi")
        security = fields[4]
        if not re.fullmatch(r"\[[^\[\]\r\n,]+\]", security):
            raise PayloadError("invalid_wifi_security")
        node_mac = fields[5] if frame == "NODEAP" else None
        if frame == "NODEAP" and not MAC_RE.fullmatch(node_mac or ""):
            raise PayloadError("invalid_node_mac")
        return {
            "type": "DATA:" + frame,
            "Type": "WIFI",
            "SSID": ssid,
            "BSSID": bssid,
            "Channel": channel,
            "RSSI": rssi,
            "Security": security,
            "NodeMAC": node_mac,
            "_record_type": "DATA:" + frame,
            "_source_collection": "wifi",
            "_source_format": "biscuit_stream",
            "_source_row_number": line_number,
        }

    if frame in {"BT", "NODEBT"}:
        if frame == "BT" and not 4 <= len(fields) <= 6:
            raise PayloadError("invalid_bt_field_count")
        if frame == "NODEBT" and len(fields) not in {5, 6}:
            raise PayloadError("invalid_nodebt_field_count")
        name, mac, rssi_text, bt_type = fields[:4]
        if not MAC_RE.fullmatch(mac):
            raise PayloadError("invalid_bluetooth_mac")
        try:
            rssi = int(rssi_text)
        except ValueError as err:
            raise PayloadError("invalid_bluetooth_rssi") from err
        if not -128 <= rssi <= 127:
            raise PayloadError("invalid_rssi")
        payload_data = None
        node_mac = None
        sf = None
        optional = fields[4:]
        if frame == "NODEBT":
            node_mac = optional.pop(0)
            if not MAC_RE.fullmatch(node_mac):
                raise PayloadError("invalid_node_mac")
        for value in optional:
            if value.upper().startswith("SF="):
                sf = value.split("=", 1)[1]
                sf_pattern = r"[0-9A-Fa-f]{2}" if strict_protocol else r"[0-9A-Fa-f]{1,4}"
                if not re.fullmatch(sf_pattern, sf):
                    raise PayloadError("invalid_sf_flags")
            elif frame == "NODEBT":
                raise PayloadError("invalid_nodebt_optional_field")
            elif value and payload_data is None:
                payload_data = value
        row = {
            "type": "DATA:" + frame,
            "Type": bt_type or "BLE",
            "Name": name,
            "MAC": mac,
            "RSSI": rssi,
            "Payload": payload_data,
            "NodeMAC": node_mac,
            "SF": sf,
            "_record_type": "DATA:" + frame,
            "_source_collection": "bluetooth",
            "_source_format": "biscuit_stream",
            "_source_row_number": line_number,
        }
        return row

    # DATA:FLOCKSIG: MAC,RSSI,Channel,SignatureCode,SignatureProfile.
    # This opt-in fingerprint stream remains distinct from legacy DATA:FLOCK hits.
    if frame == "FLOCKSIG":
        if len(fields) != 5:
            raise PayloadError("invalid_flocksig_field_count")
        mac, rssi_text, channel_text, signature_code, signature_profile = fields
        if not MAC_RE.fullmatch(mac):
            raise PayloadError("invalid_flocksig_mac")
        try:
            rssi, channel = int(rssi_text), int(channel_text)
        except ValueError as err:
            raise PayloadError("invalid_flocksig_numeric_field") from err
        valid_channels = (
            set(range(1, 15))
            | set(range(36, 65, 4))
            | set(range(100, 145, 4))
            | set(range(149, 178, 4))
        )
        if not -128 <= rssi <= 127:
            raise PayloadError("invalid_rssi")
        if channel not in valid_channels:
            raise PayloadError("invalid_wifi_channel")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", signature_code):
            raise PayloadError("invalid_flocksig_signature_code")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", signature_profile):
            raise PayloadError("invalid_flocksig_signature_profile")
        return {
            "type": "DATA:FLOCKSIG",
            "Type": "FLOCK_SIGNATURE",
            "detectionCategory": "FLOCK_SIGNATURE",
            "MAC": mac,
            "RSSI": rssi,
            "Channel": channel,
            "Radio": "WIFI",
            "SignatureCode": signature_code,
            "SignatureProfile": signature_profile,
            "_record_type": "DATA:FLOCKSIG",
            "_source_collection": "flocksig",
            "_source_format": "biscuit_stream",
            "_source_row_number": line_number,
        }

    # DATA:FLOCK: MAC,Name,RSSI,Serial,Method[,Radio]
    if len(fields) not in {5, 6}:
        raise PayloadError("invalid_flock_field_count")
    mac, name, rssi_text, serial, method = fields[:5]
    if not MAC_RE.fullmatch(mac):
        raise PayloadError("invalid_flock_mac")
    try:
        rssi = int(rssi_text)
    except ValueError as err:
        raise PayloadError("invalid_flock_rssi") from err
    if not -128 <= rssi <= 127:
        raise PayloadError("invalid_rssi")
    radio = fields[5] if len(fields) == 6 else None
    return {
        "type": "DATA:FLOCK",
        "Type": "FLOCK",
        "MAC": mac,
        "Name": name,
        "RSSI": rssi,
        "Serial": serial,
        "Method": method,
        "Radio": radio,
        "_record_type": "DATA:FLOCK",
        "_source_collection": "flock",
        "_source_format": "biscuit_stream",
        "_source_row_number": line_number,
    }
