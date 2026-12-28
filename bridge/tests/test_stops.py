"""What a Biscuit has to be told to stop before its link is let go (ADR-0047)."""

from __future__ import annotations

import asyncio

import pytest

from biscuit_bridge import stops as stops_module
from biscuit_bridge.catalogue import CATALOGUE
from biscuit_bridge.parser import RspFrame
from biscuit_bridge.stops import OwedStops

SCANS_AND_ATTACKS = (
    "scanap",
    "scansta",
    "scanall",
    "sniffbeacon",
    "sniffprobe",
    "sniffdeauth",
    "sniffpwn",
    "sniffpinescan",
    "sniffmultissid",
    "sniffpmkid",
    "packetmonitor",
    "packetcount",
    "channelanalyze",
    "attack",
    "scanping",
    "scanarp",
    "scanports",
    "scanssh",
    "scantelnet",
    "wardrive",
    "wardrive5g",
    "btwardrive",
    "flockwardrive",
    "btflockwardrive",
    "wardriveall",
    "sniffbt",
    "sniffskim",
    "flocksig",
)

# By hand, so that a new command is a decision: which stop ends it, "" for none.
THE_STOP = {
    "portalstart": "portalstop",
    "karmastart": "karmastop",
    # A stop; and what ends by itself, or must not be interrupted.
    "stopscan": "",
    "portalstop": "",
    "karmastop": "",
    "updateall": "",
    "bondclearall": "",
    "portallist": "",
    "portalcreds": "",
    "portalclearcreds": "",
    "portalremote": "",
    "portaldownload": "",
    "portaldelete": "",
    **dict.fromkeys(
        SCANS_AND_ATTACKS,
        "stopscan",
    ),
}


class Biscuit:
    """Takes what is written to it, and answers as it is told to."""

    def __init__(self, stops: OwedStops, answer: str | None = "OK") -> None:
        self._stops, self._answer = stops, answer
        self.got: list[str] = []

    async def take(self, command: str) -> None:
        self.got.append(command)
        if self._answer is not None:
            word = command.split(":")[1]
            self._stops.answered(RspFrame(command=word, result=self._answer))


def started(*commands: str) -> OwedStops:
    stops = OwedStops()
    for command in commands:
        say(stops, command)
    return stops


def say(stops: OwedStops, command: str, answer: str | None = "OK") -> None:
    """Write a command that the Biscuit answers."""
    stops.writing(command)
    if answer is not None:
        stops.answered(RspFrame(command=command.split(":")[1], result=answer))


def deliver(stops: OwedStops, answer: str | None = "OK") -> tuple[bool, list[str]]:
    biscuit = Biscuit(stops, answer)
    return asyncio.run(stops.deliver(biscuit.take)), biscuit.got


def test_every_command_of_the_catalogue_has_its_stop():
    assert {spec.command for spec in CATALOGUE} == set(THE_STOP)
    for command, stop in THE_STOP.items():
        stops = started(f"CMD:{command}:")
        assert bool(stops) == bool(stop), command
        assert deliver(stops) == (True, [f"CMD:{stop}:"] if stop else []), command
        assert not stops


def test_a_stop_that_was_confirmed_is_not_owed_any_more():
    assert deliver(started("CMD:scanap:", "CMD:stopscan:-f")) == (True, [])
    # It ends a scan. Whether it ends a portal as well is not known.
    assert deliver(started("CMD:portalstart:ssid=x", "CMD:stopscan:")) == (
        True,
        ["CMD:portalstop:"],
    )


def test_a_stop_that_was_only_written_is_still_owed():
    """Somebody presses Stop and at once Disconnect: it can still be lost with the link."""
    stops = started("CMD:scanap:")
    say(stops, "CMD:stopscan:", None)
    assert stops

    async def scenario() -> None:
        letting_go = asyncio.create_task(stops.deliver(Biscuit(stops, None).take))
        await asyncio.sleep(0)
        # The answer to the first is not the answer to the second.
        for answers in (1, 2):
            assert not letting_go.done()
            stops.answered(RspFrame(command="stopscan", result="OK"))
            await asyncio.sleep(0.01)
            assert letting_go.done() is (answers == 2)
        assert await letting_go is True

    asyncio.run(scenario())


def test_the_answer_to_an_earlier_stop_leaves_what_was_started_since():
    stops = started("CMD:scanap:")
    say(stops, "CMD:stopscan:", None)
    say(stops, "CMD:scansta:", None)
    stops.answered(RspFrame(command="stopscan", result="OK"))
    assert stops
    assert deliver(stops) == (True, ["CMD:stopscan:"])


def test_an_answer_that_never_came_is_not_waited_for_later():
    now = [0.0]
    stops = OwedStops(clock=lambda: now[0])
    say(stops, "CMD:scanap:")
    say(stops, "CMD:stopscan:", None)
    now[0] += stops_module.ANSWER_WITHIN + 1
    say(stops, "CMD:stopscan:")
    assert not stops


def test_the_end_of_the_link_ends_the_wait():
    stops = started("CMD:scanap:")

    async def gone(_command: str) -> None:
        stops.link_ended()

    async def scenario() -> bool:
        async with asyncio.timeout(stops_module.STOP_LIMIT / 2):
            return await stops.deliver(gone)

    assert asyncio.run(scenario()) is False
    # What was written on that link is not answered on the next one.
    stops.answered(RspFrame(command="stopscan", result="OK"))
    assert stops


def test_a_start_that_was_refused_owes_nothing():
    """A scan that somebody else has started is running: it is not ours to stop."""
    stops = OwedStops()
    say(stops, "CMD:scanap:", "ERROR:busy")
    assert not stops
    # But one of ours goes on when the next is refused.
    say(stops, "CMD:scanap:")
    say(stops, "CMD:scanap:", "ERROR:busy")
    say(stops, "CMD:scansta:", "ERROR")
    assert deliver(stops) == (True, ["CMD:stopscan:"])


def test_what_is_remembered_does_not_grow():
    stops = started("CMD:portalstart:ssid=x", *["CMD:scanap:"] * 1000)
    say(stops, "CMD:scanap:", "ERROR")
    assert len(stops._sent) < 20
    assert deliver(stops) == (True, ["CMD:portalstop:", "CMD:stopscan:"])


def test_each_is_stopped_and_the_general_stop_comes_last():
    stops = started("CMD:attack:type=x", "CMD:portalstart:ssid=x", "CMD:karmastart:ssid=x")
    assert deliver(stops) == (True, ["CMD:karmastop:", "CMD:portalstop:", "CMD:stopscan:"])


def test_a_command_whose_write_failed_may_have_arrived():
    stops = OwedStops()
    stops.writing("CMD:scanap:")
    assert deliver(stops) == (True, ["CMD:stopscan:"])


def test_a_stop_that_the_biscuit_rejected_is_owed_again():
    stops = started("CMD:karmastart:ssid=x")
    stops.writing("CMD:karmastop:")
    stops.answered(RspFrame(command="KARMASTOP", result="ERROR:busy"))
    assert deliver(stops) == (True, ["CMD:karmastop:"])


def test_a_rejection_of_what_was_not_started_owes_nothing():
    stops = OwedStops()
    say(stops, "CMD:karmastop:", "ERROR")
    assert not stops


def test_a_stop_is_only_confirmed_by_its_own_answer(monkeypatch):
    monkeypatch.setattr(stops_module, "STOP_LIMIT", 0.05)
    for answer in (None, "ERROR"):
        stops = started("CMD:scanap:")
        assert deliver(stops, answer) == (False, ["CMD:stopscan:"])
        assert stops  # so it can be tried again, on the next link
        stops.link_ended()
        assert deliver(stops) == (True, ["CMD:stopscan:"])
    stops = started("CMD:scanap:")

    async def other(_command: str) -> None:
        stops.answered(RspFrame(command="scanap", result="OK"))

    assert asyncio.run(stops.deliver(other)) is False


def test_a_link_that_takes_nothing_does_not_raise():
    stops = started("CMD:scanap:")

    async def broken(_command: str) -> None:
        raise OSError("no such object")

    assert asyncio.run(stops.deliver(broken)) is False
    assert stops


def test_the_wait_ends_with_its_own_task_only():
    """The Bluetooth stack can end a wait with a cancellation of its own."""

    async def called_off(_command: str) -> None:
        raise asyncio.CancelledError

    async def scenario() -> None:
        stops = started("CMD:scanap:")
        assert await stops.deliver(called_off) is False
        letting_go = asyncio.create_task(stops.deliver(Biscuit(stops, None).take))
        await asyncio.sleep(0)
        letting_go.cancel()
        with pytest.raises(asyncio.CancelledError):
            await letting_go
        assert stops

    asyncio.run(scenario())


def test_a_link_that_never_returns_costs_no_more_than_the_limit(monkeypatch):
    monkeypatch.setattr(stops_module, "STOP_LIMIT", 0.05)

    async def stuck(_command: str) -> None:
        await asyncio.Event().wait()

    async def scenario() -> bool:
        async with asyncio.timeout(2):
            return await started("CMD:scanap:").deliver(stuck)

    assert asyncio.run(scenario()) is False


def test_what_is_somebody_elses_is_forgotten():
    stops = started("CMD:scanap:", "CMD:karmastart:ssid=x")
    stops.forget()
    stops.answered(RspFrame(command="karmastop", result="ERROR"))
    assert not stops


@pytest.mark.parametrize("result", ["OK", "ERROR"])
def test_an_answer_that_nobody_waits_for_is_nothing(result):
    stops = OwedStops()
    stops.answered(RspFrame(command="scanap", result=result))
    assert not stops
