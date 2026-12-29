"""What Home Assistant is told of the senders and of new findings, up to the publisher."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("aiohttp")

from service_helpers import INGEST_PATH, bearer, make_config, run, with_ingest

from biscuit_bridge.receiver_senders import GROUPS as TOLD_GROUPS
from biscuit_bridge.receiver_senders import STATES as TOLD_STATES
from biscuit_bridge.receiver_senders import project
from wardrive_receiver import lines
from wardrive_receiver.categories import GROUPS
from wardrive_receiver.database import InIndex
from wardrive_receiver.service import home
from wardrive_receiver.service.home import FindingEvents, LiveNow, sender
from wardrive_receiver.service.live_port import LIVE_PATH
from wardrive_receiver.service.settings import EventsConfig

NOW = datetime(2026, 10, 1, 12, 0, 30, tzinfo=UTC)
VAN = {"source_id": "0" * 16, "name": "Van", "enabled": True}
SESSION = "s" * 24
HELLO = {"schema": lines.SCHEMA, "v": 1, "t": "hello", "board": "esp32c6"}
SECRET_NAME = "Example"


def _config(tmp_path):
    return replace(make_config(tmp_path), events=EventsConfig(home_assistant_details=True))


def _twin() -> bytes:
    common = {"Type": "WIFI", "SSID": SECRET_NAME, "FirstSeen": datetime.now(UTC).isoformat()}
    common |= {"CurrentLatitude": "10.5", "CurrentLongitude": "20.5"}
    return json.dumps(
        [
            {**common, "MAC": "0C:00:00:00:00:01", "AuthMode": "WPA2_PSK"},
            {**common, "MAC": "0C:00:00:00:00:02", "AuthMode": "OPEN"},
        ]
    ).encode()


async def _upload(client, token) -> None:
    headers = {**bearer(token), "Content-Type": "application/json"}
    async with client.post(INGEST_PATH, data=_twin(), headers=headers) as response:
        assert response.status == 200


async def _looked(receiver) -> None:
    async with asyncio.timeout(20):
        while (await receiver.detection())["waiting"]:
            await asyncio.sleep(0.01)
        # The event is queued right after the finding is stored.
        await receiver.detector.stop()
        await receiver._run(int)


def _ago(**some) -> str:
    return (NOW - timedelta(**some)).isoformat()


@pytest.mark.parametrize(
    ("source", "indexed", "live", "state"),
    [
        (VAN, InIndex(), LiveNow(), home.WAITING),
        (VAN, InIndex(_ago(minutes=5)), LiveNow(), home.RECENTLY),
        (VAN, InIndex(_ago(hours=2)), LiveNow(), home.QUIET),
        (VAN, InIndex(_ago(hours=2)), LiveNow(False, 60.0), home.RECENTLY),
        (VAN, InIndex(_ago(hours=2)), LiveNow(True, 1.0), home.SILENT),
        (VAN, InIndex(), LiveNow(True, 1.0, {"networks": 1}), home.HEARING),
        ({**VAN, "enabled": False}, InIndex(_ago(minutes=5)), LiveNow(), home.OFF),
    ],
)
def test_how_a_sender_is(source, indexed, live, state):
    assert sender(source, indexed, live, NOW)["state"] == state


def test_what_is_stored_and_what_is_live_overlap():
    said = sender(
        VAN,
        InIndex(_ago(minutes=5), 2, {"networks": 5, "trackers": 1}),
        LiveNow(True, 40.0, {"networks": 7}),
        NOW,
    )
    assert said["heard"] == {"networks": 7, "trackers": 1}
    assert said["last_data"] == "2026-10-01T11:59:00+00:00"
    assert said["open_findings"] == 2


def test_an_old_finding_is_no_news_and_the_queue_has_an_end():
    waiting = FindingEvents()
    old, odd = {"received_at": _ago(hours=2)}, {"received_at": "never"}
    waiting.add([old, odd], NOW)
    assert waiting.take() == {"events": [], "omitted": 0, "pending": 0}
    waiting.add([{"received_at": _ago(minutes=1)}] * (home.MAX_PENDING + 3), NOW)
    taken = waiting.take()
    assert (len(taken["events"]), taken["omitted"]) == (home.TAKE_LIMIT, 3)
    assert taken["pending"] == home.MAX_PENDING - home.TAKE_LIMIT
    assert waiting.take()["omitted"] == 0


def test_nothing_is_told_unless_it_is_switched_on(tmp_path):
    async def body(client, receiver):
        _, token = await receiver.add_source("Van")
        await _upload(client, token)
        await _looked(receiver)
        status = await receiver.status()
        assert status["home_assistant_details"] == 0
        # The numbers are there all the same.
        assert (status["open_findings"], status["open_findings_high"]) == (1, 0)
        assert await receiver.take_for_home_assistant() == {
            "senders": [],
            "findings": {"events": [], "omitted": 0, "pending": 0},
        }

    run(with_ingest(make_config(tmp_path), body))


def test_the_bridge_understands_every_field_and_nothing_heard_is_in_it(tmp_path):
    async def body(client, receiver):
        source_id, token = await receiver.add_source("Van")
        await receiver.add_source("Shed")
        await _upload(client, token)
        await _looked(receiver)
        assert (await receiver.status())["home_assistant_details"] == 1
        raw = await receiver.take_for_home_assistant()
        said = project(raw)
        van, shed = said.senders
        assert (van.id, van.name, van.is_own) == (source_id, "Van", False)
        assert van.state["state"] == home.RECENTLY
        assert van.state["last_data"] is not None
        assert (van.state["open_findings"], van.state["networks"]) == (1, 2)
        assert shed.state["state"] == home.WAITING
        assert shed.state["last_data"] is None
        (event,) = said.events
        assert None not in event.values()
        assert event["rule"] == "wifi.open-twin"
        assert event["sender"] == "Van"
        for heard in (SECRET_NAME, "0C:00", "0c00", "10.5", "20.5"):
            assert heard not in json.dumps(raw)
        # Taken is taken, and the same upload again says nothing new.
        assert project(await receiver.take_for_home_assistant()).events == ()

    run(with_ingest(_config(tmp_path), body))


def test_a_connected_device_and_one_of_the_app_itself(tmp_path):
    async def body(client, receiver):
        source_id, token = await receiver.add_source("Board")
        link = await client.ws_connect(LIVE_PATH, headers=bearer(token))
        await link.send_json({**HELLO, "session": SESSION})
        await link.receive_json()

        async def states():
            said = project(await receiver.take_for_home_assistant())
            return {one.id: one for one in said.senders}

        assert (await states())[source_id].state["state"] == home.SILENT
        wifi = {"t": "wifi", "mac": "02:00:00:00:00:01", "rssi": -60}
        await link.send_json({"t": "lines", "n": 0, "lines": [wifi]})
        await link.receive_json()
        seen = (await states())[source_id].state
        assert (seen["state"], seen["networks"]) == (home.HEARING, 1)
        await receiver.take_from_app("board", "one", "Garage", SESSION, 0, [wifi])
        (own,) = [one for one in (await states()).values() if one.is_own]
        assert (own.name, own.state["networks"]) == ("Garage", 1)
        # It is counted as before once the part is stored.
        await receiver.live.tidy(everything=True)
        assert (await states())[source_id].state["networks"] == 1
        await receiver.remove_source(source_id)
        assert source_id not in await states()

    run(with_ingest(_config(tmp_path), body))


def test_both_halves_have_the_same_words():
    assert home.STATES == TOLD_STATES
    assert {name: title for name, (title, _) in TOLD_GROUPS.items()} == dict(GROUPS)
