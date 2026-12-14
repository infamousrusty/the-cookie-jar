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
from dataclasses import dataclass
from typing import Any


class PayloadError(ValueError):
    """Raised when an uploaded payload cannot be parsed safely."""


# Defence-in-depth limits on untrusted payloads (CWE-400 resource exhaustion,
# CWE-674 uncontrolled recursion). The HTTP ingest layer separately caps the raw
# body size; these bound the work the parser itself does, which matters because
# the parser is reused on the executor path and during startup recovery, so a
# single hostile upload must not be able to stall the process (review finding
# S1). Defaults are generous for legitimate uploads and overridable per install.
MAX_RECORDS = 250_000
MAX_LINE_BYTES = 65_536
MAX_JSON_DEPTH = 64


@dataclass(frozen=True, slots=True)
class ParserLimits:
    """Caps applied to a single payload. Inject to tighten per deployment."""

    max_records: int = MAX_RECORDS
    max_line_bytes: int = MAX_LINE_BYTES
    max_json_depth: int = MAX_JSON_DEPTH


DEFAULT_LIMITS = ParserLimits()


def _check_json_depth(text: str, max_depth: int) -> None:
    """Reject pathologically nested JSON before ``json.loads`` builds it.

    CPython's JSON scanner recurses per nesting level, so very deep input can
    exhaust the C stack (an unreliable, interpreter-dependent failure). This
    O(n) pre-scan tracks structural depth while correctly skipping string
    contents and escapes, and fails closed well before the recursion limit.
    """
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{" or ch == "[":
            depth += 1
            if depth > max_depth:
                raise PayloadError("json_nesting_too_deep")
        elif ch == "}" or ch == "]":
            depth -= 1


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


def detect_format(payload: bytes, content_type: str | None) -> str:
    """Detect JSON, CSV, or a Biscuit DATA stream.

    Explicit JSON/CSV media types take precedence. Unknown app media types are
    accepted only when the bytes have a recognisable textual structure.
    """
    if not payload or not payload.strip():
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
    nonempty = [line.strip() for line in text.splitlines() if line.strip()]
    if nonempty and all(line.startswith(("DATA:", "STATUS:", "RSP:")) for line in nonempty):
        if any(line.startswith("DATA:") for line in nonempty):
            return "biscuit_stream"
        raise PayloadError("no_supported_records")
    first_line = nonempty[0] if nonempty else ""
    if "," in first_line or "\t" in first_line or ";" in first_line:
        return "csv"
    if media_type not in SNIFF_TYPES:
        raise PayloadError("unsupported_content_type")
    raise PayloadError("unable_to_detect_payload_format")


def parse_payload(
    payload: bytes, content_type: str | None, limits: ParserLimits | None = None
) -> tuple[str, int]:
    """Return (format, observation count) after syntax and record validation."""
    fmt = detect_format(payload, content_type)
    return fmt, len(extract_records(payload, fmt, limits))


@dataclass(frozen=True, slots=True)
class ParsedUpload:
    """One upload, parsed exactly once."""

    format: str
    records: list[dict[str, Any]]
    source_metadata: dict[str, Any]


def parse_upload(
    payload: bytes, content_type: str | None, limits: ParserLimits | None = None
) -> ParsedUpload:
    """Detect the format and parse the payload a single time (review finding S1).

    The ingest path needs the format, the records and the envelope metadata.
    Calling ``parse_payload``, ``extract_records`` and
    ``extract_source_metadata`` in turn would load a JSON body three times;
    this returns all three from one load. CPU-bound: call it from a worker
    thread, never from an event loop.
    """
    limits = limits or DEFAULT_LIMITS
    fmt = detect_format(payload, content_type)
    if fmt == "json":
        value = _load_json(payload, limits)
        return ParsedUpload(
            fmt, _records_from_json(value, limits), _source_metadata_from_json(value)
        )
    return ParsedUpload(fmt, extract_records(payload, fmt, limits), {})


def extract_records(
    payload: bytes, payload_format: str, limits: ParserLimits | None = None
) -> list[dict[str, Any]]:
    """Parse a payload into source dictionaries without dropping source fields."""
    limits = limits or DEFAULT_LIMITS
    if payload_format == "json":
        return extract_json_records(payload, limits)
    if payload_format == "csv":
        return extract_csv_records(payload, limits)
    if payload_format == "biscuit_stream":
        return extract_biscuit_stream_records(payload, limits)
    raise PayloadError("unsupported_payload_format")


def _enforce_record_cap(count: int, limits: ParserLimits) -> None:
    if count > limits.max_records:
        raise PayloadError("too_many_records")


def _load_json(payload: bytes, limits: ParserLimits) -> Any:
    """Decode and load a JSON payload once, after the nesting-depth pre-scan."""
    try:
        text = payload.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as err:
        raise PayloadError("invalid_json") from err
    _check_json_depth(text, limits.max_json_depth)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, RecursionError) as err:
        raise PayloadError("invalid_json") from err


def _records_from_json(value: Any, limits: ParserLimits) -> list[dict[str, Any]]:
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


def extract_json_records(
    payload: bytes, limits: ParserLimits | None = None
) -> list[dict[str, Any]]:
    limits = limits or DEFAULT_LIMITS
    return _records_from_json(_load_json(payload, limits), limits)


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
            row.setdefault("_source_collection", key)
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
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return {}
    return _source_metadata_from_json(value)


def _source_metadata_from_json(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("format") != "biscuit-observations":
        return {}
    metadata: dict[str, Any] = {
        "source_format": "biscuit-observations",
        "source_version": value.get("version"),
    }
    drive = value.get("drive")
    if isinstance(drive, dict):
        metadata["drive"] = drive
    includes = value.get("includes")
    if isinstance(includes, list) and all(isinstance(item, str) for item in includes):
        metadata["includes"] = includes
    return metadata


def _find_record_list(value: dict[str, Any]) -> list[Any] | None:
    for key, candidate in value.items():
        if key.lower() in RECORD_KEYS and isinstance(candidate, list):
            return candidate
    for key, candidate in value.items():
        if key.lower() in RECORD_KEYS and isinstance(candidate, dict):
            nested = _find_record_list(candidate)
            if nested is not None:
                return nested
    for candidate in value.values():
        if isinstance(candidate, dict):
            nested = _find_record_list(candidate)
            if nested is not None:
                return nested
    return None


def _as_record(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {"value": value}


def extract_csv_records(payload: bytes, limits: ParserLimits | None = None) -> list[dict[str, Any]]:
    limits = limits or DEFAULT_LIMITS
    # Bound a single CSV field's size (CWE-400); csv's default 128 KiB is reset
    # explicitly so the cap is a documented, deterministic value per deployment.
    try:
        csv.field_size_limit(limits.max_line_bytes)
    except (OverflowError, ValueError):  # platform-dependent ceiling
        csv.field_size_limit(MAX_LINE_BYTES)
    try:
        text = payload.decode("utf-8-sig", errors="strict")
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except UnicodeDecodeError as err:
        raise PayloadError("invalid_csv_encoding") from err
    except csv.Error as err:
        raise PayloadError("invalid_csv") from err

    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise PayloadError("csv_header_missing")

    header_index = 0
    first = [cell.strip() for cell in rows[0]]
    first_cell = first[0].lower() if first else ""
    known_columns = {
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
    if first_cell.startswith("wiglewifi-") and len(rows) > 1:
        second = {re.sub(r"[^a-z0-9]", "", cell.lower()) for cell in rows[1]}
        if second & known_columns:
            header_index = 1

    headers = [cell.strip() for cell in rows[header_index]]
    if not headers or not any(headers) or any("\x00" in h for h in headers):
        raise PayloadError("csv_header_missing")
    if len({h.casefold() for h in headers if h}) != len([h for h in headers if h]):
        raise PayloadError("csv_duplicate_headers")

    result: list[dict[str, Any]] = []
    for line_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if not any(cell.strip() for cell in row):
            continue
        record: dict[str, Any] = {}
        for i, header in enumerate(headers):
            if header:
                record[header] = row[i] if i < len(row) else ""
        if len(row) > len(headers):
            record["_extra_columns"] = row[len(headers) :]
        record.setdefault("_source_format", "csv")
        record.setdefault("_source_row_number", line_number)
        result.append(record)
        _enforce_record_cap(len(result), limits)
    return result


def extract_biscuit_stream_records(
    payload: bytes, limits: ParserLimits | None = None
) -> list[dict[str, Any]]:
    """Parse the line-oriented Biscuit DATA notification stream.

    STATUS/RSP records are transport control messages; DATA:STATS is telemetry,
    not a device observation, and is excluded. DATA:FLOCKSIG is retained as its
    own category and is never merged with conventional DATA:FLOCK sightings.
    """
    limits = limits or DEFAULT_LIMITS
    try:
        text = payload.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as err:
        raise PayloadError("invalid_stream_encoding") from err
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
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
        records.append(_stream_record(frame, fields, line_number))
        _enforce_record_cap(len(records), limits)
    if not records:
        raise PayloadError("no_supported_records")
    return records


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
