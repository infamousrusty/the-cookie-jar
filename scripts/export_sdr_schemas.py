#!/usr/bin/env python3
"""Generate and verify the published formats of the SDR platform.

The classes in ``sdr/cookie_jar_sdr/contracts/`` are the single source. This
script writes what others read from them into ``docs/sdr/schemas/``: a JSON Schema
for each record, the layout of the stream frame, the messages beside it, the error
codes and one example of the capabilities of each known radio. CI runs it with
``--check``.

The app's own contracts have ``scripts/export_schemas.py``. The two share nothing
on purpose: neither may change because the other one did.

Usage::

    python scripts/export_sdr_schemas.py            # write the files
    python scripts/export_sdr_schemas.py --check    # exit 1 if any differ
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import struct
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "sdr") not in sys.path:
    sys.path.insert(0, str(REPO / "sdr"))

import msgspec  # noqa: E402

from cookie_jar_sdr.contracts import (  # noqa: E402
    ERROR_CODES,
    RECORDS,
    VERSION,
    DeviceCapabilities,
    Transport,
    encode,
    frames,
)
from cookie_jar_sdr.hardware import esp32, rtl2832u  # noqa: E402
from cookie_jar_sdr.interface import OPERATIONS, Operation, facts, status_of, stream  # noqa: E402
from cookie_jar_sdr.interface.operations import STREAM  # noqa: E402

TARGET = REPO / "docs" / "sdr" / "schemas"

RECORDS_BY_CLASS = {kind.__name__ for kind in RECORDS.values()}

_EXAMPLE_DEVICE = "d_" + "0" * 26
_EXAMPLE_TIME = dt.datetime(2026, 12, 27, tzinfo=dt.UTC)


def _tighten(node: Any) -> None:
    """Close every object, and make the version a fixed and required value."""
    if isinstance(node, list):
        for item in node:
            _tighten(item)
    elif isinstance(node, dict):
        fields = node.get("properties")
        if isinstance(fields, dict):
            node["additionalProperties"] = False
            if "v" in fields:
                fields["v"] = {"const": VERSION}
                node["required"] = ["v", *node.get("required", [])]
        for value in node.values():
            _tighten(value)


def record_schema(name: str) -> dict[str, Any]:
    """The JSON Schema of one record."""
    schema = msgspec.json.schema(RECORDS[name])
    _tighten(schema)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://the-cookie-jar/contracts/sdr/{name}.v{VERSION}.schema.json",
        **schema,
    }


def frame_layout() -> dict[str, Any]:
    """Name, offset and type of every field of the frame header."""
    types = {"4s": "ascii", "B": "uint8", "H": "uint16", "I": "uint32", "Q": "uint64"}

    def described(fields: tuple[tuple[str, str], ...], offset: int) -> list[dict[str, Any]]:
        rows = []
        for name, letter in fields:
            rows.append({"name": name, "offset": offset, "type": types.get(letter, "float32")})
            offset += struct.calcsize("<" + letter)
        return rows

    common = struct.calcsize("<" + "".join(letter for _, letter in frames.COMMON_FIELDS))
    return {
        "version": frames.FRAME_VERSION,
        "byte_order": "little",
        "magic": frames.MAGIC.decode(),
        "header_bytes": frames.HEADER_BYTES,
        "largest_body_bytes": frames.MAX_BODY_BYTES,
        "kinds": {kind.name.lower(): kind.value for kind in frames.FrameKind},
        "encodings": {item.name.lower(): item.value for item in frames.Encoding},
        "rules": frames.RULES,
        "flags": {flag.name.lower(): flag.value for flag in frames.Flag if flag.name},
        "common": described(frames.COMMON_FIELDS, 0),
        "spectrum": described(frames.SPECTRUM_FIELDS, common),
        "audio": described(frames.AUDIO_FIELDS, common),
    }


def _closed(kinds: list[Any], place: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """References to these classes, and all that they consist of: records with their
    version, and nothing with a field that is not known."""
    references, parts = msgspec.json.schema_components(kinds, ref_template=place + "{name}")
    for name, schema in parts.items():
        if name in RECORDS_BY_CLASS:
            _tighten(schema)
        elif "properties" in schema:
            schema["additionalProperties"] = False
    return list(references), parts


def mqtt_messages() -> dict[str, Any]:
    """The JSON Schema of what a broker is told, by the last word of the topic."""
    references, parts = _closed(list(facts.FACTS.values()), "#/$defs/")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://the-cookie-jar/contracts/sdr/mqtt-messages.v{VERSION}.schema.json",
        "title": "What a broker for MQTT is told, each at the topic that is its type",
        "oneOf": references,
        "$defs": parts,
    }


def stream_messages() -> dict[str, Any]:
    """The JSON Schema of the messages on ``/stream``, for each direction."""
    ways: dict[str, tuple[dict[str, Any], str]] = {
        "FromPage": (stream.FROM_PAGE, "What a page may send"),
        "ToPage": (stream.TO_PAGE, "What a page gets, besides the frames"),
    }
    kinds = [kind for messages, _ in ways.values() for kind in messages.values()]
    references, parts = _closed(kinds, "#/$defs/")
    by_kind = dict(zip(kinds, references, strict=True))
    for name, (messages, meaning) in ways.items():
        parts[name] = {
            "description": meaning,
            "oneOf": [by_kind[kind] for kind in messages.values()],
        }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://the-cookie-jar/contracts/sdr/stream-messages.v{VERSION}.schema.json",
        "anyOf": [{"$ref": f"#/$defs/{name}"} for name in ways],
        "$defs": dict(sorted(parts.items())),
    }


def capability_examples() -> dict[str, DeviceCapabilities]:
    """What each known radio offers, for each way to connect it."""
    known = (_EXAMPLE_DEVICE, _EXAMPLE_TIME)
    examples = {"nooelec-nesdr-smart-v4": rtl2832u.r820t(*known)}
    for chip in esp32.CHIPS.values():
        if chip.native_usb:
            examples[f"{chip.name.lower()}-usb"] = esp32.ordinary(chip, Transport.USB, *known)
        examples[f"{chip.name.lower()}-serial"] = esp32.ordinary(chip, Transport.SERIAL, *known)
    for transport in (Transport.USB, Transport.NETWORK):
        name = f"esp32-s31-streaming-{transport.value}"
        examples[name] = esp32.s31_stream(transport, *known)
    return examples


#: What any operation can be refused with, besides what is its own.
_ANYWHERE = ("bad_record", "too_many_requests", "internal_error", "unavailable")


def refusals(operation: Operation) -> list[str]:
    """Every error code with which this operation can be refused."""
    codes = [*_ANYWHERE, *operation.refuses]
    if operation.role is not None:
        codes += ["not_signed_in", "not_allowed"]
    if operation.proof:
        codes.append("password_needed")
    if (operation.writes and not operation.by_machine) or operation is STREAM:
        codes.append("foreign_request")
    if operation.places:
        codes.append("not_found")
    if operation.takes is not None:
        codes.append("too_large")
    return codes


def _described(operation: Operation, names: dict[Any, dict[str, Any]]) -> dict[str, Any]:
    """One operation of the table in the words of OpenAPI."""

    def content(kind: Any) -> dict[str, Any]:
        return {"application/json": {"schema": names[kind]}}

    entry: dict[str, Any] = {
        "operationId": operation.name,
        "summary": operation.summary,
        "tags": [operation.name.split(".")[0]],
        "security": []
        if operation.role is None
        else [
            {"signIn": []},
            *([{"token": []}] if operation.token and not operation.proof else []),
        ],
        "x-role": operation.role.value if operation.role else None,
        "x-password-again": operation.proof,
    }
    parameters: list[dict[str, Any]] = [
        {"name": place, "in": "path", "required": True, "schema": {"type": "string"}}
        for place in operation.places
    ]
    if operation.query is not None:
        fields = msgspec.json.schema(operation.query)["$defs"][operation.query.__name__]
        parameters += [
            {"name": name, "in": "query", "schema": schema}
            for name, schema in fields["properties"].items()
        ]
    if parameters:
        entry["parameters"] = parameters
    if operation.takes is not None:
        entry["requestBody"] = {"required": True, "content": content(operation.takes)}
    if operation is STREAM:
        entry["description"] = (
            "A WebSocket. Its messages are in stream-messages.v1.schema.json, and the layout "
            "of its binary frames is in stream-frame.v1.json."
        )
        entry["responses"] = {"101": {"description": "The connection is open"}}
    elif operation.file is not None:
        files = {
            kind: {"schema": {"type": "string", "format": "binary"}}
            for kind in operation.file.split(", ")
        }
        entry["parameters"].append({"name": "Range", "in": "header", "schema": {"type": "string"}})
        entry["responses"] = {
            "200": {"description": "The whole file", "content": files},
            "206": {"description": "The part that was asked for", "content": files},
            "416": {"description": "The file has no such part"},
        }
    elif operation.plain is not None:
        entry["responses"] = {
            "200": {
                "description": "The text",
                "content": {operation.plain: {"schema": {"type": "string"}}},
            }
        }
    elif operation.gives is None:
        entry["responses"] = {"204": {"description": "Done"}}
    else:
        entry["responses"] = {"200": {"description": "Done", "content": content(operation.gives)}}
    by_status: dict[int, list[str]] = {}
    for code in refusals(operation):
        by_status.setdefault(status_of(code), []).append(code)
    for status, codes in sorted(by_status.items()):
        entry["responses"][str(status)] = {
            "description": "Refused: " + ", ".join(codes),
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Refusal"}}},
        }
    return entry


def openapi() -> dict[str, Any]:
    """The public interface as OpenAPI 3.1, made from the table of operations."""
    kinds = sorted(
        {
            kind
            for op in OPERATIONS.values()
            for kind in (op.takes, op.gives if op.plain is None else None)
            if kind is not None
        },
        key=lambda kind: kind.__name__,
    )
    schemas, components = _closed(kinds, "#/components/schemas/")
    components["Refusal"] = {
        "type": "object",
        "required": ["error"],
        "properties": {
            "error": {
                "type": "object",
                "required": ["code", "detail"],
                "properties": {
                    "code": {"enum": list(ERROR_CODES)},
                    "detail": {"type": "string", "description": "Names a field, never its value"},
                },
            }
        },
    }
    paths: dict[str, Any] = {}
    names = dict(zip(kinds, schemas, strict=True))
    for operation in (*OPERATIONS.values(), STREAM):
        paths.setdefault(operation.path, {})[operation.method.lower()] = _described(
            operation, names
        )
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "The Cookie Jar SDR platform",
            "version": "1",
            "description": "Receive-only. Made from the table of operations in the code.",
        },
        "servers": [{"url": "/api/v1"}],
        "paths": paths,
        "components": {
            "schemas": dict(sorted(components.items())),
            "securitySchemes": {
                "signIn": {"type": "apiKey", "in": "cookie", "name": "__Host-sdr"},
                "token": {"type": "http", "scheme": "bearer"},
            },
        },
    }


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=True) + "\n"


def artefacts() -> dict[str, str]:
    """Every generated file: its path below the target and its text."""
    files = {
        f"{name}.v{VERSION}.schema.json": _json(record_schema(name)) for name in sorted(RECORDS)
    }
    files[f"stream-frame.v{frames.FRAME_VERSION}.json"] = _json(frame_layout())
    files[f"stream-messages.v{VERSION}.schema.json"] = _json(stream_messages())
    files[f"mqtt-messages.v{VERSION}.schema.json"] = _json(mqtt_messages())
    files[f"error-codes.v{VERSION}.txt"] = "".join(f"{code}\n" for code in ERROR_CODES)
    files[f"openapi.v{VERSION}.json"] = _json(openapi())
    for name, example in capability_examples().items():
        files[f"examples/{name}.json"] = _json(json.loads(encode(example)))
    return files


def differences(target: Path) -> list[str]:
    """What in the target is missing, changed or not generated."""
    wanted = artefacts()
    found = {
        path.relative_to(target).as_posix(): path.read_text(encoding="utf-8")
        for path in target.rglob("*")
        if path.is_file()
    }
    return sorted(
        name for name in wanted.keys() | found.keys() if wanted.get(name) != found.get(name)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="compare only, and write nothing")
    args = parser.parse_args(argv)
    if args.check:
        changed = differences(TARGET)
        for name in changed:
            print(f"out of date: docs/sdr/schemas/{name}", file=sys.stderr)
        if changed:
            print("Run: python scripts/export_sdr_schemas.py", file=sys.stderr)
        return 1 if changed else 0
    for name in differences(TARGET) if TARGET.exists() else ():
        (TARGET / name).unlink(missing_ok=True)
    for name, text in artefacts().items():
        path = TARGET / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
