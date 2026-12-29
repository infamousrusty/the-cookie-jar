"""Device lines: what may be in one, and what the index makes of it."""

from __future__ import annotations

import json

import pytest

from wardrive_receiver import lines
from wardrive_receiver.database import normalise_record
from wardrive_receiver.parser import PayloadError, parse_upload

HELLO = {"schema": "cookiejar.lines", "v": 1, "t": "hello", "fw": "gateway", "ver": "0.1.0"}
WIFI = {"t": "wifi", "ms": 15230, "mac": "02:00:00:00:00:01", "ssid_hex": "6578616d706c65"}
BLE = {"t": "ble", "ms": 15310, "mac": "02:00:00:00:00:02", "name_hex": "", "rssi": -78}


def _file(*some, hello=HELLO) -> bytes:
    return "".join(json.dumps(one) + "\n" for one in (hello, *some)).encode()


def _rows(payload):
    parsed = parse_upload(payload, None)
    return parsed, [normalise_record(one, "u", at) for at, one in enumerate(parsed.records, 1)]


def test_the_example_of_the_documents_is_two_observations():
    parsed, (wifi, ble) = _rows(_file(WIFI | {"rssi": -61, "ch": 36, "auth": "WPA2_PSK"}, BLE))
    assert (parsed.format, parsed.count) == (lines.FORMAT, 2)
    assert (wifi["radio_type"], wifi["mac"], wifi["ssid"]) == (
        *("WIFI", "02:00:00:00:00:01", "example"),
    )
    assert (wifi["channel"], wifi["rssi"], wifi["auth_mode"]) == (36, -61, "WPA2_PSK")
    assert (ble["radio_type"], ble["ssid"], ble["rssi"]) == ("BLE", None, -78)
    # Nobody knows when the board began to count.
    assert wifi["timestamp"] is None


def test_a_time_since_the_start_counts_from_the_time_of_the_first_line():
    _, (row,) = _rows(_file(WIFI, hello=HELLO | {"ts": 1_790_000_000_000}))
    assert row["timestamp"].startswith("2026-09-21T14:13:35")


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (
            {"t": "zigbee", "id": "1A62/0001", "net": "1A62", "ch": 15},
            ("ZIGBEE", "ZIGBEE_DEVICE", "1A62/0001"),
        ),
        (
            {"t": "find", "mac": "02:00:00:00:00:03", "radio": "ble", "found": "AIRTAG"},
            ("BLE", "AIRTAG", "02:00:00:00:00:03"),
        ),
        (
            {"t": "sensor", "model": "Example-TH", "id": "7", "readings": {"temperature_c": 4.5}},
            ("ISM", "ISM_SENSOR", "Example-TH/7"),
        ),
        (
            {"t": "aircraft", "id": "abc123", "at_lat": 54.5, "at_lon": -31.5},
            ("ADS_B", "ADS_B", "ABC123"),
        ),
        (
            {"t": "ship", "id": "000000001", "at_lat": 54.5, "at_lon": -31.5},
            ("AIS", "SHIP", "000000001"),
        ),
        ({"t": "station", "id": "N0CALL-9"}, ("APRS", "AMATEUR_STATION", "N0CALL-9")),
    ],
)
def test_every_kind_has_a_place_in_the_index(line, found):
    _, (row,) = _rows(_file(line))
    assert (row["radio_type"], row["detection_category"], row["mac"].upper()) == (
        found[0],
        found[1],
        found[2].upper(),
    )
    # What it says of where it is, is not where it was heard.
    assert row["latitude"] is None and row["longitude"] is None


@pytest.mark.parametrize(
    "line",
    [
        WIFI | {"mac": "02:00:00:00:00"},
        WIFI | {"mac": 5},
        WIFI | {"ssid_hex": "6"},
        WIFI | {"ssid_hex": "61" * 33},
        WIFI | {"rssi": -61.5},
        WIFI | {"rssi": True},
        WIFI | {"auth": "<b>"},
        WIFI | {"lat": 54.5},
        WIFI | {"lat": 54.5, "lon": -31.5},  # and no accuracy
        WIFI | {"lat": 91, "lon": 0, "acc": 5},
        {"t": "wifi"},
        {"t": "nothing"},
        {"t": ["wifi"]},
        {"no": "kind"},
        {"t": "sensor", "model": "X", "readings": {"a": "b"}},
        {"t": "sensor", "model": "X", "readings": {"a": {"b": 1}}},
    ],
)
def test_a_line_with_something_wrong_takes_only_itself(line):
    parsed, rows = _rows(_file(BLE, line, WIFI))
    assert [row["radio_type"] for row in rows] == ["BLE", "WIFI"]
    assert parsed.source_metadata["skipped_lines"] == 1


def test_a_name_cannot_be_another_line_or_field():
    name = '","mac":"02:00:00:00:00:99"}\n{"t":"wifi'
    _, (row,) = _rows(_file(WIFI | {"ssid_hex": name.encode()[:32].hex()}))
    assert row["mac"] == "02:00:00:00:00:01"
    assert "\n" not in row["ssid"]


def test_what_is_not_listed_is_left_out():
    parsed = parse_upload(_file(WIFI | {"owner": "somebody", "ch": None}), None)
    (record,) = parsed.records
    assert "somebody" not in json.dumps(record)


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (_file(WIFI, hello=HELLO | {"v": 2}), "unsupported_lines_version"),
        (_file(WIFI, hello=HELLO | {"v": True}), "unsupported_lines_version"),
        (_file(WIFI, hello=HELLO | {"t": "wifi"}), "no_hello"),
        (_file(WIFI, hello=HELLO | {"board": "a\nb"}), "invalid_line"),
        (_file(), "no_supported_records"),
        (_file({"t": "status", "ms": 1}), "no_supported_records"),
    ],
)
def test_a_file_that_is_none_is_refused_with_its_reason(payload, code):
    with pytest.raises(PayloadError, match=code):
        parse_upload(payload, None)


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ('{"t":"wifi","t":"ble"}', "repeated_name"),
        ('{"t":"wifi","rssi":NaN}', "invalid_json"),
        ("[" * 1000, "invalid_json"),
        ("[]", "invalid_json"),
        (json.dumps({"t": "x" * 1024}), "line_too_long"),
        (json.dumps({"t": "\u00e9" * 600}, ensure_ascii=False), "line_too_long"),
        ('{"n":' + "9" * 1000 + "}", None),
    ],
)
def test_what_is_no_line_is_said_to_be_none(line, code):
    if code is None:
        lines.load(line)
        return
    with pytest.raises(lines.BadLine, match=code):
        lines.load(line)
