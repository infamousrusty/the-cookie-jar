"""What the app's own devices hear goes to the receiver: once, only when asked for, and only
what may be kept."""

from __future__ import annotations

import asyncio
import json
import sys
from functools import partial
from pathlib import Path

import pytest

pytest.importorskip("aiohttp")

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER, REMOTE_USER_ID_HEADER, WRITE_HEADER
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.heard import HeardTable
from biscuit_bridge.identity import MacMode
from biscuit_bridge.parser import parse_line
from biscuit_bridge.receiver_errors import ReceiverError, ReceiverUnavailable
from biscuit_bridge.recorder import (
    FromAList,
    FromTheRadio,
    NotNow,
    Origin,
    Recorder,
    as_line,
    origins,
    result_as_line,
)
from biscuit_bridge.sighting import LowPowerObservation, Policy, sighting
from biscuit_bridge.webui import build_app

NOW = 1_790_000_000.0


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class Biscuit:
    """A live list, filled with the lines that a Biscuit prints."""

    def __init__(self, mode=MacMode.HASHED):
        self.clock = Clock()
        self.table = HeardTable(clock=self.clock)
        self.policy = Policy(mode, b"k" * 32, -100, self.table.ref_key)
        self.reader = FromAList(self.read, self.clock)

    async def read(self):
        return self.table.snapshot(1000)["items"]

    def says(self, *said):
        for one in said:
            obs = parse_line(one) if isinstance(one, str) else one
            if (seen := sighting(obs, self.policy)) is not None:
                self.table.note(seen)

    async def lines(self, after=0.0):
        self.clock.now += after
        return await self.reader.take()


NET = "DATA:AP:Home,02:00:00:00:00:01,6,-50,[WPA2-PSK]"
PHONE = "DATA:BT:Somebody's phone,02:00:00:00:00:02,-60,BLE"


def test_a_device_is_written_down_once_a_minute_with_how_often_it_was_heard():
    async def body():
        biscuit = Biscuit()
        await biscuit.reader.begin()
        biscuit.says(NET, NET)
        (line,) = await biscuit.lines()
        assert line == {
            **{"t": "wifi", "mac": "02:00:00:00:00:01", "ssid_hex": b"Home".hex()},
            **{"auth": "WPA2-PSK", "ch": 6, "rssi": -50, "n": 2, "ts": round(NOW * 1000)},
        }
        biscuit.says(NET)
        assert await biscuit.lines(20) == []
        biscuit.says(NET.replace("-50", "-39"))
        assert (await biscuit.lines(20))[0]["n"] == 2  # much nearer
        biscuit.says(NET)
        assert await biscuit.lines(20) == []
        (line,) = await biscuit.lines(60)
        # Said late, and with the time at which it was heard.
        assert (line["n"], line["ts"]) == (1, round((NOW + 40) * 1000))
        assert await biscuit.lines(600) == []

    asyncio.run(body())


def test_what_was_heard_before_the_switch_is_not_kept_afterwards():
    async def body():
        biscuit = Biscuit()
        biscuit.says(NET, PHONE)
        await biscuit.reader.begin()
        assert await biscuit.lines(120) == []
        biscuit.says(NET)
        assert [(line["t"], line["n"]) for line in await biscuit.lines()] == [("wifi", 1)]

    asyncio.run(body())


def test_a_list_that_was_emptied_counts_from_the_beginning():
    async def body():
        biscuit = Biscuit()
        await biscuit.reader.begin()
        biscuit.says(NET, NET, NET)
        await biscuit.lines()
        biscuit.table.clear()
        biscuit.says(NET)
        assert [line["n"] for line in await biscuit.lines(5)] == [1]

    asyncio.run(body())


@pytest.mark.parametrize("mode", [MacMode.HASHED, MacMode.TRUNCATED, MacMode.RAW])
def test_a_persons_device_has_the_name_that_the_operator_chose_for_it(mode):
    async def body():
        biscuit = Biscuit(mode)
        await biscuit.reader.begin()
        biscuit.says(PHONE)
        (line,) = await biscuit.lines()
        text = json.dumps(line)
        assert ("mac" in line) is (mode == MacMode.RAW)
        assert ("02:00:00:00:00:02" in text) is (mode == MacMode.RAW)
        assert line["t"] == "ble" and "found" not in line

    asyncio.run(body())


def test_what_is_never_kept():
    async def body():
        biscuit = Biscuit(MacMode.RAW)
        await biscuit.reader.begin()
        biscuit.says(
            "DATA:STA:02:00:00:00:00:03,02:00:00:00:00:01,6,-40",
            "DATA:PROBE:02:00:00:00:00:04,6,-40,Hotel",
        )
        assert len(biscuit.table) >= 1
        assert await biscuit.lines() == []

    asyncio.run(body())
    beacon = {
        **{"kind": "bt", "id": "a" * 24, "detail": "IBEACON", "rssi": -50, "channel": None},
        "name": "01234567-89AB-CDEF-0123-456789ABCDEF 1/2",
    }
    assert "name_hex" not in as_line(beacon, 1, 1)
    leaving = {
        **{"kind": "find", "what": "disconnect", "id": "b" * 24, "name": "", "rssi": -50},
        **{"detail": "DEAUTH one", "network": "02:00:00:00:00:01", "channel": 6},
    }
    assert as_line(leaving, 1, 1) is None
    thrown_out = as_line(leaving | {"id": leaving["network"]}, 1, 1)
    assert (thrown_out["found"], thrown_out["mac"]) == ("DISCONNECT_FRAMES", leaving["network"])


@pytest.mark.parametrize("address", ["02:00:00:00:00:00:00:09", "1A62/0001"])
def test_zigbee(address):
    async def body():
        biscuit = Biscuit(MacMode.RAW)
        await biscuit.reader.begin()
        biscuit.says(LowPowerObservation(address, "1A62", 15, -70, True))
        (line,) = await biscuit.lines()
        assert (line["t"], line["net"]) == ("zigbee", "1A62")
        assert (line["ch"], line["encrypted"]) == (15, True)
        assert line.get("mac", line.get("id")) == address

    asyncio.run(body())


RESULT = {
    **{"result_id": "res_1", "heard_at": "2026-09-21T14:13:20.000Z", "simulated": False},
    **{"subject_kind": "sensor", "subject": "k3v9s0q2", "id_mode": "keyed"},
    **{"frequency_hz": 433_920_000, "level_dbfs": -12.5},
    "fields": {"model": "Example-TH", "channel": "1", "battery_ok": True, "temperature_c": 4.5},
}


def test_what_the_radio_understood():
    assert result_as_line(RESULT) == {
        **{"t": "sensor", "ts": round(NOW * 1000), "model": "Example-TH", "id": "k3v9s0q2"},
        **{"khz": 433_920, "dbfs": -12.5, "readings": {"temperature_c": 4.5}},
    }
    aircraft = result_as_line(
        RESULT
        | {
            **{"subject_kind": "aircraft", "subject": "abc123"},
            "fields": {
                **{"call_sign": "EXAMPLE1", "altitude_ft": 31000.0, "speed_kn": 440.2},
                **{"latitude": 54.5, "longitude": -31.5, "squawk": "1000"},
            },
        }
    )
    assert (aircraft["at_lat"], aircraft["at_lon"], aircraft["alt_ft"]) == (54.5, -31.5, 31000)
    # Where it is, is not where it was heard.
    assert "lat" not in aircraft and aircraft["name_hex"] == b"EXAMPLE1".hex()


@pytest.mark.parametrize(
    "more",
    [
        {"simulated": True},
        {"subject": "", "subject_kind": "device"},
        {"subject_kind": "lora", "subject": ""},
        {"subject_kind": "station", "subject": "000000001"},
        {"subject_kind": "something-new"},
        {"heard_at": "yesterday"},
        {"fields": None},
    ],
)
def test_what_of_the_radio_is_not_kept(more):
    assert result_as_line(RESULT | more) is None


class Radio:
    """Answers as the platform does: the newest first, or the oldest first after a result."""

    def __init__(self, socket):
        self.results = []
        self._socket = socket

    def hears(self, *numbers):
        self.results += [RESULT | {"result_id": f"res_{n}", "subject": f"s{n}"} for n in numbers]

    async def __aenter__(self):
        async def answer(request):
            assert request.headers["X-Sdr-Person"] == "home-assistant"
            limit, after = int(request.query["limit"]), request.query.get("after")
            if after is None:
                return web.json_response({"results": self.results[::-1][:limit]})
            at = [one["result_id"] for one in self.results].index(after) + 1
            return web.json_response({"results": self.results[at : at + limit]})

        app = web.Application()
        app.router.add_get("/api/v1/decoder-results", answer)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.UnixSite(self._runner, self._socket).start()
        return self

    async def __aexit__(self, *_):
        await self._runner.cleanup()


class Receiver:
    """The receiver's end. ``fails`` with an error for as long as it is set."""

    def __init__(self):
        self.fails = None
        self.batches = []

    async def keep(self, **said):
        if self.fails is not None:
            raise self.fails
        self.batches.append(said)
        return len(said["lines"])

    @property
    def who(self):
        return [
            line.get("id", line.get("mac")) for batch in self.batches for line in batch["lines"]
        ]


def _recorder(path, receiver, *origins):
    async def listed():
        return list(origins)

    return Recorder(path / "keeping.json", receiver, listed)


def test_the_radio_is_read_on_where_it_was_left_also_after_a_start(tmp_path):
    async def body():
        receiver = Receiver()
        socket = str(tmp_path / "radio.sock")
        origin = Origin("radio", "decoders", "Radio", lambda: FromTheRadio(socket))
        async with Radio(socket) as radio:
            radio.hears(1, 2)
            recorder = _recorder(tmp_path, receiver, origin)
            assert await recorder.switch("radio/decoders", True)
            await recorder.round()
            assert receiver.batches == []
            radio.hears(3)
            await recorder.round()
            assert receiver.who == ["s3"]
            # The receiver is away: it is asked for again, and not left out.
            receiver.fails = ReceiverUnavailable()
            radio.hears(4)
            await recorder.round()
            recorder = _recorder(tmp_path, receiver, origin)
            await recorder.round()
            receiver.fails = None
            radio.hears(5)
            await recorder.round()
            await recorder.round()
            assert receiver.who == ["s3", "s4", "s5"]
        await recorder.round()
        (one,) = await recorder.status()
        assert (one["problem"], one["is_on"], one["stored"]) == ("away", True, 2)

    asyncio.run(body())


def test_a_long_absence_is_caught_up_with_in_steps(tmp_path):
    async def body():
        socket = str(tmp_path / "radio.sock")
        async with Radio(socket) as radio:
            radio.hears(0)
            reader = FromTheRadio(socket)
            await reader.begin()
            radio.hears(*range(1, 1001))
            found = [len(await reader.take()) for _ in range(4)]
            assert found == [400, 400, 200, 0]

    asyncio.run(body())


def _with_biscuit(tmp_path, body):
    async def whole():
        biscuit, receiver = Biscuit(), Receiver()
        read = partial(FromAList, biscuit.read, biscuit.clock)
        origin = Origin("local", "biscuit", "Biscuit", read)
        await body(biscuit, receiver, _recorder(tmp_path, receiver, origin))

    asyncio.run(whole())


def test_nothing_goes_anywhere_until_somebody_switches_it_on_and_after_it_is_off(tmp_path):
    async def body(biscuit, receiver, recorder):
        biscuit.says(NET)
        await recorder.round()
        assert not (tmp_path / "keeping.json").exists()
        assert not await recorder.switch("board/none", True)
        assert await recorder.switch("local/biscuit", True)
        biscuit.says(PHONE)
        await recorder.round()
        assert len(receiver.batches) == 1
        assert await recorder.switch("local/biscuit", False)
        biscuit.says(NET)
        biscuit.clock.now += 100
        await recorder.round()
        assert len(receiver.batches) == 1
        assert json.loads((tmp_path / "keeping.json").read_text())["on"] == {}

    _with_biscuit(tmp_path, body)


def test_a_batch_waits_until_it_is_stored_and_keeps_its_number(tmp_path):
    async def body(biscuit, receiver, recorder):
        await recorder.switch("local/biscuit", True)
        receiver.fails = ReceiverError(502, "receiver_error")
        biscuit.says(NET)
        await recorder.round()
        biscuit.says(PHONE)
        await recorder.round()
        assert (await recorder.status())[0]["problem"] == "receiver_error"
        receiver.fails = None
        await recorder.round()
        await recorder.round()
        assert [(one["number"], len(one["lines"])) for one in receiver.batches] == [(0, 1), (1, 1)]
        assert len({one["session"] for one in receiver.batches}) == 1
        # The receiver has forgotten the session: another begins, with the same lines.
        receiver.fails = ReceiverError(409, "request_refused")
        biscuit.says("DATA:AP:Other,02:00:00:00:00:07,1,-50,OPEN")
        await recorder.round()
        receiver.fails = None
        await recorder.round()
        last = receiver.batches[-1]
        assert last["number"] == 0 and last["session"] != receiver.batches[0]["session"]
        assert receiver.who[-1] == "02:00:00:00:00:07"

    _with_biscuit(tmp_path, body)


def test_a_file_that_cannot_be_read_keeps_nothing(tmp_path):
    async def body(biscuit, receiver, _recorder_):
        for text in ("{", "[]", '{"on": 5}', '{"on": {"local/biscuit": {}}}'):
            (tmp_path / "keeping.json").write_text(text)
            recorder = _recorder(
                tmp_path, receiver, Origin("local", "biscuit", "B", lambda: biscuit.reader)
            )
            assert not (await recorder.status())[0]["is_on"]

    _with_biscuit(tmp_path, body)


def test_a_radio_without_decoders_says_so(tmp_path):
    async def body():
        socket = str(tmp_path / "radio.sock")
        runner = web.AppRunner(web.Application())
        await runner.setup()
        await web.UnixSite(runner, socket).start()
        try:
            with pytest.raises(NotNow, match="no_decoders"):
                await FromTheRadio(socket).begin()
        finally:
            await runner.cleanup()

    asyncio.run(body())


def test_every_line_is_one_that_the_receiver_takes(tmp_path):
    """The two halves are separate programs, so what one writes is given to the other here."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "receiver"))
    from wardrive_receiver import lines

    async def body():
        for mode in (MacMode.HASHED, MacMode.TRUNCATED, MacMode.RAW):
            biscuit = Biscuit(mode)
            await biscuit.reader.begin()
            biscuit.says(
                NET,
                PHONE,
                "DATA:AP:,02:00:00:00:00:08,36,-50,OPEN",
                "DATA:AP:" + "\u00e9" * 32 + ",02:00:00:00:00:09,36,-50,<b>",
                "DATA:BT:,02:00:00:00:00:0A,-60,AIRTAG",
                LowPowerObservation("02:00:00:00:00:00:00:09", "1A62", 15, -70, True),
                LowPowerObservation("1A62/0001", "1A62", 15, -70, False),
            )
            found = await biscuit.lines()
            assert len(found) == 7
            for line in found:
                assert lines.heard(lines.load(lines.write(line))) == line
        who = {"aircraft": "abc123", "ship": "000000001", "station": "N0CALL-9"}
        for kind, subject in who.items():
            fields = {"altitude_ft": 5.0, "speed_kn": 5.5, "course_deg": 7.0, "name": "Example"}
            line = result_as_line(
                RESULT | {"subject_kind": kind, "subject": subject, "fields": fields}
            )
            assert lines.heard(line) == line
        assert lines.heard(result_as_line(RESULT)) is not None

    asyncio.run(body())


class Runner:
    """Of the runner what the interface and the list of origins ask of it."""

    def __init__(self, biscuit):
        self.heard = biscuit.table
        self.noted = []

    def state_snapshot(self):
        return {}

    def note(self, key, kind, caller, detail=""):
        self.noted.append((key, kind, caller.user, detail))


class Boards:
    def __init__(self, biscuit):
        self._table = biscuit.table

    def ids(self):
        return ["d_1"]

    def name(self, _one):
        return "Garage"

    def snapshot(self, _one, limit):
        return self._table.snapshot(limit)


class HomeAssistant:
    def __init__(self, biscuit):
        self._biscuit = biscuit
        self.is_there = True

    async def devices(self):
        if not self.is_there:
            raise HaDevicesError("ha_unavailable")
        return [{"device_id": "abcdef", "name": "Kitchen", "address": ""}]

    async def heard(self, _one):
        if not self.is_there:
            raise HaDevicesError("ha_unavailable")
        return {"items": await self._biscuit.read()}


def test_each_kind_of_device_is_listed_and_read(tmp_path):
    async def body():
        biscuit, receiver = Biscuit(), Receiver()
        ha = HomeAssistant(biscuit)
        listed = origins(Runner(biscuit), ha, Boards(biscuit), str(tmp_path / "no.sock"))
        recorder = Recorder(tmp_path / "keeping.json", receiver, listed)
        keys = [one["key"] for one in await recorder.status()]
        assert keys == ["local/biscuit", "ha/abcdef", "board/d_1", "radio/decoders"]
        for key in keys:
            assert await recorder.switch(key, True)
        biscuit.says(NET)
        await recorder.round()
        assert [(one["kind"], one["name"]) for one in receiver.batches] == [
            ("local", "Biscuit on this app's own connection"),
            ("ha", "Kitchen"),
            ("board", "Garage"),
        ]
        ha.is_there = False
        await recorder.round()
        shown = {one["key"]: one for one in await recorder.status()}
        assert (shown["ha/abcdef"]["name"], shown["ha/abcdef"]["is_there"]) == ("Kitchen", False)
        assert shown["ha/abcdef"]["problem"] == shown["radio/decoders"]["problem"] == "away"

    asyncio.run(body())


def _with_page(tmp_path, body, *, has_receiver=True):
    async def whole():
        biscuit = Biscuit()
        runner = Runner(biscuit)
        listed = origins(runner, None, None, "")
        recorder = Recorder(tmp_path / "keeping.json", Receiver(), listed)
        app = build_app(runner, recorder=recorder if has_receiver else None)
        async with TestClient(TestServer(app)) as client:
            await body(client, runner)

    asyncio.run(whole())


OWN = "/app/api/receiver/own"
ADMIN = {WRITE_HEADER: "1", REMOTE_USER_ID_HEADER: "0123456789abcdef0123456789abcdef"}


def test_the_switch_on_the_page_is_on_record(tmp_path):
    async def body(client, runner):
        answer = await client.get(OWN)
        assert answer.headers["Cache-Control"] == "no-store"
        (one,) = (await answer.json())["devices"]
        assert (one["key"], one["is_on"]) == ("local/biscuit", False)
        said = {"key": "local/biscuit", "on": True}
        (one,) = (await (await client.post(OWN, json=said, headers=ADMIN)).json())["devices"]
        assert one["is_on"]
        assert runner.noted == [("keep.on", "receiver", ADMIN[REMOTE_USER_ID_HEADER], "local")]

    _with_page(tmp_path, body)


@pytest.mark.parametrize(
    ("said", "status", "code"),
    [
        ({"key": "local/biscuit"}, 400, "bad_request"),
        ({"key": "local/biscuit", "on": 1}, 400, "bad_request"),
        ({"key": "../v1/status", "on": True}, 400, "bad_request"),
        ({"key": "board/d_9", "on": True}, 404, "origin_not_found"),
        ({"key": "local/biscuit", "on": True, "more": 1}, 400, "unknown_field"),
    ],
)
def test_what_the_page_may_ask(tmp_path, said, status, code):
    async def body(client, runner):
        answer = await client.post(OWN, json=said, headers=ADMIN)
        assert (answer.status, (await answer.json())["error"]) == (status, code)
        assert runner.noted == []

    _with_page(tmp_path, body)


def test_only_an_administrator_and_only_with_a_receiver(tmp_path):
    async def body(client, _runner):
        everyone = {**ADMIN, REMOTE_USER_GROUPS_HEADER: "system-users"}
        assert (await client.get(OWN, headers=everyone)).status == 403
        said = {"key": "local/biscuit", "on": True}
        assert (await client.post(OWN, json=said, headers=everyone)).status == 403
        assert (await client.post(OWN, json=said)).status == 403  # from another page
        assert (await client.post(OWN, json=said, headers=ADMIN)).status == 404
        assert await (await client.get(OWN)).json() == {"devices": []}

    _with_page(tmp_path, body, has_receiver=False)
