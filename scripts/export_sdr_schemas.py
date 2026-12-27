#!/usr/bin/env python3
"""Generate and verify the published formats of the SDR platform.

The classes in ``sdr/cookie_jar_sdr/contracts/`` are the single source. This
script writes what others read from them into ``docs/sdr/schemas/``: a JSON Schema
for each record, the layout of the stream frame, the error codes and one example
of the capabilities of each known radio. CI runs it with ``--check``.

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

TARGET = REPO / "docs" / "sdr" / "schemas"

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


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=True) + "\n"


def artefacts() -> dict[str, str]:
    """Every generated file: its path below the target and its text."""
    files = {
        f"{name}.v{VERSION}.schema.json": _json(record_schema(name)) for name in sorted(RECORDS)
    }
    files[f"stream-frame.v{frames.FRAME_VERSION}.json"] = _json(frame_layout())
    files[f"error-codes.v{VERSION}.txt"] = "".join(f"{code}\n" for code in ERROR_CODES)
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
