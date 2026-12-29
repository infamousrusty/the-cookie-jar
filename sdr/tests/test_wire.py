"""The connections between agent, dsp and controller, and the relay in the middle."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest
from bench import Deaf, FakeNode, Machine, PlayedSocket, platform, run, until

from cookie_jar_sdr.contracts import ContractError, FoundRadio, IdKind, Transport, new_id
from cookie_jar_sdr.dsp import service
from cookie_jar_sdr.dsp.relay import Relay
from cookie_jar_sdr.link import ways, wire
from cookie_jar_sdr.link.nodes import (
    DOWN,
    LARGEST_MESSAGE,
    UP,
    Action,
    Done,
    Grant,
    Hello,
    Inventory,
    Order,
    Withdraw,
    read,
    write,
)
from cookie_jar_sdr.link.wire import Wire


def test_whoever_does_not_read_is_cut_off(caplog):
    async def check():
        socket = PlayedSocket()
        socket.reads.clear()
        one = Wire(socket, DOWN, "the controller")
        writer = asyncio.create_task(one.write_until_over())
        await asyncio.sleep(0)
        for _ in range(wire._WAITING + 2):
            one.send(Hello())
        assert one.over
        await writer
        assert socket.closed

    run(check())
    assert "does not read" in caplog.text


def test_the_last_words_still_leave():
    async def check():
        socket = PlayedSocket()
        one = Wire(socket, DOWN, "x")
        for term in range(3):
            one.send(Hello(highest_term=term))
        one.end()
        one.send(Hello(highest_term=9))
        await one.write_until_over()
        assert [read(text, UP).highest_term for text in socket.sent] == [0, 1, 2]

    run(check())


def test_of_notes_only_the_newest_leaves_and_messages_go_first():
    async def check():
        socket = PlayedSocket()
        one = Wire(socket, DOWN, "x")
        for term in range(1_000):
            one.note(term % 2, Hello(highest_term=term))
        one.note("gone", Hello(highest_term=5))
        assert one.take_back("gone")
        assert not one.take_back("gone")
        one.send(Hello(highest_term=1))
        writer = asyncio.create_task(one.write_until_over())
        await until(lambda: len(socket.sent) == 3)
        one.note(0, Hello(highest_term=7))
        await until(lambda: len(socket.sent) == 4)
        assert [read(text, UP).highest_term for text in socket.sent] == [1, 998, 999, 7]
        # They are no last words.
        one.note(0, Hello(highest_term=8))
        one.end()
        one.note(0, Hello(highest_term=9))
        await writer
        assert len(socket.sent) == 4

    run(check())


def test_what_a_reader_does_not_know_is_passed_over():
    """The other end may be newer."""
    assert read('{"type": "weather", "x": 1}', UP) is None
    assert read('{"type": "hello", "colour": "red"}', UP) == Hello()
    # What goes down is nothing that a node may send up.
    order = Withdraw(device_id=new_id(IdKind.DEVICE), term=1, fence=1)
    assert read(write(order), UP) is None
    assert read(write(order), DOWN) == order
    for wrong in ("", "[]", "3", '{"x": 1}', '{"type": ["hello"]}', '{"type": "hello"', "\ud800"):
        with pytest.raises(ContractError):
            read(wrong.encode("utf-8", "surrogatepass"), UP)
    with pytest.raises(ContractError) as refused:
        read(" " * LARGEST_MESSAGE + "{}", UP)
    assert refused.value.code == "too_large"


def test_an_order_has_settings_when_the_radio_shall_work():
    numbers = {"order": 1, "device_id": new_id(IdKind.DEVICE), "term": 1, "fence": 1}
    with pytest.raises(ValueError, match="settings"):
        Order(**numbers, action=Action.OPEN)
    assert Order(**numbers, action=Action.CLOSE).wanted is None


# --- the relay ---


def stick(place):
    return FoundRadio(transport=Transport.USB, product="p", place=place, drivers=("simulated",))


def grant(device_id, place, **more):
    return Grant(
        device_id=device_id,
        locator=stick(place).locator,
        driver="simulated",
        **{"term": 1, "fence": 1, **more},
    )


class PlayedMachine:
    """A relay, with everybody around it played by the test."""

    def __init__(self) -> None:
        self.now = 0.0
        self.deaf = Deaf()
        self.relay = Relay(("agent", "agent-net"), lambda: self.now, self.deaf)
        self.tasks: list[asyncio.Task[None]] = []

    def connect(self, name):
        socket = PlayedSocket()
        if name == "controller":
            work = self.relay.serve_controller(Wire(socket, DOWN, name))
        else:
            work = self.relay.serve_agent(name, Wire(socket, UP, name))
        self.tasks.append(asyncio.create_task(work))
        return socket

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


def said(socket, known):
    return [read(text, known) for text in socket.sent]


def test_two_agents_are_one_node():
    async def check():
        async with PlayedMachine() as machine:
            usb, net = machine.connect("agent"), machine.connect("agent-net")
            controller = machine.connect("controller")
            usb.hear(Hello(machine="m"), Inventory(radios=(stick("1-1"),)))
            net.hear(Hello(machine="m"), Inventory(radios=(stick("10.0.0.7"),)))
            await settle()
            assert [r.place for r in said(controller, UP)[-1].radios] == ["1-1", "10.0.0.7"]
            one, two, nowhere = (new_id(IdKind.DEVICE) for _ in range(3))
            lost = Order(order=7, device_id=nowhere, term=1, fence=1, action=Action.CLOSE)
            controller.hear(grant(one, "1-1"), grant(two, "10.0.0.7"), grant(nowhere, "9-9"), lost)
            await settle()
            assert [m.device_id for m in said(usb, DOWN)] == [one]
            assert [m.device_id for m in said(net, DOWN)] == [two]
            # An order for a radio that no agent has is answered here.
            answer = said(controller, UP)[-1]
            assert isinstance(answer, Done)
            assert (answer.order, answer.problem.code) == (7, "radio_lost")
            # One of them goes, and its radios with it.
            await net.close()
            await settle()
            assert [r.place for r in said(controller, UP)[-1].radios] == ["1-1"]
            assert machine.deaf.gone == ["agent-net"]

    run(check())


def test_an_agent_that_was_away_gets_the_leases_that_still_hold():
    async def check():
        async with PlayedMachine() as machine:
            controller, agent = machine.connect("controller"), machine.connect("agent")
            agent.hear(Hello(), Inventory(radios=(stick("1-1"), stick("1-2"), stick("1-3"))))
            await settle()
            one, two, three = (new_id(IdKind.DEVICE) for _ in range(3))
            controller.hear(grant(one, "1-1", valid_s=30), grant(two, "1-2", valid_s=10))
            controller.hear(grant(three, "1-3"), Withdraw(device_id=three, term=1, fence=1))
            await settle()
            await agent.close()
            await settle()
            machine.now = 12.0
            again = machine.connect("agent")
            again.hear(Hello(highest_term=1), Inventory(radios=(stick("1-1"), stick("1-2"))))
            await settle()
            repeated = said(again, DOWN)
            assert [(m.device_id, m.valid_s) for m in repeated] == [(one, 18.0)]
            assert not controller.closed
            assert not again.closed

    run(check())


def test_the_controller_hears_of_a_later_term_before_anything_else():
    async def check():
        async with PlayedMachine() as machine:
            controller, agent = machine.connect("controller"), machine.connect("agent")
            await settle()
            assert said(controller, UP)[0].highest_term == 0
            agent.hear(Hello(highest_term=12), Inventory(radios=()))
            await settle()
            assert controller.closed
            again = machine.connect("controller")
            await settle()
            assert said(again, UP)[0].highest_term == 12
            # Its own term is no news to it.
            device_id = new_id(IdKind.DEVICE)
            again.hear(grant(device_id, "1-1", term=13))
            await agent.close()
            third = machine.connect("agent")
            third.hear(Hello(highest_term=13))
            await settle()
            assert not again.closed

    run(check())


@pytest.mark.parametrize("first", [Inventory(radios=()), "nonsense", '{"type": "other"}'])
def test_an_agent_that_does_not_say_hello(first, monkeypatch):
    from cookie_jar_sdr.dsp import relay

    monkeypatch.setattr(relay, "_HELLO_S", 0.05)

    async def check():
        async with PlayedMachine() as machine:
            agent = machine.connect("agent")
            agent.hear(first)
            await asyncio.wait_for(machine.tasks[0], 2)
            assert agent.closed

    run(check())


# --- keeping connected ---


def test_a_connection_that_does_not_last_is_tried_less_and_less(monkeypatch, caplog):
    async def check():
        waits: list[float] = []
        sleep = asyncio.sleep
        answers = iter(["refused", "refused", "short", "refused"])

        async def fast(seconds):
            waits.append(seconds)
            await sleep(0)

        async def connect():
            if next(answers, "refused") == "refused":
                raise ways.Unreachable("there is no connection")
            return None

        async def work(_):
            """It ends at once."""

        monkeypatch.setattr(service.asyncio, "sleep", fast)
        task = asyncio.create_task(service.keep_connected("x", connect, work))
        while len(waits) < 8:
            await sleep(0)
        task.cancel()
        assert waits[:7] == [0.25, 0.5, 1.0, 2.0, 5.0, 5.0, 5.0]

    run(check())
    # Once for each reason in a row.
    assert caplog.text.count("no connection to x") == 2


def test_why_a_server_cannot_be_reached():
    assert str(ways._nobody(TimeoutError())) == "it does not answer"
    assert str(ways._nobody(aiohttp.ClientError("https://secret"))) == "there is no connection"
    for answer in ({"error": {"code": "join_refused"}}, {"error": {"code": "other"}}, [], {}):
        expected = "join_refused" if "join_refused" in str(answer) else "unavailable"
        assert ways._code(answer) == expected


def test_a_dsp_that_connects_first_waits_for_the_others():
    """The programs start in any order."""

    async def check():
        async with platform() as p:
            admin = await p.administrator()
            await p.controller.stop()
            machine = Machine(p.paths)
            machine.plug()
            machine.start_relay()
            await asyncio.sleep(0.3)
            await machine.start_agent()
            await p.restart_controller()

            async def found():
                return (await p.ask("devices.list", cookie=admin)).data["radios"]

            assert len(await until(found)) == 1
            await machine.stop_relay()
            await machine.stop_agent()
            async with FakeNode(p.paths.node_socket) as node:
                node.say(Hello())
                await asyncio.sleep(0.05)
                assert not node.cut_off

    run(check())
