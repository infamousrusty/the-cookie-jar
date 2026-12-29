"""Live data: what is confirmed is on the disk, once, whatever happens to link and receiver."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime

import pytest

pytest.importorskip("aiohttp")

from aiohttp import WSMsgType, WSServerHandshakeError
from service_helpers import CSV_UPLOAD, INGEST_PATH, bearer, make_config, run, with_ingest

from wardrive_receiver import lines
from wardrive_receiver.service import live as live_module
from wardrive_receiver.service.live import Live, Thinner
from wardrive_receiver.service.live_port import LIVE_PATH

SESSION = "0123456789abcdef"
HELLO = {"schema": lines.SCHEMA, "v": 1, "t": "hello", "session": SESSION, "board": "esp32c6"}


def _wifi(number: int, **more):
    return {
        "t": "wifi",
        "mac": f"02:00:00:00:{number >> 8:02X}:{number & 255:02X}",
        "rssi": -60,
    } | more


async def _node(receiver, name="Board"):
    return await receiver.add_source(name)


async def _open(client, token, hello=HELLO):
    link = await client.ws_connect(LIVE_PATH, headers=bearer(token))
    await link.send_json(hello)
    return link, await link.receive_json()


async def _send(link, number, *some):
    await link.send_json({"t": "lines", "n": number, "lines": list(some)})
    return await link.receive_json()


async def _stored(receiver):
    """Everything in the index, after all parts went into the archive."""
    await receiver.live.tidy(everything=True)
    return receiver.database.list_observations_sync(page_size=100)["items"]


def test_what_a_device_sends_is_confirmed_shown_and_stored(tmp_path):
    async def body(client, receiver):
        source_id, token = await _node(receiver)
        link, welcome = await _open(client, token)
        assert (welcome["t"], welcome["next"]) == ("welcome", None)
        first = _wifi(1, ssid_hex=b"Example".hex())
        assert await _send(link, 0, first, {"t": "wifi", "mac": "x"}, {"t": "status", "ms": 1}) == {
            **{"t": "stored", "n": 0, "kept": 1, "thinned": 0, "skipped": 1}
        }
        # Shown at once, before any part is closed.
        shown = receiver.live.snapshot()
        assert [(one["name"], one["is_connected"]) for one in shown["sessions"]] == [
            ("Board", True)
        ]
        (item,) = shown["items"]
        assert (item["from"], item["kind"], item["name"], item["rssi"]) == (
            *("Board", "ap", "Example", -60),
        )
        assert receiver.database.stats_sync()["uploads"] == 0

        assert (await _send(link, 1, _wifi(2)))["t"] == "stored"
        await link.send_json({"t": "end"})
        assert (await link.receive_json()) == {"t": "ended"}
        rows = await _stored(receiver)
        assert {row["mac"] for row in rows} == {_wifi(1)["mac"], _wifi(2)["mac"]}
        # The receiver gave them their time.
        assert all(row["timestamp"] for row in rows)
        (upload,) = receiver.database.list_uploads_sync()["items"]
        assert (upload["format"], upload["source_name"]) == (lines.FORMAT, "Board")
        assert upload["source_id"] == source_id
        # The open part holds no line, and says only which batch comes next.
        (left,) = (receiver.config.storage.data_dir / "live").iterdir()
        assert left.read_text().endswith('{"t":"batch","n":1}\n')

    run(with_ingest(make_config(tmp_path), body))


def test_what_an_own_device_found_keeps_its_category(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        said = ("DISCONNECT_FRAMES", "WIFI_PINEAPPLE", "PWNAGOTCHI", "AIRTAG")
        found = [
            {"t": "find", "ms": n, "mac": f"02:00:00:00:00:{n:02X}", "radio": "wifi", "found": name}
            for n, name in enumerate(said)
        ]
        await _send(link, 0, *found)
        await link.close()
        assert {row["detection_category"] for row in await _stored(receiver)} == set(said)

    run(with_ingest(make_config(tmp_path), body))


def test_a_device_without_a_clock_says_how_long_it_has_listened(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        two_hours = 2 * 3600 * 1000
        link, _ = await _open(client, token, HELLO | {"ms": two_hours})
        await _send(link, 0, _wifi(1, ms=5000), _wifi(2, ms=two_hours))
        await link.close()
        rows = {row["mac"]: row["timestamp"] for row in await _stored(receiver)}
        first, last = (datetime.fromisoformat(rows[_wifi(n)["mac"]]) for n in (1, 2))
        assert (last - first).total_seconds() == 7195
        assert abs((datetime.now(UTC) - last).total_seconds()) < 60

    run(with_ingest(make_config(tmp_path), body))


def test_after_a_lost_link_nothing_is_missing_and_nothing_twice(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await _send(link, 5, _wifi(1))
        link._response.close()  # no goodbye
        link, welcome = await _open(client, token)
        assert welcome["next"] == 6
        # It did not hear that 5 was stored, and sends it again.
        assert (await _send(link, 5, _wifi(1)))["kept"] == 0
        refused = await _send(link, 8, _wifi(3))
        assert (refused["code"], refused["next"]) == ("not_the_next_batch", 6)
        assert (await _send(link, 6, _wifi(2)))["kept"] == 1
        await link.close()
        assert len(await _stored(receiver)) == 2

    run(with_ingest(make_config(tmp_path), body))


def test_after_a_crash_it_goes_on_behind_the_last_whole_batch(tmp_path):
    config = make_config(tmp_path)
    token = ""

    async def before(client, receiver):
        nonlocal token
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await _send(link, 0, _wifi(1))
        await _send(link, 1, _wifi(2))
        await link.close()

    async def after(client, receiver):
        link, welcome = await _open(client, token)
        assert welcome["next"] == 2
        await _send(link, 2, _wifi(3))
        await link.close()
        rows = await _stored(receiver)
        assert sorted(row["mac"][-2:] for row in rows) == ["01", "02", "03"]
        assert receiver.database.stats_sync()["uploads"] == 2

    run(with_ingest(config, before))
    (part,) = (config.storage.data_dir / "live").iterdir()
    whole = part.read_bytes()
    # The power went while a third batch was written: a line, and a piece of one.
    part.write_bytes(whole + json.dumps(_wifi(9)).encode() + b'\n{"t":"wi')
    run(with_ingest(config, after))


def test_a_part_that_was_stored_just_before_a_crash_is_not_stored_again(tmp_path):
    config = make_config(tmp_path)
    folder = config.storage.data_dir / "live"

    async def before(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await _send(link, 0, _wifi(1))
        await link.close()
        (part,) = folder.iterdir()
        kept = part.read_bytes()
        await receiver.live.tidy(everything=True)
        part.write_bytes(kept)  # as if it had not been deleted yet

    async def after(_client, receiver):
        assert len(await _stored(receiver)) == 1
        assert receiver.database.stats_sync()["uploads"] == 1

    run(with_ingest(config, before))
    run(with_ingest(config, after))


@pytest.mark.parametrize("how", ["rotate", "disable", "revoke"])
def test_a_device_that_may_not_send_any_more_is_cut_off(tmp_path, how):
    async def body(client, receiver):
        source_id, token = await _node(receiver)
        link, _ = await _open(client, token)
        if how == "rotate":
            await receiver.rotate_source(source_id)
        elif how == "disable":
            await receiver.update_source(source_id, enabled=False)
        else:
            await receiver.remove_source(source_id)
        message = await asyncio.wait_for(link.receive(), 5)
        assert message.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED)
        assert link.close_code == 4401
        with pytest.raises(WSServerHandshakeError) as refused:
            await client.ws_connect(LIVE_PATH, headers=bearer(token))
        assert refused.value.status == 401

    run(with_ingest(make_config(tmp_path), body))


def test_a_new_link_of_the_same_device_takes_the_place_of_the_old_one(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        old, _ = await _open(client, token)
        new, _ = await _open(client, token)
        await asyncio.wait_for(old.receive(), 5)
        assert old.close_code == 4409
        assert (await _send(new, 0, _wifi(1)))["t"] == "stored"

    run(with_ingest(make_config(tmp_path), body))


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ({"t": "lines", "n": -1, "lines": []}, "invalid_batch"),
        ({"t": "lines", "n": 0, "lines": {}}, "invalid_batch"),
        ({"t": "lines", "n": 0, "lines": [{}] * 501}, "too_many_lines"),
        ({"t": "scan"}, "unknown_message"),
        ([], "invalid_json"),
    ],
)
def test_what_is_no_batch_ends_the_link(tmp_path, said, code):
    async def body(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await link.send_json(said)
        assert (await link.receive_json())["code"] == code
        await link.receive()
        assert link.closed

    run(with_ingest(make_config(tmp_path), body))


@pytest.mark.parametrize(
    ("hello", "code"),
    [
        (HELLO | {"v": 2}, "unsupported_lines_version"),
        (HELLO | {"session": "short"}, "invalid_line"),
        ({name: value for name, value in HELLO.items() if name != "session"}, "invalid_session"),
        ({"t": "lines"}, "no_hello"),
    ],
)
def test_a_link_begins_with_a_first_line_that_is_one(tmp_path, hello, code):
    async def body(client, receiver):
        _, token = await _node(receiver)
        _, answer = await _open(client, token, hello)
        assert answer == {"t": "refused", "code": code}

    run(with_ingest(make_config(tmp_path), body))


def test_the_link_is_let_in_by_the_checks_of_an_upload(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        assert (await client.get(LIVE_PATH)).status == 401
        assert (await client.get(LIVE_PATH, headers=bearer(token))).status == 426
        async with client.get(INGEST_PATH, headers=bearer(token)) as check:
            assert (await check.json())["lines_versions"] == [1]

    run(with_ingest(make_config(tmp_path), body))
    strict = make_config(tmp_path / "strict", require_https=True)

    async def refused(client, _receiver):
        assert (await client.get(LIVE_PATH)).status == 403

    run(with_ingest(strict, refused))


def test_during_a_backup_nothing_is_written_and_the_device_is_told_when_to_come_back(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await receiver.begin_backup()
        refused = await _send(link, 0, _wifi(1))
        assert refused == {"t": "refused", "code": "backup_running", "after": 60}
        receiver.end_backup()
        assert (await _send(link, 0, _wifi(1)))["kept"] == 1

    run(with_ingest(make_config(tmp_path), body))


def test_a_write_that_fails_is_not_confirmed_and_can_be_sent_again(tmp_path, monkeypatch):
    async def body(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await _send(link, 0, _wifi(1))
        append = Live._append_sync

        def torn(self, session, data):
            append(self, session, data[:20])
            session.size -= 20
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(Live, "_append_sync", torn)
        assert (await _send(link, 1, _wifi(2)))["code"] == "storage_error"
        monkeypatch.setattr(Live, "_append_sync", append)
        # Not taken for one that was just heard.
        assert (await _send(link, 1, _wifi(2)))["kept"] == 1
        await link.close()
        assert len(await _stored(receiver)) == 2

    run(with_ingest(make_config(tmp_path), body))


def test_a_part_is_closed_when_it_is_large_and_the_link_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr(live_module, "PART_BYTES", 2000)

    async def body(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        for number in range(30):
            said = await _send(link, number, *(_wifi(number * 10 + at) for at in range(10)))
            assert said["kept"] == 10
        await link.close()
        await receiver.live.tidy(everything=True)
        stats = receiver.database.stats_sync()
        assert stats["observations"] == 300 and stats["uploads"] >= 10

    run(with_ingest(make_config(tmp_path), body))


def test_the_oldest_live_data_makes_room_and_no_file_of_somebody_does(tmp_path, monkeypatch):
    monkeypatch.setattr(live_module, "PART_BYTES", 4000)
    config = make_config(tmp_path, max_archive_bytes=1024 * 1024)

    async def body(client, receiver):
        _, token = await _node(receiver)
        sent = await client.post(INGEST_PATH, data=CSV_UPLOAD, headers=bearer(token))
        by_hand = (await sent.json())["upload_id"]
        link, _ = await _open(client, token)
        for number in range(60):
            some = (_wifi(number * 40 + at) for at in range(40))
            assert (await _send(link, number, *some))["kept"] == 40
            await receiver.live.tidy()
        # While somebody reads, what was deleted waits in the index's log.
        async with asyncio.timeout(20):
            while (await receiver.detection())["waiting"]:
                await asyncio.sleep(0.01)
            await receiver.detector.stop()
            log = receiver.database.path.with_name(f"{receiver.database.path.name}-wal")
            while log.stat().st_size > 64 * 1024:
                receiver.database.log_is_left = True
                await receiver._run(receiver.database.empty_log_sync)
        held = receiver.archive_bytes + receiver.database.size_sync()
        assert held <= config.storage.max_archive_bytes
        assert receiver.database.get_upload_sync(by_hand) is not None
        gone = [
            entry
            for entry in receiver.database.audit_log_sync(page_size=100)["items"]
            if entry["action"] == "live_made_room"
        ]
        assert gone
        # The newest is still there.
        newest = receiver.database.list_uploads_sync()["items"][0]
        assert newest["format"] == lines.FORMAT

    run(with_ingest(config, body))


def test_what_the_app_is_told_by_its_own_devices_goes_the_same_way(tmp_path):
    async def body(_client, receiver):
        send = receiver.take_from_app
        following, taken = await send("biscuit", "one", "Kitchen", SESSION, 0, [_wifi(1)])
        assert (following, taken.kept) == (1, 1)
        again, taken = await send("biscuit", "one", "Kitchen", SESSION, 0, [_wifi(1)])
        assert (again, taken.is_new) == (1, False)
        await send("board", "one", "Garage", SESSION, 0, [_wifi(1)])
        assert len(await _stored(receiver)) == 2
        names = {one["source_name"] for one in receiver.database.list_uploads_sync()["items"]}
        assert names == {"Kitchen", "Garage"}

    run(with_ingest(make_config(tmp_path), body))


def test_a_newer_release_finds_its_live_data_as_it_left_it(tmp_path):
    config = make_config(tmp_path)

    async def newer(client, receiver):
        _, token = await _node(receiver)
        link, _ = await _open(client, token)
        await _send(link, 0, _wifi(1))
        await link.close()

    run(with_ingest(config, newer))
    (part,) = (config.storage.data_dir / "live").iterdir()
    text = part.read_text().replace('"v":1', '"v":2', 1)
    part.write_text(text)

    async def body(_client, _receiver):
        pass

    run(with_ingest(config, body))
    (left,) = (config.storage.data_dir / "live").iterdir()
    assert left.suffix == ".unreadable" and left.read_text() == text


def test_one_line_a_minute_unless_it_says_more():
    thin = Thinner()
    now = time.time()
    assert thin.keep(_wifi(1), now) == _wifi(1)
    assert thin.keep(_wifi(1), now + 10) is None
    assert thin.keep(_wifi(1, n=4), now + 20) is None
    # Much nearer: worth a line of its own, with what was not said since the last.
    assert thin.keep(_wifi(1, rssi=-49), now + 30)["n"] == 6
    assert thin.keep(_wifi(1), now + 89) is None
    assert thin.keep(_wifi(1), now + 91)["n"] == 2
    here = {"lat": 54.5, "lon": -31.5, "acc": 5}
    assert thin.keep(_wifi(1, **here), now + 92) is not None
    assert thin.keep(_wifi(1, **here | {"lat": 54.5001}), now + 93) is None  # eleven metres
    assert thin.keep(_wifi(1, **here | {"lat": 54.5003}), now + 94) is not None
    # Another device is another device.
    assert thin.keep(_wifi(2), now + 94) is not None
