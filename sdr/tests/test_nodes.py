"""Machines with radios: how one joins, and what one that misbehaves can do."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import json
import os
import subprocess
import sys
import termios
import time

import msgspec
import pytest
from bench import ROOT, Certificates, FakeNode, Front, Machine, full_disk, platform, run, until

from cookie_jar_sdr.contracts import (
    ContractError,
    FoundRadio,
    IdKind,
    ReceiverConfiguration,
    SessionState,
    Transport,
    encode,
    new_id,
)
from cookie_jar_sdr.controller import links, registry, service
from cookie_jar_sdr.drivers.simulated import Description, SimulatedRadio
from cookie_jar_sdr.link import ways
from cookie_jar_sdr.link.joining import Invitation, NodeKey, as_text, from_text
from cookie_jar_sdr.link.nodes import (
    KEY_HEADER,
    LEASE_S,
    MOST_RADIOS,
    Action,
    Done,
    Grant,
    Hello,
    Inventory,
    Order,
    Report,
    Withdraw,
)
from cookie_jar_sdr.runtime import Paths
from cookie_jar_sdr.store import nodes
from cookie_jar_sdr.store.devices import Service

SETTINGS = {"centre_hz": 100_000_000, "sample_rate_sps": 1_000_000}


def stick(place, serial="", **more):
    return FoundRadio(
        transport=Transport.USB,
        product="0bda:2838",
        serial=serial,
        place=place,
        drivers=("simulated",),
        **more,
    )


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    folder = tmp_path_factory.mktemp("certificates")
    return Certificates(folder / "ours"), Certificates(folder / "false")


# --- joining ---


#: The interpreter of the other machine, which can have older libraries: a gateway takes those
#: of Debian. See docs/sdr/TESTING.md.
NODE_PYTHON = os.environ.get("SDR_TEST_NODE_PYTHON", sys.executable)


async def sdrctl_join(file, text):
    """As somebody does it on the other machine."""
    process = await asyncio.create_subprocess_exec(
        *(NODE_PYTHON, "-m", "cookie_jar_sdr.sdrctl", "join", "--file", str(file)),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
    )
    out, err = await process.communicate(text.encode() + b"\n")
    return process.returncode, out.decode(), err.decode()


@contextlib.contextmanager
def another_machine(folder):
    paths = Paths(state=folder, run=folder)
    for name in ("agent", "node"):
        (folder / name).mkdir()
    yield paths


def test_a_machine_joins_works_and_is_shut_out(tmp_path, certificates, monkeypatch):
    """Over HTTPS with an authority of one's own, for longer than any time limit."""
    ours, _ = certificates
    monkeypatch.setattr(ways, "_PATIENCE", ways.aiohttp.ClientTimeout(total=1.5, connect=1.0))

    async def check():
        async with platform(ours.authority) as p, Front(p.address, ours) as front:
            admin = await p.administrator()
            wish = {"name": "Shed", "url": front.url}
            made = await p.ask("enrolments.create", wish, cookie=admin)
            text = made.data["text"]
            file = tmp_path / "node.json"
            code, out, err = await sdrctl_join(file, text)
            assert (code, err) == (0, ""), err
            assert "An administrator has to let this machine in" in out
            assert file.stat().st_mode & 0o777 == 0o600
            key = NodeKey.load(file)
            assert key.key not in out

            async def shed():
                listed = (await p.ask("nodes.list", cookie=admin)).data["nodes"]
                return next(node for node in listed if node["node_id"] == key.node_id)

            assert ((await shed())["state"], (await shed())["name"]) == ("pending", "Shed")
            async with ways.Remote(key.url, key.authority) as way:
                with pytest.raises(ContractError) as refused:
                    await way.connect(key.key)
                assert refused.value.code == "node_not_admitted"
            # The same text opens nothing a second time, and says nothing else.
            again = await sdrctl_join(tmp_path / "other.json", text)
            assert (again[0], again[1]) == (1, "")
            assert "The code to join is wrong, used or too old." in again[2]

            with another_machine(tmp_path) as paths:
                async with Machine(paths, key) as machine:
                    machine.plug()
                    await asyncio.sleep(0.6)
                    assert (await shed())["state"] == "pending"
                    place = {"node_id": key.node_id}
                    let_in = await p.ask(
                        "nodes.change", {"admitted": True}, cookie=admin, places=place
                    )
                    assert let_in.status == 200
                    radio = (await until(lambda: _radios(p, admin)))[0]["device"]
                    assert (radio["node_id"], radio["state"]) == (key.node_id, "found")
                    assert (await shed())["state"] == "online"

                    device = {"device_id": radio["device_id"]}
                    for name, body in (
                        ("devices.change", {"enabled": True}),
                        ("lease.take", {}),
                        ("session.open", SETTINGS),
                    ):
                        done = await p.ask(name, body, cookie=admin, places=device)
                        assert done.status == 200, done.data
                    first = p.controller.registry._links[key.node_id]

                    async def long_enough():
                        """More than the 1.5 seconds that a request may take."""
                        session = (await _radios(p, admin))[0]["session"]
                        return session if session["samples"] > 1_500_000 else None

                    running = await until(long_enough)
                    assert p.controller.registry._links[key.node_id] is first
                    assert running["state"] == "running"

                    # A line that takes two seconds there and back ends no lease.
                    front.delay_s = 1.0
                    change = {
                        "run": running["configuration"]["run"],
                        "revision": 1,
                        "centre_hz": 88_000_000,
                    }
                    began = time.monotonic()
                    tuned = await p.ask("session.configure", change, cookie=admin, places=device)
                    assert (tuned.status, tuned.data["revision"]) == (200, 2)
                    assert time.monotonic() - began > 1.0
                    assert p.controller.registry._links[key.node_id] is first
                    front.delay_s = 0.0

                    # A line that breaks comes back by itself, and the radio played on.
                    await front.cut()
                    began = time.monotonic()
                    await until(lambda: p.controller.registry._links.get(key.node_id) is not first)

                    async def back():
                        session = (await _radios(p, admin))[0]["session"]
                        return session if session["state"] == "running" else None

                    session = await until(back)
                    assert time.monotonic() - began < 10
                    assert session["session_id"] == running["session_id"]
                    assert (session["reconnects"], session["configuration"]) == (0, tuned.data)
                    first = await until(lambda: p.controller.registry._links.get(key.node_id))

                    shut = await p.ask(
                        "nodes.change", {"admitted": False}, cookie=admin, places=place
                    )
                    assert shut.data["state"] == "revoked"
                    await until(lambda: first.over)
                    ended = (await _radios(p, admin))[0]
                    assert (ended["session"]["state"], ended["session"]["error"]) == (
                        "closed",
                        "node_offline",
                    )
                    await until(lambda: machine.agent._radios[radio["device_id"]].idle)
                    await asyncio.sleep(1.0)
                    assert key.node_id not in p.controller.registry._links
                    back = await p.ask(
                        "nodes.change", {"admitted": True}, cookie=admin, places=place
                    )
                    assert back.code == "not_offered"
                    assert (await p.ask("nodes.remove", cookie=admin, places=place)).status == 204
                    assert await _radios(p, admin) == []

    run(check())


async def _radios(p, admin):
    return (await p.ask("devices.list", cookie=admin)).data["radios"]


def test_a_false_server_learns_nothing(tmp_path, certificates):
    """The new machine looks at the certificate before it says the code."""
    ours, false = certificates

    async def check():
        async with platform(ours.authority) as p, Front(p.address, false) as front:
            admin = await p.administrator()
            wish = {"name": "Shed", "url": front.url}
            made = await p.ask("enrolments.create", wish, cookie=admin)
            code, _, err = await sdrctl_join(tmp_path / "node.json", made.data["text"])
            assert code == 1
            assert "its certificate is not one of the expected authority" in err
            assert front.heard == []
            assert not (tmp_path / "node.json").exists()

    run(check())


def test_an_old_code_opens_nothing():
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            body = {"name": "Shed", "url": "https://radio.example"}
            made = await p.ask("enrolments.create", body, cookie=admin)
            invitation = from_text(made.data["text"])
            assert (invitation.url, invitation.authority) == (body["url"], "")
            await p.controller.registry._database.run(
                lambda c: c.execute("UPDATE enrolments SET expires_us = expires_us - 900000000")
            )
            late = await p.ask("nodes.join", {"code": invitation.code})
            assert late.code == "join_refused"
            wrong = await p.ask("nodes.join", {"code": "cje_" + "A" * 43})
            assert wrong.code == "join_refused"
            assert [e["action"] for e in await p.log(admin)][:1] == ["nodes.join"]
            assert len((await p.ask("nodes.list", cookie=admin)).data["nodes"]) == 1

    run(check())


def test_no_more_machines_than_the_limit(monkeypatch):
    from cookie_jar_sdr.controller import joining

    monkeypatch.setattr(joining, "MOST_NODES", 2)
    monkeypatch.setattr(joining, "_MOST_WAITING", 2)

    async def check():
        async with platform() as p:
            admin = await p.administrator()
            body = {"name": "Shed", "url": "https://radio.example"}
            codes = []
            for _ in range(2):
                made = await p.ask("enrolments.create", body, cookie=admin)
                codes.append(from_text(made.data["text"]).code)
            assert (await p.ask("enrolments.create", body, cookie=admin)).code == "too_many"
            assert (await p.ask("nodes.join", {"code": codes[0]})).status == 200
            assert (await p.ask("nodes.join", {"code": codes[1]})).code == "too_many"

    run(check())


def test_the_certificate_file_may_hold_more_than_certificates(tmp_path, certificates):
    """A private key in it stays where it is."""
    ours, _ = certificates
    both = tmp_path / "both.pem"
    both.write_text(ours.key.read_text() + "\n" + ours.authority.read_text(), "utf-8")

    async def check():
        body = {"name": "Shed", "url": "https://radio.example"}
        async with platform(both) as p:
            admin = await p.administrator()
            made = await p.ask("enrolments.create", body, cookie=admin)
            authority = from_text(made.data["text"]).authority
            assert "PRIVATE" not in authority
            assert authority.strip() == ours.authority.read_text().strip()
            both.write_text("nothing", "utf-8")
            assert (await p.ask("enrolments.create", body, cookie=admin)).code == "unavailable"

    run(check())


@pytest.mark.parametrize(
    "spoil",
    [
        lambda text: text[:-20],
        lambda text: "x" + text,
        lambda text: text.replace(".", ""),
        lambda text: text + "é",
        lambda text: "",
        lambda text: text + "A" * 70_000,
    ],
)
def test_half_a_text_is_refused_and_not_repeated(spoil):
    text = as_text(Invitation(url="https://radio.example:8443", code="cje_secret"))
    assert from_text(f"  {text[:30]}\n{text[30:]} ").code == "cje_secret"
    with pytest.raises(ContractError) as refused:
        from_text(spoil(text))
    assert refused.value.code == "bad_record"
    assert "secret" not in str(refused.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://radio.example",
        "https://radio.example/path",
        "https://user@radio.example",
        "https://radio.example?x",
        "https://",
        "ftp://radio.example",
    ],
)
def test_a_machine_joins_over_https_only(url):
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            made = await p.ask("enrolments.create", {"name": "Shed", "url": url}, cookie=admin)
            assert made.code == "bad_record"

    run(check())


@pytest.mark.parametrize("header", [None, "Bearer cjn_" + "A" * 43, "Basic abc", "Bearer x\ty"])
def test_nobody_connects_without_the_key_of_a_machine(header):
    async def check():
        async with platform() as p:
            upgrade = {
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": base64.b64encode(bytes(16)).decode(),
            }
            if header:
                upgrade["Authorization"] = header
            answered = await p.raw("GET", "/node", headers=upgrade)
            assert (answered.status, answered.code) == (401, "not_signed_in")
            plain = await p.raw("GET", "/node", headers={"Authorization": "Bearer cjn_x"})
            assert plain.status in (400, 401)

    run(check())


def test_the_key_is_kept_whole_and_for_the_owner_of_the_folder(tmp_path):
    key = NodeKey(url="https://radio.example", node_id=new_id(IdKind.NODE), key="cjn_x")
    file = tmp_path / "node.json"
    (tmp_path / "node.json.new").write_text("left behind")
    if os.geteuid() == 0:
        os.chown(tmp_path, 4242, 4243)
    key.save(file)
    assert NodeKey.load(file) == key
    assert file.stat().st_mode & 0o777 == 0o600
    assert file.stat().st_uid == tmp_path.stat().st_uid
    assert [path.name for path in tmp_path.iterdir()] == ["node.json"]
    assert json.loads(file.read_text())["key"] == "cjn_x"


# --- a node that says what it likes ---


@contextlib.asynccontextmanager
async def fake(*radios, hello=True):
    """A platform whose own machine is played by the test."""
    async with platform() as p:
        admin = await p.administrator()
        async with FakeNode(p.paths.node_socket) as node:
            if hello:
                node.say(Hello(software="test", machine="test"), Inventory(radios=radios))
            yield p, admin, node


async def ready(p, admin, count=1):
    """The radios once they are there, all of them in service."""

    async def there():
        radios = await _radios(p, admin)
        return radios if len(radios) == count else None

    radios = await until(there)
    for radio in radios:
        place = {"device_id": radio["device"]["device_id"]}
        await p.ask("devices.change", {"enabled": True}, cookie=admin, places=place)
    return [radio["device"]["device_id"] for radio in radios]


@pytest.mark.parametrize(
    "text",
    [
        "{}",
        "[]",
        "nonsense",
        '{"type": "inventory", "radios": []}',
        '{"type": "hello", "highest_term": -1}',
        '{"type": "hello", "software": "a\\nb"}',
        '{"type": "hello", "highest_term": 9007199254740991}',
        "[" * 100_000,
    ],
)
def test_a_node_that_does_not_begin_properly_is_cut_off(text):
    async def check():
        async with fake(hello=False) as (p, _, node):
            await node.socket.send_str(text)
            await until(lambda: node.cut_off)
            assert p.controller.registry._links == {}
            assert p.controller.registry._terms == {}

    run(check())


def test_a_node_cannot_speak_about_the_radios_of_another():
    async def check():
        async with fake(stick("1-1")) as (p, admin, node):
            await ready(p, admin)
            known = p.controller.registry
            other = await known._database.run(
                lambda c: nodes.add_remote(c, "Shed", b"k" * 32, software="", machine="", now_us=1)
            )
            known.node_changed(other)
            row = registry._new_row(other.node_id, stick("9-9"), 1, Service.FOUND)
            known.refresh(row)
            # One that nobody knows was perhaps removed a moment ago. It must not run.
            gone = new_id(IdKind.DEVICE)
            node.say(_report(gone, SessionState.RUNNING), _report(gone, SessionState.CLOSED))
            await until(lambda: node.got(Withdraw))
            await asyncio.sleep(0.1)
            assert [message.device_id for message in node.got(Withdraw)] == [gone]
            assert not node.cut_off
            node.say(_report(row.device_id, SessionState.RUNNING))
            await until(lambda: node.cut_off)
            assert known.radio(row.device_id).session is None

    run(check())


def _report(device_id, state, term=1, fence=1, **more):
    return Report(device_id=device_id, term=term, fence=fence, state=state, **more)


def test_a_node_that_talks_without_end_does_not_stop_the_others():
    async def check():
        async with fake() as (p, admin, node):
            began = time.monotonic()
            for _ in range(15):
                node.say(Inventory(radios=(stick("1-1"),)), Inventory(radios=()))
            node.say(Inventory(radios=(stick("1-1"), stick("1-2"))))
            slowest = 0.0
            while len(await _radios(p, admin)) < 2:
                asked = time.monotonic()
                await p.ask("account.read", cookie=admin)
                slowest = max(slowest, time.monotonic() - asked)
                await asyncio.sleep(0.02)
            # Ten of them in a second, because each can mean something to store.
            assert time.monotonic() - began > 2.0
            assert slowest < 0.5
            assert not node.cut_off

    run(check())


def test_what_was_only_seen_makes_room_for_what_is_there():
    """A server can name other radios each time that it is asked."""

    async def check():
        many = tuple(stick(f"1-{n:02}") for n in range(MOST_RADIOS))
        async with fake(*many) as (p, admin, node):
            known = p.controller.registry.radios

            def connected():
                return {r.row.found.place for r in known.values() if r.connected}

            await until(lambda: len(connected()) == MOST_RADIOS)
            for place, enabled in (("1-05", True), ("1-63", False)):
                (used,) = (i for i, r in known.items() if r.row.found.place == place)
                await p.ask(
                    "devices.change",
                    {"enabled": enabled},
                    cookie=admin,
                    places={"device_id": used},
                )
            node.say(Inventory(radios=tuple(stick(f"2-{n:02}") for n in range(MOST_RADIOS))))
            await until(lambda: connected() == {f"2-{n:02}" for n in range(MOST_RADIOS - 2)})
            # What somebody has decided about stays, although it is gone.
            places = [radio["device"]["locator"] for radio in await _radios(p, admin)]
            assert len(places) == MOST_RADIOS
            assert {place for place in places if "@1-" in place} == {
                "usb:0bda:2838:@1-05",
                "usb:0bda:2838:@1-63",
            }
            # No more go than have to, and the one that is there goes last.
            node.say(Inventory(radios=(stick("2-61"),)))
            await until(lambda: connected() == {"2-61"})
            node.say(Inventory(radios=(stick("2-61"), stick("3-1"), stick("3-2"))))
            await until(lambda: connected() == {"2-61", "3-1", "3-2"})
            assert len(await _radios(p, admin)) == MOST_RADIOS
            assert not node.cut_off

    run(check())


def test_more_radios_than_there_is_room_for(caplog):
    async def check():
        many = tuple(stick(f"1-{n}") for n in range(MOST_RADIOS))
        async with fake(*many) as (p, admin, node):
            await ready(p, admin, MOST_RADIOS)
            node.say(Inventory(radios=(stick("2-1"),)))
            await until(lambda: all(not r.connected for r in p.controller.registry.radios.values()))
            assert len(await _radios(p, admin)) == MOST_RADIOS
            assert "more than 64 radios" in caplog.text
            assert not node.cut_off

    run(check())


def test_a_stick_in_another_socket_is_the_same_stick():
    async def check():
        first = (stick("1-1", "A"), stick("1-2", "B"), stick("1-3", "same"), stick("1-4", "same"))
        async with fake(*first) as (p, admin, node):
            await ready(p, admin, 4)
            before = {
                r["device"]["locator"]: r["device"]["device_id"] for r in await _radios(p, admin)
            }
            node.say(
                Inventory(
                    radios=(
                        # Exchanged, so each is known by its own number.
                        stick("1-2", "A"),
                        stick("1-1", "B"),
                        # Both have the same number, so nobody can tell which is which.
                        stick("1-5", "same"),
                        stick("1-6", "same"),
                    )
                )
            )

            async def moved():
                radios = [r["device"] for r in await _radios(p, admin)]
                return radios if len(radios) == 6 else None

            after = {r["device_id"]: (r["locator"], r["state"]) for r in await until(moved)}
            assert after[before["usb:0bda:2838:A@1-1"]] == ("usb:0bda:2838:A@1-2", "ready")
            assert after[before["usb:0bda:2838:B@1-2"]] == ("usb:0bda:2838:B@1-1", "ready")
            states = sorted(state for place, state in after.values() if "same" in place)
            assert states == ["found", "found", "lost", "lost"]

    run(check())


@contextlib.asynccontextmanager
async def reserved():
    """One radio of the test's own node, in service and reserved."""
    async with fake(stick("1-1")) as (p, admin, node):
        device_id = (await ready(p, admin))[0]
        place = {"device_id": device_id}

        async def ask(name, body=None):
            return await p.ask(name, body, cookie=admin, places=place)

        assert (await ask("lease.take", {})).status == 200
        await until(lambda: node.got(Grant))
        yield p, node, ask, device_id


async def _answer(node, count=1, **done):
    """Answer the next order as a node would."""
    await until(lambda: len(node.got(Order)) >= count)
    order = node.got(Order)[count - 1]
    in_force = order.wanted and ReceiverConfiguration(
        device_id=order.device_id,
        run=7,
        revision=1,
        centre_hz=order.wanted.centre_hz,
        sample_rate_sps=order.wanted.sample_rate_sps,
    )
    node.say(Done(order=order.order, configuration=in_force, **done))


def test_an_open_radio_that_falls_silent_is_not_shown_as_running():
    async def check():
        async with reserved() as (p, node, ask, device_id):
            opening = asyncio.create_task(ask("session.open", SETTINGS))
            await _answer(node)
            assert (await opening).data["state"] == "running"
            known = p.controller.registry
            node.say(_report(device_id, SessionState.RUNNING, samples=5))
            await until(lambda: known.radio(device_id).session.samples == 5)
            known._clock = lambda: time.monotonic() + 3.0

            async def state():
                found = (await ask("devices.read")).data["session"]
                return found["state"], found["error"]

            async def silent():
                return await state() == ("recovering", "no_answer")

            await until(silent)
            node.say(_report(device_id, SessionState.RUNNING, samples=6))
            await until(lambda: known.radio(device_id).session.samples == 6)
            assert await state() == ("running", None)
            known._clock = lambda: time.monotonic() + 3.0 + LEASE_S
            session = await until(lambda: _ended(ask))
            assert (session["state"], session["error"]) == ("failed", "no_answer")
            await until(lambda: node.got(Order)[-1].action is Action.CLOSE)

    run(check())


async def _ended(ask):
    session = (await ask("devices.read")).data["session"]
    return session if session["ended_at"] else None


def test_a_radio_that_opens_too_late_is_closed_again(monkeypatch):
    monkeypatch.setitem(links._ORDER_S, Action.OPEN, 0.3)

    async def check():
        async with reserved() as (_, node, ask, device_id):
            assert (await ask("session.open", SETTINGS)).code == "no_answer"
            assert [order.action for order in node.got(Order)] == [Action.OPEN, Action.CLOSE]
            assert (await ask("devices.read")).data["device"]["state"] == "ready"
            # It did not hear that, and says that the radio runs.
            node.say(_report(device_id, SessionState.RUNNING))
            await until(lambda: len(node.got(Order)) == 3)
            assert node.got(Order)[-1].action is Action.CLOSE
            # An answer to an order that nobody waits for any more changes nothing.
            await _answer(node)
            assert (await ask("devices.read")).data["session"]["state"] == "failed"

    run(check())


def test_a_radio_that_runs_for_nobody_is_taken_back():
    async def check():
        async with reserved() as (_, node, ask, device_id):
            old = node.got(Grant)[-1]
            assert (await ask("lease.give")).status == 204
            await until(lambda: len(node.got(Withdraw)) == 1)
            node.say(_report(device_id, SessionState.RUNNING, old.term, old.fence))
            await until(lambda: len(node.got(Withdraw)) == 2)
            assert node.got(Withdraw)[-1].fence == old.fence
            node.say(_report(device_id, SessionState.CLOSED, old.term, old.fence))
            await asyncio.sleep(0.1)
            assert len(node.got(Withdraw)) == 2

    run(check())


def test_a_connection_that_breaks_during_an_order():
    async def check():
        async with reserved() as (_, node, ask, _device_id):
            opening = asyncio.create_task(ask("session.open", SETTINGS))
            await until(lambda: node.got(Order))
            await node.socket.close()
            assert (await opening).code == "node_offline"
            radio = (await ask("devices.read")).data
            assert (radio["session"]["state"], radio["session"]["error"]) == (
                "failed",
                "node_offline",
            )
            assert (await ask("session.open", SETTINGS)).code == "node_offline"
            assert (await ask("lease.take", {})).status == 200  # kept, it may come back

    run(check())


def test_the_newest_connection_of_a_machine_counts():
    async def check():
        async with fake(stick("1-1")) as (p, admin, node):
            await ready(p, admin)
            async with FakeNode(p.paths.node_socket) as second:
                second.say(Hello(), Inventory(radios=(stick("1-1"),)))
                await until(lambda: node.cut_off)
                await asyncio.sleep(0.1)
                assert (await _radios(p, admin))[0]["device"]["state"] == "ready"
                assert not second.cut_off

    run(check())


def test_what_a_replaced_connection_still_says_does_not_count():
    async def check():
        async with reserved() as (p, node, ask, device_id):
            opening = asyncio.create_task(ask("session.open", SETTINGS))
            await _answer(node)
            await opening
            known = p.controller.registry
            session, first = known.radio(device_id), known._links[known.local_id]
            gate = asyncio.Event()

            async def held_back(_):
                await gate.wait()

            first._came = held_back
            node.say(_report(device_id, SessionState.RUNNING, samples=999))
            await asyncio.sleep(0.1)
            async with FakeNode(p.paths.node_socket) as second:
                second.say(Hello(), Inventory(radios=(stick("1-1"),)))
                await until(lambda: known._links[known.local_id] is not first)
                second.say(_report(device_id, SessionState.RUNNING, samples=5))
                await until(lambda: session.session.samples == 5)
                gate.set()
                await until(lambda: node.cut_off)
                await asyncio.sleep(0.1)
                assert session.session.samples == 5

    run(check())


def test_only_dsp_speaks_for_this_machine(monkeypatch):
    async def check():
        async with platform() as p:
            await p.administrator()
            monkeypatch.setattr(service, "expected_uid", lambda *_, **__: 1)
            await p.restart_controller()
            for path in (p.paths.node_socket, p.paths.controller_socket):
                async with ways.Local(path) as way:
                    with pytest.raises(ways.Unreachable, match="status 403"):
                        await way.connect({KEY_HEADER: "cjn_x"})

    run(check())


def test_new_radios_wait_until_there_is_room_on_the_disk():
    async def check():
        async with fake(stick("1-1", "A")) as (p, admin, node):
            await ready(p, admin)
            now = Inventory(radios=(stick("1-9", "A"), stick("1-2")))
            with full_disk():
                node.say(now)
                known = p.controller.registry
                await until(lambda: [r.row.found.place for r in known.radios.values()] == ["1-9"])
                assert (await _radios(p, admin))[0]["device"]["state"] == "ready"
                assert not node.cut_off
            node.say(now)
            assert len(await ready(p, admin, 2)) == 2

    run(check())


# --- what a machine that joined can and cannot do to the others ---


async def shed(p, admin):
    """Another machine that has joined and was let in: its id and its key."""
    wish = {"name": "Shed", "url": "https://radio.example"}
    made = await p.ask("enrolments.create", wish, cookie=admin)
    code = from_text(made.data["text"]).code
    joined = (await p.ask("nodes.join", {"code": code})).data
    place = {"node_id": joined["node_id"]}
    let_in = await p.ask("nodes.change", {"admitted": True}, cookie=admin, places=place)
    assert let_in.data["state"] == "offline"
    return joined["node_id"], joined["key"]


@pytest.mark.parametrize("operation", ["nodes.change", "nodes.remove"])
def test_a_machine_that_is_shut_out_while_it_connects_stays_out(operation):
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            node_id, key = await shed(p, admin)
            known = p.controller.registry
            store = known._database.run

            async def meanwhile(work):
                """The administrator is a little faster than the rest of the connection."""
                result = await store(work)
                known._database.run = store
                body = {"admitted": False} if operation == "nodes.change" else None
                done = await p.ask(operation, body, cookie=admin, places={"node_id": node_id})
                assert done.status in (200, 204)
                return result

            async with FakeNode(p.paths.controller_socket, key) as node:
                known._database.run = meanwhile
                node.say(Hello(), Inventory(radios=(stick("1-1"),)))
                await until(lambda: node.cut_off)
            assert known._links == {}
            assert await _radios(p, admin) == []

    run(check())


def test_the_terms_of_one_machine_are_not_those_of_another():
    async def check():
        async with fake(stick("1-1")) as (p, admin, node):
            _, key = await shed(p, admin)
            for highest in (900, 901, 950):
                # 900 it had claimed first. 901 it has from us, so nothing changes.
                async with FakeNode(p.paths.controller_socket, key) as other:
                    other.say(Hello(highest_term=highest), Inventory(radios=(stick("9-9"),)))
                    here, there = await ready(p, admin, 2)
                    place = {"device_id": there}
                    await until(lambda there=there: p.controller.registry.radio(there).connected)
                    lease = await p.ask("lease.take", {}, cookie=admin, places=place)
                    assert lease.data["term"] == {900: 901, 901: 901, 950: 951}[highest]
                    await until(lambda other=other: other.got(Grant))
                    await p.ask("lease.give", cookie=admin, places=place)
            lease = await p.ask("lease.take", {}, cookie=admin, places={"device_id": here})
            assert lease.data["term"] == 1
            assert not node.cut_off

    run(check())


def test_messages_of_no_known_kind_count_as_well():
    async def check():
        async with fake() as (p, admin, node):
            began = time.monotonic()
            for _ in range(450):
                await node.socket.send_str('{"type": "gossip"}')
            node.say(Inventory(radios=(stick("1-1"),)))
            await until(lambda: _radios(p, admin))
            assert time.monotonic() - began > 1.9
            # A long one counts as many.
            began = time.monotonic()
            for _ in range(8):
                await node.socket.send_str(json.dumps({"type": "gossip", "text": "x" * 250_000}))
            node.say(Inventory(radios=(stick("1-1"), stick("1-2"))))

            async def both():
                return len(await _radios(p, admin)) == 2

            await until(both)
            assert time.monotonic() - began > 0.9
            assert not node.cut_off

    run(check())


def test_two_connections_of_one_machine_find_a_radio_once():
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            known = p.controller.registry
            store = known._database.run

            async def slowly(work):
                await asyncio.sleep(0.15)
                return await store(work)

            known._database.run = slowly
            async with (
                FakeNode(p.paths.node_socket) as first,
                FakeNode(p.paths.node_socket) as second,
            ):
                first.say(Hello(), Inventory(radios=(stick("1-1"),)))
                await asyncio.sleep(0.2)
                second.say(Hello(), Inventory(radios=(stick("1-1"),)))
                # The other one is cut off, and what it still says does not count.
                first.say(Inventory(radios=()))
                await until(lambda: first.cut_off)
                await asyncio.sleep(0.6)
                (radio,) = await _radios(p, admin)
                assert radio["device"]["state"] == "found"

    run(check())


@pytest.mark.parametrize(
    ("answer", "code", "detail"),
    [
        ({"code": "no_such_word"}, "radio_failed", "no_such_word"),
        ({"code": "radio_busy", "detail": "by another"}, "radio_busy", "by another"),
        # Text that turns itself round, or that is a book, is no answer at all.
        ({"code": "radio_busy", "detail": "a\u202eb"}, "node_offline", None),
        ({"code": "radio_busy", "detail": "x" * 81}, "node_offline", None),
    ],
)
def test_what_a_machine_says_about_a_failure(answer, code, detail):
    async def check():
        async with reserved() as (_, node, ask, _device_id):
            opening = asyncio.create_task(ask("session.open", SETTINGS))
            await until(lambda: node.got(Order))
            order = node.got(Order)[0].order
            said = {"type": "done", "order": order, "problem": answer}
            await node.socket.send_str(json.dumps(said))
            refused = await opening
            assert refused.code == code
            if detail is not None:
                assert refused.data["error"]["detail"] == detail

    run(check())


def test_a_machine_that_mixes_its_radios_up():
    async def check():
        async with reserved() as (p, node, ask, device_id):
            opening = asyncio.create_task(ask("session.open", SETTINGS))
            await until(lambda: node.got(Order))
            order = node.got(Order)[0]
            other = ReceiverConfiguration(
                device_id=new_id(IdKind.DEVICE),
                run=1,
                revision=1,
                centre_hz=100_000_000,
                sample_rate_sps=1_000_000,
            )
            node.say(Done(order=order.order, configuration=other))
            assert (await opening).code == "radio_failed"
            assert (await ask("devices.read")).data["session"]["state"] == "failed"
            report = {
                "type": "report",
                "device_id": device_id,
                "term": 1,
                "fence": 1,
                "state": "running",
                "configuration": json.loads(encode(other)),
            }
            await node.socket.send_str(json.dumps(report))
            await until(lambda: node.cut_off)
            assert p.controller.registry.radio(device_id).open_session is None

    run(check())


def test_what_a_radio_offers_belongs_to_its_driver_and_is_not_endless(monkeypatch):
    async def check():
        async with reserved() as (p, node, ask, device_id):
            offered = SimulatedRadio(ROOT, Description(), device_id).capabilities
            opening = asyncio.create_task(ask("session.open", SETTINGS))
            await _answer(node)
            await opening
            known = p.controller.registry.radio(device_id)
            monkeypatch.setattr(registry, "_LONGEST_OFFER", 100)
            node.say(_report(device_id, SessionState.RUNNING, samples=1, capabilities=offered))
            await until(lambda: known.session.samples == 1)
            assert known.row.capabilities is None
            monkeypatch.undo()
            node.say(_report(device_id, SessionState.RUNNING, capabilities=offered))
            await until(lambda: known.row.capabilities == offered)
            node.say(Inventory(radios=(seen_by("rtlsdr", "simulated"),)))
            await until(lambda: known.row.found.drivers == ("rtlsdr", "simulated"))
            assert (known.row.driver, known.row.capabilities) == ("simulated", offered)
            assert (await ask("devices.change", {"driver": "rtlsdr"})).status == 200
            assert (known.row.driver, known.row.capabilities) == ("rtlsdr", None)
            assert not node.cut_off

    run(check())


def seen_by(*drivers):
    return msgspec.structs.replace(stick("1-1"), drivers=drivers)


def test_the_driver_is_the_first_choice_until_somebody_decides():
    """The drivers do not see a new radio at the same moment."""

    async def check():
        async with fake(seen_by("soapy")) as (p, admin, node):

            async def radio(*drivers):
                async def there():
                    radios = await _radios(p, admin)
                    device = radios[0]["device"] if radios else {}
                    return device if device.get("drivers") == list(drivers) else None

                return await until(there)

            assert (await radio("soapy"))["driver"] == "soapy"
            node.say(Inventory(radios=(seen_by("rtlsdr", "soapy"),)))
            device = await radio("rtlsdr", "soapy")
            assert device["driver"] == "rtlsdr"
            places = {"device_id": device["device_id"]}

            async def put(**fields):
                answered = await p.ask("devices.change", fields, cookie=admin, places=places)
                assert answered.status == 200

            async def plugged_in_again(first):
                """The driver that is left after another moment."""
                for drivers in ((first,), ("rtlsdr", "soapy")):
                    node.say(Inventory(radios=()))
                    await until(
                        lambda: not p.controller.registry.radio(places["device_id"]).connected
                    )
                    node.say(Inventory(radios=(seen_by(*drivers),)))
                    seen = await radio(*drivers)
                return seen["driver"]

            assert await plugged_in_again("soapy") == "rtlsdr"
            # Chosen, although it is not in service yet.
            await put(driver="soapy")
            assert await plugged_in_again("rtlsdr") == "soapy"
            await put(driver="rtlsdr", enabled=True)
            assert await plugged_in_again("soapy") == "rtlsdr"

    run(check())


def test_when_a_machine_was_last_heard():
    async def check():
        async with fake() as (p, admin, node):

            async def heard():
                machine = (await p.ask("nodes.list", cookie=admin)).data["nodes"][0]
                return machine["state"], dt.datetime.fromisoformat(machine["last_seen_at"])

            await until(lambda: p.controller.registry._links)
            await asyncio.sleep(0.5)
            node.say(Inventory(radios=()))
            await asyncio.sleep(0.1)
            state, since = await heard()
            assert state == "online"
            await node.socket.close()
            await until(lambda: not p.controller.registry._links)
            state, after = await heard()
            assert state == "offline"
            assert after >= since

    run(check())


def test_a_line_that_carries_nothing_any_more(tmp_path, certificates):
    """Neither end is told. The radio must be back within ten seconds, and must not be
    shown as running in the meantime."""
    ours, _ = certificates

    async def check():
        async with platform(ours.authority) as p, Front(p.address, ours) as front:
            admin = await p.administrator()
            node_id, key = await shed(p, admin)
            authority = ours.authority.read_text("utf-8")
            own = NodeKey(url=front.url, authority=authority, node_id=node_id, key=key)
            with another_machine(tmp_path) as paths:
                async with Machine(paths, own) as machine:
                    machine.plug()
                    place = {"device_id": (await ready(p, admin))[0]}
                    for name, body in (("lease.take", {}), ("session.open", SETTINGS)):
                        done = await p.ask(name, body, cookie=admin, places=place)
                        assert done.status == 200, done.data
                    known = p.controller.registry
                    session = known.radio(place["device_id"])
                    first = known._links[node_id]
                    front.swallow()
                    began = time.monotonic()
                    await until(lambda: session.session.state is SessionState.RECOVERING)
                    assert time.monotonic() - began < 5
                    await until(lambda: known._links.get(node_id) not in (None, first))
                    await until(lambda: session.session.state is SessionState.RUNNING)
                    assert time.monotonic() - began < 10
                    assert session.session.reconnects == 0

    run(check())


def test_a_long_text_can_be_pasted_into_a_terminal(tmp_path, certificates):
    """A terminal cuts a line after 4095 characters, and shows what is typed."""
    ours, _ = certificates
    code = "cje_" + "A" * 43
    authority = ours.authority.read_text("utf-8") * 8
    text = as_text(Invitation(url="https://127.0.0.1:1", authority=authority, code=code))
    assert len(text) > 5_000
    ours_end, its_end = os.openpty()
    try:
        with subprocess.Popen(
            [
                *(sys.executable, "-m", "cookie_jar_sdr.sdrctl", "join"),
                *("--file", str(tmp_path / "node.json")),
            ],
            stdin=its_end,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
            text=True,
        ) as process:
            assert "Paste the text" in process.stdout.readline()
            time.sleep(0.2)
            for at in range(0, len(text), 1000):
                os.write(ours_end, text[at : at + 1000].encode())
                time.sleep(0.02)
            os.write(ours_end, b"\r")
            _, said = process.communicate(timeout=20)
        assert process.returncode == os.EX_TEMPFAIL
        assert "there is no connection" in said
        os.set_blocking(ours_end, False)
        with contextlib.suppress(BlockingIOError):
            assert text[:100] not in os.read(ours_end, 65536).decode()
        assert termios.tcgetattr(its_end)[3] & termios.ECHO
    finally:
        os.close(ours_end)
        os.close(its_end)
