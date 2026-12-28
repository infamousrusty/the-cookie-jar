"""Sharing a scan among devices (``groups.py``), and keeping a board at it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress

import pytest
from boards.board import Board
from boards.firmwares import EvilM5, GhostEsp

from biscuit_bridge.adapters import MANAGED
from biscuit_bridge.board_player import BoardPlayer
from biscuit_bridge.groups import ALL_TOPICS, MAX_DEVICES, MENUS, Group, Plan, share
from biscuit_bridge.platform.bus import EventBus
from biscuit_bridge.platform.capabilities import CapabilityClass, capability_class
from biscuit_bridge.platform.dispatcher import AT_ONCE, Dispatcher
from biscuit_bridge.platform.errors import CommandError
from biscuit_bridge.platform.registry import Endpoint, Registry
from biscuit_bridge.platform.session import Phase, Session
from biscuit_bridge.scans import SCANS, Scan, turns
from biscuit_bridge.transports.serial import SerialTransport

BISCUIT, GHOST = MENUS["biscuit"], MENUS["ghostesp"]


def _keys(plan: Plan) -> dict[str, list[str]]:
    return {device: [scan.key for scan in scans] for device, scans in plan.turns.items()}


# -- sharing ------------------------------------------------------------------


def test_two_boards_that_can_do_the_same_do_one_thing_each() -> None:
    plan = share(["networks", "bluetooth"], {"a": GHOST, "b": GHOST})
    assert sorted(keys for (keys,) in _keys(plan).values()) == ["ble.scan", "wifi.scan.ap"]


def test_a_board_takes_work_from_a_biscuit_so_that_neither_has_to_take_turns() -> None:
    plan = share(["networks", "clients", "bluetooth"], {"biscuit": BISCUIT, "ghost": GHOST})
    # The Biscuit hears clients and networks in one scan, so the other board does the rest.
    assert _keys(plan) == {"biscuit": ["scan_all"], "ghost": ["ble.scan"]}


def test_one_device_takes_turns() -> None:
    assert _keys(share(["networks", "bluetooth"], {"a": GHOST})) == {
        "a": ["wifi.scan.ap", "ble.scan"]
    }


def test_what_nobody_hears_is_said() -> None:
    plan = share(["networks", "zigbee", "probes"], {"a": GHOST})
    assert _keys(plan) == {"a": ["wifi.scan.ap"]}
    assert plan.unheard == ("probes", "zigbee")


def test_a_device_with_nothing_to_do_helps_where_it_can() -> None:
    plan = share(["networks"], {"a": GHOST, "b": GHOST, "zigbee": MENUS["sniffer802154"]})
    assert _keys(plan) == {"a": ["wifi.scan.ap"], "b": ["wifi.scan.ap"], "zigbee": []}


def test_everyone_can_listen_for_everything() -> None:
    plan = share(["networks", "bluetooth"], {"a": GHOST, "b": GHOST}, everyone=True)
    assert _keys(plan) == {"a": ["wifi.scan.ap", "ble.scan"], "b": ["wifi.scan.ap", "ble.scan"]}


def test_everything_that_somebody_hears_is_listened_for_by_somebody() -> None:
    topics = [topic.id for topic in ALL_TOPICS]
    menus = {f"{name}-{i}": menu for name, menu in MENUS.items() for i in range(3)}
    plan = share(topics, menus)
    heard = {topic for scans in plan.turns.values() for scan in scans for topic in scan.hears}
    assert heard >= set(topics) and plan.unheard == ()
    # Three Biscuits share what only they hear: none has much more than the others.
    rounds = [len(scans) for device, scans in plan.turns.items() if device.startswith("biscuit")]
    assert max(rounds) - min(rounds) <= 1
    assert plan == share(reversed(topics), menus)


@pytest.mark.parametrize(
    ("topics", "menus"),
    [
        ([], {"a": GHOST}),
        (["deauth"], {"a": GHOST}),
        (["networks"], {}),
        (["networks"], {str(i): GHOST for i in range(MAX_DEVICES + 1)}),
    ],
)
def test_what_makes_no_sense_is_refused(topics, menus) -> None:
    with pytest.raises(ValueError):
        share(topics, menus)


def test_the_menus_offer_what_the_adapters_do_and_nothing_that_attacks() -> None:
    for name, menu in MENUS.items():
        if name == "biscuit":
            continue
        adapter = MANAGED[name]()
        for scan in menu:
            assert adapter.encode(scan.key, {})
            assert capability_class(scan.key) is CapabilityClass.PASSIVE
    assert {topic for menu in MENUS.values() for scan in menu for topic in scan.hears} == {
        topic.id for topic in ALL_TOPICS
    }


def test_turns_of_another_menu() -> None:
    assert turns(["bluetooth"], GHOST) == (GHOST[2],)
    with pytest.raises(ValueError):
        turns(["probes"], GHOST)
    assert turns(["networks"]) == turns(["networks"], SCANS)


# -- a group ------------------------------------------------------------------


class _Player:
    def __init__(self, fails: str = "") -> None:
        self.fails = fails
        self.did: list[object] = []

    async def play(self, scans: tuple[Scan, ...], seconds: float) -> None:
        self.did.append([scan.key for scan in scans])
        if self.fails == "play":
            raise CommandError("device_not_ready")

    async def stop(self) -> None:
        self.did.append("stop")
        if self.fails == "stop":
            raise CommandError("device_not_ready")


def test_one_that_does_not_start_does_not_hold_up_the_others() -> None:
    async def main() -> None:
        good, bad = _Player(), _Player("play")
        group = Group({"good": good, "bad": bad})
        plan = share(["networks", "bluetooth"], {"good": GHOST, "bad": GHOST})
        refused = await group.start(plan, 30)
        assert [(one.device, str(one.error)) for one in refused] == [("bad", "device_not_ready")]
        assert group.playing == {"good"}
        # What failed on the way may have arrived.
        assert bad.did[-1] == "stop"
        assert await group.stop() == () and group.playing == frozenset()
        assert good.did[-1] == "stop"

    asyncio.run(main())


def test_one_that_does_not_stop_is_still_known_and_can_be_stopped_again() -> None:
    async def main() -> None:
        good, bad = _Player(), _Player("stop")
        group = Group({"good": good, "bad": bad})
        await group.start(share(["networks"], {"good": GHOST, "bad": GHOST}), 30)
        assert [one.device for one in await group.stop()] == ["bad"]
        assert group.playing == {"bad"}
        bad.fails = ""
        assert await group.stop() == () and group.playing == frozenset()

    asyncio.run(main())


def test_a_device_without_a_part_in_the_new_plan_is_stopped() -> None:
    async def main() -> None:
        a, b = _Player(), _Player()
        group = Group({"a": a, "b": b})
        await group.start(share(["networks", "bluetooth"], {"a": GHOST, "b": GHOST}), 30)
        await group.start(Plan({"a": (GHOST[0],), "b": ()}), 30)
        assert b.did[-1] == "stop" and group.playing == {"a"}

    asyncio.run(main())


# -- a board ------------------------------------------------------------------


def _with_board(
    tmp_path, adapter: str, board: Board, check: Callable[..., Awaitable[None]], **options: float
) -> None:
    async def main() -> None:
        registry = Registry.load(tmp_path / "devices.json")
        device = registry.add(label="Board", adapter=adapter, endpoint=Endpoint("serial", "x"))
        session = Session(
            device_id=device.device_id,
            adapter=MANAGED[adapter](),
            transport=SerialTransport("unused", opener=board.open),
            bus=EventBus(),
            tick=0.01,
        )
        dispatcher = Dispatcher(registry)
        dispatcher.bind(device.device_id, session, frozenset(scan.key for scan in MENUS[adapter]))
        player = BoardPlayer(dispatcher, device.device_id, look=0.01, **{"retry": 0.05, **options})
        running = asyncio.create_task(session.run())
        try:
            await _until(lambda: session.phase is Phase.READY)
            await asyncio.wait_for(check(player, dispatcher, device.device_id), 20)
        finally:
            await player.end()
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running

    asyncio.run(main())


async def _until(seen: Callable[[], object]) -> None:
    for _ in range(800):
        if seen():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


def _starts(board: Board) -> list[str]:
    return [line for line in board.received if line.startswith("wdstream start")]


WIFI_ON, BLE_ON = "wdstream start -wifi -ch auto", "wdstream start -ble"


def test_a_board_takes_its_turns_and_is_stopped(tmp_path) -> None:
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        await player.play(GHOST, 0.1)
        await _until(lambda: len(_starts(board)) >= 3)
        assert _starts(board)[:3] == [WIFI_ON, BLE_ON, WIFI_ON]
        await player.stop()
        await _until(lambda: board.received[-1] == "wdstream stop")
        assert not player.playing

    _with_board(tmp_path, "ghostesp", board, check)


def test_one_scan_is_left_alone(tmp_path) -> None:
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        await player.play((GHOST[0],), 0.05)
        await asyncio.sleep(0.4)
        assert _starts(board) == [WIFI_ON] and player.playing and player.waiting == ""

    _with_board(tmp_path, "ghostesp", board, check)


def test_a_board_that_was_away_starts_again(tmp_path) -> None:
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        await player.play((GHOST[2],), 60)
        await _until(lambda: _starts(board))
        board.unplug()
        await _until(lambda: not dispatcher.session(device_id).transport.health().open)
        board.plug_in()
        await _until(lambda: len(_starts(board)) == 2)
        assert _starts(board) == [BLE_ON, BLE_ON]

    _with_board(tmp_path, "ghostesp", board, check)


def test_the_last_word_is_somebody_elses(tmp_path) -> None:
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        await player.play(GHOST, 60)
        await dispatcher.dispatch(device_id, "ble.scan", {})
        await _until(lambda: not player.playing)
        await _until(lambda: _starts(board)[-1] == BLE_ON)
        sent = dispatcher.sent(device_id)
        await player.stop()
        assert dispatcher.sent(device_id) == sent

    _with_board(tmp_path, "ghostesp", board, check)


def test_a_stop_from_elsewhere_is_not_undone(tmp_path) -> None:
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        await player.play(GHOST, 0.1)
        await dispatcher.stop(device_id)
        begun = len(_starts(board))
        await asyncio.sleep(0.4)
        assert len(_starts(board)) == begun and not player.playing

    _with_board(tmp_path, "ghostesp", board, check)


def test_a_scan_that_ends_by_itself_is_asked_for_again(tmp_path) -> None:
    board = EvilM5([("AA:BB:CC:00:00:01", "one", -50, 1)])

    async def check(player, dispatcher, device_id) -> None:
        await player.play(MENUS["evil_m5"], 60)
        await _until(lambda: board.received.count("scan_wifi") >= 2)

    _with_board(tmp_path, "evil_m5", board, check, again=0.2)


def test_a_refused_scan_is_passed_over_and_said(tmp_path) -> None:
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        await player.play((GHOST[0], Scan("gnss.read", ("bluetooth",))), 0.05)
        await _until(lambda: player.waiting == "not_offered")
        await _until(lambda: len(_starts(board)) >= 2)

    _with_board(tmp_path, "ghostesp", board, check)


def test_one_that_cannot_start_says_so_at_once(tmp_path) -> None:
    async def check(player, dispatcher, device_id) -> None:
        with pytest.raises(CommandError, match="not_offered"):
            await player.play((Scan("gnss.read", ()),), 60)
        assert not player.playing and dispatcher.sent(device_id) == 0
        await player.stop()
        assert dispatcher.sent(device_id) == 0
        with pytest.raises(ValueError):
            await player.play((), 60)

    _with_board(tmp_path, "ghostesp", GhostEsp(), check)


def test_what_is_chosen_last_is_done_also_when_it_has_to_wait(tmp_path) -> None:
    """Somebody who changes their mind quickly: the board is spared, the last word counts."""
    board = GhostEsp()

    async def check(player, dispatcher, device_id) -> None:
        for _ in range(AT_ONCE):
            await player.play((GHOST[0],), 60)
        await player.play((GHOST[1], GHOST[0]), 60)
        assert dispatcher.sent(device_id) == AT_ONCE
        assert player.playing and player.status().waiting == "rate_limited"
        await _until(lambda: player.status().running)
        assert dispatcher.sent(device_id) == AT_ONCE + 1
        assert player.status().turn == 0  # it had to wait, and was not passed over
        await player.play((GHOST[0],), 60)
        await player.stop()  # before its turn came: what the board does ends as well
        assert dispatcher.sent(device_id) == AT_ONCE + 2 and not player.playing

    _with_board(tmp_path, "ghostesp", board, check)


def test_one_that_waits_gives_way_to_somebody_else(tmp_path) -> None:
    async def check(player, dispatcher, device_id) -> None:
        for _ in range(AT_ONCE + 1):
            await player.play((GHOST[0],), 60)
        await dispatcher.stop(device_id)
        await _until(lambda: not player.playing)
        assert dispatcher.sent(device_id) == AT_ONCE + 1  # the stop, and nothing after it

    _with_board(tmp_path, "ghostesp", GhostEsp(), check)


def test_turns_that_come_too_fast_wait_without_leaving_one_out(tmp_path) -> None:
    async def check(player, dispatcher, device_id) -> None:
        await player.play((GHOST[0], GHOST[1]), 0.05)
        await _until(lambda: player.status().waiting == "rate_limited")
        waits_for = player.status().turn
        await _until(lambda: player.status().running)
        assert player.status().turn == waits_for

    _with_board(tmp_path, "ghostesp", GhostEsp(), check)
