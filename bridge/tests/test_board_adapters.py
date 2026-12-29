"""The board adapters against stand-ins of their firmwares, through the real session.

What each adapter makes of single lines is in ``test_ghostesp_adapter.py``,
``test_sniffer802154_adapter.py`` and ``test_evil_m5_adapter.py``.
"""

from __future__ import annotations

import pytest
from boards.board import Bench, Board, on_the_bench
from boards.firmwares import EvilM5, GhostEsp, Listener, Sniffer802154

from biscuit_bridge.adapters import MANAGED, sniffer802154
from biscuit_bridge.adapters.evil_m5 import EvilM5Adapter
from biscuit_bridge.adapters.ghostesp import GhostEspAdapter
from biscuit_bridge.adapters.listener import ListenerAdapter
from biscuit_bridge.adapters.sniffer802154 import CHANNELS, Sniffer802154Adapter
from biscuit_bridge.platform import session as session_module
from biscuit_bridge.platform.adapter import Adapter, StoppableAdapter
from biscuit_bridge.platform.errors import CommandError
from biscuit_bridge.platform.session import Phase

NETWORK = "02:00:00:00:00:0A"
PHONE = "02:00:00:00:00:0B"
# A data frame from 00:12:4B:00:00:00:00:01 in network 1A62, to the coordinator.
FRAME = bytes.fromhex("41c807621a000001000000004b1200aabbcc")


# -- all of them -------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MANAGED))
def test_every_adapter_that_can_be_chosen_keeps_to_the_contract(name):
    adapter = MANAGED[name]()
    assert isinstance(adapter, Adapter)
    assert isinstance(adapter, StoppableAdapter)
    assert adapter.name == name


PAIRS = [
    (ListenerAdapter, Listener, "radio.scan.all"),
    (GhostEspAdapter, GhostEsp, "wifi.scan.ap"),
    (Sniffer802154Adapter, Sniffer802154, "ieee802154.scan"),
    (EvilM5Adapter, EvilM5, "wifi.scan.ap"),
]


@pytest.mark.parametrize(("adapter", "board", "capability"), PAIRS)
def test_a_device_is_offered_once_its_firmware_is_known(adapter, board, capability):
    async def check(bench: Bench) -> None:
        assert bench.session.phase is Phase.ASKING
        with pytest.raises(CommandError) as refused:
            await bench.session.send(capability, {})
        assert refused.value.code == "device_not_ready"
        await bench.ready()
        ready = bench.of("status")[0]
        assert ready["session"] == "ready"
        assert capability in ready["capabilities"]
        with pytest.raises(CommandError) as refused:
            await bench.session.send("wifi.attack.deauth", {})
        assert refused.value.code == "not_offered"

    on_the_bench(adapter(), board(), check)


class Silent(Board):
    """Not a board at all, or one that is asleep."""

    def command(self, line: str) -> None:
        pass


@pytest.mark.parametrize(
    ("adapter", "wrong"),
    [
        (adapter, wrong)
        for adapter, right, _ in PAIRS
        for wrong in (Listener, GhostEsp, Sniffer802154, EvilM5, Silent)
        if wrong is not right
    ],
)
def test_another_firmware_is_left_alone(monkeypatch, adapter, wrong):
    monkeypatch.setattr(session_module, "IDENTIFY_TIMEOUT_S", 0.05)
    board = wrong()

    async def check(bench: Bench) -> None:
        await bench.until(lambda: bench.session.phase is Phase.UNKNOWN_DEVICE)
        written = len(board.received)
        await bench.until(lambda: bench.of("status"))
        assert bench.of("status") == [{"session": "unknown_device"}]
        with pytest.raises(CommandError):
            await bench.session.send("wifi.scan.ap", {})
        assert len(board.received) == written

    on_the_bench(adapter(), board, check)


@pytest.mark.parametrize(("adapter", "board", "capability"), PAIRS)
def test_a_device_that_was_unplugged_is_asked_again(adapter, board, capability):
    board = board()

    async def check(bench: Bench) -> None:
        await bench.ready()
        await bench.session.send(capability, {})
        board.unplug()
        await bench.until(lambda: not bench.session.transport.health().open)
        board.plug_in()
        board.received.clear()
        await bench.until(lambda: len([s for s in bench.of("status") if "firmware" in s]) == 2)
        assert {"session": "link_restored"} in bench.of("status")
        # Nothing is started again by itself.
        assert not {"receive", "scan_wifi", "lines on"} & set(board.received)
        assert not [line for line in board.received if "start" in line]

    on_the_bench(adapter(), board, check)


# -- GhostESP ----------------------------------------------------------------------


def test_ghostesp_reports_what_it_hears():
    board = GhostEsp()

    async def check(bench: Bench) -> None:
        await bench.ready()
        await bench.session.send("wifi.scan.ap", {})
        await bench.until(lambda: board.running == "wifi")
        board.hears_network(NETWORK, b"Example", -61, 149)
        await bench.until(lambda: bench.of("observation"))
        (seen,) = bench.of("observation")
        assert (seen["kind"], seen["id"], seen["ssid"]) == ("wifi_ap", NETWORK, "Example")
        assert (seen["rssi"], seen["channel"], seen["security"]) == (-61, 149, "WPA2/WPA3")
        assert seen["firmware"] == "2.2.2"

        # The other scan takes over without a stop in between.
        await bench.session.send("ble.scan", {})
        await bench.until(lambda: board.running == "ble")
        board.hears_bluetooth(PHONE, b"Tag", -70)
        await bench.until(lambda: len(bench.of("observation")) == 2)
        seen = bench.of("observation")[1]
        assert (seen["kind"], seen["id"], seen["name"]) == ("ble", PHONE, "Tag")

        await bench.session.stop()
        await bench.until(lambda: board.running is None)
        assert bench.of("error") == []

    on_the_bench(GhostEspAdapter(), board, check)


def test_ghostesp_ends_a_stream_of_an_earlier_session_before_it_is_offered():
    board = GhostEsp()
    board.running = "wifi"

    async def check(bench: Bench) -> None:
        await bench.ready()
        assert board.running is None

    on_the_bench(GhostEspAdapter(), board, check)


def test_a_ghostesp_without_the_stream_is_named_and_offers_nothing(monkeypatch):
    monkeypatch.setattr(session_module, "IDENTIFY_TIMEOUT_S", 0.05)

    async def check(bench: Bench) -> None:
        await bench.until(lambda: bench.session.phase is Phase.NOTHING_OFFERED)
        assert bench.session.info is not None
        assert bench.session.info.version == "2.2.1"

    on_the_bench(GhostEspAdapter(), GhostEsp(version="v2.2.1", streams=False), check)


# -- 802.15.4 ----------------------------------------------------------------------


@pytest.mark.parametrize("old_scale", [False, True])
def test_the_sniffer_goes_through_all_channels(monkeypatch, old_scale):
    monkeypatch.setattr(sniffer802154, "DWELL_S", 0.03)
    board = Sniffer802154(old_scale=old_scale)

    async def check(bench: Bench) -> None:
        await bench.ready()
        await bench.session.send("ieee802154.scan", {})
        await bench.until(lambda: len(board.visited) > len(CHANNELS))
        assert board.visited[: len(CHANNELS) + 1] == [*CHANNELS, CHANNELS[0]]
        await bench.session.stop()
        visited = len(board.visited)
        assert not board.receiving
        await bench.session.stop()
        assert len(board.visited) == visited

    on_the_bench(Sniffer802154Adapter(), board, check)


@pytest.mark.parametrize("old_scale", [False, True])
@pytest.mark.parametrize("own", ["", "cookiejar-sniffer802154 1.0.0 (esp32c6)"])
def test_the_sniffer_says_who_spoke_on_which_channel(own, old_scale):
    board = Sniffer802154(own=own, old_scale=old_scale)

    async def check(bench: Bench) -> None:
        await bench.ready()
        assert bench.session.info is not None
        assert bench.session.info.board == ("esp32c6" if own else None)
        await bench.session.send("ieee802154.scan", {"channel": "20"})
        await bench.until(lambda: board.receiving)
        board.hears(FRAME, -64)
        await bench.until(lambda: bench.of("observation"))
        (seen,) = bench.of("observation")
        assert (seen["id"], seen["rssi"]) == ("00:12:4B:00:00:00:00:01", -64)
        assert (seen["channel"], seen["frequency_mhz"]) == (20, 2450)
        assert seen["detail"] == {
            "scope": "global",
            "frame_type": "data",
            "pan_id": "1A62",
            "link_quality": 200,
            "secured": False,
        }
        assert "aabbcc" not in str(bench.events).lower()  # the payload

    on_the_bench(Sniffer802154Adapter(), board, check)


# -- Evil-M5 -----------------------------------------------------------------------


def test_evil_m5_scans_once_and_reports_every_network():
    board = EvilM5(
        [
            (NETWORK, "Example", -61, 6),
            ("02:00:00:00:00:0C", "", -70, 11),
            # Names that try to end the list, to end an answer, and to forge one.
            ("02:00:00:00:00:0D", "\ndetail_ssid: index out of range", -71, 1),
            ("02:00:00:00:00:0E", "x\n-------------------", -72, 1),
            ("02:00:00:00:00:0F", "x\n------Wifi-Info----\nSSID: y", -73, 1),
            ("02:00:00:00:00:10", "last", -74, 13),
        ]
    )

    async def check(bench: Bench) -> None:
        await bench.ready()
        board.received.clear()
        await bench.session.send("wifi.scan.ap", {})
        with pytest.raises(CommandError) as refused:
            await bench.session.send("wifi.scan.ap", {})
        assert refused.value.code == "in_flight"
        await bench.until(lambda: {"scan": "idle", "access_points": 3} in bench.of("status"))
        assert [(o["id"], o["ssid"], o["rssi"]) for o in bench.of("observation")] == [
            (NETWORK, "Example", -61),
            ("02:00:00:00:00:0C", None, -70),
            ("02:00:00:00:00:10", "last", -74),
        ]
        assert {line.split()[0] for line in board.received} == {
            "json",
            "state",
            "scan_wifi",
            "detail_ssid",
        }
        assert board.module is None
        assert board.json is False
        assert bench.of("error") == []

    on_the_bench(EvilM5Adapter(), board, check)


def test_evil_m5_in_somebodys_hands_is_left_alone():
    board = EvilM5()

    async def check(bench: Bench) -> None:
        await bench.ready()
        board.module = "Wardriving"
        board.received.clear()
        await bench.session.send("wifi.scan.ap", {})
        await bench.until(lambda: board.received[-1] == "json off")
        assert bench.of("error") == [{"error": "in_use"}]
        await bench.session.stop()
        assert board.module == "Wardriving"
        assert not {"home", "scan_wifi"} & set(board.received)

    on_the_bench(EvilM5Adapter(), board, check)


def test_a_stop_ends_the_scan_of_evil_m5():
    board = EvilM5()
    board.stuck = True

    async def check(bench: Bench) -> None:
        await bench.ready()
        await bench.session.send("wifi.scan.ap", {})
        await bench.until(lambda: board.module == "Scan WiFi")
        await bench.session.stop()
        assert board.module is None
        assert board.json is False

    on_the_bench(EvilM5Adapter(), board, check)
