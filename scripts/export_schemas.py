#!/usr/bin/env python3
"""Generate and verify the committed platform contract artefacts.

The JSON Schemas under ``docs/contracts/`` and the capability registry export
are generated from the single source of truth in
``bridge/biscuit_bridge/platform/``. CI runs this with ``--check`` so a change
to a contract that is not re-exported fails, exactly like ``test_core_sync``.

Usage::

    python scripts/export_schemas.py           # write the artefacts
    python scripts/export_schemas.py --check    # exit 1 if any differ
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BRIDGE = REPO / "bridge"
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from biscuit_bridge.platform import capabilities as caps  # noqa: E402
from biscuit_bridge.platform import envelope as env  # noqa: E402
from biscuit_bridge.platform import observation as obs  # noqa: E402
from biscuit_bridge.platform import registry as reg  # noqa: E402
from biscuit_bridge.platform.details import DETAILS  # noqa: E402

CONTRACTS_DIR = REPO / "docs" / "contracts"

_ISO_TS = {"type": "string", "format": "date-time"}


def envelope_schema() -> dict:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://the-cookie-jar/contracts/envelope.v1.schema.json",
        "title": "Event envelope v1",
        "type": "object",
        "additionalProperties": False,
        "required": [
            "v",
            "event_id",
            "type",
            "ts",
            "device_id",
            "adapter",
            "transport",
        ],
        "properties": {
            "v": {"const": env.ENVELOPE_VERSION},
            "event_id": {"type": "string", "pattern": "^[0-9A-HJKMNP-TV-Z]{26}$"},
            "type": {"enum": sorted(env.EVENT_TYPES)},
            "ts": _ISO_TS,
            "device_id": {"type": "string", "pattern": "^d_[0-9A-HJKMNP-TV-Z]{26}$"},
            "adapter": {"type": "string", "minLength": 1},
            "transport": {"type": "string", "minLength": 1},
            "correlation_id": {"type": ["string", "null"]},
            "payload": {"type": "object"},
        },
    }


def observation_schema() -> dict:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://the-cookie-jar/contracts/live-observation.v1.schema.json",
        "title": "Live observation v1",
        "type": "object",
        "additionalProperties": False,
        "required": ["v", "kind", "rx_ts", "device_id", "adapter", "id", "id_mode"],
        "properties": {
            "v": {"const": obs.OBSERVATION_VERSION},
            "kind": {"enum": sorted(obs.KINDS)},
            "rx_ts": _ISO_TS,
            "dev_ts": {"oneOf": [_ISO_TS, {"type": "null"}]},
            "device_id": {"type": "string", "pattern": "^d_[0-9A-HJKMNP-TV-Z]{26}$"},
            "adapter": {"type": "string", "minLength": 1},
            "firmware": {"type": ["string", "null"]},
            "id": {"type": "string", "minLength": 1, "maxLength": obs.TEXT_MAX_CHARS},
            "id_mode": {"enum": sorted(obs.ID_MODES)},
            "ssid": {"type": ["string", "null"], "maxLength": obs.NAME_MAX_CHARS},
            "name": {"type": ["string", "null"], "maxLength": obs.NAME_MAX_CHARS},
            "rssi": {
                "type": ["integer", "null"],
                "minimum": obs.RSSI_MIN,
                "maximum": obs.RSSI_MAX,
            },
            "channel": {
                "type": ["integer", "null"],
                "minimum": obs.CHANNEL_MIN,
                "maximum": obs.CHANNEL_MAX,
            },
            "frequency_mhz": {"type": ["integer", "null"], "minimum": 1},
            "security": {"type": ["string", "null"], "maxLength": obs.TEXT_MAX_CHARS},
            "ble_type": {"type": ["string", "null"], "maxLength": obs.TEXT_MAX_CHARS},
            "lat": {"type": ["number", "null"], "minimum": -90, "maximum": 90},
            "lon": {"type": ["number", "null"], "minimum": -180, "maximum": 180},
            "alt_m": {"type": ["number", "null"]},
            "accuracy_m": {"type": ["number", "null"]},
            "location_source": {"enum": sorted(obs.LOCATION_SOURCES)},
            "raw": {"type": ["string", "null"], "maxLength": obs.RAW_MAX_BYTES},
            "detail": {"type": ["object", "null"]},
        },
        # A kind with a record of its own always carries it; the others never do.
        "allOf": [
            *(
                {
                    "if": {"properties": {"kind": {"const": kind}}},
                    "then": {"required": ["detail"], "properties": {"detail": record.schema()}},
                }
                for kind, record in sorted(DETAILS.items())
            ),
            {
                "if": {"properties": {"kind": {"enum": sorted(obs.KINDS - DETAILS.keys())}}},
                "then": {"properties": {"detail": {"type": "null"}}},
            },
        ],
    }


def batch_schema() -> dict:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://the-cookie-jar/contracts/live-batch.v1.schema.json",
        "title": "Live batch v1",
        "type": "object",
        "additionalProperties": False,
        "required": ["v", "batch_id", "device_id", "adapter", "records"],
        "properties": {
            "v": {"const": 1},
            "batch_id": {"type": "string", "pattern": "^[0-9A-HJKMNP-TV-Z]{26}$"},
            "device_id": {"type": "string", "pattern": "^d_[0-9A-HJKMNP-TV-Z]{26}$"},
            "adapter": {"type": "string", "minLength": 1},
            "firmware": {"type": ["string", "null"]},
            "records": {
                "type": "array",
                "maxItems": 500,
                "items": {"$ref": "live-observation.v1.schema.json"},
            },
        },
    }


def devices_schema() -> dict:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://the-cookie-jar/contracts/devices.v1.schema.json",
        "title": "Device registry v1",
        "description": "On-disk shape of /data/devices.json (managed devices).",
        "type": "object",
        "additionalProperties": False,
        "required": ["version", "devices"],
        "properties": {
            "version": {"const": reg.REGISTRY_VERSION},
            "devices": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "device_id",
                        "label",
                        "adapter",
                        "endpoint",
                        "created_at",
                        "enabled",
                    ],
                    "properties": {
                        "device_id": {
                            "type": "string",
                            "pattern": "^d_[0-9A-HJKMNP-TV-Z]{26}$",
                        },
                        "label": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": reg.LABEL_MAX_CHARS,
                        },
                        "adapter": {"type": "string", "minLength": 1},
                        "endpoint": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["transport", "locator"],
                            "properties": {
                                "transport": {"type": "string", "minLength": 1},
                                "locator": {"type": "string", "minLength": 1},
                                "usb": {"type": ["string", "null"]},
                            },
                        },
                        "created_at": _ISO_TS,
                        "enabled": {"type": "boolean"},
                    },
                },
            },
        },
    }


def capabilities_export() -> dict:
    return {
        "version": 1,
        "capabilities": [
            {
                "id": c.id,
                "class": c.cls.value,
                "params": list(c.params),
                "description": c.description,
            }
            for c in sorted(caps.CAPABILITIES, key=lambda c: c.id)
        ],
    }


ARTEFACTS = {
    "envelope.v1.schema.json": envelope_schema,
    "live-observation.v1.schema.json": observation_schema,
    "live-batch.v1.schema.json": batch_schema,
    "devices.v1.schema.json": devices_schema,
    "capabilities.v1.json": capabilities_export,
}


def _render(builder) -> str:
    return json.dumps(builder(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if any committed artefact is stale",
    )
    args = parser.parse_args(argv)

    CONTRACTS_DIR.mkdir(parents=True, exist_ok=True)
    stale: list[str] = []
    for name, builder in ARTEFACTS.items():
        rendered = _render(builder)
        path = CONTRACTS_DIR / name
        if args.check:
            current = path.read_text(encoding="utf-8") if path.exists() else ""
            if current != rendered:
                stale.append(name)
        else:
            path.write_text(rendered, encoding="utf-8")
            print(f"wrote {path.relative_to(REPO)}")

    if args.check and stale:
        print(
            "stale contract artefacts (run scripts/export_schemas.py): " + ", ".join(sorted(stale)),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
