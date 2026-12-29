"""First-seen device events: produced only when switched on, and say nothing personal.

The real receiver, started on a temporary data directory, with uploads taken
through its own accept path and events taken through the admin socket, as the
bridge takes them. What the bridge then does with them (projection, the Home
Assistant event entity) is in ``bridge/tests/test_receiver_entities.py`` and,
against this service, in ``test_admin_ui_contract.py``.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from dataclasses import replace
from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import make_config, run  # noqa: E402

from wardrive_receiver.events import DEVICE_KEY_HEX_LEN, derive_device_key  # noqa: E402
from wardrive_receiver.service import diagnostics  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.first_seen import (  # noqa: E402
    KEY_FILE,
    MAX_PENDING,
    TAKE_LIMIT,
    FirstSeenEvents,
)
from wardrive_receiver.service.receiver import Receiver  # noqa: E402
from wardrive_receiver.service.settings import ConfigError, EventsConfig, from_mapping  # noqa: E402
from wardrive_receiver.service.state import StateError, load_or_create_key  # noqa: E402

HEADER = (
    "WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    "MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
)
ROWS = [
    "AA:BB:CC:DD:EE:01,home-of-jo,WIFI,2026-10-12 00:01:00,54.512345,-1.187654,-58,8",
    "AA:BB:CC:DD:EE:02,cafe,WIFI,2026-10-12 00:01:01,54.6,-1.2,-60,8",
    # The same device twice in one upload is one event.
    "aa:bb:cc:dd:ee:02,cafe,WIFI,2026-10-12 00:01:02,54.6,-1.2,-61,8",
]
FIRST = (HEADER + "\n".join(ROWS) + "\n").encode()
# One device already seen, one new.
SECOND = (
    HEADER
    + "AA:BB:CC:DD:EE:01,home-of-jo,WIFI,2026-10-13 00:01:00,54.5,-1.1,-50,8\n"
    + "AA:BB:CC:DD:EE:03,library,WIFI,2026-10-13 00:01:01,54.6,-1.2,-62,8\n"
).encode()
PERSONAL = ("AA:BB:CC", "aa:bb:cc", "home-of-jo", "cafe", "library", "54.5", "-1.18", "Node")


# The smallest file the loader accepts.
PLAIN = {"ingest": {"require_https": False}}


def _config(tmp_path, **events: Any):
    return replace(make_config(tmp_path), events=EventsConfig(**events))


def _many(count: int) -> bytes:
    rows = [
        f"02:00:00:00:{i // 256:02X}:{i % 256:02X},net{i},WIFI,2026-10-12 00:01:00,,,-70,"
        for i in range(count)
    ]
    return (HEADER + "\n".join(rows) + "\n").encode()


def _scenario(config, body, *uploads: bytes):
    async def scenario():
        receiver = Receiver(config)
        await receiver.start()
        _source_id, token = await receiver.add_source("Node North")
        source = receiver.authenticate(token)
        for payload in uploads:
            await receiver.accept(
                token=token,
                source=source,
                payload=payload,
                content_type="text/csv",
                idempotency_key=None,
            )
        client = TestClient(TestServer(build_admin_app(receiver)))
        await client.start_server()
        try:
            return await body(client, receiver)
        finally:
            await client.close()
            await receiver.stop()

    return run(scenario())


async def _take(client) -> dict[str, Any]:
    response = await client.post("/v1/events/first-seen/take")
    assert response.status == 200, await response.text()
    assert response.headers["Cache-Control"] == "no-store"
    return await response.json()


def _key(tmp_path) -> bytes:
    saved = json.loads((tmp_path / "data" / KEY_FILE).read_text())
    return bytes.fromhex(saved["key"])


# -- off by default ----------------------------------------------------------------


def test_events_are_off_by_default_and_nothing_is_kept(tmp_path):
    async def body(client, receiver):
        status = await (await client.get("/v1/status")).json()
        return status, await _take(client)

    status, taken = _scenario(make_config(tmp_path), body, FIRST)
    assert status["first_seen_events"] == 0
    assert taken == {"events": [], "omitted": 0, "pending": 0}
    # No key is made for a feature that is off.
    assert not (tmp_path / "data" / KEY_FILE).exists()


# -- on ----------------------------------------------------------------------------


def test_a_network_that_asks_not_to_be_mapped_makes_no_event(tmp_path):
    upload = (
        HEADER
        + "02:00:00:00:00:01,quay_nomap,WIFI,2026-10-12 00:01:00,,,-58,8\n"
        + "02:00:00:00:00:02,Quay_OptOut,WIFI,2026-10-12 00:01:01,,,-58,8\n"
        + "02:00:00:00:00:03,quay,WIFI,2026-10-12 00:01:02,,,-58,8\n"
    ).encode()

    async def body(client, receiver):
        return await _take(client), receiver.database.stats_sync()

    taken, stats = _scenario(_config(tmp_path, first_seen=True), body, upload)
    assert [event["device_key"] for event in taken["events"]] == [
        derive_device_key(_key(tmp_path), "WIFI", "02:00:00:00:00:03")
    ]
    # Not counted as left out either: that number is for events that did not fit.
    assert taken["omitted"] == 0
    assert stats["observations"] == 3


@pytest.mark.parametrize("names", [("quay_nomap", ""), ("", "quay_nomap")])
def test_a_record_without_the_name_does_not_make_that_event_either(tmp_path, names):
    upload = (
        HEADER
        + "".join(
            f"02:00:00:00:00:01,{name},WIFI,2026-10-12 00:01:0{i},,,-58,8\n"
            for i, name in enumerate(names)
        )
    ).encode()

    async def body(client, _receiver):
        return await _take(client)

    taken = _scenario(_config(tmp_path, first_seen=True), body, upload)
    assert taken == {"events": [], "omitted": 0, "pending": 0}


def test_nor_does_one_under_another_technology_in_a_later_upload(tmp_path):
    def upload(name: str, technology: str, address: str) -> bytes:
        row = f"{address},{name},{technology},2026-10-12 00:01:00,,,-58,8\n"
        return (HEADER + row).encode()

    async def body(client, _receiver):
        return await _take(client)

    taken = _scenario(
        _config(tmp_path, first_seen=True),
        body,
        upload("quay_nomap", "WIFI", "02:00:00:00:00:0A"),
        upload("", "BLE", " 02:00:00:00:00:0a"),
        upload("", "BLE", "02:00:00:00:00:0b"),
    )
    assert [event["device_key"] for event in taken["events"]] == [
        derive_device_key(_key(tmp_path), "BLE", "02:00:00:00:00:0b")
    ]


def test_each_new_device_becomes_one_event_with_a_pseudonym_and_nothing_personal(tmp_path):
    async def body(client, receiver):
        status = await (await client.get("/v1/status")).json()
        first = await _take(client)
        again = await _take(client)
        return status, first, again

    status, first, again = _scenario(_config(tmp_path, first_seen=True), body, FIRST)
    assert status["first_seen_events"] == 1
    assert first["omitted"] == 0 and first["pending"] == 0
    events = first["events"]
    assert len(events) == 2
    key = _key(tmp_path)
    assert {event["device_key"] for event in events} == {
        derive_device_key(key, "WIFI", "AA:BB:CC:DD:EE:01"),
        derive_device_key(key, "WIFI", "AA:BB:CC:DD:EE:02"),
    }
    for event in events:
        assert len(event["device_key"]) == DEVICE_KEY_HEX_LEN
        assert set(event) == {
            "action",
            "device_key",
            "technology",
            "radio_type",
            "detection_category",
            "vendor_name",
            "timestamp",
            "rssi",
            "source_name",
        }
        assert event["action"] == "device_detected"
        assert event["source_name"] is None
    text = json.dumps(events)
    for personal in PERSONAL:
        assert personal not in text
    # Taking is delivery: nothing is offered twice.
    assert again == {"events": [], "omitted": 0, "pending": 0}


def test_a_device_already_in_the_index_is_not_new(tmp_path):
    async def body(client, receiver):
        return await _take(client)

    taken = _scenario(_config(tmp_path, first_seen=True), body, FIRST, SECOND)
    key = _key(tmp_path)
    keys = [event["device_key"] for event in taken["events"]]
    assert keys.count(derive_device_key(key, "WIFI", "AA:BB:CC:DD:EE:01")) == 1
    assert derive_device_key(key, "WIFI", "AA:BB:CC:DD:EE:03") in keys
    assert len(keys) == 3


def test_the_key_is_owner_only_and_the_same_after_a_restart(tmp_path):
    config = _config(tmp_path, first_seen=True)

    async def body(client, receiver):
        return await _take(client)

    _scenario(config, body, FIRST)
    path = tmp_path / "data" / KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = path.read_bytes()
    # The same device under a new upload id, after a restart: still known, and
    # a later new device gets a key under the same secret.
    taken = _scenario(config, body, SECOND)
    assert path.read_bytes() == before
    assert [event["device_key"] for event in taken["events"]] == [
        derive_device_key(_key(tmp_path), "WIFI", "AA:BB:CC:DD:EE:03")
    ]


def test_at_most_max_per_upload_events_and_the_rest_are_counted(tmp_path):
    async def body(client, receiver):
        return await _take(client)

    taken = _scenario(_config(tmp_path, first_seen=True, max_per_upload=5), body, _many(12))
    assert len(taken["events"]) == 5
    assert taken["omitted"] == 7


def test_a_backlog_is_taken_in_parts_and_a_full_queue_counts_what_it_drops(tmp_path):
    async def body(client, receiver):
        parts = []
        while True:
            taken = await _take(client)
            parts.append(taken)
            if not taken["pending"]:
                return parts

    # Six uploads of 100 different new devices each.
    uploads = [_many(100).replace(b"02:00:00", f"02:{n:02X}:00".encode()) for n in range(6)]
    parts = _scenario(_config(tmp_path, first_seen=True, max_per_upload=100), body, *uploads)
    taken = [event for part in parts for event in part["events"]]
    assert len(taken) == MAX_PENDING
    assert all(len(part["events"]) <= TAKE_LIMIT for part in parts)
    # 600 new devices, 500 kept: the 100 that did not fit are reported once.
    assert sum(part["omitted"] for part in parts) == 100
    assert parts[0]["omitted"] == 100


def test_an_unusable_key_turns_events_off_but_not_the_receiver(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="wardrive_receiver")
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    damaged = b'{"key": "not a key"}'
    (data / KEY_FILE).write_bytes(damaged)
    os.chmod(data / KEY_FILE, 0o600)

    async def body(client, receiver):
        status = await (await client.get("/v1/status")).json()
        uploads = await (await client.get("/v1/data/uploads")).json()
        return status, await _take(client), uploads

    status, taken, uploads = _scenario(_config(tmp_path, first_seen=True), body, FIRST)
    assert status["first_seen_events"] == 0
    assert taken["events"] == []
    assert uploads["total"] == 1  # the upload itself was kept
    # Never replaced: a new key would rename every device.
    assert (data / KEY_FILE).read_bytes() == damaged
    assert "first-seen events are off" in caplog.text


def test_an_upload_recovered_at_start_announces_nothing(tmp_path):
    async def body(client, receiver):
        return await _take(client)

    _scenario(make_config(tmp_path), body, FIRST)
    # The index is lost; the archive is not. The next start re-indexes it.
    for name in ("wardrive.sqlite3", "wardrive.sqlite3-wal", "wardrive.sqlite3-shm"):
        (tmp_path / "data" / name).unlink(missing_ok=True)
    taken = _scenario(_config(tmp_path, first_seen=True), body)
    assert taken == {"events": [], "omitted": 0, "pending": 0}


def test_diagnostics_say_whether_events_are_on(tmp_path):
    config = _config(tmp_path, first_seen=True, max_per_upload=7)
    assert diagnostics.configuration(config)["events"] == {
        "first_seen": True,
        "max_per_upload": 7,
        "home_assistant_details": False,
    }


# -- the parts on their own ---------------------------------------------------------


def test_the_key_file_is_made_once_and_a_damaged_one_is_refused(tmp_path):
    key = load_or_create_key(tmp_path / KEY_FILE)
    assert len(key) == 32
    assert load_or_create_key(tmp_path / KEY_FILE) == key
    for content in ('{"key": 5}', "[]", '{"key": "' + "g" * 64 + '"}', "not json"):
        (tmp_path / KEY_FILE).write_text(content)
        with pytest.raises(StateError):
            load_or_create_key(tmp_path / KEY_FILE)
        assert (tmp_path / KEY_FILE).read_text() == content


def test_a_short_key_is_refused():
    with pytest.raises(ValueError, match="16 bytes"):
        FirstSeenEvents(b"short")


def test_a_device_without_an_address_is_not_an_event():
    events = FirstSeenEvents(b"k" * 32)
    assert events.add([{"mac": "", "technology": "WIFI"}, {"technology": "BLE"}]) == 0
    assert events.take() == {"events": [], "omitted": 0, "pending": 0}


def test_the_event_never_carries_the_network_name_or_position():
    events = FirstSeenEvents(b"k" * 32)
    events.add(
        [
            {
                "mac": "AA:BB:CC:DD:EE:FF",
                "technology": "WIFI",
                "ssid": "home-of-jo",
                "latitude": 54.5,
                "longitude": -1.1,
                "rssi": -40,
            }
        ]
    )
    (event,) = events.take()["events"]
    assert "ssid" not in event and "latitude" not in event and "mac" not in event
    assert "home-of-jo" not in json.dumps(event)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"events": {"first_seen": "yes"}}, "events.first_seen"),
        ({"events": {"max_per_upload": 0}}, "events.max_per_upload"),
        ({"events": {"max_per_upload": 101}}, "events.max_per_upload"),
        ({"events": {"first_seem": True}}, "unknown key"),
        ({"events": []}, "must be a table"),
    ],
)
def test_the_events_section_is_checked(raw, message):
    with pytest.raises(ConfigError, match=message):
        from_mapping({**PLAIN, **raw})


def test_the_events_section_defaults_to_off():
    config = from_mapping(PLAIN)
    assert config.events == EventsConfig(first_seen=False, max_per_upload=20)
    on = from_mapping({**PLAIN, "events": {"first_seen": True}})
    assert on.events.first_seen is True
