"""What a Biscuit says about itself is shown as it stands, and is untrusted all the same."""

from __future__ import annotations

import json

import pytest

from biscuit_bridge.health import read_health


def test_plain_values_are_shown_by_their_names():
    told = {"up": 12, "temp": 41.5, "sd": True, "gps": False, "mode": " idle\n now "}
    assert read_health(json.dumps(told).encode()) == {
        "up": "12",
        "temp": "41.5",
        "sd": "yes",
        "gps": "no",
        "mode": "idle now",
    }


def test_everything_else_is_left_out():
    told = {"list": [1], "table": {"a": 1}, "none": None, "": "x", "blank": " \t", "ok": 1}
    assert read_health(json.dumps(told).encode()) == {"ok": "1"}


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"OK",
        b"\xff\xfe",
        b"[1]",
        b'"x"',
        b'{"a":',
        b"[" * 512,
        b'{"a": "' + b"x" * 600 + b'"}',
    ],
)
def test_what_is_no_table_is_none(raw):
    assert read_health(raw) == {}


def test_it_is_cut_to_a_size():
    rows = read_health(json.dumps({f"n{i}": i for i in range(40)}).encode())
    assert len(rows) == 24
    [(name, value)] = read_health(json.dumps({"n" * 90: "v" * 90}).encode()).items()
    assert (len(name), len(value)) == (48, 48)
