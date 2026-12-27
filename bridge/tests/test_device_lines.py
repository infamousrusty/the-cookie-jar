"""The lines of a Biscuit, as the bridge and the platform's adapter read them.

``tests/fixtures/device_lines.v1.json`` is one table for everything that reads such lines.
The receiver's half is ``receiver/tests/test_device_lines.py``.
"""

import json
from pathlib import Path

import pytest

from biscuit_bridge import parser
from biscuit_bridge.adapters.biscuit import BiscuitAdapter
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext

TABLE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "device_lines.v1.json"
LINES = json.loads(TABLE.read_text(encoding="utf-8"))["lines"]
FINDS = {"flock": parser.FLOCK, "flock_mark": parser.FLOCK, "meta": parser.META}


def _reads(entry):
    return None if entry.get("not_in") == "bridge" else entry["reads"]


def _what_the_bridge_read(found):
    if isinstance(found, parser.APObservation):
        return {
            "kind": "ap",
            "address": found.bssid,
            "name": found.ssid,
            "channel": found.channel,
            "rssi": found.rssi,
            "security": found.security,
        }
    if isinstance(found, parser.BTObservation):
        return {
            "kind": "bt",
            "address": found.mac,
            "name": found.name,
            "rssi": found.rssi,
            "type": found.dev_type,
            "payload": found.payload_hex,
        }
    if isinstance(found, parser.Detection):
        said = {"address": found.mac, "name": found.name, "rssi": found.rssi}
        channel = {} if found.channel is None else {"channel": found.channel}
        return {"kind": found.what, **said, "detail": found.detail, **channel}
    return None if isinstance(found, parser.Unknown) else {"kind": "other"}


@pytest.mark.parametrize("entry", LINES, ids=lambda entry: entry["name"])
def test_the_bridge_reads_a_line_as_the_table_says(entry):
    reads = _reads(entry)
    if reads is not None:
        # The bridge has no use for the hint, and one kind for what is found by a mark.
        reads = {key: value for key, value in reads.items() if key != "hint"}
        reads["kind"] = FINDS.get(reads["kind"], reads["kind"])
    assert _what_the_bridge_read(parser.parse_line(entry["line"])) == reads


@pytest.mark.parametrize("entry", LINES, ids=lambda entry: entry["name"])
def test_the_adapter_passes_on_what_the_bridge_read(entry):
    context = DecodeContext(
        device_id=ids.new_device_id(),
        adapter="biscuit",
        transport="ble",
        rx_ts="2026-12-27T00:00:00.000Z",
        firmware=None,
    )
    reads = _reads(entry)
    told = [
        event.payload
        for event in BiscuitAdapter().decode(entry["line"], context)
        if event.type == "observation"
    ]
    if reads is None or reads["kind"] not in {"ap", "bt"}:
        assert [one for one in told if one["kind"] != "wifi_sta"] == []
        return
    (observation,) = told
    assert observation["id"] == reads["address"]
    assert observation["rssi"] == reads["rssi"]
    assert (observation.get("ssid") or observation.get("name") or "") == reads["name"]
