"""The link comes and comes back without a command, and leaves others their turn (ADR-0038).

The keeper by itself, second by second on a clock of the test's, and then the whole
entry inside a real Home Assistant core.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from bleak.exc import BleakError
from fakes import ADDRESS, Scanner
from harness import MockConfigEntry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar import coordinator
from custom_components.the_cookie_jar import link as keeper
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    DOMAIN,
    OPT_KEEP_CONNECTED,
    OPT_MIN_RSSI,
    RELEASE_SECONDS,
    STATUS_CHAR,
)
from custom_components.the_cookie_jar.core import pauses
from custom_components.the_cookie_jar.link import LinkKeeper, Unreachable
from custom_components.the_cookie_jar.websocket import device_summary

SETTLE = keeper.SETTLE_SECONDS  # the ``link`` fixture makes it 0
CHECK = keeper.CHECK_SECONDS  # and the ``radio`` fixture this


async def turns() -> None:
    """Let the keeper look, and an attempt begin or end."""
    for _ in range(6):
        await asyncio.sleep(0)


# -- the keeper by itself --------------------------------------------------------------


class Radio:
    """One Biscuit as Home Assistant's Bluetooth hears it, and what is tried on it."""

    def __init__(self, hass, clock) -> None:
        self.clock = clock
        self.advertises = False
        self.listed = True  # whether a Biscuit that is silent is still in the list
        self.heard_at: float | None = None
        self.fails: BaseException | None = None
        self.hangs = False
        self.let_go = 0
        self.tried: list[float] = []  # seconds since the start
        self.began = clock.mono
        self.why: Unreachable | None = Unreachable("nothing hears it")
        self.changes = 0
        self.keeper = LinkKeeper(hass, ADDRESS, self.connect, lambda: self.why, self.changed)

    @property
    def now(self) -> float:
        return self.clock.mono - self.began

    def last_service_info(self, _hass, _address, connectable):
        assert connectable is True
        if self.heard_at is None or not (self.listed or self.advertises):
            return None
        return SimpleNamespace(time=self.heard_at)

    def changed(self) -> None:
        self.changes += 1

    async def connect(self) -> None:
        self.tried.append(self.now)
        if self.hangs:
            try:
                await asyncio.Event().wait()
            finally:
                for _ in range(3):  # it takes a moment to let go
                    await asyncio.sleep(0)
                self.let_go += 1
        if self.fails is not None:
            raise self.fails
        self.up()

    def up(self) -> None:
        self.advertises = False
        self.keeper.up()

    def lost(self) -> None:
        self.keeper.ended(asked=False)
        self.advertises = True

    async def pass_time(self, seconds: int) -> None:
        for _ in range(seconds):
            self.clock.advance(1)
            if self.advertises:
                self.heard_at = self.clock.mono
            await turns()


@pytest.fixture
async def radio(hass, clock):
    radio = Radio(hass, clock)
    with (
        patch.object(coordinator.bluetooth, "async_last_service_info", radio.last_service_info),
        patch.object(keeper, "CHECK_SECONDS", 0),
        patch.object(keeper.random, "random", return_value=0.0),
    ):
        radio.keeper.start(asyncio.ensure_future)
        yield radio
        await radio.keeper.stop()


async def test_a_biscuit_that_turns_up_is_connected_to_within_ten_seconds(radio):
    await radio.pass_time(600)
    assert radio.tried == []  # nothing is tried on one that nobody hears
    radio.advertises = True
    await radio.pass_time(10)
    assert radio.tried == [601 + SETTLE]
    # When it is looked for just before it is heard. And not all the time: Home
    # Assistant has other things to do.
    assert 1 + SETTLE + CHECK <= 10
    assert CHECK >= 1
    await radio.pass_time(600)
    assert len(radio.tried) == 1  # it holds


async def test_whoever_takes_it_first_keeps_it(radio):
    """The phone app, or the app's own Bluetooth getting its link back."""
    for _ in range(2):
        radio.advertises = True
        await radio.pass_time(int(SETTLE))
        radio.advertises = False
        await radio.pass_time(20)
    assert radio.tried == []


async def test_also_when_they_had_it_for_so_long_that_it_left_the_list(radio):
    radio.heard_at = radio.clock.mono - 5
    await radio.pass_time(30)
    radio.listed = False
    await radio.pass_time(120)
    radio.advertises = True  # they lose it for a moment
    await radio.pass_time(int(SETTLE))
    radio.advertises = False
    await radio.pass_time(20)
    assert radio.tried == []


@pytest.mark.parametrize("every", [1, 5, 9])
async def test_one_that_is_heard_now_and_then_is_there(radio, every):
    for _ in range(5):
        radio.heard_at = radio.clock.mono
        await radio.pass_time(every)
    assert len(radio.tried) == 1


async def test_one_that_is_listed_but_not_heard_again_is_tried_seldom(radio):
    """An adapter need not tell of an advertisement that says nothing new."""
    radio.fails = TimeoutError()
    radio.heard_at = radio.clock.mono - 5
    await radio.pass_time(200)
    assert radio.tried == [61, 122, 184]
    radio.listed = False
    await radio.pass_time(600)
    assert len(radio.tried) == 3


async def test_a_lost_link_is_restored(radio):
    radio.advertises = True
    await radio.pass_time(100)
    radio.lost()
    at = radio.now
    await radio.pass_time(10)
    [_first, again] = radio.tried
    assert again - at <= 10


@pytest.mark.parametrize("failure", [TimeoutError(), BleakError("no slot")])
async def test_failures_are_followed_by_longer_and_longer_pauses(radio, failure):
    radio.fails = failure
    radio.advertises = True
    await radio.pass_time(400)
    pauses = [b - a for a, b in zip(radio.tried, radio.tried[1:], strict=False)]
    # Each is the pause, and the time in which it has to be heard after that.
    assert pauses[:7] == [pause + SETTLE for pause in (1, 2, 4, 8, 16, 32, 60)]
    assert set(pauses[7:]) == {60 + SETTLE}


async def test_it_goes_on_for_days(radio):
    """Doubled each time, a pause is more than a number can hold after a thousand."""
    radio.fails = TimeoutError()
    radio.advertises = True
    with (
        patch.object(pauses, "LONGEST_PAUSE", 1.0),
        patch.object(keeper, "LONGEST_PAUSE", 1.0),
        patch.object(keeper, "SETTLE_SECONDS", 0.0),
    ):
        await radio.pass_time(2300)
    assert len(radio.tried) > 1100


async def test_a_pause_is_shortened_by_up_to_a_quarter(radio):
    with patch.object(keeper.random, "random", return_value=1.0):
        radio.fails = TimeoutError()
        radio.advertises = True
        await radio.pass_time(400)
    assert radio.tried[-1] - radio.tried[-2] == 45 + SETTLE


@pytest.mark.parametrize(("held", "pause"), [(59, 32), (60, 1)])
async def test_only_a_link_that_held_begins_with_a_short_pause_again(radio, held, pause):
    radio.fails = TimeoutError()
    radio.advertises = True
    await radio.pass_time(40)
    assert len(radio.tried) == 5
    radio.fails = None
    while radio.advertises:
        await radio.pass_time(1)
    await radio.pass_time(held)
    radio.lost()
    at = radio.now
    await radio.pass_time(70)
    assert radio.tried[-1] - at == pause + SETTLE


async def test_a_link_that_somebody_asked_to_end_was_not_a_bad_one(radio):
    radio.fails = TimeoutError()
    radio.advertises = True
    await radio.pass_time(60)
    radio.up()
    radio.keeper.ended(asked=True)
    radio.advertises, radio.fails, at = True, None, radio.now
    await radio.pass_time(10)
    assert radio.tried[-1] - at == 1 + SETTLE


async def test_it_can_be_left_to_somebody_else_for_a_while(radio):
    radio.advertises = True
    await radio.pass_time(20)
    radio.keeper.hold_off(RELEASE_SECONDS)
    radio.keeper.ended(asked=True)
    radio.advertises, at = True, radio.now
    await radio.pass_time(200)
    assert radio.keeper.held_off_for == RELEASE_SECONDS - 200
    await radio.pass_time(RELEASE_SECONDS - 201)
    assert len(radio.tried) == 1
    await radio.pass_time(10)
    assert radio.tried[1:] == [at + RELEASE_SECONDS + SETTLE]
    assert radio.keeper.held_off_for == 0


async def test_it_is_pending_until_there_is_a_link_again(radio):
    radio.up()
    assert not radio.keeper.pending
    radio.keeper.hold_off(RELEASE_SECONDS)
    radio.keeper.ended(asked=True)
    await radio.pass_time(RELEASE_SECONDS + 300)  # it never came back
    assert (radio.keeper.held_off_for, radio.keeper.pending, radio.tried) == (0, True, [])
    radio.advertises = True
    await radio.pass_time(10)
    assert (len(radio.tried), radio.keeper.pending) == (1, False)


async def test_one_that_was_taken_is_connected_to_when_it_is_let_go_of(radio):
    radio.up()
    radio.keeper.hold_off(RELEASE_SECONDS)
    radio.keeper.ended(asked=True)
    radio.advertises = True
    await radio.pass_time(15)  # the time to open the phone app
    radio.advertises = False  # which has it now
    await radio.pass_time(int(keeper.TAKEN_AFTER) + 30)
    radio.advertises = True  # for a moment only: the phone app connects anew
    await radio.pass_time(int(keeper.BACK_AFTER) - 2)
    radio.advertises = False
    await radio.pass_time(60)
    assert radio.tried == []
    radio.advertises, at = True, radio.now
    await radio.pass_time(20)
    assert len(radio.tried) == 1
    assert keeper.BACK_AFTER <= radio.tried[0] - at <= keeper.BACK_AFTER + SETTLE + 2


async def test_one_that_is_missed_for_a_moment_has_not_been_taken(radio):
    radio.up()
    radio.keeper.hold_off(RELEASE_SECONDS)
    radio.keeper.ended(asked=True)
    at = radio.now
    for _ in range(10):
        radio.advertises = True
        await radio.pass_time(20)
        radio.advertises = False
        await radio.pass_time(int(keeper.TAKEN_AFTER) - 5)
    assert radio.now - at < RELEASE_SECONDS
    assert radio.tried == []


async def test_that_ends_an_attempt_that_is_going_on(radio):
    radio.hangs = radio.advertises = True
    await radio.pass_time(20)
    assert len(radio.tried) == 1
    for _ in range(3):  # whoever asks, and however often
        radio.keeper.hold_off(RELEASE_SECONDS)
    await radio.pass_time(RELEASE_SECONDS - 1)
    assert (len(radio.tried), radio.let_go) == (1, 1)
    radio.hangs = False
    await radio.pass_time(10)
    assert len(radio.tried) == 2


async def test_a_command_takes_it_back(radio):
    radio.keeper.hold_off(RELEASE_SECONDS)
    radio.up()
    assert radio.keeper.held_off_for == 0


async def test_an_attempt_has_let_go_when_the_keeper_has_stopped(radio):
    radio.hangs = radio.advertises = True
    await radio.pass_time(20)
    await radio.keeper.stop()
    assert radio.let_go == 1
    radio.keeper.hold_off(RELEASE_SECONDS)  # a release that came just before
    await radio.pass_time(RELEASE_SECONDS + 100)
    assert len(radio.tried) == 1


async def test_a_bluetooth_stack_that_cancels_an_attempt_does_not_end_the_keeper(radio):
    radio.fails = asyncio.CancelledError()
    radio.advertises = True
    await radio.pass_time(100)
    assert radio.tried[:3] == [1 + SETTLE, 8, 13]  # with the pauses of a failure


async def test_one_that_is_not_kept_is_not_held_off_either(radio):
    await radio.keeper.stop()
    radio.keeper.hold_off(RELEASE_SECONDS)
    radio.advertises = True
    await radio.pass_time(700)
    assert (radio.tried, radio.keeper.held_off_for) == ([], 0)
    await radio.keeper.stop()  # which it can be twice


def said(caplog) -> list[tuple[str, str]]:
    return [
        (record.levelname, record.message)
        for record in caplog.records
        if record.name == keeper.__name__
    ]


async def test_each_reason_is_logged_once(radio, caplog):
    caplog.set_level(logging.INFO)
    radio.fails = TimeoutError("no answer")
    radio.advertises = True
    await radio.pass_time(300)
    [(level, words)] = said(caplog)
    assert level == "WARNING"
    assert "TimeoutError: no answer" in words
    radio.fails = OSError("no slot")
    await radio.pass_time(300)
    assert len(said(caplog)) == 2
    radio.fails = None
    await radio.pass_time(100)
    radio.fails = OSError("no slot")
    radio.lost()
    await radio.pass_time(100)
    assert len(said(caplog)) == 3  # there was a link in between


@pytest.mark.parametrize(("misconfigured", "level"), [(False, "INFO"), (True, "WARNING")])
async def test_that_nothing_can_be_tried_is_said_when_it_lasts(radio, caplog, misconfigured, level):
    caplog.set_level(logging.INFO)
    radio.why.misconfigured = misconfigured
    await radio.pass_time(int(keeper.SAY_AFTER) - 1)  # a proxy needs a while after a start
    assert said(caplog) == []
    await radio.pass_time(600)
    [(logged, words)] = said(caplog)
    assert (logged, words) == (level, "nothing hears it. It is connected to when that changes")
    radio.why = None  # it has been heard in the same moment
    await radio.pass_time(600)
    assert len(said(caplog)) == 1


async def test_it_is_told_when_the_reason_for_there_being_no_link_changes(radio):
    await radio.pass_time(100)
    assert radio.changes == 1
    radio.why = SimpleNamespace(code="passive_only", misconfigured=True)
    await radio.pass_time(100)
    assert radio.changes == 2
    radio.fails = TimeoutError()
    radio.advertises = True  # something hears it that can connect
    await radio.pass_time(100)
    assert radio.changes == 3


# -- the whole entry -------------------------------------------------------------------

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


async def set_up(hass, **options) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS}, options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def device_id(hass, entry) -> str:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def act(hass, entry, action: str, **data) -> None:
    await hass.services.async_call(
        DOMAIN, action, {"device_id": device_id(hass, entry), **data}, blocking=True
    )


async def press(hass, key: str) -> None:
    entity_id = er.async_get(hass).async_get_entity_id("button", DOMAIN, f"{ADDRESS}_btn_{key}")
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    await hass.async_block_till_done()


def state_of(hass, platform: str, suffix: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ADDRESS}_{suffix}")
    return hass.states.get(entity_id).state


@pytest.fixture
def looks_all_the_time():
    with patch.object(keeper, "CHECK_SECONDS", 0):
        yield


async def pass_time(hass, clock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance(1)
        await turns()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_biscuit_that_is_not_there_yet_is_connected_to_when_it_is_heard(hass, link, clock):
    link.reachable = False
    entry = await set_up(hass)
    await pass_time(hass, clock, 120)
    assert (link.establishing, state_of(hass, "sensor", "link")) == (0, "disconnected")
    with patch.object(keeper, "SETTLE_SECONDS", SETTLE):
        link.reachable = True
        await pass_time(hass, clock, 10)
    assert state_of(hass, "sensor", "link") == "connected"
    assert link.client.writes == []  # nothing was sent to it
    link.drop()
    await hass.async_block_till_done()
    assert state_of(hass, "sensor", "link") == "disconnected"
    await pass_time(hass, clock, 10)
    assert state_of(hass, "sensor", "link") == "connected"
    assert [client.writes for client in link.clients] == [[], []]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_scan_or_an_attack_does_not_go_on_with_the_link(hass, link, clock):
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="scan_ap")
    link.drop()
    await hass.async_block_till_done()
    # A Biscuit does not say what it does, and it may well go on with that scan.
    assert state_of(hass, "sensor", "scan") == "unknown"
    await pass_time(hass, clock, 10)
    assert [client.writes for client in link.clients] == [[b"CMD:scanap:"], []]
    assert state_of(hass, "sensor", "scan") == "unknown"
    await act(hass, entry, "stop_scan")
    await hass.async_block_till_done()
    assert state_of(hass, "sensor", "scan") == "idle"


async def test_set_up_does_not_wait_for_the_biscuit(hass, link):
    link.hold = asyncio.Event()  # it never answers
    async with asyncio.timeout(5):
        entry = await set_up(hass)
    assert link.establishing == 1
    async with asyncio.timeout(5):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert link.clients == []


async def test_a_command_waits_for_the_attempt_that_is_going_on(hass, link):
    """A Biscuit takes one connection."""
    link.hold = asyncio.Event()
    entry = await set_up(hass)
    command = hass.async_create_task(act(hass, entry, "stop_scan"))
    await turns()
    await turns()
    link.hold.set()
    await command
    assert (link.establishing, len(link.clients)) == (1, 1)
    assert link.client.writes == [b"CMD:stopscan:"]


async def test_links_that_do_not_hold_are_restored_later_and_later(hass, link, clock):
    with (
        patch.object(keeper, "CHECK_SECONDS", 0),
        patch.object(keeper.random, "random", return_value=0.0),
    ):
        entry = await set_up(hass)
        took = []
        for _ in range(5):
            link.drop()
            took.append(0)
            while not entry.runtime_data.connected:
                await pass_time(hass, clock, 1)
                took[-1] += 1
    assert took == [1, 2, 4, 8, 16]


async def test_a_proxy_that_cannot_connect_is_named_in_the_log(hass, link, clock, caplog):
    link.reachable = False
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09", "passive-proxy")]
    with patch.object(keeper, "CHECK_SECONDS", 0):
        await set_up(hass)
        await pass_time(hass, clock, 40)
    [(level, words)] = said(caplog)
    assert level == "WARNING"
    assert "passive-proxy" in words
    assert "active: true" in words


@pytest.mark.usefixtures("looks_all_the_time")
async def test_when_it_is_switched_off_only_a_command_connects(hass, link, clock):
    entry = await set_up(hass, **{OPT_KEEP_CONNECTED: False})
    await pass_time(hass, clock, 100)
    assert link.establishing == 0
    await act(hass, entry, "stop_scan")
    assert link.client.writes == [b"CMD:stopscan:"]
    link.drop()
    await pass_time(hass, clock, 100)
    assert link.establishing == 1
    await act(hass, entry, "stop_scan")
    await press(hass, "release")  # which then only ends the link
    assert (link.client.closed, entry.runtime_data.released_for) == (True, 0)


@pytest.mark.usefixtures("looks_all_the_time")
async def test_release_leaves_the_biscuit_alone_for_ten_minutes(hass, link, clock):
    entry = await set_up(hass)
    conn = entry.runtime_data
    link.client.send(b"DATA:BT:Tag,11:22:33:44:55:66,-60,BLE\n")
    conn.scan.asked(by_app=True)
    conn.set_scan_state("sniffbt", "all")
    await press(hass, "release")
    assert (link.client.closed, link.client.writes) == (True, [])
    assert state_of(hass, "sensor", "link") == "pending"
    assert state_of(hass, "binary_sensor", "connectivity") == "off"  # at once
    told = device_summary(hass, entry)
    # The app's scans that take turns end with it: the next one would take it back.
    assert (told["released_for"], told["scan_told"]) == (RELEASE_SECONDS, "elsewhere")
    await pass_time(hass, clock, RELEASE_SECONDS - 10)
    assert (len(link.clients), device_summary(hass, entry)["released_for"]) == (1, 10)
    await pass_time(hass, clock, 20)
    assert (len(link.clients), device_summary(hass, entry)["released_for"]) == (2, 0)
    assert device_summary(hass, entry)["pending"] is False
    assert conn.connected is True


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_command_takes_a_released_biscuit_back(hass, link, clock):
    entry = await set_up(hass)
    await press(hass, "release")
    await press(hass, "scan_wifi")
    assert (len(link.clients), link.client.writes) == (2, [b"CMD:scanall:"])
    assert device_summary(hass, entry)["released_for"] == 0


async def test_a_release_ends_an_attempt_that_is_going_on(hass, link):
    link.hold = asyncio.Event()
    entry = await set_up(hass)
    async with asyncio.timeout(5):
        await press(hass, "release")
    link.hold.set()
    await turns()
    assert (link.clients, entry.runtime_data.connected) == ([], False)


@pytest.mark.usefixtures("looks_all_the_time")
@pytest.mark.parametrize("asked", ["start_bt_scan", "stop_scan"])
async def test_a_release_after_a_command_that_still_connects_holds(hass, link, clock, asked):
    """Whoever acts last decides, and the command was asked for first."""
    link.hold = asyncio.Event()
    entry = await set_up(hass)
    command = hass.async_create_task(act(hass, entry, asked))
    await turns()
    release = hass.async_create_task(press(hass, "release"))
    await turns()
    link.hold.set()
    await asyncio.gather(command, release)
    [client] = link.clients
    assert (len(client.writes), client.closed) == (1, True)
    assert entry.runtime_data.released_for == RELEASE_SECONDS
    await pass_time(hass, clock, RELEASE_SECONDS - 10)
    assert len(link.clients) == 1


@pytest.mark.usefixtures("looks_all_the_time")
async def test_an_automation_that_is_stopped_does_not_leave_a_release_half_done(hass, link, clock):
    entry = await set_up(hass)
    button = er.async_get(hass).async_get_entity_id("button", DOMAIN, f"{ADDRESS}_btn_release")
    press_it = {"action": "button.press", "target": {"entity_id": button}}
    assert await async_setup_component(hass, "script", {"script": {"away": {"sequence": press_it}}})
    link.hold_closing = asyncio.Event()
    await hass.services.async_call("script", "away", blocking=False)
    await turns()
    assert link.client.closed  # it is on its way
    await hass.services.async_call("script", "turn_off", {"entity_id": "script.away"}, True)
    link.hold_closing.set()
    await turns()
    await pass_time(hass, clock, 5)
    assert state_of(hass, "sensor", "link") == "pending"
    assert state_of(hass, "binary_sensor", "connectivity") == "off"
    assert entry.runtime_data.released_for == RELEASE_SECONDS - 5
    await pass_time(hass, clock, RELEASE_SECONDS)
    assert state_of(hass, "sensor", "link") == "connected"


@pytest.mark.usefixtures("looks_all_the_time")
async def test_options_saved_during_a_release_leave_one_that_looks_for_the_biscuit(hass, link):
    link.hold = asyncio.Event()
    entry = await set_up(hass)
    old = entry.runtime_data
    release = hass.async_create_task(integration.async_release(hass, entry))
    hass.config_entries.async_update_entry(entry, options={OPT_MIN_RSSI: -80})
    await release
    await hass.async_block_till_done()
    assert entry.runtime_data is not old
    names = [task.get_name() for task in asyncio.all_tasks()]
    looking = [name for name in names if name == f"{DOMAIN} link {ADDRESS}"]
    assert len(looking) == 2  # it, and its attempt
    link.hold.set()


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_stop_as_the_link_comes_up_is_written_last(hass, link):
    """What waits for the link has not gone out yet when the link is there."""
    link.hold = asyncio.Event()
    entry = await set_up(hass)
    scans = [hass.async_create_task(act(hass, entry, "start_bt_scan")) for _ in range(3)]
    await turns()
    link.hold.set()
    while not entry.runtime_data.connected:
        await asyncio.sleep(0)
    await integration.async_stop_scan(hass, entry)
    await asyncio.gather(*scans)
    assert link.client.writes == [b"CMD:sniffbt:type=all"] * 3 + [b"CMD:stopscan:"]


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_link_that_takes_no_command_is_made_anew(hass, link, clock):
    """The stack need not say that a link has ended: one that has crashed does not."""
    entry = await set_up(hass)
    link.write_error = OSError("no such object")
    with pytest.raises(HomeAssistantError, match="no such object"):
        await act(hass, entry, "stop_scan")
    assert link.client.closed is True
    await hass.async_block_till_done()
    assert state_of(hass, "sensor", "link") == "disconnected"
    link.write_error = None
    await pass_time(hass, clock, 10)
    assert state_of(hass, "sensor", "link") == "connected"
    link.drop(link.clients[0])  # and it says so after all
    assert entry.runtime_data.connected is True
    await act(hass, entry, "stop_scan")
    assert link.client.writes == [b"CMD:stopscan:"]


@pytest.mark.usefixtures("looks_all_the_time")
async def test_how_the_biscuit_is_heard_is_shown_as_it_is_now(hass, link, clock):
    def shown() -> str:
        entity_id = er.async_get(hass).async_get_entity_id(
            "binary_sensor", DOMAIN, f"{ADDRESS}_connectivity"
        )
        return hass.states.get(entity_id).attributes["reachability"]

    link.reachable = False
    link.establish_error = TimeoutError()
    await set_up(hass)
    await pass_time(hass, clock, 5)
    assert shown() == "not_seen"
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09", "passive-proxy")]
    await pass_time(hass, clock, 5)
    assert shown() == "passive_only"
    link.reachable = True
    await pass_time(hass, clock, 5)
    assert shown() == "connectable"


async def test_stopping_home_assistant_lets_go_of_the_biscuit(hass, link):
    """Bluetooth on the host goes on, and the Biscuit would stay connected to nobody."""
    entry = await set_up(hass)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert link.client.closed is True
    with pytest.raises(HomeAssistantError, match="set up anew"):
        await integration.async_stop_scan(hass, entry)
    with contextlib.suppress(Exception):
        await hass.config_entries.async_unload(entry.entry_id)
    assert len(link.clients) == 1


# -- what runs is stopped before the link is closed (ADR-0047) ---------------------------


async def _options(hass, entry) -> None:
    hass.config_entries.async_update_entry(entry, options={OPT_MIN_RSSI: -80})
    await hass.async_block_till_done()


async def _rename(hass, entry) -> None:
    hass.config_entries.async_update_entry(entry, title="Another name")
    await hass.async_block_till_done()


async def _remove(hass, entry) -> None:
    await hass.config_entries.async_remove(entry.entry_id)


async def _stop_home_assistant(hass, _entry) -> None:
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()


@pytest.mark.parametrize("close", [_options, _rename, _remove, _stop_home_assistant])
async def test_the_last_thing_a_biscuit_hears_is_the_stop(hass, link, caplog, close):
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    client = link.client
    await close(hass, entry)
    assert client.writes == [b"CMD:sniffprobe:", b"CMD:stopscan:"]
    assert client.closed is True
    assert "may still be running" not in caplog.text


async def test_nothing_is_sent_to_one_that_was_told_nothing(hass, link):
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    await act(hass, entry, "stop_scan")
    client = link.client
    await _remove(hass, entry)
    assert client.writes == [b"CMD:sniffprobe:", b"CMD:stopscan:"]


async def test_a_released_biscuit_goes_on_with_what_it_does(hass, link):
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    client = link.client
    await integration.async_release(hass, entry)
    await _remove(hass, entry)
    assert client.writes == [b"CMD:sniffprobe:"]


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_stop_that_could_not_be_delivered_goes_out_first(hass, link, clock, caplog):
    """The options are saved while the Biscuit is out of range, to switch attacks off for one."""
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    link.reachable = False
    link.drop()
    await hass.async_block_till_done()
    await _options(hass, entry)
    assert "may still be running" in caplog.text
    conn = entry.runtime_data
    assert conn.last_error == "stop_not_confirmed"
    link.reachable = True
    scan = hass.async_create_task(act(hass, entry, "start_bt_scan"))
    await pass_time(hass, clock, 10)
    await scan
    assert link.client.writes == [b"CMD:stopscan:", b"CMD:sniffbt:type=all"]
    assert conn.last_error == ""
    # Once is enough.
    link.drop()
    await pass_time(hass, clock, 10)
    assert link.client.writes == []


async def test_a_biscuit_that_does_not_confirm_the_stop_is_said_to_go_on(hass, link, caplog):
    link.answers = None
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    with patch("custom_components.the_cookie_jar.core.stops.STOP_LIMIT", 0.05):
        await _options(hass, entry)
        assert link.clients[0].writes == [b"CMD:sniffprobe:", b"CMD:stopscan:"]
        assert "may still be running" in caplog.text
        # The next link tries again, and says so when that is not confirmed either.
        async with asyncio.timeout(5):
            while len(link.clients) == 1 or not entry.runtime_data.last_error:
                await asyncio.sleep(0.01)
        assert link.client.writes == [b"CMD:stopscan:"]
        assert entry.runtime_data.last_error == "stop_not_confirmed"
        await _remove(hass, entry)


@pytest.mark.usefixtures("looks_all_the_time")
async def test_a_stop_from_before_does_not_end_a_scan_started_since(hass, link, clock):
    """The first link did not confirm it, and by then somebody has stopped it themselves."""
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    link.answers, answers = None, link.answers
    with patch("custom_components.the_cookie_jar.core.stops.STOP_LIMIT", 0.05):
        await _options(hass, entry)
        conn = entry.runtime_data
        async with asyncio.timeout(5):
            while len(link.clients) == 1 or not conn.last_error:
                await asyncio.sleep(0.01)
    assert link.client.writes == [b"CMD:stopscan:"]
    link.answers = answers
    await act(hass, entry, "stop_scan")
    await act(hass, entry, "start_bt_scan")
    link.drop()
    await pass_time(hass, clock, 10)
    assert len(link.clients) == 3
    assert link.client.writes == []


async def test_the_biscuit_is_let_go_of_when_the_wait_is_called_off(hass, link):
    entry = await set_up(hass)
    await act(hass, entry, "run_command", key="sniff_probe")
    link.answers = None
    letting_go = hass.async_create_task(entry.runtime_data.async_disconnect())
    async with asyncio.timeout(5):
        while b"CMD:stopscan:" not in link.client.writes:
            await asyncio.sleep(0)
    letting_go.cancel()
    await asyncio.wait({letting_go})
    assert link.client.closed is True


async def test_a_stop_is_not_overtaken_by_what_it_is_to_stop(hass, link):
    entry = await set_up(hass)
    client = link.client
    link.hold_writing = asyncio.Event()
    conn = entry.runtime_data
    scan = hass.async_create_task(conn.async_send("CMD:sniffprobe:"))
    late = hass.async_create_task(conn.async_send("CMD:scanap:"))
    await asyncio.sleep(0)
    letting_go = hass.async_create_task(conn.async_disconnect())
    for _ in range(5):
        await asyncio.sleep(0)
    link.hold_writing.set()
    await asyncio.wait({scan, late, letting_go})
    assert client.writes == [b"CMD:sniffprobe:", b"CMD:stopscan:"]
    assert client.closed is True and not conn.stops
    assert isinstance(late.exception(), RuntimeError)


@pytest.mark.usefixtures("looks_all_the_time")
async def test_what_it_says_about_itself_is_read_when_it_is_back(hass, link, clock):
    entry = await set_up(hass)
    assert device_summary(hass, entry)["health"] == {}  # it says nothing here
    link.readable[STATUS_CHAR] = b'{"uptime": 61, "sd": true}'
    await press(hass, "release")
    assert device_summary(hass, entry)["pending"] is True
    await pass_time(hass, clock, RELEASE_SECONDS + 10)
    assert device_summary(hass, entry)["health"] == {"uptime": "61", "sd": "yes"}
    # It is for the app's page: no entity has it.
    assert not any("uptime" in str(state.as_dict()) for state in hass.states.async_all())
    assert link.client.writes == []  # nothing is sent to it for that
