"""Unit tests for the UART line parser and identity handling.

Run: cd bridge && python -m pytest -q
These tests require no hardware or network.
"""

import pytest

from biscuit_bridge.identity import (
    MacMode,
    is_locally_administered,
    oui,
    pseudonymise,
)
from biscuit_bridge.parser import (
    BTObservation,
    ErrorFrame,
    Telemetry,
    Unknown,
    parse_line,
)


# -- BT observation records -----------------------------------------------

def test_basic_ble_record():
    r = parse_line("DATA:BT:JBL Flip,AA:BB:CC:DD:EE:FF,-67,BLE")
    assert isinstance(r, BTObservation)
    assert r.mac == "AA:BB:CC:DD:EE:FF"
    assert r.rssi == -67
    assert r.dev_type == "BLE"
    assert r.name == "JBL Flip"
    assert r.is_known_type


def test_name_with_commas_is_preserved():
    # name contains commas; the fixed trailing fields are split from the right
    r = parse_line("DATA:BT:Bob's Phone, Model X,11:22:33:44:55:66,-42,CLASSIC")
    assert isinstance(r, BTObservation)
    assert r.name == "Bob's Phone, Model X"
    assert r.dev_type == "CLASSIC"
    assert r.rssi == -42


def test_crlf_and_whitespace_tolerated():
    r = parse_line("  DATA:BT:X,00:11:22:33:44:55,-50,AXON  \r\n")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "AXON"


def test_empty_name_allowed():
    r = parse_line("DATA:BT:,00:11:22:33:44:55,-50,MESHTASTIC")
    assert isinstance(r, BTObservation)
    assert r.name == ""


@pytest.mark.parametrize(
    "line,reason",
    [
        ("DATA:BT:name,NOTAMAC,-50,BLE", "bad_mac"),
        ("DATA:BT:name,00:11:22:33:44:55,notanint,BLE", "bad_rssi"),
        ("DATA:BT:name,00:11:22:33:44:55,30,BLE", "rssi_out_of_range"),
        ("DATA:BT:name,00:11:22:33:44:55,-50,", "empty_type"),
        ("DATA:BT:onlyonefield", "too_few_fields"),
    ],
)
def test_malformed_bt_records(line, reason):
    r = parse_line(line)
    assert isinstance(r, Unknown)
    assert r.reason == reason


# -- JSON frames -----------------------------------------------------------

def test_telemetry_frame():
    r = parse_line('{"v":1,"c5Connected":true,"wroomHeap":12345,"temperatureC":41}')
    assert isinstance(r, Telemetry)
    assert r.c5_connected is True
    assert r.raw["wroomHeap"] == 12345


def test_error_frame():
    r = parse_line('{"v":1,"event":"error","error":"invalid_frame"}')
    assert isinstance(r, ErrorFrame)
    assert r.error == "invalid_frame"


def test_bad_json():
    r = parse_line('{"v":1,')
    assert isinstance(r, Unknown)
    assert r.reason == "bad_json"


# -- robustness ------------------------------------------------------------

def test_none_and_empty():
    assert isinstance(parse_line(None), Unknown)
    assert isinstance(parse_line(""), Unknown)
    assert isinstance(parse_line("   "), Unknown)


def test_oversize_line_rejected():
    r = parse_line("DATA:BT:" + "A" * 600)
    assert isinstance(r, Unknown)
    assert r.reason == "oversize"


def test_unrecognised_prefix():
    r = parse_line("[WD-HEALTH] some health counter line")
    assert isinstance(r, Unknown)
    assert r.reason == "unrecognised_prefix"


# -- identity / data minimisation -----------------------------------------

def test_locally_administered_detection():
    # second-lowest bit of the first octet set => locally administered
    assert is_locally_administered("02:00:00:00:00:00")
    assert is_locally_administered("AA:BB:CC:DD:EE:FF")  # A=1010 -> bit1 set
    assert not is_locally_administered("00:11:22:33:44:55")


def test_oui():
    assert oui("aa:bb:cc:dd:ee:ff") == "AA:BB:CC"


def test_pseudonymise_raw_and_truncated():
    mac = "AA:BB:CC:DD:EE:FF"
    assert pseudonymise(mac, MacMode.RAW, b"") == mac
    assert pseudonymise(mac, MacMode.TRUNCATED, b"") == "AA:BB:CC:XX:XX:XX"


def test_pseudonymise_hashed_is_stable_and_keyed():
    mac = "AA:BB:CC:DD:EE:FF"
    key1 = b"0123456789abcdef"
    key2 = b"fedcba9876543210"
    h1 = pseudonymise(mac, MacMode.HASHED, key1)
    h1_again = pseudonymise(mac, MacMode.HASHED, key1)
    h2 = pseudonymise(mac, MacMode.HASHED, key2)
    assert h1 == h1_again          # stable within a deployment
    assert h1 != h2                # different key breaks linkability
    assert h1 != mac               # not the raw identifier


def test_pseudonymise_hashed_requires_key():
    with pytest.raises(ValueError):
        pseudonymise("AA:BB:CC:DD:EE:FF", MacMode.HASHED, b"short")
