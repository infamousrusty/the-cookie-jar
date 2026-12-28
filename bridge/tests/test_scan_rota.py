"""Scans that take turns on a Biscuit (``scan_rota``).

A fake line stands in for the way to the Biscuit. It notes every scan it is
given, and can hold one up, fail it, or find the Biscuit doing something else.
A turn lasts a hundredth of a second here and nothing rests on that: a test
waits for what must happen, and gives the turns time for several more where
nothing may.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from typing import ClassVar

import pytest
from on_record import on_record

pytest.importorskip("aiohttp")
from test_ha_devices import DEVICE_ID, biscuit
from test_ha_devices import run as with_home_assistant

from biscuit_bridge import runner as runner_module
from biscuit_bridge import scan_rota
from biscuit_bridge.audit import INTERFACE, Caller
from biscuit_bridge.capture import CaptureError
from biscuit_bridge.catalogue import ATTACK, INDEX, MANAGING
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.runner import LINK_LOST, OVER_MQTT, Runner
from biscuit_bridge.scan_rota import (
    ENDED_FOR_SECONDS,
    PATIENCE_SECONDS,
    HomeAssistantLine,
    LocalLine,
    ScanError,
    ScanRota,
)
from biscuit_bridge.scan_state import ELSEWHERE, NOTHING_TOLD, REJECTED, ScanState
from biscuit_bridge.scans import SCANS, turns

TURN = 0.01
LONG = 60  # a turn that does not end within a test
# Three topics that no one scan hears together, and their scans in turn.
THREE = ["probes", "disconnects", "frames"]
KEYS = ["sniff_probe", "sniff_deauth", "packetcount"]
SOMEBODY = Caller(INTERFACE, "0123456789abcdef" * 2)

UNREACHABLE = ScanError("biscuit_unreachable")
AWAY = ScanError("ha_unavailable")
REFUSED = ScanError("command_refused", "unknown_param")


class FakeLine:
    """The way to one Biscuit. ``outcomes`` says how each send ends; ``None`` is well."""

    def __init__(
        self,
        *outcomes: Exception | None,
        hold_at: int | None = None,
        stay_at: int | None = None,
    ) -> None:
        self.log: list[str] = []  # every scan asked for, failed ones too
        self.state: str | None = "idle"  # None: it cannot be told
        self.away: ScanError | None = None  # nobody can be asked: why
        self.rejects: set[str] = set()  # scans it answers with an error
        self._outcomes = list(outcomes)
        # The send with this number waits until ``release`` is set.
        self._hold_at = hold_at
        self.holding, self.release = asyncio.Event(), asyncio.Event()
        # The turn with this number never ends: the question that ends it is not answered.
        self._stay_at = stay_at
        self.staying = asyncio.Event()

    async def send(self, scan) -> None:
        self.log.append(scan.key)
        if len(self.log) == self._hold_at:
            self.holding.set()
            await self.release.wait()
        outcome = self._outcomes.pop(0) if self._outcomes else None
        if outcome is not None:
            raise outcome
        if self.state is not None:
            self.state = REJECTED if scan.key in self.rejects else scan.key

    async def told(self) -> str | None:
        if len(self.log) == self._stay_at:
            self.staying.set()
            await asyncio.Event().wait()
        if self.away is not None:
            raise self.away
        return self.state


def others() -> set[asyncio.Task]:
    return asyncio.all_tasks() - {asyncio.current_task()}


async def until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.001)


async def time_for_turns() -> None:
    await asyncio.sleep(4 * TURN)


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def run(scenario, **options) -> None:
    """Hand ``scenario`` a rota; whatever it did with it, no task may stay behind."""

    async def main():
        rota = ScanRota(**options)
        try:
            async with asyncio.timeout(5):
                await scenario(rota)
        finally:
            async with asyncio.timeout(5):
                await rota.aclose()
        await settle()
        assert others() == set()

    asyncio.run(main())


# -- starting ---------------------------------------------------------------------


def test_one_scan_starts_at_once_and_has_no_turns():
    async def scenario(rota):
        line = FakeLine()
        status = await rota.start("b", line, ["networks"], TURN)
        assert line.log == ["scan_ap"]
        assert (status["turns"], status["left"]) == ([["networks"]], None)
        assert others() == set()
        await time_for_turns()
        assert line.log == ["scan_ap"]
        assert rota.status("b") == status

    run(scenario)


def test_several_scans_take_turns_in_order_and_start_again_from_the_first():
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        assert line.log == KEYS[:1]  # the first has been started, and only that
        await until(lambda: len(line.log) >= 7)
        assert line.log[:7] == (KEYS * 3)[:7]

    run(scenario)


def test_what_is_said_about_the_turns():
    now = [1000.0]

    async def scenario(rota):
        assert rota.status("b") is None
        # In the order of the catalogue whatever the order asked for, and
        # without what a scan hears beside it.
        first = await rota.start("b", FakeLine(), ["frames", "bluetooth", "networks"], LONG)
        assert first == {
            "chosen": ["networks", "frames", "bluetooth"],
            "turns": [["networks", "bluetooth"], ["frames"]],
            "now": 0,
            "next": 1,
            "seconds": LONG,
            "left": 60,
            "waiting": "",
            "refused": [],
            "ended": "",
            "ended_age": None,
        }
        now[0] += 20
        assert rota.status("b") == {**first, "left": 40}
        now[0] += 100  # a change of turn that is late is not a negative time
        assert rota.status("b") == {**first, "left": 0}
        assert rota.status("another") is None

        line = FakeLine(stay_at=2)
        await rota.start("b", line, THREE, LONG)
        now[0] += LONG
        await line.staying.wait()
        assert rota.status("b")["now"] == 1

    run(scenario, clock=lambda: now[0], answer_seconds=TURN)


@pytest.mark.parametrize("topics", [[], ["networks", "atk_rickroll"]])
def test_a_choice_that_is_not_known_changes_nothing(topics):
    async def scenario(rota):
        earlier, line = FakeLine(), FakeLine()
        before = await rota.start("b", earlier, THREE, LONG)
        with pytest.raises(ValueError):
            await rota.start("b", line, topics, TURN)
        assert line.log == []
        assert rota.status("b")["chosen"] == before["chosen"]

    run(scenario)


def test_a_new_choice_takes_the_place_of_the_one_before():
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) >= 2)
        await rota.start("b", line, ["networks"], TURN)
        assert rota.status("b")["chosen"] == ["networks"]
        await time_for_turns()
        assert line.log[-1] == "scan_ap"

    run(scenario)


async def _whether_they_go_on(rota, line) -> bool:
    """Whether the turns on ``line`` go on; if not, that nothing more is sent."""
    if rota.status("b") is None:
        sent = len(line.log)
        await time_for_turns()
        assert len(line.log) == sent
        return False
    sent = len(line.log)
    await until(lambda: len(line.log) >= sent + 3)
    assert rota.status("b")["chosen"] == THREE
    return True


@pytest.mark.parametrize(
    ("outcome", "go_on"),
    [
        (REFUSED, True),
        (ScanError("bad_request"), True),
        (ScanError("integration_missing"), False),
        (UNREACHABLE, False),
        (ScanError("ha_unavailable"), False),
        (RuntimeError("odd"), False),
    ],
)
def test_a_first_scan_that_fails_leaves_earlier_turns_only_when_it_was_refused(outcome, go_on):
    async def scenario(rota):
        earlier = FakeLine()
        await rota.start("b", earlier, THREE, TURN)
        with pytest.raises(type(outcome)) as raised:
            await rota.start("b", FakeLine(outcome), ["networks"], TURN)
        assert raised.value is outcome
        assert await _whether_they_go_on(rota, earlier) is go_on

    run(scenario)


# -- a command that is not a turn ---------------------------------------------------


def test_no_turn_starts_from_a_command_on_its_way_to_the_end_of_the_turns():
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        async with rota.handover("b"):
            before = list(line.log)
            await time_for_turns()  # several are due, and wait
            assert line.log == before
            line.log.append("stop")
        assert rota.status("b") is None
        await time_for_turns()
        assert line.log == [*before, "stop"]

    run(scenario)


@pytest.mark.parametrize(
    ("failure", "go_on"),
    [
        (HaDevicesError("command_refused", "terms_not_accepted"), True),
        (HaDevicesError("bad_request", "key"), True),
        (HaDevicesError("capture_busy"), True),
        (HaDevicesError("integration_outdated"), True),
        (HaDevicesError("app_outdated"), True),
        (CaptureError("already_running"), True),
        # Not sent either: Home Assistant is starting. The turns would go on by
        # themselves once it is there, after the Stop that was pressed before.
        (HaDevicesError("integration_missing"), False),
        (HaDevicesError("ha_device_not_found"), False),
        (HaDevicesError("ha_unauthorized"), False),
        # These may have gone out, whatever became of the answer.
        (HaDevicesError("biscuit_unreachable"), False),
        (HaDevicesError("ha_unavailable"), False),
        (RuntimeError("odd"), False),
        (asyncio.CancelledError(), False),
    ],
)
def test_a_command_that_fails_ends_the_turns_unless_it_was_refused(failure, go_on):
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        with pytest.raises(type(failure)):
            async with rota.handover("b"):
                raise failure
        assert await _whether_they_go_on(rota, line) is go_on

    run(scenario)


def test_a_stop_sent_while_a_turn_is_being_started_is_the_last_thing_the_biscuit_gets():
    async def scenario(rota):
        line = FakeLine(hold_at=2)
        await rota.start("b", line, THREE, TURN)
        await line.holding.wait()

        async def stop():
            async with rota.handover("b"):
                line.log.append("stop")

        stopping = asyncio.create_task(stop())
        await settle()
        assert "stop" not in line.log  # it would be overtaken by the scan
        line.release.set()
        await stopping
        await time_for_turns()
        assert line.log == [*KEYS[:2], "stop"]
        assert rota.status("b") is None

    run(scenario)


def test_a_stop_that_waits_for_nothing_ends_the_turn_that_is_being_started():
    """Behind Home Assistant that turn arrives first: it carries out what it gets in order."""

    async def scenario(rota):
        line = FakeLine(hold_at=2)
        await rota.start("b", line, THREE, TURN)
        await line.holding.wait()
        async with rota.halt("b"):
            line.log.append("stop")
        assert rota.status("b") is None
        await time_for_turns()
        assert line.log == [*KEYS[:2], "stop"]

    run(scenario)


def test_a_stop_during_the_first_scan_leaves_no_turns_behind():
    async def scenario(rota):
        line = FakeLine(hold_at=1)
        starting = asyncio.create_task(rota.start("b", line, THREE, TURN))
        await line.holding.wait()
        async with rota.halt("b"):
            line.log.append("stop")
        line.release.set()
        with pytest.raises(ScanError) as stopped:
            await starting
        assert stopped.value.code == "stopped_meanwhile"
        assert rota.status("b") is None
        await time_for_turns()
        assert line.log == [KEYS[0], "stop"]
        # The next choice is a new one.
        await rota.start("b", FakeLine(), THREE, LONG)
        assert rota.status("b")["ended"] == ""

    run(scenario)


@pytest.mark.parametrize("arrives", [True, False])
def test_the_turns_end_whether_or_not_the_stop_arrives(arrives):
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        with nullcontext() if arrives else pytest.raises(ScanError):
            async with rota.halt("b"):
                if not arrives:
                    raise AWAY
        assert await _whether_they_go_on(rota, line) is False

    run(scenario)


def test_a_stop_calls_off_what_was_asked_for_before_it_only():
    async def scenario(rota):
        before, elsewhere = rota.objection("b"), rota.objection("another")
        assert before() == ""
        async with rota.halt("b"):
            assert before() == "stopped_meanwhile"
        assert (before(), elsewhere()) == ("stopped_meanwhile", "")
        assert rota.objection("b")() == ""

    run(scenario)


def test_after_a_stop_nothing_more_is_stopped_for_a_handover():
    async def scenario(rota):
        stopped = []

        async def stop():
            stopped.append(True)

        async with rota.handover("b"):
            pass
        later = rota.stopper("b", stop)
        async with rota.halt("b"):
            pass
        await later()
        assert stopped == []

    run(scenario)


def test_a_start_that_was_given_up_on_may_have_gone_out():
    async def scenario(rota):
        earlier, line = FakeLine(), FakeLine(hold_at=1)
        await rota.start("b", earlier, THREE, TURN)
        starting = asyncio.create_task(rota.start("b", line, ["networks"], TURN))
        await line.holding.wait()
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
        assert await _whether_they_go_on(rota, earlier) is False

    run(scenario)


def test_two_biscuits_do_not_wait_for_one_another():
    async def scenario(rota):
        stuck, line = FakeLine(hold_at=1), FakeLine()
        starting = asyncio.create_task(rota.start("a", stuck, THREE, TURN))
        await stuck.holding.wait()
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) >= 3)
        async with rota.handover("b"):
            pass
        assert not starting.done()
        stuck.release.set()
        await starting
        assert rota.status("a")["chosen"] == THREE  # the command was not for this one

    run(scenario)


# -- when somebody else uses the Biscuit ----------------------------------------------


def test_a_biscuit_that_runs_something_else_at_a_change_of_turn_is_left_to_it():
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        line.state = "idle"
        await until(lambda: rota.status("b")["ended"])
        await settle()
        assert others() == set()
        assert line.log == KEYS[:1]
        assert rota.status("b")["ended"] == "taken_over"
        assert rota.status("b")["chosen"] == THREE  # so that it can be started again

    run(scenario)


def test_turns_go_on_while_it_cannot_be_told_what_the_biscuit_runs():
    async def scenario(rota):
        line = FakeLine()
        line.state = None
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) >= 4)
        assert rota.status("b")["ended"] == ""

    run(scenario)


@pytest.mark.parametrize(
    ("last", "why"),
    [
        ("idle", "taken_over"),
        (ELSEWHERE, "taken_over"),
        (NOTHING_TOLD, "restarted"),  # Home Assistant, which has forgotten what it was
    ],
)
def test_an_answer_that_shows_another_command_ends_the_turns(last, why):
    async def scenario(rota):
        await rota.start("b", FakeLine(), THREE, LONG)
        # That it is out of reach says nothing, nor that it rejected the app's own scan.
        for told, ended in ((KEYS[0], ""), (None, ""), (REJECTED, ""), (last, why)):
            assert rota.running() == ["b"]
            rota.saw("b", rota.mark("b"), told)
            assert rota.status("b")["ended"] == ended
        assert rota.running() == []
        await settle()
        assert others() == set()

    run(scenario)


def test_an_answer_from_before_or_during_a_change_of_turn_is_no_takeover():
    async def scenario(rota):
        line = FakeLine(hold_at=2, stay_at=2)
        await rota.start("b", line, THREE, TURN)
        before = rota.mark("b")
        await line.holding.wait()
        during = rota.mark("b")
        for mark in (before, during):
            rota.saw("b", mark, KEYS[1])
        assert rota.status("b")["ended"] == ""

        line.release.set()
        await line.staying.wait()
        for mark in (before, during):
            rota.saw("b", mark, KEYS[0])
        assert rota.status("b")["ended"] == ""

        # The same answer, asked for now, is one.
        rota.saw("b", rota.mark("b"), KEYS[0])
        assert rota.status("b")["ended"] == "taken_over"

    run(scenario)


@pytest.mark.parametrize("now", ["idle", "scan_all", NOTHING_TOLD, REJECTED])
def test_for_a_single_scan_only_the_choice_is_forgotten(now):
    async def scenario(rota):
        await rota.start("b", FakeLine(), ["networks"], LONG)
        for running in ("scan_ap", None):
            rota.saw("b", rota.mark("b"), running)
            assert rota.status("b")["chosen"] == ["networks"]
        rota.saw("b", rota.mark("b"), now)
        assert rota.status("b") is None

    run(scenario)


# -- turns that cannot be started -------------------------------------------------------


@pytest.mark.parametrize("miss", [REFUSED, UNREACHABLE, AWAY, ScanError("integration_missing")])
@pytest.mark.parametrize(
    ("running", "ended"),
    [
        ("idle", "taken_over"),  # stopped
        ("wardrive", "taken_over"),
        (NOTHING_TOLD, "restarted"),
        (KEYS[0], ""),  # the scan before
        (REJECTED, ""),
        (None, ""),
    ],
)
def test_what_somebody_else_did_after_a_missed_turn_is_left_alone(miss, running, ended):
    async def scenario(rota):
        line = FakeLine(None, miss)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: rota.status("b")["waiting"] or rota.status("b")["refused"])
        line.state = running
        await until(lambda: rota.status("b")["ended"] or len(line.log) >= 3)
        assert rota.status("b")["ended"] == ended
        assert len(line.log) == (2 if ended else 3)

    run(scenario, retry_seconds=TURN)


def test_nothing_is_sent_to_somebody_who_cannot_be_asked_first():
    """Home Assistant is starting: it may no longer know of a Stop, and must say so first."""

    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)
        line.away = AWAY
        await until(lambda: rota.status("b")["waiting"])
        await time_for_turns()
        assert (line.log, rota.status("b")["ended"]) == (KEYS[:1], "")
        assert (rota.status("b")["waiting"], rota.status("b")["next"]) == ("ha_unavailable", 1)
        line.away, line.state = None, NOTHING_TOLD
        await until(lambda: rota.status("b")["ended"])
        assert (line.log, rota.status("b")["ended"]) == (KEYS[:1], "restarted")

    run(scenario, retry_seconds=TURN)


@pytest.mark.parametrize(("miss", "goes_on"), [(REFUSED, False), (UNREACHABLE, True)])
def test_a_scan_that_may_have_been_started_is_not_somebody_elses(miss, goes_on):
    async def scenario(rota):
        line = FakeLine(None, miss, hold_at=3)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: rota.status("b")["waiting"] or rota.status("b")["refused"])
        line.state = KEYS[1]  # the one whose start failed
        rota.saw("b", rota.mark("b"), KEYS[1])
        assert rota.status("b")["ended"] == ("" if goes_on else "taken_over")
        if goes_on:
            await line.holding.wait()  # nor at the next change of turn
        line.release.set()

    run(scenario, retry_seconds=TURN)


@pytest.mark.parametrize(
    ("running", "still"),
    [
        ("sniffbt type=findmy", True),
        ("sniffbt", True),  # an integration from before the type was told
        ("sniffbt type=flipper", False),
    ],
)
def test_the_same_scan_for_another_kind_of_device_is_another_scan(running, still):
    async def scenario(rota):
        await rota.start("b", FakeLine(), ["trackers"], LONG)
        rota.saw("b", rota.mark("b"), running)
        assert (rota.status("b") is not None) is still

        line = FakeLine(stay_at=2)
        line.state = None
        await rota.start("b", line, ["trackers", "airtag", "flipper"], TURN)
        await line.staying.wait()  # both turns are ``sniffbt``
        assert rota.status("b")["turns"] == [["trackers", "airtag"], ["flipper"]]
        rota.saw("b", rota.mark("b"), "sniffbt type=findmy")
        assert rota.status("b")["ended"] == "taken_over"

    run(scenario)


def test_a_scan_that_is_refused_is_passed_over():
    async def scenario(rota):
        line = FakeLine(None, REFUSED, stay_at=3)
        await rota.start("b", line, THREE, TURN)
        await line.staying.wait()
        assert line.log == KEYS
        status = rota.status("b")
        assert (status["now"], status["waiting"], status["ended"]) == (2, "", "")
        assert status["refused"] == [{"turn": 1, "why": "unknown_param"}]

    run(scenario, retry_seconds=0.001)


def test_what_is_refused_is_said_until_it_runs():
    """An empty list would else read as if there were none of it here."""

    async def scenario(rota):
        line = FakeLine()
        line.rejects = set(KEYS[1:])
        refused = [{"turn": turn, "why": "not_taken"} for turn in (1, 2)]
        await rota.start("b", line, THREE, 2 * TURN)
        await until(lambda: rota.status("b")["refused"] == refused)
        while len(line.log) < 9:  # in the rounds after it too, without a break
            assert rota.status("b")["refused"] == refused
            await asyncio.sleep(0)
        line.rejects = {KEYS[2]}
        await until(lambda: rota.status("b")["refused"] == refused[1:])
        assert rota.status("b")["ended"] == ""

    run(scenario, answer_seconds=0.001, retry_seconds=0.001)


def test_between_a_refusal_and_the_next_scan_nothing_has_its_turn():
    async def scenario(rota):
        await rota.start("b", FakeLine(None, REFUSED), THREE, TURN)
        await until(lambda: rota.status("b")["refused"])
        status = rota.status("b")
        assert (status["now"], status["next"], status["waiting"]) == (None, 2, "")

    run(scenario, retry_seconds=LONG)


def test_a_scan_that_the_biscuit_rejects_does_not_keep_its_turn():
    """It takes the command, and answers a moment later that it does not run it."""

    async def scenario(rota):
        line = FakeLine()
        line.rejects = {KEYS[1]}
        await rota.start("b", line, THREE, 2 * TURN)
        await until(lambda: rota.status("b")["refused"])
        assert rota.status("b")["refused"] == [{"turn": 1, "why": "not_taken"}]
        assert line.log == KEYS[:2]
        await until(lambda: len(line.log) >= 6)
        assert line.log[:6] == KEYS * 2
        assert rota.status("b")["ended"] == ""

    run(scenario, answer_seconds=0.001, retry_seconds=0.001)


def test_when_the_biscuit_rejects_every_scan_the_turns_end():
    async def scenario(rota):
        line = FakeLine()
        line.rejects = set(KEYS)
        await rota.start("b", line, THREE, LONG)
        await until(lambda: rota.status("b")["ended"])
        assert rota.status("b")["ended"] == "not_taken"
        assert line.log == KEYS

    run(scenario, answer_seconds=0.001, retry_seconds=0.001)


def test_while_nobody_answers_the_same_scan_is_tried_again():
    async def scenario(rota):
        line = FakeLine(None, AWAY, ScanError("integration_missing"), UNREACHABLE)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) >= 6)
        assert line.log[:6] == [KEYS[0], *[KEYS[1]] * 4, KEYS[2]]
        assert rota.status("b")["ended"] == ""

    run(scenario, retry_seconds=0.001)


def test_it_is_said_while_the_next_scan_is_waited_for():
    async def scenario(rota):
        line = FakeLine(None, UNREACHABLE)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) == 2)
        await settle()
        status = rota.status("b")
        assert (status["now"], status["next"]) == (0, 1)
        assert (status["waiting"], status["refused"]) == ("biscuit_unreachable", [])
        assert status["ended"] == ""

    run(scenario, retry_seconds=LONG)


@pytest.fixture
def pauses(monkeypatch):
    """Every pause of a second or more. None of them takes any time; a clock can add them up."""
    asked: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        if seconds >= 1:
            asked.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(scan_rota.asyncio, "sleep", sleep)
    return asked


def test_the_turn_after_a_miss_is_a_whole_one(pauses):
    async def scenario(rota):
        line = FakeLine(None, UNREACHABLE, None, REFUSED, stay_at=5)
        await rota.start("b", line, THREE, LONG)
        await line.staying.wait()
        # The answer is waited for and then the rest of the turn, after the
        # first scan, the one tried twice and the one after the one refused.
        assert pauses == [3, 57, 5, 3, 57, 5, 3]

    run(scenario, retry_seconds=5, clock=lambda: float(sum(pauses)))


def test_nobody_answering_ends_the_turns_after_half_an_hour(pauses):
    async def scenario(rota):
        line = FakeLine(None, *[UNREACHABLE] * 1000)
        await rota.start("b", line, THREE, LONG)
        await until(lambda: rota.status("b")["ended"])
        assert rota.status("b")["ended"] == "biscuit_unreachable"
        away = pauses[2:]
        assert away[:5] == [10, 20, 40, 60, 60] and set(away[5:]) == {60}
        assert PATIENCE_SECONDS <= sum(away) < PATIENCE_SECONDS + 60
        assert set(line.log[1:]) == {KEYS[1]}

    run(scenario, clock=lambda: float(sum(pauses)))


def test_an_outage_that_ends_does_not_count_towards_the_next(pauses):
    async def scenario(rota):
        line = FakeLine(None, *[AWAY] * 25, None, *[AWAY] * 25, stay_at=53)
        await rota.start("b", line, THREE, LONG)
        await line.staying.wait()
        assert rota.status("b")["ended"] == ""

    run(scenario, clock=lambda: float(sum(pauses)))


def test_an_outage_in_between_does_not_make_a_refused_scan_due_again():
    """What nobody answered is sent again; what was refused is passed over."""

    async def scenario(rota):
        line = FakeLine(None, UNREACHABLE, REFUSED, UNREACHABLE)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) >= 5)
        assert line.log[:5] == [KEYS[0], KEYS[1], KEYS[1], KEYS[2], KEYS[2]]
        assert rota.status("b")["ended"] == ""

    run(scenario, retry_seconds=0.001)


def test_an_outage_does_not_wipe_out_the_refusals_before_it():
    async def scenario(rota):
        line = FakeLine(None, REFUSED, UNREACHABLE, REFUSED, UNREACHABLE, REFUSED)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: rota.status("b")["ended"])
        assert rota.status("b")["ended"] == "unknown_param"
        assert len(line.log) == 6

    run(scenario, retry_seconds=0.001)


def test_without_a_connection_of_its_own_the_app_does_not_go_on_trying():
    """Nothing but the operator connects to a Biscuit on the app's own Bluetooth again."""

    async def scenario(rota):
        for why in ("link_lost", "not_connected"):
            line = FakeLine(None, ScanError("command_refused", why))
            await rota.start("b", line, THREE, TURN)
            await until(lambda: rota.status("b")["ended"])
            assert rota.status("b")["ended"] == why
            assert line.log == KEYS[:2]

    run(scenario, retry_seconds=LONG)


def test_three_refusals_in_a_row_end_the_turns_and_say_why():
    async def scenario(rota):
        other = ScanError("bad_request")
        line = FakeLine(None, other, other, REFUSED)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: rota.status("b")["ended"])
        assert rota.status("b")["ended"] == "unknown_param"  # the reason says more
        await time_for_turns()
        assert line.log == [*KEYS, KEYS[0]]

    run(scenario, retry_seconds=0.001)


def test_refusals_with_a_scan_between_them_do_not_add_up():
    async def scenario(rota):
        missed = (REFUSED, REFUSED)
        line = FakeLine(None, *missed, None, *missed, None, *missed)
        await rota.start("b", line, THREE, TURN)
        await until(lambda: len(line.log) >= 10)
        assert line.log[:10] == (KEYS * 4)[:10]
        assert rota.status("b")["ended"] == ""

    run(scenario, retry_seconds=0.001)


@pytest.mark.parametrize("fault", [RuntimeError, asyncio.CancelledError])
@pytest.mark.parametrize("where", ["send", "told"])
def test_a_fault_ends_the_turns_and_is_not_silent(where, fault, caplog):
    async def scenario(rota):
        line = FakeLine()
        await rota.start("b", line, THREE, TURN)

        async def broken(*_args):
            raise fault("odd")

        setattr(line, where, broken)
        await until(lambda: rota.status("b")["ended"])
        assert rota.status("b")["ended"] == "internal_error"

    run(scenario)
    assert any(record.exc_info for record in caplog.records)


def test_turns_end_when_the_biscuit_gets_another_name():
    async def scenario(rota):
        line = FakeLine()
        await rota.start("old", line, THREE, TURN)
        rota.renamed("old", "new")
        assert (rota.running(), rota.status("old")) == ([], None)
        status = rota.status("new")
        assert (status["chosen"], status["ended"]) == (THREE, "restarted")
        await settle()
        assert others() == set()
        count = len(line.log)
        await time_for_turns()
        assert len(line.log) == count
        # Why they ended before is kept, and so is what was asked for since.
        rota.renamed("new", "newer")
        assert rota.status("newer") == status
        await rota.start("last", FakeLine(), ["networks"], TURN)
        rota.renamed("newer", "last")
        assert (rota.status("last")["chosen"], rota.status("newer")) == (["networks"], None)
        rota.renamed("nobody", "somebody")
        assert rota.status("somebody") is None

    run(scenario)


def test_whose_turns_have_ended_is_remembered_for_as_long_as_why():
    now = [0.0]

    async def scenario(rota):
        await rota.start("goes on", FakeLine(), THREE, LONG)
        await rota.start("ended", FakeLine(), THREE, LONG)
        await rota.start("one scan", FakeLine(), ["networks"], LONG)
        rota.saw("ended", rota.mark("ended"), "idle")
        assert (rota.running(), rota.remembered()) == (["goes on"], ["goes on", "ended"])
        now[0] += ENDED_FOR_SECONDS
        assert rota.remembered() == ["goes on"]
        assert rota.status("one scan")["ended"] == ""

    run(scenario, clock=lambda: now[0])


def test_why_the_turns_ended_is_said_for_a_while_and_then_forgotten():
    now = [0.0]

    async def scenario(rota):
        await rota.start("b", FakeLine(), THREE, LONG)
        now[0] += 2 * ENDED_FOR_SECONDS  # turns that go on are not forgotten
        rota.saw("b", rota.mark("b"), "idle")
        assert rota.status("b")["ended_age"] == 0
        now[0] += ENDED_FOR_SECONDS - 1
        assert rota.status("b")["ended"] == "taken_over"
        assert rota.status("b")["ended_age"] == ENDED_FOR_SECONDS - 1
        now[0] += 1
        assert rota.status("b") is None

    run(scenario, clock=lambda: now[0])


# -- stopping what was started in a handover ----------------------------------------------


@pytest.mark.parametrize("trouble", [REFUSED, UNREACHABLE, AWAY], ids=lambda error: error.code)
def test_what_a_handover_started_is_stopped_unless_the_app_sent_something_since(trouble):
    """What did not arrive changes nothing: the Biscuit would go on scanning for good."""

    async def scenario(rota):
        stopped = []

        async def stop():
            stopped.append(True)

        async with rota.handover("b"):
            pass
        first = rota.stopper("b", stop)
        with pytest.raises(ScanError):
            await rota.start("b", FakeLine(trouble), THREE, LONG)
        with pytest.raises(ScanError):  # such as a Stop
            async with rota.handover("b"):
                raise trouble
        await rota.start("another", FakeLine(), THREE, LONG)
        await first()
        assert stopped == [True]

        async with rota.handover("b"):
            pass
        second = rota.stopper("b", stop)
        await rota.start("b", FakeLine(), THREE, LONG)
        await second()
        assert stopped == [True]
        assert rota.status("b")["ended"] == ""

        third = rota.stopper("b", stop)
        async with rota.handover("b"):
            pass
        await third()
        assert stopped == [True]

    run(scenario)


def test_a_stop_waits_for_the_scan_that_is_being_started():
    async def scenario(rota):
        stopped = []

        async def stop():
            stopped.append(True)

        stop_first = rota.stopper("b", stop)
        line = FakeLine(hold_at=1)
        starting = asyncio.create_task(rota.start("b", line, THREE, LONG))
        await line.holding.wait()
        stopping = asyncio.create_task(stop_first())
        await settle()
        line.release.set()
        await asyncio.gather(starting, stopping)
        assert stopped == []
        assert rota.status("b")["ended"] == ""

    run(scenario)


# -- the end ------------------------------------------------------------------------------


def test_closing_leaves_no_task_behind():
    async def scenario(rota):
        busy, asleep = FakeLine(hold_at=2), FakeLine()
        await rota.start("a", busy, THREE, TURN)
        await rota.start("b", asleep, THREE, LONG)
        await busy.holding.wait()
        await rota.aclose()
        assert others() == set()
        assert rota.status("a") is None and rota.status("b") is None

    run(scenario)


# -- through Home Assistant ---------------------------------------------------------------


def test_a_scan_goes_to_home_assistant_as_a_command():
    async def scenario(fake, ha, _server):
        [scan] = turns(["flipper"])
        await HomeAssistantLine(ha, DEVICE_ID).send(scan)
        [message] = fake.asked
        assert message == {
            "id": message["id"],
            "type": "the_cookie_jar/command",
            "device_id": DEVICE_ID,
            "key": "sniffbt",
            "args": "type=flipper",
            "confirm": "",
        }

    with_home_assistant(scenario)


@pytest.mark.parametrize(
    ("code", "message", "expected"),
    [
        ("command_refused", "bad_value", ("command_refused", "bad_value")),
        ("unreachable", "send_failed", ("biscuit_unreachable", "")),
        ("not_found", "unknown_device", ("ha_device_not_found", "")),
    ],
)
def test_what_home_assistant_answers_is_passed_on_as_its_code(code, message, expected):
    async def scenario(fake, ha, _server):
        fake.answers["the_cookie_jar/command"] = {
            "type": "result",
            "success": False,
            "error": {"code": code, "message": message},
        }
        with pytest.raises(ScanError) as raised:
            await HomeAssistantLine(ha, DEVICE_ID).send(SCANS[0])
        assert (raised.value.code, raised.value.reason) == expected

    with_home_assistant(scenario)


def test_what_a_biscuit_behind_home_assistant_was_told():
    async def scenario(fake, ha, _server):
        line = HomeAssistantLine(ha, DEVICE_ID)
        other = biscuit(device_id="f" * 32, name="Another", scan_told="scan_ap")
        for told in ("sniff_probe", "sniffbt type=airtag", NOTHING_TOLD, REJECTED):
            fake.devices = [other, biscuit(scan_told=told)]
            assert await line.told() == told
        # Somebody stopped it, and then it was carried away.
        fake.devices = [other, biscuit(connected=False, scan_told="idle")]
        assert await line.told() == "idle"
        # An integration from before this app names the scan it started, and
        # knows nothing once the connection is gone, as after a restart.
        fake.devices = [other, biscuit(scan_state="sniffbt", scan_told=None)]
        assert await line.told() == "sniffbt"
        fake.devices = [other, biscuit(connected=False, scan_told=None)]
        assert await line.told() == NOTHING_TOLD
        # Nobody to ask: no longer there, or no answer.
        fake.devices = [other]
        with pytest.raises(ScanError, match="ha_device_not_found"):
            await line.told()
        fake.answers["the_cookie_jar/devices"] = "not json"
        with pytest.raises(ScanError, match="ha_bad_response"):
            await line.told()

    with_home_assistant(scenario)


# -- on this app's own Bluetooth ----------------------------------------------------------


class FakeRunner:
    def __init__(self, error: str = "") -> None:
        self.error = error
        self.last_error = ""
        self.sent: list[tuple[str, str]] = []
        self.connect("02:00:00:00:00:01")

    def connect(self, address: str) -> None:
        self.connected, self.scan = address, ScanState()

    def doing(self) -> dict:
        return {"connected": bool(self.connected), "scan_told": self.scan.told or ELSEWHERE}

    async def carry_out(self, payload, _caller, *, objection) -> str:
        if against := objection():
            return against
        self.sent.append((self.connected, payload["key"]))
        self.scan.told = payload["key"]
        return self.error


@pytest.mark.parametrize(
    ("error", "problem", "expected"),
    [
        ("not_connected", "", ("command_refused", "not_connected")),
        ("not_connected", "link_lost", ("command_refused", "link_lost")),
        ("bad_value", "link_lost", ("command_refused", "bad_value")),
        # These were tried, so the Biscuit may have got them.
        ("bluetooth_failed", "bluetooth_failed", ("bluetooth_failed", "")),
        ("internal_error", "internal_error", ("internal_error", "")),
    ],
)
def test_why_a_local_scan_did_not_start(error, problem, expected):
    async def scenario():
        await LocalLine(FakeRunner()).send(SCANS[0])
        runner = FakeRunner(error)
        runner.last_error = problem
        with pytest.raises(ScanError) as raised:
            await LocalLine(runner).send(SCANS[0])
        assert (raised.value.code, raised.value.reason) == expected

    asyncio.run(scenario())


def test_a_local_scan_behind_something_stuck_is_given_up_on(monkeypatch):
    monkeypatch.setattr(scan_rota, "_LOCAL_TIMEOUT_SECONDS", 0.01)

    class Stuck(FakeRunner):
        async def carry_out(self, _payload, _caller, *, objection) -> str:
            await asyncio.Event().wait()
            return ""  # pragma: no cover - it is given up on

    with pytest.raises(ScanError) as raised:
        asyncio.run(LocalLine(Stuck()).send(SCANS[0]))
    assert raised.value.code == "connect_timeout"


def test_turns_belong_to_the_biscuit_that_was_connected_when_they_began():
    async def scenario(rota):
        runner = FakeRunner()
        line, first = LocalLine(runner), runner.connected
        await rota.start("local", line, THREE, TURN)
        await until(lambda: len(runner.sent) >= 3)
        runner.connect("02:00:00:00:00:02")  # somebody has connected to another
        assert await line.told() == ELSEWHERE
        await until(lambda: rota.status("local")["ended"])
        assert rota.status("local")["ended"] == "taken_over"
        assert {address for address, _key in runner.sent} == {first}

    run(scenario)


def test_a_local_scan_is_tried_again_only_while_the_link_holds():
    async def scenario(rota):
        runner = FakeRunner()
        await rota.start("local", LocalLine(runner), THREE, TURN)
        runner.error = "connect_timeout"
        await until(lambda: rota.status("local")["waiting"])
        due = rota.status("local")["next"]
        tried = len(runner.sent)
        await until(lambda: len(runner.sent) >= tried + 2)
        assert (rota.status("local")["next"], rota.status("local")["ended"]) == (due, "")
        assert {key for _address, key in runner.sent[tried:]} == {KEYS[due]}
        runner.error = ""  # the adapter answers again: the turns go on from there
        await until(lambda: rota.status("local")["now"] == due)
        runner.error, runner.last_error = "not_connected", LINK_LOST
        await until(lambda: rota.status("local")["ended"])
        assert rota.status("local")["ended"] == LINK_LOST
        tried = len(runner.sent)
        await settle()
        assert len(runner.sent) == tried

    run(scenario, retry_seconds=0.001)


def test_what_is_said_of_turns_is_said_of_their_biscuit_only():
    async def scenario(rota):
        first, second = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
        started = await rota.start("local", FakeLine(), THREE, LONG, whose=first)
        assert started["turns"] == [[topic] for topic in THREE]
        assert rota.status("local", first.upper())["chosen"] == THREE
        assert rota.status("local", second) is None
        await rota.start("local", FakeLine(), ["networks"], LONG, whose=second)
        assert rota.status("local", first) is None

    run(scenario)


class Publisher:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


class Connected:
    """The client of the app's own Bluetooth. ``sent`` is what the last test's took."""

    sent: ClassVar[list[str]] = []
    is_connected = True

    def __init__(self, address, *, on_line, on_lost) -> None:
        self.on_line = on_line
        self.on_lost = on_lost

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def send(self, command) -> None:
        self.sent.append(command)
        if "stop" in command:  # as a Biscuit does; without it the stop would stay owed
            self.on_line(f"RSP:{command.split(':')[1]}:OK")


@asynccontextmanager
async def connected_runner(tmp_path, monkeypatch):
    """The app's own, with its queue of commands, and a Biscuit that takes everything."""
    cfg = BridgeConfig()
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
    cfg.transport = "ble"
    monkeypatch.setattr(runner_module, "BiscuitBleClient", Connected)
    Connected.sent = []
    runner = Runner(cfg, Publisher())  # type: ignore[arg-type]
    await runner._connect("02:00:00:00:00:01")
    commands = asyncio.create_task(runner._command_loop())
    yield runner
    commands.cancel()
    await settle()


def test_the_runner_takes_every_scan_and_says_that_it_runs(tmp_path, monkeypatch):
    """Otherwise each change of turn would look as if somebody had taken the Biscuit."""

    async def scenario():
        async with connected_runner(tmp_path, monkeypatch) as runner:
            line = LocalLine(runner)
            for scan in SCANS:
                await line.send(scan)
                named = scan.key if scan.key != "sniffbt" else f"{scan.key} {scan.args}"
                assert await line.told() == named

    asyncio.run(scenario())


def test_a_turn_is_checked_and_noted_as_the_same_scan_started_by_hand(tmp_path, monkeypatch):
    """There is one way in. These three scans are not audited, so for this test they are."""
    for key in KEYS:
        monkeypatch.setitem(INDEX, key, replace(INDEX[key], kind=MANAGING))

    def noted(runner) -> list[dict]:
        return [{**entry, "ts": "", "id": ""} for entry in on_record(runner)]

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            for key in KEYS:
                assert await runner.carry_out({"command": "run", "key": key}, SOMEBODY) == ""
            by_hand = noted(runner)
            assert [(entry["event"], entry["command"]) for entry in by_hand] == [
                (event, key) for key in KEYS for event in ("attempt", "sent")
            ]
            assert {entry["user"] for entry in by_hand} == {SOMEBODY.user}
            await rota.start("local", LocalLine(runner, SOMEBODY), THREE, TURN)
            await until(lambda: len(noted(runner)) >= 2 * len(by_hand))
            assert noted(runner)[len(by_hand) :][: len(by_hand)] == by_hand
            # And what the checks refuse is refused: the turn does not go out.
            monkeypatch.setitem(INDEX, KEYS[1], replace(INDEX[KEYS[1]], kind=ATTACK))
            await until(lambda: rota.status("local")["refused"])
            assert rota.status("local")["refused"] == [{"turn": 1, "why": "terms_not_accepted"}]
            last = noted(runner)[-1]
            assert (last["event"], last["class"]) == ("refused", "attack")

    run(scenario)


@pytest.mark.parametrize("link_lost", [False, True])
def test_a_stop_over_mqtt_holds_when_the_biscuit_is_connected_to_again(
    tmp_path, monkeypatch, link_lost
):
    """An automation does that within one turn, say, while nobody has the page open."""

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            await rota.start("local", LocalLine(runner), THREE, 0.05)
            address = runner.connected
            await runner._execute({"command": "stop_scan"}, OVER_MQTT)
            if link_lost:
                runner._ble.on_lost()
            else:
                await runner._execute({"command": "disconnect"}, OVER_MQTT)
            await runner._execute({"command": "connect", "address": address}, OVER_MQTT)
            await until(lambda: rota.status("local")["ended"])
            assert rota.status("local")["ended"] == "taken_over"
            assert Connected.sent == ["CMD:sniffprobe:", "CMD:stopscan:"]

    run(scenario)


@pytest.mark.parametrize("seconds", [TURN, LONG])
@pytest.mark.parametrize("restored", [False, True])
def test_a_lost_link_ends_the_turns_also_when_the_app_has_restored_it(
    tmp_path, monkeypatch, restored, seconds
):
    """Nobody has taken over, so that is not said, and no scan is sent over the new link."""

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            address = runner.connected
            await rota.start("local", LocalLine(runner), THREE, seconds, whose=address)
            runner._ble.on_lost()
            if restored:
                await runner._open(address)
                assert runner.connected == address
            if seconds == LONG:  # somebody looks at the page before the turn is over
                rota.saw("local", rota.mark("local"), runner.doing()["scan_told"])
            await until(lambda: rota.status("local", address)["ended"])
            assert rota.status("local", address)["ended"] == LINK_LOST
            await settle()
            assert Connected.sent == ["CMD:sniffprobe:"]
            if restored:  # one press goes on with them
                await rota.start("local", LocalLine(runner), THREE, LONG)
                assert Connected.sent == ["CMD:sniffprobe:"] * 2
                # A Stop over MQTT is told from the lost link of before.
                await runner._execute(STOP, OVER_MQTT)
                assert runner.doing()["scan_told"] == "elsewhere"

    run(scenario)


@pytest.mark.parametrize("restored", [False, True])
def test_a_scan_that_waited_while_the_link_was_lost_is_not_sent(tmp_path, monkeypatch, restored):
    """The app had looked before that, so only the last check can tell."""

    async def scenario(_rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            line = LocalLine(runner)
            address = runner.connected
            runner._ble.on_lost()
            if restored:
                await runner._open(address)
            with pytest.raises(ScanError) as failed:
                await line.send(turns(["probes"])[0])
            assert (failed.value.code, failed.value.reason) == ("command_refused", LINK_LOST)
            assert Connected.sent == []

    run(scenario)


def test_a_scan_that_was_written_as_the_link_was_lost_is_not_shown_as_running(
    tmp_path, monkeypatch
):
    async def loses_the_link(client, _command) -> None:
        client.on_lost()

    async def scenario(_rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            monkeypatch.setattr(Connected, "send", loses_the_link)
            await runner._execute({"command": "run", "key": "scan_all"})
            doing = runner.doing()
            assert (doing["connected"], doing["scan_state"], doing["scan_known"]) == (
                False,
                "idle",
                False,
            )

    run(scenario)


STOP = {"command": "stop_scan"}
DISCONNECT = {"command": "disconnect"}
CONNECT = {"command": "connect", "address": "02:00:00:00:00:01"}


@pytest.mark.parametrize(
    ("commands", "searching", "ended", "stops"),
    [
        ((STOP,), False, "taken_over", 1),
        ((STOP, CONNECT), False, "taken_over", 1),
        ((STOP, DISCONNECT, CONNECT), False, "taken_over", 1),
        # Whoever closes the link stops the scan first (ADR-0047).
        ((CONNECT,), False, "taken_over", 1),
        ((DISCONNECT,), False, "not_connected", 1),
        # The connect waits for the search, and the Stop for the connect.
        ((CONNECT, STOP), True, "taken_over", 2),
    ],
)
def test_no_scan_follows_what_an_automation_did_while_the_app_was_connecting(
    tmp_path, monkeypatch, commands, searching, ended, stops
):
    """The turn changes several times while the link is being made."""

    async def slowly(_client) -> None:
        await asyncio.sleep(5 * TURN)

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            await rota.start("local", LocalLine(runner), THREE, TURN)
            monkeypatch.setattr(Connected, "connect", slowly)
            if searching:
                runner._requested_search = asyncio.create_task(asyncio.sleep(5 * TURN, ""))
            for command in commands:
                runner._queue.put_nowait((command, OVER_MQTT, None, None))
            await until(lambda: rota.status("local")["ended"])
            await asyncio.sleep(12 * TURN)
            assert rota.status("local")["ended"] == ended
            assert Connected.sent == ["CMD:sniffprobe:", *["CMD:stopscan:"] * stops]

    run(scenario)


def test_a_stop_over_mqtt_that_waits_before_the_next_scan_holds(tmp_path, monkeypatch):
    """It came after the app had looked whether somebody wanted something else."""

    class Line(LocalLine):
        looked = 0

        async def told(self) -> str | None:
            told = await super().told()
            # Asked once whether the Biscuit took the scan, and then before the next.
            self.looked += told == KEYS[1]
            if self.looked == 2:
                self._runner._queue.put_nowait((STOP, OVER_MQTT, None, None))
            return told

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            await rota.start("local", Line(runner), THREE, TURN)
            await until(lambda: rota.status("local")["ended"])
            assert rota.status("local")["ended"] == "taken_over"
            assert Connected.sent == ["CMD:sniffprobe:", "CMD:sniffdeauth:", "CMD:stopscan:"]
            # What the operator starts now is wanted after that Stop.
            await rota.start("local", LocalLine(runner), ["networks"], LONG)
            assert Connected.sent[-1].startswith("CMD:scanap:")

    run(scenario)


def test_a_scan_is_not_for_the_biscuit_that_is_just_being_connected_to(tmp_path, monkeypatch):
    """The page still shows the one before."""

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            await runner._execute({"command": "disconnect"})
            line = LocalLine(runner)
            await runner._execute({"command": "connect", "address": "02:00:00:00:00:02"})
            with pytest.raises(ScanError) as raised:
                await rota.start("local", line, THREE, LONG)
            assert (raised.value.code, raised.value.reason) == ("command_refused", "not_connected")
            assert Connected.sent == []

    run(scenario)


def test_the_same_scan_sent_over_mqtt_ends_the_turns(tmp_path, monkeypatch):
    """Whoever sent it wants that scan, and not the next one in a minute."""

    async def scenario(rota):
        async with connected_runner(tmp_path, monkeypatch) as runner:
            await rota.start("local", LocalLine(runner), THREE, 0.05)
            await runner._execute({"command": "run", "key": KEYS[0]}, OVER_MQTT)
            await until(lambda: rota.status("local")["ended"])
            assert rota.status("local")["ended"] == "taken_over"
            assert runner.scan.key == KEYS[0]

    run(scenario)
