"""Version-aware, strict parsers for Biscuit and compatible wardrive exports.

Supported input families:
* WiGLE CSV exports (including the Biscuit/WiGLE metadata preamble)
* Biscuit ``biscuit-observations`` JSON export v1
* Generic JSON arrays/envelopes used by earlier integration versions
* What this project exports itself, as CSV and as JSON (``exchange.py``)
* What the phone app sends of another detector's findings, as JSON (``phone.py``)
* A recording of the lines that a Biscuit prints (``device_lines.py``)
* Device lines: what our own boards, scripts and this app write (``lines.py``)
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
from math import isfinite
from typing import Any

from . import exchange, lines, phone
from .device_lines import ABOUT_ITSELF, TELEMETRY, NoObservation, read_line
from .fields import NAME, TIME, fold, fold_any, names_who_or_where, says_who_or_where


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
MAX_LINES = 500_000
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
    ``max_lines`` is for a recording, in which a line need not be a record.
    """

    max_records: int = MAX_RECORDS
    max_line_bytes: int = MAX_LINE_BYTES
    max_json_depth: int = MAX_JSON_DEPTH
    max_columns: int = MAX_COLUMNS
    max_cells: int = MAX_CELLS
    max_repeated_names: int = MAX_REPEATED_NAMES
    max_lines: int = MAX_LINES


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
    max_lines=_NO_LIMIT,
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


# A character above U+FFFF is written as two halves. A name that was cut between them ends
# in one, which is no character and cannot be stored: it is replaced, and the rest is kept.
_SURROGATE = re.compile(r"\\u[dD][89a-fA-F]")
_HALF = r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}"
_HALVES = re.compile(
    # As much as is in order at once: a piece for each escape would take a great deal.
    rf"(?:[^\\]++|\\u[dD][89abAB][0-9a-fA-F]{{2}}\\u[dD][c-fC-F][0-9a-fA-F]{{2}}|(?!{_HALF})\\.)++"
    rf"|({_HALF})",
    re.DOTALL,
)


def _number(text: str) -> float | None:
    """A number of a document. One that is too large to hold has no value."""
    return number if isfinite(number := float(text)) else None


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


# How much of a file says what it is, less what a Biscuit says of itself.
_OPENING_LINES = 100


def detect_format(payload: bytes, content_type: str | None) -> str:
    """Whether a file is JSON, CSV, or a recording of a Biscuit's lines.

    A JSON type is taken at its word. Any other is not where the file says something else:
    as a table, a recording or a document would be one that says nothing. A type that is
    not known here is only refused when the bytes have no structure that is.
    """
    if not payload or payload.isspace():
        raise PayloadError("empty_payload")
    if lines.is_lines(next(_openings(payload), "")):
        return lines.FORMAT
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    if media_type in JSON_TYPES or media_type.endswith("+json"):
        return "json"
    if media_type.startswith("multipart/"):
        raise PayloadError("multipart_not_supported_by_single_payload_parser")

    first = ""
    others = 0
    is_of_a_device = False
    for line in _openings(payload):
        if line.startswith("DATA:"):
            return "biscuit_stream"
        if line.startswith(ABOUT_ITSELF):
            is_of_a_device = True
        elif not line.startswith(TELEMETRY):
            if not first and not line.startswith(("{", "[")) and _is_csv_header(line):
                return "csv"
            others += 1
        first = first or line
        if others == _OPENING_LINES:
            break
    if not first:
        raise PayloadError("empty_payload")
    if is_of_a_device and not others:
        return "biscuit_stream"
    if first.startswith(("{", "[")):
        return "json"
    if media_type in CSV_TYPES:
        return "csv"
    if not _is_text(payload):
        raise PayloadError(
            "invalid_text_encoding" if media_type in SNIFF_TYPES else "unsupported_content_type"
        )
    if not first.startswith(ABOUT_ITSELF) and any(mark in first for mark in ",\t;"):
        return "csv"
    if media_type not in SNIFF_TYPES:
        raise PayloadError("unsupported_content_type")
    raise PayloadError("unable_to_detect_payload_format")


def _openings(payload: bytes) -> Iterator[str]:
    """How each line with something in it begins."""
    text = _open_recording(payload)
    is_known = False
    while part := text.readline(MAX_LINE_BYTES):
        ends = part.endswith(("\n", "\r"))
        if not is_known and (part := part.strip()):
            is_known = True
            yield part
            if not ends and part.startswith(("{", "[")):
                return  # a document on one line, which can be the whole file
        if ends:
            is_known = False


def _is_text(payload: bytes) -> bool:
    try:
        payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return True


def _is_csv_header(line: str) -> bool:
    cells = line.split(",")
    return _is_wigle_preamble(cells) or _names_columns(cells)


def _names_columns(cells: list[str]) -> bool:
    return names_who_or_where(cells) or not _CSV_COLUMNS.isdisjoint(map(fold_any, cells))


def _is_wigle_preamble(cells: list[str]) -> bool:
    """Whether this is WiGLE's own line about the app and the device."""
    return cells[0].strip().lower().startswith("wiglewifi-")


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

    A file is refused when nothing in it says who was heard or where, unless a receiver
    wrote it. This is asked of an upload that arrives and not in ``iter_records``, which also
    reads what was accepted before. A JSON body is loaded once, for its records and for the
    metadata of its envelope. CPU-bound: call it from a worker thread, never from an event
    loop.
    """
    limits = limits or DEFAULT_LIMITS
    fmt = detect_format(payload, content_type)
    if fmt == "json":
        value = _load_json(payload, limits)
        records = _json_records(value, limits)
        metadata = _source_metadata_from_json(value)
        is_own = metadata.get("source_format") in (exchange.FORMAT, phone.FORMAT)
        if records and not is_own and not any(map(says_who_or_where, records)):
            raise PayloadError("no_supported_records")
        return ParsedUpload(fmt, len(records), records, metadata)
    metadata = {}
    if fmt == "csv":
        headers, _, rows = _csv_table(payload, limits)
        # Whether a row is good does not need the record that is made of it.
        first = next(rows, None)
        count = 0 if first is None else 1 + sum(1 for _ in rows)
        if not names_who_or_where(headers):
            raise PayloadError("no_supported_records")
        if first is not None and exchange.is_own_table(headers):
            metadata = _about_own_file(first[headers.index(exchange.PROFILE_COLUMN)])
    else:
        found = (_device_lines if fmt == lines.FORMAT else _stream_lines)(payload, limits)
        count, skipped = _count_stream(found)
        if skipped:
            metadata[SKIPPED_LINES] = skipped
    records_again = _Reread(partial(iter_records, payload, fmt, limits))
    return ParsedUpload(fmt, count, records_again, metadata)


# How many lines of a recording hold no observation, among what is known of its source.
SKIPPED_LINES = "skipped_lines"


def _count_stream(lines_found: Iterable[dict[str, Any] | ValueError]) -> tuple[int, int]:
    """How many lines of a recording hold an observation, and how many do not."""
    count = skipped = 0
    why = "no_supported_records"
    for found in lines_found:
        if isinstance(found, dict):
            count += 1
            continue
        skipped += 1
        if why == "no_supported_records":
            why = str(found)
    if not count:
        raise PayloadError(why)
    return count, skipped


def iter_records(
    payload: bytes, payload_format: str, limits: ParserLimits | None = None
) -> Iterator[dict[str, Any]]:
    """Read a payload's records one by one, without dropping source fields.

    What is wrong with a payload is raised where it is found, so records before it
    have been given by then.
    """
    limits = limits or DEFAULT_LIMITS
    if payload_format == lines.FORMAT:
        return (found for found in _device_lines(payload, limits) if isinstance(found, dict))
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


def _open_recording(payload: bytes) -> io.TextIOWrapper:
    """The same for what a Biscuit printed, as the bridge reads it (``stream.py``).

    A network's name is any 32 bytes. What is no text in one is replaced, and a carriage
    return ends a line only where nothing else does.
    """
    return io.TextIOWrapper(
        io.BytesIO(payload),
        encoding="utf-8-sig",
        errors="replace",
        newline="\n" if b"\n" in payload else "\r",
    )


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
    if _SURROGATE.search(text):
        text = _HALVES.sub(lambda match: r"\ufffd" if match[1] else match[0], text)
    try:
        # NaN and Infinity are no JSON. Python reads them, and would write them again.
        return json.loads(text, parse_constant=lambda _: None, parse_float=_number)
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
        if value.get("format") == exchange.FORMAT:
            return _own_records(value, limits)
        if value.get("format") == phone.FORMAT:
            return _phone_records(value, limits)

        rows = _find_record_list(value)
        if rows is not None:
            _enforce_record_cap(len(rows), limits)
            return [_as_record(v) for v in rows]
        # Single-object JSON envelopes remain supported for senders that post one
        # detection per request.
        return [value]
    except RecursionError as err:
        raise PayloadError("invalid_json_nesting") from err


def _own_records(value: dict[str, Any], limits: ParserLimits) -> list[dict[str, Any]]:
    """The records of a JSON file that this project wrote. Each says whose form it has."""
    _check_own_version(value.get("version"), value.get("profile"))
    rows = value.get("observations")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise PayloadError("invalid_json")
    _enforce_record_cap(len(rows), limits)
    of_file = {exchange.PROFILE_COLUMN: value.get("profile"), "_source_format": exchange.FORMAT}
    records = [{**row, **of_file} for row in rows]
    if not all(map(exchange.is_as_written, records)):
        raise PayloadError("export_was_changed")
    return records


def _phone_records(value: dict[str, Any], limits: ParserLimits) -> list[dict[str, Any]]:
    findings = value.get("findings")
    if isinstance(findings, list):
        _enforce_record_cap(len(findings), limits)
    try:
        return phone.read(value)
    except phone.PhoneFileError as err:
        raise PayloadError(str(err)) from err


def _check_own_version(version: Any, profile: Any) -> None:
    """A file of a later version can mean something else by a column that this one has."""
    if not exchange.is_readable(version) or profile not in exchange.PROFILES:
        raise PayloadError("unsupported_export_version")


def _own_rows(headers: list[str], rows: Iterable[list[str]]) -> Iterator[list[str]]:
    """The rows of a table that this project wrote, each of the version that it says."""
    version, profile = map(headers.index, exchange.STAMP_COLUMNS)
    is_complete = exchange.is_complete(headers)
    for row in rows:
        if len(row) != len(headers):
            raise PayloadError("invalid_csv")
        _check_own_version(row[version], row[profile])
        if not is_complete or not exchange.is_as_written(dict(zip(headers, row, strict=True))):
            raise PayloadError("export_was_changed")
        yield row


def _about_own_file(profile: Any) -> dict[str, Any]:
    return {
        "source_format": exchange.FORMAT,
        "source_version": exchange.VERSION,
        "source_profile": profile,
    }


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
        return _source_metadata_from_json(_load_json(payload, ARCHIVE_LIMITS))
    except PayloadError:
        return {}


# What an envelope says about itself is kept beside the payload, and in the index once
# more. A part of it that takes more than this as text is in the payload alone.
MAX_METADATA_PART = 64 * 1024


def _source_metadata_from_json(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    if value.get("format") == exchange.FORMAT:
        return _about_own_file(value.get("profile"))
    if value.get("format") == phone.FORMAT:
        return phone.about(value)
    if value.get("format") != "biscuit-observations":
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
        self.limit = limit
        self.taken = 0

    def __iter__(self) -> _CsvLines:
        return self

    def __next__(self) -> str:
        line = self._text.readline(self.limit - self.taken + 1)
        if not line:
            raise StopIteration
        self.taken += len(line)
        if self.taken > self.limit:
            raise PayloadError("csv_record_too_long")
        return line


def _csv_rows(payload: bytes, limits: ParserLimits) -> Iterator[list[str]]:
    """The rows in which there is something, the header among them."""
    # Bound a single CSV field's size (CWE-400); csv's default 128 KiB is reset
    # explicitly so the cap is a documented, deterministic value per deployment.
    csv.field_size_limit(limits.max_line_bytes)
    lines = _CsvLines(payload, limits.max_line_bytes)
    is_header = True
    try:
        for row in csv.reader(lines, strict=True):
            lines.taken = 0
            if not any(map(str.strip, row)):
                continue
            if len(row) > limits.max_columns:
                raise PayloadError("too_many_columns")
            if is_header and exchange.is_own_table(row):
                lines.limit = max(lines.limit, exchange.LONGEST_ROW)
            is_header = False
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
    if _is_wigle_preamble(header):  # it comes before the names
        second = next(rows, None)
        if second is not None:
            if _names_columns(second):
                header, number = second, 3
            else:
                rows = chain([second], rows)

    headers = [cell.strip() for cell in header]
    if any("\x00" in h for h in headers):
        raise PayloadError("csv_header_missing")
    if len({h.casefold() for h in headers if h}) != len([h for h in headers if h]):
        raise PayloadError("csv_duplicate_headers")
    rows = _capped(headers, rows, limits)
    if exchange.is_own_table(headers):
        rows = _own_rows(headers, rows)
    return headers, number, rows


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


# The way in which WiGLE's CSV, and all that follow it, write one.
_A_TIME = re.compile(r"\s*\d{4}-\d\d-\d\d[ T]\d\d:\d\d")


def _columns(headers: list[str], aliases: Iterable[str]) -> list[int]:
    """Where the columns stand that have one of these names."""
    wanted = set(map(fold, aliases))
    return [at for at, header in enumerate(headers) if fold_any(header) in wanted]


def _with_its_name_whole(
    row: list[str], columns: int, names: list[int], times: list[int]
) -> list[str]:
    """A row that is too long, as it is without the commas in the name.

    Some programs write a name with commas in it without quotation marks. Every cell behind
    it stands further on then, and a position would be read as something else. The times
    show by how much. A row whose times are in their place has cells too many at its end.
    """
    behind = [at for at in times if names and at > names[0]]
    if not behind:
        return row
    for commas in range(len(row) - columns, 0, -1):
        if all(_A_TIME.match(row[at + commas]) for at in behind):
            end = names[0] + commas + 1
            return [*row[: names[0]], ",".join(row[names[0] : end]), *row[end:]]
    return row


def _csv_records(payload: bytes, limits: ParserLimits) -> Iterator[dict[str, Any]]:
    """One record for each row. A row that ends early has nothing in the rest."""
    headers, first, rows = _csv_table(payload, limits)
    names, times = _columns(headers, NAME), _columns(headers, TIME)
    is_own = exchange.is_own_table(headers)
    for number, row in enumerate(rows, start=first):
        if len(row) > len(headers):
            row = _with_its_name_whole(row, len(headers), names, times)
        record: dict[str, Any] = {
            header: cell
            for header, cell in zip(headers, chain(row, repeat("")), strict=False)
            if header
        }
        if is_own:
            record = {name: exchange.unguarded(cell) for name, cell in record.items()}
            record["_source_format"] = exchange.FORMAT
        if len(row) > len(headers):
            record["_extra_columns"] = row[len(headers) :]
        record.setdefault("_source_format", "csv")
        record.setdefault("_source_row_number", number)
        yield record


def _device_lines(payload: bytes, limits: ParserLimits) -> Iterator[dict[str, Any] | ValueError]:
    """For each line of a file of device lines that has something to say, what it says."""

    def each() -> Iterator[str]:
        text = _open_recording(payload)
        number = 0
        while line := text.readline(limits.max_line_bytes + 2):
            number += 1
            if number > limits.max_lines:
                raise PayloadError("too_many_lines")
            yield line

    count = 0
    try:
        for found in lines.read(each()):
            if isinstance(found, dict):
                count += 1
                _enforce_record_cap(count, limits)
                found["_source_row_number"] = count
            yield found
    except lines.BadLine as err:
        raise PayloadError(str(err)) from err


def _stream_records(payload: bytes, limits: ParserLimits) -> Iterator[dict[str, Any]]:
    """The observations in a recording of a Biscuit's lines, less the lines without one."""
    return (record for record in _stream_lines(payload, limits) if isinstance(record, dict))


def _stream_lines(payload: bytes, limits: ParserLimits) -> Iterator[dict[str, Any] | NoObservation]:
    """For each line in which there is something, its observation or why it has none.

    A recording is what a Biscuit printed, so its answers, errors and telemetry are in it,
    and a line may be cut off. None of that takes anything from the others.
    """
    text = _open_recording(payload)
    count = number = 0
    while line := text.readline(limits.max_line_bytes + 2):  # with the end of the line
        number += 1
        if number > limits.max_lines:
            raise PayloadError("too_many_lines")
        line = line.rstrip("\r\n")
        if len(line) > limits.max_line_bytes:
            raise PayloadError(f"stream_line_too_long_{number}")
        if not (line := line.strip()):
            continue
        try:
            record = read_line(line)
        except NoObservation as none:
            yield none
            continue
        count += 1
        _enforce_record_cap(count, limits)
        record["_source_row_number"] = number
        yield record
