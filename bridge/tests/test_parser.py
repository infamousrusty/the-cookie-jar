"""Unit tests for the Biscuit protocol parser and identity handling.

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
    APObservation,
    BTObservation,
    ErrorFrame,
    RspFrame,
    STAObservation,
    StatusFrame,
    Telemetry,
    TimeRequest,
    Unknown,
    parse_line,
)

# -- BT observation records (DATA:BT:Name,MAC,RSSI,Type[,PayloadHex]) -------


def test_basic_ble_record():
    r = parse_line("DATA:BT:JBL Flip,AA:BB:CC:DD:EE:FF,-67,BLE")
    assert isinstance(r, BTObservation)
    assert r.mac == "AA:BB:CC:DD:EE:FF"
    assert r.rssi == -67
    assert r.dev_type == "BLE"
    assert r.name == "JBL Flip"
    assert r.payload_hex is None
    assert r.is_known_type


def test_bt_record_with_payload():
    r = parse_line("DATA:BT:Tag,11:22:33:44:55:66,-42,BLE,0201061aff4c00")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "BLE"
    assert r.payload_hex == "0201061aff4c00"


def test_bt_classic_and_types():
    r = parse_line("DATA:BT:Speaker,11:22:33:44:55:66,-42,CLASSIC")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "CLASSIC"


def test_empty_name_allowed():
    r = parse_line("DATA:BT:,00:11:22:33:44:55,-50,MESHTASTIC")
    assert isinstance(r, BTObservation)
    assert r.name == ""


def test_crlf_and_whitespace_tolerated():
    r = parse_line("  DATA:BT:X,00:11:22:33:44:55,-50,AXON  \r\n")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "AXON"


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


# -- Wi-Fi AP records (DATA:AP:SSID,BSSID,Channel,RSSI,Security) ------------


def test_ap_record_2ghz_and_5ghz():
    r = parse_line("DATA:AP:ExampleNet,AA:BB:CC:00:11:22,149,-43,[WPA2_WPA3_PSK]")
    assert isinstance(r, APObservation)
    assert r.ssid == "ExampleNet"
    assert r.bssid == "AA:BB:CC:00:11:22"
    assert r.channel == 149
    assert r.rssi == -43
    assert r.band == "5GHz"

    r2 = parse_line("DATA:AP:ExampleNet,AA:BB:CC:00:11:23,6,-41,[WPA2_PSK]")
    assert isinstance(r2, APObservation)
    assert r2.band == "2.4GHz"


def test_ap_ssid_with_comma_preserved():
    # SSID may contain commas; fixed trailing fields are split from the right.
    r = parse_line("DATA:AP:Cafe, The,AA:BB:CC:00:11:22,36,-55,[WPA2_PSK]")
    assert isinstance(r, APObservation)
    assert r.ssid == "Cafe, The"
    assert r.channel == 36


def test_ap_hidden_ssid_empty():
    r = parse_line("DATA:AP:,AA:BB:CC:00:11:24,11,-72,[WPA2_PSK]")
    assert isinstance(r, APObservation)
    assert r.ssid == ""


def test_ap_bad_bssid():
    r = parse_line("DATA:AP:x,NOTAMAC,6,-50,[OPEN]")
    assert isinstance(r, Unknown)
    assert r.reason == "bad_bssid"


# -- Station records (DATA:STA:) -------------------------------------------


def test_sta_record_extracts_mac_and_rssi():
    r = parse_line("DATA:STA:11:22:33:44:55:66,AA:BB:CC:00:11:22,-60")
    assert isinstance(r, STAObservation)
    assert r.mac == "11:22:33:44:55:66"
    assert r.rssi == -60
    assert len(r.fields) == 3


# -- Control frames --------------------------------------------------------


def test_rsp_frame_ok():
    r = parse_line("RSP:stopscan:OK")
    assert isinstance(r, RspFrame)
    assert r.command == "stopscan"
    assert r.ok


def test_status_frame():
    r = parse_line("STATUS:1:Ready")
    assert isinstance(r, StatusFrame)
    assert r.code == "1"
    assert r.text == "Ready"


def test_error_text_frame():
    r = parse_line("ERROR:unknown command")
    assert isinstance(r, ErrorFrame)
    assert r.error == "unknown command"


def test_time_request():
    assert isinstance(parse_line("TIME:REQUEST:"), TimeRequest)


# -- JSON telemetry (inter-MCU UART) ---------------------------------------


def test_telemetry_frame():
    r = parse_line('{"v":1,"c5Connected":true,"wroomHeap":12345,"temperatureC":41}')
    assert isinstance(r, Telemetry)
    assert r.c5_connected is True
    assert r.raw["wroomHeap"] == 12345


def test_json_error_frame():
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
    assert is_locally_administered("02:00:00:00:00:00")
    assert is_locally_administered("AA:BB:CC:DD:EE:FF")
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
    assert h1 == pseudonymise(mac, MacMode.HASHED, key1)
    assert h1 != pseudonymise(mac, MacMode.HASHED, key2)
    assert h1 != mac


def test_pseudonymise_hashed_requires_key():
    with pytest.raises(ValueError):
        pseudonymise("AA:BB:CC:DD:EE:FF", MacMode.HASHED, b"short")


@pytest.mark.parametrize("channel", ["-1", "256", "9" * 30, "six"])
def test_ap_record_with_a_channel_that_cannot_be_is_unknown(channel):
    """A Wi-Fi channel is one octet; a larger number would not even fit in JSON everywhere."""
    r = parse_line(f"DATA:AP:Net,AA:BB:CC:00:00:01,{channel},-50,[WPA2_PSK]")
    assert isinstance(r, Unknown)
    assert r.reason == "bad_channel"
