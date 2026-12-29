"""The agent in detail: leases, one radio and its queue, child processes, counting."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import itertools
import json
import os
import queue
import re
import shutil
import signal
import tempfile
import threading
from pathlib import Path

import msgspec
import pytest
from bench import ROOT, Deaf, Machine, run, until

from cookie_jar_sdr.agent import child, processes, radio, search
from cookie_jar_sdr.agent.meter import Meter
from cookie_jar_sdr.agent.pipe import (
    FROM_CHILD,
    Configure,
    Configured,
    Failed,
    Found,
    Open,
    Opened,
    Status,
    read_line,
    write_line,
)
from cookie_jar_sdr.agent.processes import Child
from cookie_jar_sdr.agent.service import Agent
from cookie_jar_sdr.contracts import (
    ContractError,
    DriverReport,
    FoundRadio,
    IdKind,
    LeasePurpose,
    ReceiverConfiguration,
    SessionState,
    Transport,
    new_id,
)
from cookie_jar_sdr.controller import leases
from cookie_jar_sdr.controller.leases import Leases
from cookie_jar_sdr.drivers import RadioError, chosen
from cookie_jar_sdr.drivers.base import Block
from cookie_jar_sdr.dsp.relay import Relay
from cookie_jar_sdr.link.nodes import (
    UP,
    Action,
    Done,
    Grant,
    Hello,
    Order,
    Report,
    Withdraw,
    read,
)
from cookie_jar_sdr.link.ways import Local
from cookie_jar_sdr.runtime import Paths

DEVICE = new_id(IdKind.DEVICE)
OTHER = new_id(IdKind.DEVICE)
KIM, LEE = new_id(IdKind.USER), new_id(IdKind.USER)
JOB = new_id(IdKind.JOB)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


# --- who has a radio ---


def test_a_lease_goes_to_one_and_by_purpose():
    held = Leases(Clock())
    first, changed = held.take(DEVICE, LeasePurpose.MANUAL, KIM, "kim", term=3)
    assert (changed, first.term, first.fence) == (True, 3, 1)
    with pytest.raises(ContractError, match="kim") as refused:
        held.take(DEVICE, LeasePurpose.MANUAL, LEE, "lee", term=3)
    assert refused.value.code == "in_use"
    with pytest.raises(ContractError):
        held.take(DEVICE, LeasePurpose.SCAN, JOB, "Scan", term=3)
    again, changed = held.take(DEVICE, LeasePurpose.MANUAL, KIM, "kim", term=3)
    assert (changed, again.lease_id, again.fence) == (False, first.lease_id, 1)
    taken, changed = held.take(DEVICE, LeasePurpose.MANUAL, LEE, "lee", term=3, take_over=True)
    assert (changed, taken.fence) == (True, 2)
    with pytest.raises(ContractError) as refused:
        held.held_by(DEVICE, KIM)
    assert refused.value.code == "no_lease"
    assert held.held_by(DEVICE, LEE) == taken


def test_a_person_takes_a_radio_from_the_scanner():
    held = Leases(Clock())
    held.take(DEVICE, LeasePurpose.SCAN, JOB, "Scan", term=3)
    taken, changed = held.take(DEVICE, LeasePurpose.MANUAL, KIM, "kim", term=3)
    assert (changed, taken.holder_id, taken.fence) == (True, KIM, 2)


def test_a_lease_ends_by_the_clock_that_does_not_jump(monkeypatch):
    clock = Clock()
    held = Leases(clock)
    first, _ = held.take(DEVICE, LeasePurpose.MANUAL, KIM, "kim", term=3)
    # The clock on the wall is set back by a day. The lease does not notice.
    back = first.acquired_at - dt.timedelta(days=1)
    monkeypatch.setattr(leases, "now", lambda: back)
    clock.now += 29.9
    again, _ = held.take(DEVICE, LeasePurpose.MANUAL, KIM, "kim", term=3)
    assert again.expires_at > again.acquired_at
    clock.now += 29.9
    assert held.of(DEVICE) == again
    assert held.run_out() == []
    clock.now += 0.1
    assert held.of(DEVICE) is None
    assert held.run_out() == [DEVICE]
    # Whoever comes now does not have to wait until it was tidied away.
    fresh, changed = held.take(DEVICE, LeasePurpose.MANUAL, LEE, "lee", term=3)
    assert (changed, fresh.fence) == (True, 2)
    assert held.run_out() == []


def test_a_higher_term_keeps_the_holders_and_voids_the_numbers():
    held = Leases(Clock())
    first, _ = held.take(DEVICE, LeasePurpose.MANUAL, KIM, "kim", term=3)
    other, _ = held.take(OTHER, LeasePurpose.MANUAL, KIM, "kim", term=3)
    held.raise_term([DEVICE], 8)
    assert held.of(OTHER) == other
    after = held.of(DEVICE)
    assert (after.holder_id, after.lease_id, after.term) == (KIM, first.lease_id, 8)
    assert after.fence > first.fence
    assert held.end(DEVICE) == after
    assert held.end(DEVICE) is None


# --- one radio at the agent ---


STICK = FoundRadio(
    transport=Transport.USB, product="0bda:2838", serial="1", place="1-1", drivers=("simulated",)
)


def settings(hertz=100_000_000, run=0, revision=0):
    return ReceiverConfiguration(
        device_id=DEVICE,
        run=run,
        revision=revision,
        centre_hz=hertz,
        sample_rate_sps=1_000_000,
    )


class PlayedChild:
    """Answers as a child process would, and remembers what it was asked."""

    def __init__(self, agent, tell) -> None:
        self.agent, self.tell = agent, tell
        self.asked, self.ends, self.stopped = [], False, False
        self.heard = agent.clock()
        self.present = None

    async def request(self, message, _patience_s):
        self.asked.append(message)
        if self.agent.slow is not None:
            await self.agent.slow.wait()
        self.heard = self.agent.clock()
        if self.agent.fails:
            return Failed(code=self.agent.fails.pop(0))
        if isinstance(message, Open):
            self.present = settings(message.wanted.centre_hz, message.run, 1)
            return Opened(configuration=self.present, capabilities=self.agent.capabilities)
        assert isinstance(message, Configure)
        self.present = settings(
            message.wanted.centre_hz, self.present.run, self.present.revision + 1
        )
        return Configured(configuration=self.present)

    def give_up(self):
        self.agent.fails.insert(0, "no_lease")
        self.agent.slow.set()

    async def stop(self):
        self.ends = True
        if self.agent.slow_end is not None:
            await self.agent.slow_end.wait()
        self.stopped = True


class PlayedAgent:
    """Everything around one :class:`radio.Radio`, with a clock that stands still."""

    def __init__(self) -> None:
        from cookie_jar_sdr.drivers.simulated import Description, SimulatedRadio

        self.clock = Clock()
        self.sent, self.children, self.fails = [], [], []
        self.slow = self.slow_end = None
        self.found = {STICK.locator: STICK}
        self.capabilities = SimulatedRadio(ROOT, Description(), DEVICE).capabilities
        numbers = itertools.count(1)

        async def start(run, tell):
            self.children.append(PlayedChild(self, tell))
            return self.children[-1]

        #: The radio that has the turn, whenever a process was started or answered.
        self.turns = []

        @contextlib.asynccontextmanager
        async def turn(one):
            self.turns.append((one.locator, len(self.children)))
            yield
            self.turns.append((one.locator, [type(m) for m in self.children[-1].asked]))

        self.radio = radio.Radio(
            DEVICE,
            radio.Outside(
                find=lambda place: self.found.get(place),
                next_run=lambda: next(numbers),
                start=start,
                turn=turn,
                send=self.sent.append,
                changed=lambda: None,
                clock=self.clock,
            ),
        )
        self.orders = itertools.count(1)

    def grant(self, term=1, fence=1, **more):
        self.radio.take_in(
            Grant(
                device_id=DEVICE,
                locator=STICK.locator,
                driver="simulated",
                term=term,
                fence=fence,
                **more,
            )
        )

    def order(self, action, wanted=None, term=1, fence=1):
        number = next(self.orders)
        self.radio.take_in(
            Order(
                order=number,
                device_id=DEVICE,
                term=term,
                fence=fence,
                action=action,
                wanted=wanted,
            )
        )
        return number

    async def answer(self, number):
        def there():
            return next((m for m in self.sent if isinstance(m, Done) and m.order == number), None)

        done = await until(there, 2.0)
        return None if done.problem is None else done.problem.code

    async def do(self, action, wanted=None, term=1, fence=1):
        return await self.answer(self.order(action, wanted, term, fence))

    async def later(self, seconds):
        """Let time pass, and let the radio notice."""
        self.clock.now += seconds
        self.radio._queue.put_nowait(None)
        await asyncio.sleep(0.01)

    @property
    def last(self):
        return next(m for m in reversed(self.sent) if isinstance(m, Report))


def with_agent(work):
    async def whole():
        agent = PlayedAgent()
        try:
            await work(agent)
        finally:
            await agent.radio.stop()

    run(whole())


def test_a_late_order_does_nothing_while_the_radio_is_busy():
    """The radio changes hands while an order of the one before waits in the queue."""

    async def check(agent):
        agent.grant()
        assert await agent.do(Action.OPEN, settings()) is None
        agent.slow = asyncio.Event()
        first = agent.order(Action.CONFIGURE, settings(88_000_000, 1, 1))
        waiting = agent.order(Action.CONFIGURE, settings(89_000_000, 1, 2))
        agent.grant(fence=2)
        late = agent.order(Action.CLOSE)
        agent.slow.set()
        # In the order in which they came: the first two are from before.
        assert await agent.answer(first) is None
        assert await agent.answer(waiting) is None
        assert await agent.answer(late) == "no_lease"
        assert agent.radio.working == STICK
        assert await agent.do(Action.CONFIGURE, settings(90_000_000, 1, 3), fence=2) is None
        assert (agent.last.fence, agent.last.configuration.centre_hz) == (2, 90_000_000)

    with_agent(check)


@pytest.mark.parametrize(("term", "fence"), [(1, 1), (0, 9), (2, 0), (3, 1), (2, 2)])
def test_only_the_present_pair_of_numbers_counts(term, fence):
    async def check(agent):
        agent.grant(2, 1)
        agent.grant(1, 5)  # from a controller that is behind
        assert await agent.do(Action.OPEN, settings(), term, fence) == "no_lease"
        assert agent.children == []
        assert await agent.do(Action.OPEN, settings(), 2, 1) is None

    with_agent(check)


def test_a_radio_keeps_its_turn_until_it_plays():
    async def check(agent):
        agent.grant()
        assert await agent.do(Action.OPEN, settings()) is None
        assert agent.turns == [(STICK.locator, 0), (STICK.locator, [Open])]
        await agent.do(Action.CONFIGURE, settings(88_000_000, 1, 1))
        assert len(agent.turns) == 2

    with_agent(check)


@pytest.mark.parametrize(("drivers", "one_by_one"), [("rtlsdr", False), ("rtlsdr,soapy", True)])
def test_only_sticks_beside_soapysdr_wait_for_each_other(drivers, one_by_one, tmp_path):
    agent = Agent(Paths(tmp_path, tmp_path), "agent", {"SDR_DRIVERS": drivers})
    others = msgspec.structs.replace(STICK, place="1-9")
    server = msgspec.structs.replace(STICK, transport=Transport.NETWORK)
    assert (agent._turn(STICK) is agent._turn(others)) is one_by_one
    assert agent._turn(server) is not agent._turn(STICK)


def test_a_renewal_does_not_wait_for_a_slow_radio():
    async def check(agent):
        agent.grant()
        agent.slow = asyncio.Event()
        opening = agent.order(Action.OPEN, settings())
        await until(lambda: agent.children)
        agent.clock.now += 20
        agent.grant()
        agent.clock.now += 20
        agent.slow.set()
        assert await agent.answer(opening) is None
        await agent.later(0)
        assert agent.last.state is SessionState.RUNNING

    with_agent(check)


def test_a_radio_without_a_lease_closes_by_itself():
    async def check(agent):
        agent.grant(valid_s=5)
        assert await agent.do(Action.OPEN, settings()) is None
        await agent.later(4.9)
        assert not agent.children[0].stopped
        await agent.later(0.1)
        assert agent.children[0].stopped
        assert (agent.last.state, agent.last.error) == (SessionState.CLOSED, "not_renewed")
        assert await agent.do(Action.OPEN, settings()) == "no_lease"
        assert agent.radio.idle

    with_agent(check)


def test_a_lease_that_is_withdrawn():
    async def check(agent):
        agent.grant(fence=2)
        assert await agent.do(Action.OPEN, settings(), fence=2) is None
        agent.radio.take_in(Withdraw(device_id=DEVICE, term=1, fence=1))
        await agent.later(0)
        assert not agent.children[0].stopped  # that one is over long since
        agent.radio.take_in(Withdraw(device_id=DEVICE, term=1, fence=2))
        await agent.later(0)
        assert agent.children[0].stopped
        assert (agent.last.state, agent.last.error) == (SessionState.CLOSED, None)

    with_agent(check)


def test_an_agent_that_is_stopped_waits_for_a_radio_that_is_closing():
    """Otherwise its process would be left behind, and the radio with it."""

    async def check(agent):
        agent.grant()
        assert await agent.do(Action.OPEN, settings()) is None
        [child], agent.slow_end = agent.children, asyncio.Event()
        agent.radio.take_in(Withdraw(device_id=DEVICE, term=1, fence=1))
        await until(lambda: child.ends)
        stopping = asyncio.create_task(agent.radio.stop())
        await asyncio.sleep(0.05)
        assert (stopping.done(), child.stopped) == (False, False)
        agent.slow_end.set()
        await stopping
        assert child.stopped

    with_agent(check)


def test_it_waits_longer_after_each_failure():
    async def check(agent):
        agent.grant(valid_s=300)
        assert await agent.do(Action.OPEN, settings()) is None
        agent.fails = ["radio_busy"] * 6
        agent.children[0].tell(agent.children[0], Failed(code="radio_lost"))
        waits = []
        for _ in range(6):
            await asyncio.sleep(0.01)
            assert agent.last.state is SessionState.RECOVERING
            waits.append(round(agent.radio._session.next_try - agent.clock.now, 3))
            tried = len(agent.children)
            await agent.later(waits[-1] - 0.01)
            assert len(agent.children) == tried
            await agent.later(0.02)
            assert len(agent.children) == tried + 1
            assert (agent.last.error, agent.children[-1].stopped) == ("radio_busy", True)
        assert waits == [0.5, 1.0, 2.0, 4.0, 5.0, 5.0]
        # A radio that comes back is tried at once.
        agent.radio.look_again()
        await asyncio.sleep(0.01)
        assert (agent.last.state, agent.last.reconnects) == (SessionState.RUNNING, 1)

    with_agent(check)


def test_a_radio_that_never_works_for_long_is_tried_less_and_less():
    async def check(agent):
        agent.grant(valid_s=300)
        assert await agent.do(Action.OPEN, settings()) is None
        waits = []
        for steady in (1, 1, 1, 11, 1):
            await agent.later(steady)
            agent.children[-1].tell(agent.children[-1], Failed(code="radio_failed"))
            await asyncio.sleep(0.01)
            waits.append(round(agent.radio._session.next_try - agent.clock.now, 3))
            await agent.later(waits[-1])
            agent.children[-1].heard = agent.clock.now
            assert agent.last.state is SessionState.RUNNING
        assert waits == [0.5, 1.0, 2.0, 0.5, 1.0]

    with_agent(check)


def test_a_child_that_says_nothing_is_replaced():
    async def check(agent):
        agent.grant()
        assert await agent.do(Action.OPEN, settings()) is None
        await agent.later(4.9)
        assert not agent.children[0].stopped
        await agent.later(0.2)
        assert agent.children[0].stopped
        assert (agent.last.state, agent.last.error) == (SessionState.RECOVERING, "no_answer")
        # What it says now comes too late, and the counts stay.
        agent.children[0].tell(agent.children[0], Status(samples=10**9))
        await agent.later(0.6)
        assert agent.last.state is SessionState.RUNNING
        assert agent.last.samples == 0

    with_agent(check)


def test_the_counts_go_on_over_a_break():
    async def check(agent):
        agent.grant()
        assert await agent.do(Action.OPEN, settings()) is None
        for turn in (1, 2):
            now = agent.children[-1]
            now.tell(now, Status(samples=100, dropped=10, missing=1))
            now.tell(now, Status(samples=1000 * turn, dropped=20, missing=2))
            now.tell(now, Failed(code="radio_failed"))
            await asyncio.sleep(0.01)
            assert agent.last.state is SessionState.RECOVERING
            await agent.later(5)
        assert (agent.last.samples, agent.last.dropped_samples, agent.last.missing_samples) == (
            3000,
            40,
            4,
        )
        assert agent.last.reconnects == 2

    with_agent(check)


def test_what_a_radio_refuses_at_the_agent():
    async def check(agent):
        agent.grant()
        assert await agent.do(Action.CONFIGURE, settings()) == "not_running"
        assert await agent.do(Action.CLOSE) is None
        agent.found = {}
        assert await agent.do(Action.OPEN, settings()) == "radio_lost"
        agent.found = {STICK.locator: STICK}
        assert await agent.do(Action.OPEN, settings()) is None
        assert await agent.do(Action.CONFIGURE, settings(1, 1, 7)) == "changed_meanwhile"
        assert await agent.do(Action.CONFIGURE, settings(1, 2, 1)) == "changed_meanwhile"
        # Opening it again gives an open radio these settings, whatever they were.
        assert await agent.do(Action.OPEN, settings(90_000_000)) is None
        assert len(agent.children) == 1
        assert agent.last.configuration.centre_hz == 90_000_000
        agent.radio.take_in(
            Grant(device_id=DEVICE, locator=STICK.locator, driver="other", term=1, fence=1)
        )
        assert await agent.do(Action.CLOSE) is None
        assert await agent.do(Action.OPEN, settings()) == "not_offered"

    with_agent(check)


def test_an_error_of_our_own_closes_the_radio(caplog):
    async def check(agent):
        agent.grant()
        assert await agent.do(Action.OPEN, settings()) is None

        async def broken(*_):
            raise RuntimeError("a mistake")

        agent.children[0].request = broken
        agent.order(Action.CONFIGURE, settings(1, 1, 1))
        await until(lambda: agent.last.state is SessionState.FAILED)
        assert agent.last.error == "internal_error"
        assert agent.children[0].stopped
        assert await agent.do(Action.OPEN, settings()) is None

    with_agent(check)
    assert "a mistake" in caplog.text


# --- child processes ---


ENVIRONMENT = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT), "SDR_DRIVERS": "simulated"}


HERE = DriverReport(name="simulated", title="Simulated radio")


async def started(task, folder, heard):
    environment = {**ENVIRONMENT, "SDR_SIMULATED": str(folder)}
    what = ("find", "simulated") if task == "find" else (task,)
    return await Child.start(environment, lambda _, message: heard.append(message), *what)


def test_a_child_ends_when_it_is_told_to(tmp_path):
    async def check():
        clock = asyncio.get_running_loop().time
        for task in ("find", "open"):
            heard = []
            one = await started(task, tmp_path, heard)
            if task == "find":
                await until(lambda: heard)  # noqa: B023
                assert heard[0] == Found(radios=(), driver=HERE)
            began = clock()
            await one.stop()
            assert clock() - began < 1.0
            assert one._process.returncode == 0

    run(check())


def test_a_child_does_not_outlive_the_agent(tmp_path):
    async def check():
        heard = []
        one = await started("find", tmp_path, heard)
        await until(lambda: heard)
        one._end.close()  # as when the agent was killed
        async with asyncio.timeout(3):
            await one._process.wait()
        await one.stop()

    run(check())


def test_a_child_in_a_library_that_hangs_does_not_outlive_the_agent_either(tmp_path):
    """Nobody is there to kill it, and the radio must not stay taken."""
    (tmp_path / "one.json").write_text('{"fault": "slow"}')

    async def check():
        one = await started("open", tmp_path, [])
        assert (await one.request(opening(), 1.0)).code == "no_answer"
        one._end.close()
        async with asyncio.timeout(4):
            assert await one._process.wait() == 1
        await one.stop()

    run(check())


def test_an_agent_does_not_say_that_there_are_no_radios_before_it_has_looked():
    async def check():
        folder = Path(tempfile.mkdtemp(prefix="sdr-"))
        (folder / "agent").mkdir()
        machine = Machine(Paths(state=folder, run=folder))
        machine.plug()
        try:
            await machine.start_agent()
            async with Local(machine.paths.agent_socket("agent")) as way:
                socket = await way.connect()
                first, second = [read((await socket.receive()).data, UP) for _ in range(2)]
                await socket.close()
            assert isinstance(first, Hello)
            assert [radio.place for radio in second.radios] == ["one"]
        finally:
            await machine.stop_agent()
            shutil.rmtree(folder)

    run(check())


def test_a_search_that_cannot_start_begins_again(monkeypatch, caplog):
    """A machine that has no room for another process has some again later."""
    monkeypatch.setattr(search, "_AGAIN_S", 0.05)
    start, failures = asyncio.create_subprocess_exec, [BlockingIOError(11, "no room"), ValueError()]

    async def fails(*arguments, **more):
        if failures:
            raise failures.pop()
        return await start(*arguments, **more)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fails)

    async def check():
        with tempfile.TemporaryDirectory(prefix="sdr-") as name:
            paths = Paths(state=Path(name), run=Path(name))
            (paths.run / "agent").mkdir()
            async with Machine(paths) as machine:
                machine.plug()
                await until(lambda: machine.agent._found)

    run(check())
    assert "no room" in caplog.text
    assert failures == []


def test_a_withdrawal_that_comes_late_ends_no_newer_lease():
    relay = Relay(("agent",), Clock(), Deaf())

    def grant(fence):
        return Grant(
            device_id=DEVICE, locator=STICK.locator, driver="simulated", term=1, fence=fence
        )

    relay._down(grant(2))
    relay._down(Withdraw(device_id=DEVICE, term=1, fence=1))
    assert relay._leases[DEVICE].grant.fence == 2
    relay._down(Withdraw(device_id=DEVICE, term=1, fence=2))
    assert relay._leases == {}


def test_a_child_that_does_not_end_is_killed(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(processes, "_CLOSING_S", 0.3)

    async def check():
        one = await started("find", tmp_path, [])
        os.kill(one._process.pid, signal.SIGSTOP)
        await one.stop()
        assert one._process.returncode == -signal.SIGKILL
        assert (await one.request(Configure(wanted=settings()), 1)).code == "radio_failed"

    run(check())
    assert "is killed" in caplog.text


def test_a_process_with_a_library_gets_little_memory_and_leaves_no_dump(tmp_path):
    async def check():
        one = await started("open", tmp_path, [])
        limits = Path(f"/proc/{one.pid}/limits")

        def limited():
            rows = [re.split(r"\s{2,}", line) for line in limits.read_text().splitlines()]
            set_to = {row[0]: row[1:3] for row in rows}
            return set_to["Max core file size"] == ["0", "0"] and set_to["Max data size"]

        soft, hard = await until(limited)
        assert int(soft) == int(hard) == 512 << 20
        await one.stop()

    run(check())


def test_a_child_that_talks_nonsense_is_given_up(tmp_path):
    async def check():
        heard = []
        one = await started("find", tmp_path, heard)
        await until(lambda: heard)
        one._lines.feed_data(b"nonsense\n")
        await until(lambda: one.gone)
        assert heard[-1] == Failed(code="radio_failed", detail="its process ended")
        await one.stop()

    run(check())


def test_the_messages_of_a_child():
    message = Found(radios=(STICK,), driver=HERE)
    assert read_line(write_line(message), FROM_CHILD) == message
    for wrong in (b"", b"[]", b"{}", b'{"type": "open"}', b'{"type": 3}', b"\xff"):
        with pytest.raises(ContractError):
            read_line(wrong, FROM_CHILD)


def test_two_drivers_for_one_radio():
    other = FoundRadio(
        transport=Transport.USB,
        product="0bda:2838",
        serial="1",
        place="1-1",
        drivers=("soapy",),
        chip="R820T",
        model="Other",
    )
    named = FoundRadio(transport=Transport.USB, product="x", place="1-2", drivers=("soapy",))
    merged = search.merge([(STICK,), (named, other)])
    assert list(merged) == [STICK.locator, named.locator]
    assert [(r.place, r.drivers, r.chip, r.model) for r in merged.values()] == [
        ("1-1", ("simulated", "soapy"), "R820T", "Other"),
        ("1-2", ("soapy",), "", ""),
    ]


@pytest.mark.parametrize("names", ["", " , ", "simulated,transmitter", "../simulated"])
def test_only_known_drivers_are_loaded(names):
    with pytest.raises(ValueError, match="choose from"):
        chosen(names)
    assert chosen(" simulated ,simulated") == ("simulated",)


# --- one open radio in its process ---


class PlayedPipe:
    def __init__(self) -> None:
        self.said = []

    def say(self, message):
        self.said.append(message)


class PlayedRadio(child.OpenRadio):
    """Records what it is told, and refuses what the test names."""

    def __init__(self, capabilities, refuses=None) -> None:
        self.capabilities, self.refuses = capabilities, refuses
        self.calls = []

    def _set(self, name, value):
        self.calls.append((name, value))
        if self.refuses == (name, value):
            raise RadioError("radio_failed", "no\nlock")

    def set_sample_rate(self, samples_per_s):
        self._set("rate", samples_per_s)

    def set_frequency(self, hertz):
        self._set("frequency", hertz)

    def set_gain(self, value):
        self._set("gain", value)

    def set_correction(self, ppm):
        self._set("correction", ppm)

    def start(self):
        self.calls.append("start")

    def discard(self):
        self.calls.append("discard")

    def read(self, patience_s):
        return Block(b"", 0, 0)

    def stop(self):
        """Nothing."""

    def close(self):
        """Nothing."""


def played(refuses=None):
    from cookie_jar_sdr.drivers.simulated import Description, SimulatedRadio

    capabilities = SimulatedRadio(ROOT, Description(), DEVICE).capabilities
    pipe, one = PlayedPipe(), PlayedRadio(capabilities, refuses)
    order = Open(device_id=DEVICE, driver="simulated", radio=STICK, run=5, wanted=settings())
    return pipe, one, child.Work(pipe, one, order, None)


class Orders(PlayedPipe):
    """Gives the child its orders, the next one after so many answers of a kind."""

    def __init__(self, *orders) -> None:
        super().__init__()
        self.orders, self.closed = queue.SimpleQueue(), threading.Event()
        self._later = list(orders)
        self.say(None)

    def say(self, message):
        self.said.append(message)
        if self._later and isinstance(message, self._later[0][0]):
            self.orders.put(self._later.pop(0)[1])


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "one.json").write_text("{}")
    return tmp_path


def opening(place="one"):
    radio = FoundRadio(transport=Transport.NONE, place=place, drivers=("simulated",))
    return Open(device_id=DEVICE, driver="simulated", radio=radio, run=5, wanted=settings())


def test_a_child_from_the_first_order_to_the_last(folder):
    pipe = Orders(
        (type(None), opening()),
        (Status, Configure(wanted=settings(88_000_000))),
        (Status, None),
    )
    child.work(pipe, {"SDR_SIMULATED": str(folder)}, None)
    kinds = [type(message).__name__ for message in pipe.said[1:]]
    assert kinds == ["Opened", "Status", "Configured", "Status"]
    first, second = pipe.said[2], pipe.said[4]
    assert 900_000 < first.samples <= 1_100_000
    assert second.samples > first.samples
    assert (second.locked, second.dropped, second.missing) == (True, 0, 0)


@pytest.mark.parametrize(
    ("fault", "place", "code"),
    [
        ("busy", "one", "radio_busy"),
        (None, "two", "radio_lost"),
        ("silent", "one", "radio_lost"),
    ],
)
def test_a_child_says_why_it_ends(folder, fault, place, code):
    (folder / "one.json").write_text(json.dumps({"fault": fault}))
    pipe = Orders((type(None), opening(place)))
    child.work(pipe, {"SDR_SIMULATED": str(folder)}, None)
    assert isinstance(pipe.said[-1], Failed)
    assert pipe.said[-1].code == code


class Finder:
    """A driver whose searches end as they are listed here."""

    def __init__(self, pipe, *turns):
        self.pipe = pipe
        self.turns = list(turns)
        self.absent = ()

    def find(self):
        turn = self.turns.pop(0)
        if not self.turns:
            self.pipe.closed.set()
        if isinstance(turn, Exception):
            raise turn
        count, self.absent = turn if isinstance(turn, tuple) else (turn, ())
        return [
            FoundRadio(transport=Transport.USB, place=f"{n:02}", drivers=("simulated",))
            for n in range(count)
        ]


def test_a_search_that_fails_once_forgets_nothing(monkeypatch, caplog):
    monkeypatch.setattr(child, "_SEARCH_S", 0.0)
    pipe = Orders()
    bad = RadioError("radio_failed", "a bad moment")
    finder = Finder(pipe, 1, bad, 70, (0, ("one place", "another")), 2)
    monkeypatch.setattr(child, "load", lambda *_: finder)
    child.search(pipe, {}, "simulated")
    said = [(len(m.radios), m.driver.problem, m.driver.detail) for m in pipe.said[1:]]
    assert said == [
        (1, None, ""),
        (1, "radio_failed", "a bad moment"),
        (64, None, ""),
        (0, "no_answer", "one place, another"),
        (2, None, ""),
    ]
    assert "a bad moment" in caplog.text
    assert "the driver simulated: works again" in caplog.text
    assert "radios left out: 6" in caplog.text
    # Each change once, and not each search.
    assert len([line for line in caplog.messages if "the driver simulated" in line]) == 5


@pytest.mark.parametrize(
    ("exc", "problem"),
    [
        (RadioError("driver_missing", "no\nlibrary"), "driver_missing"),
        (ValueError("no\nlibrary"), "wrong_setting"),
    ],
)
def test_a_driver_that_cannot_work_says_so_again_and_again(monkeypatch, caplog, exc, problem):
    """And is not started again and again, because nothing changes by that."""
    monkeypatch.setattr(child, "_SEARCH_S", 0.01)

    def load(*_):
        raise exc

    monkeypatch.setattr(child, "load", load)
    pipe = Orders()
    threading.Timer(0.2, pipe.closed.set).start()
    child.search(pipe, {}, "simulated")
    report = msgspec.structs.replace(HERE, problem=problem, detail="no library")
    assert len(pipe.said) > 3
    assert set(pipe.said[1:]) == {Found(radios=(), driver=report)}
    assert caplog.text.count("no library") == 1


def test_a_radio_that_says_something_impossible_hides_no_other(monkeypatch, caplog):
    monkeypatch.setattr(child, "_SEARCH_S", 0.0)
    pipe = Orders()
    finder = Finder(pipe, 3, 3, 3)
    find = finder.find

    def one_is_bad():
        first, *others = find()
        return [msgspec.structs.replace(first, serial="\u3164"), *others]

    finder.find = one_is_bad
    monkeypatch.setattr(child, "load", lambda *_: finder)
    child.search(pipe, {}, "simulated")
    assert [len(message.radios) for message in pipe.said[1:]] == [2, 2, 2]
    assert caplog.text.count("radios left out: 1") == 1


def test_a_driver_that_crashes_takes_no_other_along(monkeypatch, tmp_path):
    """Its radios stay, and it says that something is wrong until it works again."""
    monkeypatch.setattr(search, "_AGAIN_S", 0.3)
    (tmp_path / "one.json").write_text("{}")

    async def check():
        changes = []
        # The second one knows no radio, but looks all the same.
        environment = {**ENVIRONMENT, "SDR_SIMULATED": str(tmp_path), "SDR_RTLTCP": "x:1"}
        looking = search.Search(
            ("simulated", "rtltcp"),
            environment,
            lambda: changes.append(looking.reports),
        )
        children = {}
        start = Child.start

        async def noted(environment, tell, *task):
            children[task[1]] = await start(environment, tell, *task)
            return children[task[1]]

        monkeypatch.setattr(Child, "start", noted)
        looking.start()
        try:
            await until(lambda: changes)
            assert [r.place for r in looking.radios.values()] == ["x:1", "one"]
            fine = looking.reports
            other = children["rtltcp"]
            os.kill(children["simulated"]._process.pid, signal.SIGSEGV)
            await until(lambda: looking.reports != fine)
            assert [r.problem for r in looking.reports] == ["driver_failed", None]
            assert len(looking.radios) == 2
            await until(lambda: looking.reports == fine)
            assert children["rtltcp"] is other
        finally:
            await looking.stop()
        assert all(one._process.returncode is not None for one in children.values())

    run(check())


def test_there_is_no_list_of_radios_before_every_driver_has_looked():
    told = []
    looking = search.Search(("simulated", "rtltcp"), {}, lambda: told.append(looking.radios))
    seen = Found(radios=(), driver=HERE)
    looking._take("rtltcp", seen)
    assert (looking.radios, told) == (None, [])
    looking._take("simulated", seen)
    assert told == [{}]


def test_a_search_that_hangs_is_ended_and_begins_again(monkeypatch, tmp_path):
    monkeypatch.setattr(search, "_AGAIN_S", 0.05)
    monkeypatch.setattr(search, "_SILENT_S", 1.5)
    monkeypatch.setattr(processes, "_CLOSING_S", 0.1)

    async def check():
        said, children = [], []
        environment = {**ENVIRONMENT, "SDR_SIMULATED": str(tmp_path)}
        looking = search.Search(("simulated",), environment, lambda: said.append(looking.reports))
        start = Child.start

        async def noted(*arguments):
            children.append(await start(*arguments))
            return children[-1]

        monkeypatch.setattr(Child, "start", noted)
        looking.start()
        try:
            await until(lambda: said)
            os.kill(children[0].pid, signal.SIGSTOP)
            await until(lambda: said[-1][0].problem == "driver_failed")
            await until(lambda: said[-1] == (HERE,))
            assert len(children) == 2
        finally:
            await looking.stop()

    run(check())


def test_settings_are_made_in_order_and_old_samples_thrown_away():
    pipe, one, work = played()
    assert one.calls == [
        ("rate", 1_000_000),
        ("correction", 0.0),
        ("frequency", 100_000_000),
        ("gain", None),
        "start",
        "discard",
    ]
    assert (pipe.said[0].configuration.run, pipe.said[0].configuration.revision) == (5, 1)
    one.calls.clear()
    work.configure(settings(433_920_000))
    # Only what is new, and nothing that was heard before counts afterwards.
    assert one.calls == [("frequency", 433_920_000), "discard"]
    assert pipe.said[1].configuration == settings(433_920_000, 5, 2)
    assert pipe.said[1].problem is None


class PlayedOutlet:
    """Takes what goes to the signal processing, and throws away every second block."""

    def __init__(self) -> None:
        self.tuned, self.blocks = [], []

    def tune(self, tuned):
        self.tuned.append(tuned)

    def send(self, block):
        self.blocks.append(block)
        return block.samples if len(self.blocks) % 2 == 0 else 0


def test_the_signal_processing_hears_how_the_radio_is_set():
    pipe, one, _ = played()
    (mode,) = one.capabilities.modes
    one.capabilities = msgspec.structs.replace(
        one.capabilities, modes=(msgspec.structs.replace(mode, full_scale=100.0),)
    )
    wanted = msgspec.structs.replace(settings(), correction_ppm=12.4)
    order = Open(device_id=DEVICE, driver="simulated", radio=STICK, run=5, wanted=wanted)
    outlet = PlayedOutlet()
    work = child.Work(pipe, one, order, outlet)
    (tuned,) = outlet.tuned
    # The radio corrects in whole steps. The rest is for the signal processing.
    assert (tuned.configuration.correction_ppm, tuned.applied_ppm) == (12.4, 12.0)
    assert (tuned.sample_format, tuned.full_scale) == (mode.sample_format, 100.0)
    assert tuned.simulated
    work.configure(settings(88_000_000))
    assert [t.configuration.revision for t in outlet.tuned] == [1, 2]


def test_samples_that_nobody_fetches_in_time_are_counted(monkeypatch):
    monkeypatch.setattr(child, "_STATUS_S", 0.0)
    pipe = Orders()
    _, one, _ = played()
    monkeypatch.setattr(one, "read", lambda _: Block(b"", 500, 0))
    order = Open(device_id=DEVICE, driver="simulated", radio=STICK, run=5, wanted=settings())
    outlet = PlayedOutlet()
    work = child.Work(pipe, one, order, outlet)
    monkeypatch.setattr(work._meter, "look", lambda _: None)
    pipe._later = [(Status, Status()), (Status, Status()), (Status, None)]
    work.go_on()
    assert [m.dropped for m in pipe.said if isinstance(m, Status)][:3] == [0, 500, 500]


def test_a_refused_setting_puts_the_old_ones_back():
    pipe, one, work = played(refuses=("frequency", 88_000_000))
    one.calls.clear()
    work.configure(settings(88_000_000))
    assert one.calls[1:4] == [("rate", 1_000_000), ("correction", 0.0), ("frequency", 100_000_000)]
    assert one.calls[-1] == "discard"
    answer = pipe.said[-1]
    # The number is a new one all the same: in between it may have heard something else.
    assert answer.configuration == settings(100_000_000, 5, 2)
    assert (answer.problem, answer.detail) == ("radio_failed", "no lock")
    one.calls.clear()
    work.configure(settings(10))
    assert one.calls == []
    assert (pipe.said[-1].problem, pipe.said[-1].configuration.revision) == ("out_of_range", 2)


# --- counting ---


def fed(meter, seconds, *, rate=1000, start=0.0, lose=(), clock_ppm=0.0, jitter=0.0):
    """Blocks of a tenth of a second, and a look every second."""
    tenths = round(seconds * 10)
    for n in range(tenths):
        at = start + (n + 1) * 0.1 * (1 - clock_ppm * 1e-6)
        if n not in lose:
            meter.add(rate // 10, 0, at + (jitter if n % 7 == 0 else 0))
        if n % 10 == 9:
            meter.look(at + 0.01)


def test_a_steady_radio_loses_nothing():
    for ppm in (-150, 0, 150):
        meter = Meter()
        meter.begin(1000)
        fed(meter, 600, clock_ppm=ppm, jitter=0.05)
        assert (meter.samples, meter.missing) == (600_000, 0), ppm


def test_what_is_lost_without_a_word_is_counted_once():
    meter = Meter()
    meter.begin(1000)
    fed(meter, 60, lose=range(200, 220))
    assert meter.samples == 58_000
    assert abs(meter.missing - 2000) <= 60


def test_what_the_driver_admits_is_not_counted_twice():
    meter = Meter()
    meter.begin(1000)
    for second in range(20):
        meter.add(500, 500, second + 1.0)
        meter.look(second + 1.01)
    assert (meter.samples, meter.dropped, meter.missing) == (10_000, 10_000, 0)


def test_a_change_of_settings_begins_a_new_count():
    meter = Meter()
    meter.begin(1000)
    fed(meter, 5)
    meter.begin(2000)
    fed(meter, 5, rate=2000, start=9.0)
    assert (meter.samples, meter.missing) == (15_000, 0)
