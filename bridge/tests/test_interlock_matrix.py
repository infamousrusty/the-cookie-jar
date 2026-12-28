"""Who may run what: every command, through both doors of the bridge, in every state.

A command reaches a Biscuit of the bridge through the app's interface or over
MQTT. Three interlocks stand before an attack: the terms are accepted, the master
switch is on, and the command names itself in ``confirm``. The app's page asks the
last of them also of the commands that change a Biscuit for good. The tests run all
commands of the catalogue through the real doors (the interface's route, a
message on the command topic) and compare what is answered, what the Biscuit is
sent and what the audit log says with two tables that were written by hand:

* ``fixtures/interlock_matrix.v1.json``: which commands are for everyone, which
  change a Biscuit for good, and what becomes of the others in each state and
  through each door;
* ``fixtures/biscuit_frames.v1.json``: whether a command is an attack, whether it
  is audited, and the frame it makes.

The integration's doors are held to the same tables in
``tests/ha_integration/test_interlock_matrix.py``.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from on_record import on_record

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer

from biscuit_bridge import legal
from biscuit_bridge.acceptance import AcceptanceLedger
from biscuit_bridge.access import WRITE_HEADER
from biscuit_bridge.catalogue import CATALOGUE
from biscuit_bridge.commands import CONN_COMMANDS, DEVICE_COMMANDS, LOCAL_COMMANDS
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.runner import Runner
from biscuit_bridge.webui import build_app

FIXTURES = Path(__file__).parent / "fixtures"
ENTRIES = json.loads((FIXTURES / "biscuit_frames.v1.json").read_text(encoding="utf-8"))["catalogue"]
MATRIX = json.loads((FIXTURES / "interlock_matrix.v1.json").read_text(encoding="utf-8"))
BY_STATE = {
    (row["terms"], row["switch"], row["confirmation"]): row["answer"]
    for row in MATRIX["attacks"]["by_state"]
}
FOR_EVERYONE = MATRIX["other_commands"]["for_everyone"]
OF_THE_REST = MATRIX["other_commands"]["the_rest"]
PERMANENT = MATRIX["other_commands"]["permanent"]["commands"]
ON_THE_PAGE = MATRIX["other_commands"]["permanent"]["on the app's page"]
CONFIRMATIONS = ("none", "another's", "its own")
SENT = "sent"
ADDRESS = "02:00:00:00:00:02"


def _expected(door: str, key: str, state: tuple[bool, bool, str]) -> str:
    if key in PERMANENT and door == "interface":
        return ON_THE_PAGE[state[2]]
    if ENTRIES[key]["class"] != "attack":
        return SENT if key in FOR_EVERYONE else OF_THE_REST.get(door, SENT)
    return MATRIX["attacks"]["never"].get(door) or BY_STATE[state]


def _confirmation(kind: str, key: str) -> str:
    another = "atk_beacon_random" if key != "atk_beacon_random" else "atk_rickroll"
    return {"none": "", "another's": another, "its own": key}[kind]


@dataclass(frozen=True)
class Outcome:
    answer: str  # SENT, or why it was refused
    frames: tuple[str, ...]  # what the Biscuit was sent
    # In the audit log: event, command, class, source, the frame, detail.
    records: tuple[tuple[str, ...], ...]


def _outcome(door: str, key: str, answer: str, *, again: bool = False) -> Outcome:
    """What the answer has to come with.

    ``again``: just after the same command. Of an active scan that is only counted.
    """
    entry, case = ENTRIES[key], ENTRIES[key]["cases"][0]
    source = "mqtt" if door == "mqtt" else "interface"
    frames, records = (), (("refused", key, entry["class"], source, "", answer),)
    if answer == SENT:
        about = (key, entry["class"], source, case.get("shown", case["frame"]), "")
        frames = (case["frame"],)
        records = (("attempt", *about), ("sent", *about)) if entry["audited"] else ()
    if again and entry["class"] == "active":
        records = ()
    return Outcome(answer, frames, records)


class Door(MqttPublisher):
    """The real publisher without a broker: messages are given to it, answers are kept."""

    def connect(self) -> None:
        self.results: list[dict] = []

    def disconnect(self) -> None:
        pass

    def publish_command_result(self, result: dict) -> None:
        self.results.append(result)

    def arrives(self, command: dict) -> None:
        message = SimpleNamespace(payload=json.dumps(command).encode(), retain=False)
        self._handle_message(None, None, message)


class Biscuit:
    """Stands in for the Bluetooth link; notes what the audit log held at each frame."""

    is_connected = True
    runner: Runner | None = None  # once set, the Biscuit confirms its stops to it

    def __init__(self, records) -> None:
        self.sent: list[str] = []
        self.on_record: list[int] = []
        self._records = records

    async def send(self, frame: str) -> None:
        self.on_record.append(len(self._records()))
        self.sent.append(frame)
        if self.runner is not None and "stop" in frame:
            self.runner._on_line(f"RSP:{frame.split(':')[1]}:OK")

    async def disconnect(self) -> None:
        self.is_connected = False


class Bench:
    """A running bridge with a Biscuit connected, and both of its doors."""

    def __init__(self, tmp_path: Path, *, terms: bool, switch: bool) -> None:
        cfg = BridgeConfig()
        cfg.transport = "uart"  # no search for Biscuits runs by itself
        cfg.mqtt.host, cfg.mqtt.tls = "127.0.0.1", False
        cfg.attacks.enabled = switch
        cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
        cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
        self.pub = Door(cfg)
        self.runner = Runner(cfg, self.pub)
        self.biscuit = Biscuit(self.records)
        if terms:
            self._accept(cfg)

    @staticmethod
    def _accept(cfg: BridgeConfig) -> None:
        variant = legal.variant_for(cfg.legal.region)
        AcceptanceLedger(cfg.legal.acceptance_log).record(
            legal.AcceptanceRecord(
                device_id=cfg.node.node_id,
                region=cfg.legal.region,
                terms_version=variant.version,
                terms_sha256=variant.sha256,
                accepted_by="A Person",
                accepted_at="2026-12-13T10:00:00.000+00:00",
            )
        )

    def records(self) -> list[dict]:
        return on_record(self.runner)

    async def __aenter__(self) -> Bench:
        self.runner._ble = self.biscuit  # type: ignore[assignment]
        self._running = asyncio.create_task(self.runner.run())
        self._client = TestClient(TestServer(build_app(self.runner, (), None, None)))
        await self._client.start_server()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self._client.close()
        self.runner.stop()
        await asyncio.wait_for(self._running, 5)

    async def _answer(self) -> str:
        """The bridge's own answer to the command given last."""
        deadline = time.monotonic() + 10
        while not self.pub.results:
            assert time.monotonic() < deadline, "no answer"
            await asyncio.sleep(0)
        [result] = self.pub.results
        return SENT if result["ok"] else result["error"]

    async def through(self, door: str, command: dict) -> Outcome:
        frames, records = len(self.biscuit.sent), len(self.records())
        self.pub.results.clear()
        if door == "interface":
            reply = await self._client.post(
                "/app/api/control/devices/local/command",
                json={**command, "address": self.runner.connected or ADDRESS},
                headers={WRITE_HEADER: "1"},
            )
            if reply.status != 202:
                said = await reply.json()
                assert reply.status == (422 if "reason" in said else 400) and not self.pub.results
                answer = said.get("reason") or said["error"]
            else:
                answer = await self._answer()
        elif door == "mqtt":
            self.pub.arrives(command)
            answer = await self._answer()
        else:  # from inside the bridge, past both doors
            await self.runner.submit_command(command)
            answer = await self._answer()
        return Outcome(
            answer,
            tuple(self.biscuit.sent[frames:]),
            tuple(
                tuple(r[n] for n in ("event", "command", "class", "source", "frame", "detail"))
                for r in self.records()[records:]
            ),
        )


def _run_command(key: str, confirm: str) -> dict:
    args = ENTRIES[key]["cases"][0]["args"]
    return {"command": "run", "key": key, "args": args, "confirm": confirm}


def test_the_table_has_a_row_for_every_state():
    states = list(itertools.product((False, True), (False, True), CONFIRMATIONS))
    assert list(BY_STATE) == states
    assert tuple(ON_THE_PAGE) == CONFIRMATIONS


def test_the_catalogue_marks_what_changes_a_biscuit_for_good():
    """No attack is among them: those ask for the same, and for more."""
    assert sorted(s.key for s in CATALOGUE if s.permanent) == PERMANENT
    assert {ENTRIES[key]["class"] for key in PERMANENT} == {"managing"}


@pytest.mark.parametrize("switch", [False, True], ids=["switch off", "switch on"])
@pytest.mark.parametrize("terms", [False, True], ids=["terms open", "terms accepted"])
@pytest.mark.parametrize("door", ["interface", "mqtt"])
def test_every_command_in_every_state(tmp_path, door, terms, switch):
    async def go() -> dict:
        async with Bench(tmp_path, terms=terms, switch=switch) as bench:
            return {
                (key, kind): await bench.through(door, _run_command(key, _confirmation(kind, key)))
                for key in ENTRIES
                for kind in CONFIRMATIONS
            }

    for (key, kind), outcome in asyncio.run(go()).items():
        expected = _expected(door, key, (terms, switch, kind))
        again = kind != CONFIRMATIONS[0]
        assert outcome == _outcome(door, key, expected, again=again), f"{key}, {kind}"


def test_the_commands_outside_the_catalogue_are_still_taken_over_mqtt(tmp_path, monkeypatch):
    commands = MATRIX["outside_the_catalogue"]["over_mqtt"]
    assert {c["command"] for c in commands} == DEVICE_COMMANDS | CONN_COMMANDS | LOCAL_COMMANDS
    done = []

    async def go() -> list[Outcome]:
        async with Bench(tmp_path, terms=False, switch=False) as bench:

            def stands_in(name: str) -> Callable[..., Awaitable[None]]:
                async def did(*args) -> None:
                    done.append((name, *args))
                    bench.runner._reply({"command": name}, ok=True)

                return did

            for name in ("connect", "disconnect", "release"):  # there is no Bluetooth here
                monkeypatch.setattr(bench.runner, f"_{name}", stands_in(name))
            search = stands_in("discover")
            monkeypatch.setattr(
                bench.runner, "_search_on_request", lambda: asyncio.ensure_future(search())
            )
            return [
                await bench.through("mqtt", {k: v for k, v in command.items() if k != "frame"})
                for command in commands
            ]

    outcomes = asyncio.run(go())
    assert outcomes == [Outcome(SENT, tuple(c[k] for k in c if k == "frame"), ()) for c in commands]
    assert done == [
        ("discover",),
        ("connect", "02:00:00:00:00:02"),
        ("release",),
        ("disconnect",),
    ]


def test_a_command_is_on_record_before_it_is_sent(tmp_path):
    """So that what the Biscuit was asked to do is known, whatever happens next."""
    audited = [key for key, entry in ENTRIES.items() if entry["audited"]]

    async def go() -> Biscuit:
        async with Bench(tmp_path, terms=True, switch=True) as bench:
            bench.biscuit.runner = bench.runner
            for key in audited:
                await bench.through("interface", _run_command(key, key))
            return bench.biscuit

    # The attempts so far, what came of those before, and this one. The last is the stop
    # that the end of the bridge sends by itself (ADR-0047).
    *commands, _stop = asyncio.run(go()).on_record
    assert commands == list(range(1, 2 * len(audited), 2))


def test_a_command_that_waited_is_not_sent_to_another_biscuit(tmp_path):
    """Between the request and its turn, a connect that came before it is carried out."""
    asked = _run_command("fw_updateall", "fw_updateall")

    async def go() -> tuple[Outcome, str, Outcome]:
        async with Bench(tmp_path, terms=True, switch=True) as bench:
            bench.runner.connected = ADDRESS
            queue_one = bench.runner.submit_command

            async def and_then_another(*args, **more) -> None:
                bench.runner.connected = "02:00:00:00:00:77"
                await queue_one(*args, **more)

            bench.runner.submit_command = and_then_another
            refused, told = await bench.through("interface", asked), bench.runner.problem
            bench.runner.submit_command = queue_one
            return refused, told, await bench.through("interface", asked)

    refused, told, sent = asyncio.run(go())
    assert refused == _outcome("interface", "fw_updateall", "other_biscuit")
    assert told == "other_biscuit"
    assert sent == _outcome("interface", "fw_updateall", SENT)


def test_without_a_biscuit_nothing_is_sent_and_the_attempt_is_on_record(tmp_path):
    async def go() -> dict:
        async with Bench(tmp_path, terms=True, switch=True) as bench:
            bench.biscuit.is_connected = False
            return {
                key: await bench.through("interface", _run_command(key, key)) for key in ENTRIES
            }

    for key, outcome in asyncio.run(go()).items():
        record = ("refused", key, ENTRIES[key]["class"], "interface", "", "not_connected")
        expected = (record,) if ENTRIES[key]["audited"] else ()
        assert outcome == Outcome("not_connected", (), expected), key


@pytest.mark.parametrize("word", ["run", "RUN", " run", "run ", "\tRun\n"])
@pytest.mark.parametrize("key", ["atk_rickroll", " atk_rickroll", "atk_rickroll "])
@pytest.mark.parametrize("door", ["inside", "mqtt"])
@pytest.mark.parametrize(
    "state", [(False, True, "its own"), (True, False, "its own"), (True, True, "none")]
)
def test_how_a_command_is_written_makes_no_difference(tmp_path, door, state, word, key):
    """Capitals and spaces are taken off once, before anything is decided.

    The interface's route takes neither; ``inside`` is the bridge behind it.
    """
    terms, switch, kind = state
    command = {"command": word, "key": key, "confirm": _confirmation(kind, "atk_rickroll")}

    async def go() -> Outcome:
        async with Bench(tmp_path, terms=terms, switch=switch) as bench:
            return await bench.through(door, command)

    expected = _expected(door, "atk_rickroll", state)
    assert asyncio.run(go()) == _outcome(door, "atk_rickroll", expected)


# -- a Biscuit that Home Assistant reaches -------------------------------------
#
# There the integration decides. The app's part is to hand on what was asked, no
# more and no less, and to say what the answer was. What changes a Biscuit for good
# is not handed on before it is confirmed.


class HomeAssistant:
    """Stands in for the integration at the other end."""

    def __init__(self, reason: str) -> None:
        self.asked: list[dict] = []
        self._reason = reason

    async def gates(self, _device_id: str, _key: str) -> bool:
        return True

    def in_order(self, _device_id: str) -> bool:
        return True

    async def command(
        self,
        device_id: str,
        key: str,
        *,
        args: str,
        confirm: str,
        user: str | None,
        objection: object = None,
    ) -> str:
        self.asked.append({"device": device_id, "key": key, "args": args, "confirm": confirm})
        if self._reason:
            raise HaDevicesError("command_refused", self._reason)
        return key


DEVICE = "abcdef0123456789"


@pytest.mark.parametrize("reason", ["", "attack_requires_confirm"], ids=["sent", "refused"])
def test_the_app_hands_on_what_was_asked_and_what_was_answered(tmp_path, reason):
    home_assistant = HomeAssistant(reason)
    asked = [
        _run_command(key, _confirmation(k, key)) for key in ENTRIES for k in ("none", "its own")
    ]

    async def go() -> list[tuple[int, dict]]:
        # All three interlocks of the app's own Biscuit are open: they say nothing
        # about one that Home Assistant reaches.
        bench = Bench(tmp_path, terms=True, switch=True)
        client = TestClient(TestServer(build_app(bench.runner, (), None, home_assistant)))
        await client.start_server()
        answers = []
        try:
            for command in asked:
                body = {name: command[name] for name in ("key", "args", "confirm")}
                reply = await client.post(
                    f"/app/api/control/devices/ha/{DEVICE}/command",
                    json=body,
                    headers={WRITE_HEADER: "1"},
                )
                answers.append((reply.status, await reply.json()))
        finally:
            await client.close()
        assert bench.biscuit.sent == []
        records.extend(tuple(r[n] for n in ("event", "command", "detail")) for r in bench.records())
        return answers

    records: list[tuple[str, ...]] = []
    answers = asyncio.run(go())
    kept = [c["key"] in PERMANENT and not c["confirm"] for c in asked]
    assert home_assistant.asked == [
        {"device": DEVICE, **{name: c[name] for name in ("key", "args", "confirm")}}
        for c, not_handed_on in zip(asked, kept, strict=True)
        if not not_handed_on
    ]
    assert sorted(records) == [("refused", key, "confirmation_required") for key in PERMANENT]
    for command, not_handed_on, (status, answer) in zip(asked, kept, answers, strict=True):
        if not_handed_on:
            assert (status, answer["error"]) == (400, "confirmation_required")
        elif reason:
            assert (status, answer["error"], answer["reason"]) == (422, "command_refused", reason)
        else:
            assert (status, answer) == (200, {"sent": command["key"]})
