"""When the bridge goes back to a Biscuit, and when it does not (``link.py``).

The clock is the test's own, so ten minutes pass at once. That a real link that
ends gets this far is shown in ``ble_peer/test_transport.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from functools import wraps

import pytest

from biscuit_bridge.ble_transport import DEVICE_NOT_FOUND, NO_ADAPTER, BluetoothError
from biscuit_bridge.link import (
    LONGEST_PAUSE,
    RELEASE_SECONDS,
    SOUND_AFTER,
    LinkKeeper,
    LinkState,
    RememberedLink,
)

ADDRESS = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"


class Clock:
    """Time that passes only when the test says so."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.pauses: list[float] = []
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        woken: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, woken))
        await woken

    async def advance(self, seconds: float) -> None:
        """Let time pass, waking each sleeper at its own moment."""
        end = self.now + seconds
        await settle()
        while due := [s for s in self._sleepers if not s[1].done() and s[0] <= end]:
            at, woken = min(due, key=lambda s: s[0])
            self.now = max(self.now, at)
            woken.set_result(None)
            await settle()
        self.now = end


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


class Bench:
    """A keeper, a Biscuit that is there or not, and what was seen of both."""

    def __init__(self, path: str = "", *, restore: bool = True, chance: float = 0.0) -> None:
        self.clock = Clock()
        self.path = path
        self.away: BluetoothError | None = None
        self.hold: asyncio.Event | None = None  # an attempt waits for it
        self.attempts: list[tuple[float, str]] = []
        self.let_go = 0
        self.states: list[str] = []
        self.keeper = LinkKeeper(
            self._connect,
            lambda: self.states.append(self.keeper.state.value),
            remembered=RememberedLink(path),
            restore=restore,
            clock=self.clock,
            sleep=self.clock.sleep,
            chance=lambda: chance,
        )

    async def _connect(self, address: str) -> None:
        self.attempts.append((self.clock.now, address))
        if self.hold is not None:
            try:
                await self.hold.wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0)  # letting go takes a moment
                self.let_go += 1
                raise
        if self.away is not None:
            raise self.away
        self.keeper.up(address)


def on_the_bench(**options):
    def decorate(test):
        @wraps(test)
        def run(tmp_path):
            async def body() -> None:
                bench = Bench(str(tmp_path / "link.json"), **options)
                running = asyncio.create_task(bench.keeper.run())
                try:
                    await test(bench)
                finally:
                    running.cancel()
                    await asyncio.wait({running})
                    await settle()
                    assert asyncio.all_tasks() == {asyncio.current_task()}

            asyncio.run(body())

        del run.__wrapped__  # or pytest asks for a fixture called "bench"
        return run

    return decorate


def not_in_range() -> BluetoothError:
    return BluetoothError(DEVICE_NOT_FOUND, "not in range")


# -- losing it -----------------------------------------------------------------------


@on_the_bench()
async def test_a_lost_link_is_restored_after_a_second(bench):
    bench.keeper.up(ADDRESS)
    bench.keeper.lost()
    assert bench.keeper.state is LinkState.RECONNECTING  # at once, not after an attempt
    await bench.clock.advance(0.9)
    assert bench.attempts == []
    await bench.clock.advance(0.1)
    assert bench.attempts == [(1001.0, ADDRESS)]
    assert bench.states == ["connected", "reconnecting", "connected"]


@on_the_bench()
async def test_the_pauses_grow_to_a_minute_and_no_further(bench):
    bench.keeper.up(ADDRESS)
    bench.away = not_in_range()
    bench.keeper.lost()
    await bench.clock.advance(600)
    assert bench.clock.pauses[:9] == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    assert set(bench.clock.pauses[6:]) == {LONGEST_PAUSE}
    # It comes back: the link stands within one pause.
    bench.away = None
    await bench.clock.advance(LONGEST_PAUSE)
    assert bench.keeper.state is LinkState.CONNECTED
    assert bench.states == ["connected", "reconnecting", "connected"]


@on_the_bench(chance=1.0)
async def test_the_pauses_are_shortened_by_chance(bench):
    bench.keeper.up(ADDRESS)
    bench.away = not_in_range()
    bench.keeper.lost()
    await bench.clock.advance(300)
    assert bench.clock.pauses[:7] == [0.75, 1.5, 3, 6, 12, 24, 45]


@on_the_bench()
async def test_a_link_that_keeps_ending_is_asked_for_less_and_less_often(bench):
    """A Biscuit that takes the link and drops it must not be hammered."""
    bench.keeper.up(ADDRESS)
    for _ in range(4):
        bench.keeper.lost()
        await bench.clock.advance(LONGEST_PAUSE / 4)
        assert bench.keeper.state is LinkState.CONNECTED
    assert bench.clock.pauses == [1, 2, 4, 8]
    await bench.clock.advance(SOUND_AFTER)
    bench.keeper.lost()
    await settle()
    assert bench.clock.pauses[-1] == 1  # it was sound in between


def test_a_failure_is_logged_once_for_each_cause(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.link")

    @on_the_bench()
    async def scenario(bench):
        bench.keeper.up(ADDRESS)
        bench.away = not_in_range()
        bench.keeper.lost()
        await bench.clock.advance(600)
        bench.away = BluetoothError(NO_ADAPTER, "none")
        await bench.clock.advance(600)
        bench.away = None
        await bench.clock.advance(60)

    scenario(tmp_path)
    assert [r.getMessage().split(";")[0] for r in caplog.records] == [
        "the link to the Biscuit was lost",
        "the Biscuit cannot be reached (device_not_found: not in range)",
        "the Biscuit cannot be reached (no_bluetooth_adapter: none)",
        "the link to the Biscuit is restored",
    ]


# -- what the operator wants comes first --------------------------------------------------


@on_the_bench()
async def test_a_link_the_operator_ended_is_not_restored(bench):
    bench.keeper.up(ADDRESS)
    await bench.keeper.leave()
    await bench.clock.advance(3600)
    assert bench.attempts == [] and bench.keeper.state is LinkState.DISCONNECTED
    assert bench.keeper.address == ""


@pytest.mark.parametrize("during", ["a pause", "an attempt"])
def test_a_disconnect_ends_the_attempts(tmp_path, during):
    @on_the_bench()
    async def scenario(bench):
        bench.hold = asyncio.Event()
        bench.keeper.up(ADDRESS)
        bench.keeper.lost()
        await bench.clock.advance(1 if during == "an attempt" else 0.5)
        await bench.keeper.leave()
        # The radio is free again when it returns, not some time later.
        assert bench.let_go == len(bench.attempts) == (during == "an attempt")
        bench.hold.set()
        await bench.clock.advance(3600)
        assert bench.keeper.state is LinkState.DISCONNECTED
        assert len(bench.attempts) == bench.let_go
        # And it can be wanted again.
        bench.keeper.up(OTHER)
        bench.keeper.lost()
        await bench.clock.advance(1)
        assert bench.attempts[-1][1] == OTHER

    scenario(tmp_path)


@on_the_bench()
async def test_a_released_biscuit_is_taken_back_after_ten_minutes(bench):
    bench.keeper.up(ADDRESS)
    await bench.keeper.release(ADDRESS)
    assert bench.keeper.released_for == RELEASE_SECONDS == 600
    await bench.clock.advance(599)
    assert bench.attempts == [] and bench.keeper.released_for == 1
    await bench.clock.advance(1)
    assert bench.attempts == [(1600.0, ADDRESS)]
    assert bench.states == ["connected", "pending", "connected"]
    assert bench.keeper.released_for == 0


@on_the_bench()
async def test_it_is_pending_until_it_is_back_however_long_that_takes(bench):
    bench.keeper.up(ADDRESS)
    await bench.keeper.release(ADDRESS)
    bench.away = BluetoothError(DEVICE_NOT_FOUND, "")
    await bench.clock.advance(RELEASE_SECONDS + 300)
    assert len(bench.attempts) > 3
    assert (bench.keeper.state, bench.keeper.released_for) == (LinkState.PENDING, 0)
    bench.away = None
    await bench.clock.advance(LONGEST_PAUSE)
    assert bench.states == ["connected", "pending", "connected"]


@on_the_bench()
async def test_one_that_was_taken_is_connected_as_soon_as_it_is_found_again(bench):
    bench.keeper.searched([])  # nothing is released yet
    bench.keeper.up(ADDRESS)
    await bench.keeper.release(ADDRESS)
    # Nobody has taken it yet, and a single search can miss one that is there.
    for found in ([ADDRESS], [OTHER], [ADDRESS.lower()], [], [ADDRESS]):
        await bench.clock.advance(30)
        bench.keeper.searched(found)
    await bench.clock.advance(0)
    assert bench.attempts == []
    bench.keeper.searched([OTHER])
    bench.keeper.searched([])
    await bench.clock.advance(60)
    assert bench.attempts == []
    bench.keeper.searched([OTHER, ADDRESS])
    await bench.clock.advance(0)
    assert bench.attempts == [(1210.0, ADDRESS)]
    assert bench.states == ["connected", "pending", "connected"]
    # What was seen then says nothing about the next release.
    await bench.keeper.release(ADDRESS)
    bench.keeper.searched([ADDRESS])
    await bench.clock.advance(RELEASE_SECONDS - 1)
    assert len(bench.attempts) == 1


@on_the_bench()
async def test_a_disconnect_ends_a_release(bench):
    bench.keeper.up(ADDRESS)
    await bench.keeper.release(ADDRESS)
    await bench.keeper.leave()
    await bench.clock.advance(3600)
    assert bench.attempts == []


@on_the_bench(restore=False)
async def test_with_the_setting_off_a_lost_link_stays_lost(bench):
    bench.keeper.up(ADDRESS)
    bench.keeper.lost()
    await bench.clock.advance(3600)
    assert bench.attempts == [] and bench.keeper.state is LinkState.DISCONNECTED
    assert bench.keeper.address == ""
    assert RememberedLink(bench.path).load() == ""


# -- faults ---------------------------------------------------------------------------------


def test_a_fault_in_an_attempt_is_not_hidden(tmp_path):
    """It ends the loop, which ``loops.Loops`` reports and starts again."""

    async def scenario():
        bench = Bench()
        bench.keeper.up(ADDRESS)
        bench.away = ZeroDivisionError()
        bench.keeper.lost()
        running = asyncio.create_task(bench.keeper.run())
        await bench.clock.advance(1)
        with pytest.raises(ZeroDivisionError):
            await running
        bench.away = None
        running = asyncio.create_task(bench.keeper.run())
        await bench.clock.advance(2)
        assert bench.keeper.state is LinkState.CONNECTED
        running.cancel()

    asyncio.run(scenario())


@on_the_bench()
async def test_an_attempt_that_is_cancelled_from_inside_is_repeated(bench):
    """bleak passes such a cancellation on when something it waited for was cancelled."""
    bench.keeper.up(ADDRESS)
    bench.away = asyncio.CancelledError()
    bench.keeper.lost()
    await bench.clock.advance(7)
    assert [at - 1000 for at, _ in bench.attempts] == [1, 3, 7]


# -- after a restart ----------------------------------------------------------------------------


@pytest.mark.parametrize("last", ["up", "lost", "release"])
def test_a_restart_goes_back_to_the_biscuit_that_was_wanted(tmp_path, last):
    @on_the_bench()
    async def before(bench):
        bench.keeper.up(ADDRESS)
        if last == "lost":
            bench.keeper.lost()
        elif last == "release":
            await bench.keeper.release(ADDRESS)

    @on_the_bench()
    async def after(bench):
        bench.keeper.start()
        assert bench.keeper.state is LinkState.RECONNECTING
        await bench.clock.advance(0)
        assert bench.attempts == [(1000.0, ADDRESS)]

    before(tmp_path)
    after(tmp_path)


def test_a_restart_does_not_go_back_after_a_disconnect(tmp_path):
    @on_the_bench()
    async def before(bench):
        bench.keeper.up(ADDRESS)
        await bench.keeper.leave()

    @on_the_bench()
    async def after(bench):
        bench.keeper.start()
        await bench.clock.advance(60)
        assert bench.attempts == [] and bench.keeper.state is LinkState.DISCONNECTED
        # An address in the configuration is asked for all the same.
        bench.keeper.start(OTHER)
        await bench.clock.advance(0)
        assert bench.attempts == [(1060.0, OTHER)]

    before(tmp_path)
    after(tmp_path)


def test_with_the_setting_off_a_restart_goes_back_to_nothing(tmp_path):
    (tmp_path / "link.json").write_text(json.dumps({"address": ADDRESS}))

    @on_the_bench(restore=False)
    async def scenario(bench):
        bench.keeper.start()
        assert bench.keeper.state is LinkState.DISCONNECTED

    scenario(tmp_path)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"{}",
        b'{"address": 5}',
        b'{"address": "CMD:x"}',
        b"\xff",
    ],
)
def test_a_damaged_file_means_no_biscuit_and_says_so(tmp_path, caplog, content):
    path = tmp_path / "link.json"
    path.write_bytes(content)
    remembered = RememberedLink(str(path))
    assert remembered.load() == ""
    assert len(caplog.records) == 1
    remembered.save(ADDRESS)
    assert remembered.load() == ADDRESS
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_file_that_cannot_be_written_does_not_stop_the_link(tmp_path, caplog):
    (tmp_path / "file").write_text("")
    remembered = RememberedLink(str(tmp_path / "file" / "link.json"))
    remembered.save(ADDRESS)
    assert "cannot be written" in caplog.text


def test_nothing_is_kept_without_a_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    remembered = RememberedLink("")
    remembered.save(ADDRESS)
    assert remembered.load() == "" and not list(tmp_path.iterdir())
