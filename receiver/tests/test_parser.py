"""Payload parsing tests, runnable without the Home Assistant package."""

import pytest

from wardrive_receiver.parser import PayloadError, extract_records, parse_payload


def test_csv_count():
    payload = b"SSID,MAC,RSSI\nexample,AA:BB:CC:DD:EE:FF,-58\nother,11:22:33:44:55:66,-71\n"
    assert parse_payload(payload, "text/csv") == ("csv", 2)


def test_json_array_count():
    assert parse_payload(b'[{"mac":"x"},{"mac":"y"}]', "application/json") == ("json", 2)


def test_json_envelope_count():
    payload = b'{"observations":[{"mac":"x"}, {}, {}]}'
    assert parse_payload(payload, "application/json") == ("json", 3)


def test_raw_json_content_type_sniff():
    assert parse_payload(b'{"records":[{"name":"a"}]}', "application/octet-stream") == ("json", 1)


def test_raw_csv_content_type_sniff():
    assert parse_payload(
        b"SSID,MAC,RSSI\nfoo,AA:BB:CC:DD:EE:FF,-50\n", "text/plain; charset=utf-8"
    ) == ("csv", 1)


def test_wigle_preamble_not_counted_as_record():
    payload = (
        b"WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
        b"MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI\n"
        b"AA:BB:CC:DD:EE:FF,beacon,BLE,2026-10-12 00:01:00,54.5,-1.1,-58\n"
    )
    fmt, count = parse_payload(payload, "application/octet-stream")
    assert (fmt, count) == ("csv", 1)
    assert extract_records(payload, fmt)[0]["SSID"] == "beacon"


def test_reject_invalid_json():
    with pytest.raises(PayloadError, match="invalid_json"):
        parse_payload(b"{", "application/json")


def test_reject_unsupported_content_type():
    with pytest.raises(PayloadError, match="unsupported_content_type"):
        parse_payload(b"data", "image/png")


def test_reject_arbitrary_plain_text():
    with pytest.raises(PayloadError, match="unable_to_detect_payload_format"):
        parse_payload(b"not a wardrive", "text/plain")


def test_biscuit_both_unknown_vendor_content_type_json():
    payload = b'{"observations":[{"mac":"aa"},{"mac":"bb"}]}'
    assert parse_payload(payload, "application/vnd.biscuit.wardrive") == ("json", 2)


def test_biscuit_both_unknown_vendor_content_type_csv():
    payload = b"MAC,SSID,RSSI\naa,device,-50\n"
    assert parse_payload(payload, "application/x-biscuit-export") == ("csv", 1)


def test_multipart_is_not_misdetected_as_csv():
    with pytest.raises(PayloadError, match="multipart_not_supported_by_single_payload_parser"):
        parse_payload(
            b"--boundary\r\nContent-Type: text/csv\r\n\r\nMAC,SSID\r\naa,device\r\n--boundary--",
            "multipart/form-data; boundary=boundary",
        )
