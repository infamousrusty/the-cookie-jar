"""What the app and the integration share about boards behind Home Assistant."""

from __future__ import annotations

import asyncio

import pytest
from boards.bluetooth import CMD, HEADER, GhostBridge, Nordic
from boards.board import Bench, Board, on_the_bench
from boards.firmwares import EvilM5, Sniffer802154
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge.adapters import RECOGNISED
from biscuit_bridge.adapters.evil_m5 import EvilM5Adapter
from biscuit_bridge.adapters.marauder import BT_SCAN_TYPES, MarauderAdapter
from biscuit_bridge.adapters.sniffer802154 import Sniffer802154Adapter
from biscuit_bridge.board_links import (
    CONSOLES,
    GHOSTESP_BRIDGE,
    NUS,
    Frame,
    command_frames,
    may_send,
    read_frame,
)
from biscuit_bridge.platform.adapter import FirmwareInfo

# -- what may be sent ----------------------------------------------------------------


def _lines(data: bytes | None) -> list[str]:
    return [line.strip() for line in (data or b"").decode().split("\n")]


@pytest.mark.parametrize("name", sorted(RECOGNISED))
def test_whatever_an_adapter_sends_may_be_sent(name):
    adapter = RECOGNISED[name]()
    sent = _lines(adapter.identify_request()) + _lines(adapter.probe_request())
    if hasattr(adapter, "encode_stop"):
        sent += _lines(adapter.encode_stop())
    for capability in adapter.declared_capabilities(FirmwareInfo(name, name, "2")):
        sent += _lines(adapter.encode(capability, {}))
    if isinstance(adapter, MarauderAdapter):
        for kind in BT_SCAN_TYPES:
            sent += _lines(adapter.encode("ble.scan", {"type": kind}))
    assert [line for line in sent if not may_send(line)] == []


@pytest.mark.parametrize(
    ("adapter", "board", "capability"),
    [
        (
            EvilM5Adapter(),
            EvilM5([("02:00:00:00:00:01", "a", -50, 1), ("02:00:00:00:00:02", "b", -60, 6)]),
            "wifi.scan.ap",
        ),
        (Sniffer802154Adapter(), Sniffer802154(), "ieee802154.scan"),
    ],
    ids=["evil_m5", "sniffer802154"],
)
def test_and_so_may_what_it_sends_step_by_step(adapter, board: Board, capability):
    async def check(bench: Bench) -> None:
        await bench.ready()
        await bench.session.send(capability, {})
        await asyncio.sleep(1.5)
        await bench.session.stop()

    on_the_bench(adapter, board, check)
    assert len(set(board.received)) > 5
    assert [line for line in board.received if not may_send(line)] == []


@pytest.mark.parametrize(
    "line",
    [
        # Marauder, GhostESP, Evil-M5, Bruce: their attacks, by their own names.
        "attack -t deauth",
        "attack -d",
        "blespam -t apple",
        "beaconspam -r",
        "startportal default",
        "aerialspoof",
        "badusb",
        "deauth",
        "spam_apple",
        "rf tx_from_file x.sub",
        "ir tx NEC 04 08",
        "transmit",
        "reboot",
        # Something allowed with more behind it.
        "scanall ; attack -t deauth",
        "scansta\nattack -d",
        "stop\r",
        " stop",
        "STOP",
        "detail_ssid 1000",
        # A digit of another alphabet is no digit to a board.
        "detail_ssid \u0661",
        "wdstream start -ble -wifi",
        "version" + " " * 300,
    ],
)
def test_nothing_else_may(line):
    assert not may_send(line)


# -- GhostESP's bridge -----------------------------------------------------------------


def test_the_two_consoles_are_the_ones_the_firmwares_have():
    for ours, theirs in ((NUS, Nordic), (GHOSTESP_BRIDGE, GhostBridge)):
        assert (ours.service, ours.write, ours.notify) == (
            theirs.SERVICE,
            theirs.WRITE,
            theirs.NOTIFY,
        )
        assert CONSOLES[ours.key] is ours
    # The bridge's numbers are words, last letter first.
    assert bytes.fromhex(GHOSTESP_BRIDGE.service.replace("-", ""))[:14] == b"GhostESPBridge"


def test_one_command_in_one_frame():
    (frame,) = command_frames(b"version", 7, 100)
    assert frame == HEADER.pack(b"GB", 1, CMD, 0, 0, 7, 7) + b"version"


@given(st.binary(min_size=1, max_size=250), st.integers(20, 244), st.integers(1, 2**32 - 1))
def test_a_long_command_comes_out_as_it_went_in(line, room, number):
    frames = list(command_frames(line, number, room))
    assert all(len(frame) <= room for frame in frames)
    flags = [frame[5] for frame in frames]
    assert flags == ([0] if len(frames) == 1 else [3, *[2] * (len(frames) - 2), 0])
    assert b"".join(read_frame(frame).data for frame in frames) == line


def test_a_frame_needs_room():
    with pytest.raises(ValueError, match="room"):
        list(command_frames(b"x", 1, 12))


def test_reading_a_frame():
    frame = HEADER.pack(b"GB", 1, 3, 0, 0, 9, 5) + b"hello"
    assert read_frame(frame) == Frame(3, 9, b"hello")
    for broken in (
        frame[:-1],
        frame + b"!",
        b"XX" + frame[2:],
        b"GB\x02" + frame[3:],
        b"GB\x01",
        b"",
    ):
        assert read_frame(broken) is None


@given(st.binary(max_size=300))
def test_whatever_comes_is_a_frame_or_nothing(data):
    read_frame(data)
