"""Tests for the pure claim-based onboarding helpers (serial verification)."""

import pytest

from biscuit_bridge.onboarding import (
    UNPROVISIONED_SERIAL,
    extract_firmware,
    extract_serial,
    normalise_serial,
    normalise_version,
    serials_match,
    versions_match,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, ""),
        ("", ""),
        ("  ", ""),
        ("abc123", "ABC123"),
        ("  abc 123 ", "ABC123"),
        ("AB-cd", "AB-CD"),
    ],
)
def test_normalise_serial(value, expected):
    assert normalise_serial(value) == expected


def test_serials_match_case_and_space_insensitive():
    assert serials_match("ABC123", "abc123")
    assert serials_match(" abc 123 ", "ABC123")
    assert serials_match("AB-CD-01", "ab-cd-01")


def test_serials_match_rejects_blanks_and_mismatch():
    assert not serials_match("", "")
    assert not serials_match(None, "ABC")
    assert not serials_match("ABC", "")
    assert not serials_match("ABC123", "ABC124")


@pytest.mark.parametrize(
    "obj,expected",
    [
        ({"serial": "SN-001"}, "SN-001"),
        ({"Serial_Number": "SN-002"}, "SN-002"),
        ({"SN": "SN-003"}, "SN-003"),
        ({"serial": 12345}, "12345"),
        ({"device": {"serial": "SN-004"}}, "SN-004"),
        ({"serial": "  SN-005  "}, "SN-005"),
        ({"nope": "x"}, None),
        ({"serial": ""}, None),
        ({"serial": "   "}, None),
        ("not a dict", None),
        (None, None),
        ({"serial": ["list"]}, None),  # non-scalar ignored
    ],
)
def test_extract_serial(obj, expected):
    assert extract_serial(obj) == expected


def test_extract_serial_priority_order():
    # 'serial' wins over later candidates when several are present.
    assert extract_serial({"device_id": "D1", "serial": "S1"}) == "S1"


def test_unprovisioned_serial_is_a_literal_match():
    # A device that reports "Not provisioned" matches a user who enters it.
    assert serials_match(UNPROVISIONED_SERIAL, "not provisioned")
    assert extract_serial({"serial": UNPROVISIONED_SERIAL}) == UNPROVISIONED_SERIAL


# -- firmware version -------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, ""),
        ("", ""),
        ("v1.7.52", "1.7.52"),
        ("V1.7.52", "1.7.52"),
        ("1.7.52", "1.7.52"),
        (" v1.7.52 ", "1.7.52"),
    ],
)
def test_normalise_version(value, expected):
    assert normalise_version(value) == expected


def test_versions_match_ignores_leading_v_and_space():
    assert versions_match("v1.7.52", "1.7.52")
    assert versions_match("1.7.52", "V1.7.52")
    assert not versions_match("1.7.52", "1.7.53")
    assert not versions_match("", "")
    assert not versions_match(None, "1.7.52")


@pytest.mark.parametrize(
    "obj,expected",
    [
        ({"firmware": "v1.7.52"}, "v1.7.52"),
        ({"firmware_version": "1.7.52"}, "1.7.52"),
        ({"fw": "1.7.52"}, "1.7.52"),
        ({"version": "1.7.52"}, "1.7.52"),
        ({"device": {"firmware": "1.7.52"}}, "1.7.52"),
        ({"nope": "x"}, None),
        ({"firmware": True}, None),  # bool is not a version
    ],
)
def test_extract_firmware(obj, expected):
    assert extract_firmware(obj) == expected
