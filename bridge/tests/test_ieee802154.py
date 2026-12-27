"""The header of an 802.15.4 frame: who sent it, for every way of saying so."""

from __future__ import annotations

import itertools

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from biscuit_bridge.ieee802154 import Sender, sender

TO_PAN, BY_PAN = 0x1A62, 0x2B73
SHORT_TO, SHORT_BY = 0x0000, 0x4C84
EXTENDED_TO = bytes.fromhex("00124B0000000001")
EXTENDED_BY = bytes.fromhex("00124B0000000002")
NONE, SHORT, EXTENDED = 0, 2, 3

# IEEE Std 802.15.4-2020, table 7-2, written out by hand: receiver, sender, the
# "PAN ID compression" bit -> the networks that are in a frame of version 2.
V2015 = {
    (NONE, NONE, 0): "",
    (NONE, NONE, 1): "to",
    (SHORT, NONE, 0): "to",
    (EXTENDED, NONE, 0): "to",
    (SHORT, NONE, 1): "",
    (EXTENDED, NONE, 1): "",
    (NONE, SHORT, 0): "by",
    (NONE, EXTENDED, 0): "by",
    (NONE, SHORT, 1): "",
    (NONE, EXTENDED, 1): "",
    (EXTENDED, EXTENDED, 0): "to",
    (EXTENDED, EXTENDED, 1): "",
    (SHORT, SHORT, 0): "to by",
    (SHORT, EXTENDED, 0): "to by",
    (EXTENDED, SHORT, 0): "to by",
    (SHORT, SHORT, 1): "to",
    (SHORT, EXTENDED, 1): "to",
    (EXTENDED, SHORT, 1): "to",
}


def _older(to: int, by: int, compressed: int) -> str:
    """The same for the versions of 2003 and 2006 (7.2.2.6 there)."""
    return " ".join(["to"] * (to != NONE) + ["by"] * (by != NONE and not compressed))


def _frame(
    version: int, to: int, by: int, compressed: int, *, kind: int = 1, no_sequence: bool = False
) -> tuple[bytes, str]:
    has = V2015[to, by, compressed] if version == 2 else _older(to, by, compressed)
    control = kind | compressed << 6 | no_sequence << 8 | to << 10 | version << 12 | by << 14
    out = control.to_bytes(2, "little") + (b"" if no_sequence else b"\x07")
    out += TO_PAN.to_bytes(2, "little") if "to" in has else b""
    out += {NONE: b"", SHORT: SHORT_TO.to_bytes(2, "little"), EXTENDED: EXTENDED_TO[::-1]}[to]
    out += BY_PAN.to_bytes(2, "little") if "by" in has else b""
    out += {NONE: b"", SHORT: SHORT_BY.to_bytes(2, "little"), EXTENDED: EXTENDED_BY[::-1]}[by]
    return out, has


@pytest.mark.parametrize("no_sequence", [False, True])
@pytest.mark.parametrize("version", [0, 1, 2])
@pytest.mark.parametrize(("to", "by", "compressed"), sorted(V2015))
def test_every_way_of_addressing(version, to, by, compressed, no_sequence):
    if no_sequence and version != 2:
        version = 2  # only there the bit means that
    frame, has = _frame(version, to, by, compressed, no_sequence=no_sequence)
    pan = "2B73" if "by" in has else "1A62" if "to" in has else None
    seen = sender(frame + b"payload")
    if by == NONE or (by == SHORT and pan is None):
        assert seen is None
        return
    assert seen is not None
    assert seen.pan_id == pan
    if by == EXTENDED:
        assert (seen.id, seen.scope) == ("00:12:4B:00:00:00:00:02", "global")
    else:
        assert (seen.id, seen.scope) == (f"{pan}/4C84", "network")
    # Cut anywhere inside the header it says nothing, and no longer frame says more.
    assert all(sender(frame[:cut]) is None for cut in range(len(frame)))
    assert sender(frame) == seen


def test_the_example_of_the_sniffers_documentation():
    frame = bytes.fromhex(
        "49a85d41a5fffff4110f10270000369756e65619d09428a04b301951821db234460aa5ec4ff506631ef8adb226"
    )
    assert sender(frame) == Sender("A541/11F4", "network", "A541", "data", secured=True)


@pytest.mark.parametrize(("kind", "name"), [(0, "beacon"), (1, "data"), (2, "ack"), (3, "command")])
def test_frame_types(kind, name):
    seen = sender(_frame(1, SHORT, SHORT, 1, kind=kind)[0])
    assert seen is not None
    assert seen.frame_type == name


@pytest.mark.parametrize("kind", [4, 5, 6, 7])
def test_types_with_another_header_are_not_read(kind):
    assert sender(_frame(1, SHORT, EXTENDED, 1, kind=kind)[0] + bytes(40)) is None


def test_what_the_standard_reserves_is_not_read():
    for to, by, version in itertools.product(range(4), range(4), range(4)):
        if 1 in (to, by) or version == 3:
            control = 1 | to << 10 | version << 12 | by << 14
            assert sender(control.to_bytes(2, "little") + bytes(range(1, 60))) is None


@pytest.mark.parametrize("short", [0xFFFE, 0xFFFF])
def test_a_device_without_an_address_yet_is_nobody(short):
    frame = _frame(1, SHORT, SHORT, 1)[0][:-2] + short.to_bytes(2, "little")
    assert sender(frame) is None


@pytest.mark.parametrize("nobody", [bytes(8), b"\xff" * 8])
def test_an_extended_address_that_is_nobodys(nobody):
    assert sender(_frame(1, SHORT, EXTENDED, 1)[0][:-8] + nobody) is None


def test_the_network_of_everybody_is_no_network():
    frame = bytearray(_frame(1, SHORT, EXTENDED, 1)[0])
    frame[3:5] = b"\xff\xff"
    seen = sender(bytes(frame))
    assert seen is not None
    assert seen.pan_id is None
    frame = bytearray(_frame(1, SHORT, SHORT, 1)[0])
    frame[3:5] = b"\xff\xff"
    assert sender(bytes(frame)) is None


@given(st.binary(max_size=127))
@example(b"")
@example(b"\x41")
def test_any_bytes_are_somebody_or_nobody(frame):
    seen = sender(frame)
    if seen is not None:
        # Only from the header, which has at most 23 bytes.
        assert sender(frame[:23]) == seen
