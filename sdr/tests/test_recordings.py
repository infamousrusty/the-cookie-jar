"""Recordings from the radio to the file, who may make and fetch them, and how they end."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import errno
import hashlib
import io
import json
import os
import sqlite3
import tarfile
import threading
import time
import wave
from urllib.parse import urlsplit

import msgspec
import numpy as np
import pytest
from aiohttp import web
from bench import full_disk, platform, run, until
from sound import tone_in
from test_scans import scanning
from test_sound import FIRST, PLAN, SECOND, on_air, open_ears

from cookie_jar_sdr.api.guard import COOKIE
from cookie_jar_sdr.api.service import BASE
from cookie_jar_sdr.contracts import (
    IdKind,
    Recording,
    RecordingKind,
    RecordingState,
    decode,
    encode,
    new_id,
    now,
)
from cookie_jar_sdr.controller import recordings as r
from cookie_jar_sdr.controller import service
from cookie_jar_sdr.controller.notices import LISTENING, RECORDING
from cookie_jar_sdr.interface import stream
from cookie_jar_sdr.store import tapes
from cookie_jar_sdr.store.database import DATABASE
from cookie_jar_sdr.store.times import as_us

MHZ = 1_000_000
IQ = {"kind": "iq", "frequency_hz": 100_200_000, "bandwidth_hz": 20_000}


def asked(channel, **more):
    return {
        "frequency_hz": channel.frequency_hz,
        "bandwidth_hz": channel.bandwidth_hz,
        "mode": channel.mode.value,
        **more,
    }


class Recorder:
    """What a person can do with recordings."""

    def __init__(self, p, desk, cookie=None):
        self.p, self.desk, self.cookie = p, desk, cookie or desk.cookie

    async def ask(self, name, body=None, recording_id=None, **more):
        places = None if recording_id is None else {"recording_id": recording_id}
        return await self.p.ask(name, body, cookie=self.cookie, places=places, **more)

    async def start(self, body):
        device_id = self.desk.places["device_id"]
        return await self.ask("recordings.start", {"device_id": device_id, **body})

    async def begin(self, body):
        started = await self.start(body)
        assert started.status == 200, started.data
        return started.data["recording_id"]

    async def all(self, **query):
        return (await self.ask("recordings.list", query=query)).data["recordings"]

    async def one(self, recording_id):
        there = await self.all(deleted="true")
        return next(one for one in there if one["recording_id"] == recording_id)

    async def until(self, recording_id, state, reason=None, patience_s=10.0):
        async def there():
            one = await self.one(recording_id)
            return one if one["state"] == state else None

        found = await until(there, patience_s)
        assert found["reason"] == reason
        return found

    async def fetch(self, recording_id, method="GET", **headers):
        address = f"{self.p.address}{BASE}/recordings/{recording_id}/file"
        headers["Cookie"] = f"{COOKIE}={self.cookie}"
        async with self.p.http.request(method, address, headers=headers) as answer:
            return answer.status, answer.headers, await answer.read()

    @property
    def files(self):
        return sorted(path.name for path in self.p.paths.recordings.iterdir())


async def accept(p, admin, notice=RECORDING):
    done = await p.ask(
        "notices.accept",
        {"version": notice.version},
        cookie=admin,
        places={"notice": notice.name},
    )
    assert done.status == 200, done.data


@contextlib.asynccontextmanager
async def studio(**settings):
    """An open radio with two stations, and an administrator who may record."""
    async with on_air() as (p, machine, desk, one):
        await accept(p, desk.cookie)
        await desk.open(gain=10.0, **settings)
        yield p, machine, desk, Recorder(p, desk), one


def heard(data):
    """The sound in a WAV file, and its rate."""
    with wave.open(io.BytesIO(data)) as file:
        assert (file.getnchannels(), file.getsampwidth()) == (1, 2)
        numbers = np.frombuffer(file.readframes(file.getnframes()), "<i2")
        return numbers / 32_767, file.getframerate()


# --- a good recording ---


def test_sound_is_recorded_as_it_is_heard_and_can_be_fetched():
    async def check():
        async with studio() as (p, _, desk, rec, one):
            recording_id = await rec.begin(asked(FIRST, longest_s=2))
            now_told = await one.told(stream.RecordingNow)
            assert now_told.recording.state is RecordingState.WRITING
            assert (await rec.fetch(recording_id))[0] == 404, "it is not finished"
            made = await rec.until(recording_id, "complete")
            assert (made["length_s"], made["lost_samples"], made["overload"]) == (2.0, 0, False)
            assert (made["content"], made["mode"], made["simulated"]) == ("speech", "nfm", True)
            assert made["started_by"] == "alex"
            passed = dt.datetime.fromisoformat(made["delete_after"]) - now()
            assert dt.timedelta(days=6.9) < passed < dt.timedelta(days=7.1)
            status, headers, data = await rec.fetch(recording_id)
            assert status == 200
            assert headers["Content-Type"] == "audio/wav"
            assert headers["Content-Disposition"].startswith('attachment; filename="')
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers["Cache-Control"] == "no-store"
            assert hashlib.sha256(data).hexdigest() == made["sha256"]
            assert len(data) == made["size_bytes"]
            sound, rate = heard(data)
            assert len(sound) == 2 * rate == 2 * made["sample_rate_sps"]
            assert tone_in(sound[rate // 4 :], rate, 1_200)[1] > 25
            await one.told(
                stream.RecordingNow, lambda m: m.recording.state is RecordingState.COMPLETE
            )
            # A part of it, as a page asks for to play it from the middle.
            status, headers, part = await rec.fetch(recording_id, Range="bytes=100-199")
            assert (status, part) == (206, data[100:200])
            assert headers["Content-Range"] == f"bytes 100-199/{len(data)}"
            assert (await rec.fetch(recording_id, Range="bytes=99999999-"))[0] == 416
            # Nobody else on this machine reads it.
            folder = p.paths.recordings
            (path,) = folder.iterdir()
            assert (folder.stat().st_mode & 0o777, path.stat().st_mode & 0o777) == (0o700, 0o600)
            log = [e for e in await p.log(desk.cookie) if e["action"].startswith("recordings.")]
            assert sorted(e["action"] for e in log) == ["recordings.file", "recordings.start"]
            assert {e["object_id"] for e in log} == {recording_id}
            assert "100200000" not in str(log)

    run(check())


def test_samples_are_recorded_as_an_archive_that_explains_them():
    async def check():
        async with studio() as (_, _, _, rec, _):
            recording_id = await rec.begin({**IQ, "longest_s": 1})
            made = await rec.until(recording_id, "complete")
            assert (made["sample_rate_sps"], made["mode"]) == (24_000, None)
            _, headers, data = await rec.fetch(recording_id)
            assert headers["Content-Type"] == "application/x-tar"
            assert headers["Content-Disposition"].endswith('.sigmf"')
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                names = archive.getnames()
                parts = [archive.extractfile(name).read() for name in names]
            assert names == [
                f"{recording_id}/{recording_id}.sigmf-data",
                f"{recording_id}/{recording_id}.sigmf-meta",
            ]
            told = json.loads(parts[1])
            assert told["global"]["core:datatype"] == "ci16_le"
            assert told["global"]["core:sample_rate"] == 24_000
            assert told["captures"][0]["core:frequency"] == 100_200_000
            assert told["annotations"] == []
            numbers = np.frombuffer(parts[0], "<i2").astype(float).view(complex) / 32_768
            assert len(numbers) == 24_000
            # A station of -30 dBFS with 10 dB of gain.
            level = 10 * np.log10(np.mean(np.abs(numbers[4_000:]) ** 2))
            assert level == pytest.approx(-20, abs=0.5)

    run(check())


def test_several_people_record_and_each_ends_their_own():
    async def check():
        async with studio() as (p, _, desk, rec, _):
            lee = Recorder(p, desk, await p.person(desk.cookie, "lee", "operator"))
            mine, theirs = await rec.begin(asked(FIRST)), await lee.begin(asked(SECOND))
            await until(lambda: len(rec.files) == 2)
            await asyncio.sleep(1)
            page_ = (await rec.ask("recordings.list")).data
            assert [one["recording_id"] for one in page_["recordings"]] == [theirs, mine]
            assert page_["used_bytes"] > 100_000
            assert page_["limit_bytes"] == 2_000 * 1024**2
            stopped = await lee.ask("recordings.stop", recording_id=theirs)
            assert (stopped.data["state"], stopped.data["reason"]) == ("complete", None)
            assert (await lee.ask("recordings.stop", recording_id=theirs)).code == "not_running"
            sound, rate = heard((await rec.fetch(theirs))[2])
            assert tone_in(sound[rate // 4 :], rate, 700)[1] > 25
            # Somebody else's is not theirs to delete. An administrator can.
            assert (await lee.ask("recordings.remove", recording_id=mine)).code == "not_allowed"
            assert (await rec.ask("recordings.remove", recording_id=theirs)).status == 204
            # One that is being made ends first.
            assert (await rec.ask("recordings.remove", recording_id=mine)).status == 204
            assert rec.files == []
            assert await rec.all() == []
            gone = await rec.all(deleted="true")
            assert {one["state"] for one in gone} == {"deleted"}
            # What it was stays known, so a copy of it can still be recognised.
            assert all(one["sha256"] for one in gone)
            assert (await rec.fetch(mine))[0] == 404
            assert (await rec.ask("recordings.remove", recording_id=mine)).code == "not_found"

    run(check())


# --- who may ---


def test_nobody_records_without_both_notices_or_what_is_not_for_everyone():
    async def check():
        async with on_air() as (p, _, desk, _):
            rec = Recorder(p, desk)
            assert (await rec.start(asked(FIRST))).code == "not_running"
            await desk.open()
            refused = await rec.start(asked(FIRST))
            assert (refused.code, refused.data["error"]["detail"]) == ("notice_needed", "recording")
            await accept(p, desk.cookie)
            for hertz, code in ((101_500_000, "not_for_everyone"), (102_500_000,) * 2):
                body = {**asked(FIRST), "frequency_hz": hertz}
                assert (await rec.start(body)).code == ("not_for_everyone" if code else None)
            # Samples of a channel are what a speech recording could be made from.
            assert (await rec.start({**IQ, "frequency_hz": 101_500_000})).code == "not_for_everyone"
            wide = {**IQ, "frequency_hz": 100_950_000, "bandwidth_hz": 200_000}
            assert (await rec.start(wide)).code == "not_for_everyone"
            done = await p.ask(
                "notices.withdraw", cookie=desk.cookie, places={"notice": LISTENING.name}
            )
            assert done.status == 204
            assert (await rec.start(asked(FIRST))).code == "notice_needed"
            viewer = Recorder(p, desk, await p.person(desk.cookie, "vera", "viewer"))
            assert (await viewer.start(asked(FIRST))).code == "not_allowed"
            assert (await viewer.fetch(new_id(IdKind.RECORDING)))[0] == 403
            assert (await viewer.ask("recordings.list")).status == 200
            for wrong in (
                {"kind": "iq", "frequency_hz": 1, "bandwidth_hz": 300_000},
                {**IQ, "mode": "nfm"},
                {"frequency_hz": 100_200_000, "bandwidth_hz": 12_500},
                asked(FIRST, longest_s=10**6),
            ):
                assert (await rec.start(wrong)).code == "bad_record"

    run(check())


async def _withdraw(p, desk, _lee_id):
    return await p.ask("notices.withdraw", cookie=desk.cookie, places={"notice": RECORDING.name})


async def _disable(p, desk, lee_id):
    return await p.ask(
        "users.change", {"disabled": True}, cookie=desk.cookie, places={"user_id": lee_id}
    )


async def _demote(p, desk, lee_id):
    return await p.ask(
        "users.change", {"role": "viewer"}, cookie=desk.cookie, places={"user_id": lee_id}
    )


async def _other_plan(p, desk, _lee_id):
    entries = [{**PLAN["entries"][2], "low_hz": 90 * MHZ}]
    made = await p.ask("band_plans.create", {**PLAN, "entries": entries}, cookie=desk.cookie)
    return await p.ask("settings.change", {"band_plan": made.data["plan_id"]}, cookie=desk.cookie)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_withdraw, "notice_needed"),
        (_disable, "not_allowed"),
        (_demote, "not_allowed"),
        (_other_plan, "not_for_everyone"),
    ],
)
def test_a_recording_ends_as_soon_as_it_is_not_allowed_any_more(change, reason):
    async def check():
        async with studio() as (p, _, desk, rec, _):
            lee = Recorder(p, desk, await p.person(desk.cookie, "lee", "operator"))
            users = (await p.ask("users.list", cookie=desk.cookie)).data["users"]
            lee_id = next(one["user_id"] for one in users if one["name"] == "lee")
            recording_id = await lee.begin(asked(FIRST))
            await asyncio.sleep(0.6)
            assert (await change(p, desk, lee_id)).status in (200, 204)
            made = await rec.until(recording_id, "partial", reason, 3)
            assert 0.1 < made["length_s"] < 3
            # What was recorded with the right to it stays.
            assert (await rec.fetch(recording_id))[0] == 200

    run(check())


# --- when something is missing ---


def test_what_is_not_heard_is_silence_and_then_the_end(monkeypatch):
    monkeypatch.setattr(r, "PATIENCE_S", 2.0)

    async def check():
        async with studio() as (_, _, desk, rec, _):
            recording_id = await rec.begin(asked(FIRST))
            samples = await rec.begin(IQ)
            await asyncio.sleep(1)
            await desk.change(centre_hz=104_500_000)
            await asyncio.sleep(1)
            await desk.change(centre_hz=100_000_000)
            await asyncio.sleep(1)
            assert (await rec.one(recording_id))["state"] == "writing"
            await desk.change(centre_hz=104_500_000)
            made = await rec.until(recording_id, "partial", "out_of_range")
            assert 0.9 < made["lost_samples"] / made["sample_rate_sps"] < 1.6
            assert 2.8 < made["length_s"] < 4
            sound, rate = heard((await rec.fetch(recording_id))[2])
            quiet = np.convolve(np.abs(sound), np.ones(480) / 480, "same") < 1e-4
            assert quiet.sum() / rate == pytest.approx(
                made["lost_samples"] / made["sample_rate_sps"], abs=0.2
            )
            # The time in the file is that of the world, also behind the hole.
            assert tone_in(sound[-rate // 2 : -rate // 10], rate, 1_200)[1] > 20
            await rec.until(samples, "partial", "out_of_range")
            with tarfile.open(fileobj=io.BytesIO((await rec.fetch(samples))[2])) as archive:
                told = json.load(archive.extractfile(archive.getnames()[1]))
            (hole,) = told["annotations"]
            assert 0.9 < hole["core:sample_count"] / 24_000 < 1.6
            # Nothing at all is no recording.
            empty = await rec.begin(asked(FIRST))
            made = await rec.until(empty, "partial", "out_of_range")
            assert (made["length_s"], made["size_bytes"], made["sha256"]) == (0.0, 0, None)
            assert (await rec.fetch(empty))[0] == 404

    run(check())


def test_a_recording_ends_with_its_radio(monkeypatch):
    monkeypatch.setattr(r, "PATIENCE_S", 1.0)

    async def check():
        async with studio() as (_, _, desk, rec, _):
            recording_id = await rec.begin(asked(FIRST))
            await asyncio.sleep(0.5)
            await desk.ask("session.close")
            made = await rec.until(recording_id, "partial", "not_running")
            assert made["length_s"] > 0.2

    run(check())


def test_a_busy_database_does_not_make_a_hole():
    async def check():
        async with studio() as (p, _, _, rec, _):
            recording_id = await rec.begin(asked(FIRST, longest_s=4))
            await until(lambda: rec.files)
            other = sqlite3.connect(p.paths.state / DATABASE)
            other.execute("BEGIN IMMEDIATE")
            await asyncio.sleep(2.5)
            other.rollback()
            other.close()
            made = await rec.until(recording_id, "complete")
            assert made["lost_samples"] == 0

    run(check())


# --- limits ---


def test_there_is_a_limit_to_how_many_are_made_at_once(monkeypatch):
    monkeypatch.setattr(r, "MOST_AT_ONCE", 2)

    async def check():
        async with studio() as (_, _, _, rec, _):
            await rec.begin(asked(FIRST))
            await rec.begin(asked(FIRST))
            assert (await rec.start(asked(FIRST))).code == "too_many"
            monkeypatch.setattr(r, "MOST_AT_ONCE", 9)
            monkeypatch.setattr(r, "MOST_FILES", 2)
            assert (await rec.start(asked(FIRST))).code == "too_many"

    run(check())


def test_many_who_ask_at_the_same_time_do_not_pass_the_limit(monkeypatch):
    monkeypatch.setattr(r, "MOST_AT_ONCE", 2)

    async def check():
        async with studio() as (p, _, _, rec, _):
            asked_for = await asyncio.gather(*(rec.start(asked(FIRST)) for _ in range(6)))
            assert sorted(one.code or "" for one in asked_for) == ["", ""] + ["too_many"] * 4
            assert len(p.controller.recordings._live) == 2
            assert p.controller.recordings._starting == 0

    run(check())


def test_what_waits_for_the_disk_has_one_limit_for_all(monkeypatch):
    monkeypatch.setattr(r, "_MOST_OF_ALL", 60_000)
    hold = threading.Event()
    write = tapes.Tape.write

    def slowly(self, pieces):
        hold.wait(10)
        return write(self, pieces)

    async def check():
        async with studio() as (p, _, _, rec, _):
            monkeypatch.setattr(tapes.Tape, "write", slowly)
            both = [await rec.begin(asked(FIRST)) for _ in range(2)]
            keeper = p.controller.recordings
            await until(lambda: keeper._in_memory() > 60_000)
            await asyncio.sleep(0.5)
            assert keeper._in_memory() < 80_000
            hold.set()
            await until(lambda: keeper._in_memory() < 30_000)
            for one in both:
                assert (await rec.ask("recordings.stop", recording_id=one)).status == 200

    try:
        run(check())
    finally:
        hold.set()


def test_a_full_store_ends_recordings_and_leaves_whole_files(monkeypatch):
    async def check():
        async with studio() as (p, _, desk, rec, _):
            first = await rec.begin(asked(FIRST))
            await asyncio.sleep(0.6)
            # The room that an administrator gives them.
            monkeypatch.setattr(r, "_MB", 4096)
            changed = await p.ask("settings.change", {"recordings_mb": 100}, cookie=desk.cookie)
            assert changed.status == 200
            await rec.until(first, "partial", "storage_full")
            assert (await rec.start(asked(FIRST))).code == "storage_full"
            sound, rate = heard((await rec.fetch(first))[2])
            assert len(sound) > rate / 5
            monkeypatch.setattr(r, "_MB", 1024**2)
            await p.ask("settings.change", {"recordings_mb": 200}, cookie=desk.cookie)
            await until(lambda: p.controller.recordings._limit == 200 * 1024**2)
            # The room on the disk, that others need as well.
            second = await rec.begin(asked(FIRST))
            await asyncio.sleep(0.6)
            monkeypatch.setattr(tapes.Tapes, "room", lambda _: r.KEEP_FREE + 100)
            made = await rec.until(second, "partial", "storage_full")
            assert made["length_s"] > 0.2

    run(check())


def test_a_disk_that_takes_nothing_more_does_not_take_the_platform_with_it():
    async def check():
        async with studio() as (_, _, _, rec, _):
            recording_id = await rec.begin(asked(FIRST))
            await asyncio.sleep(0.5)
            with full_disk():
                ended = await until(
                    lambda: next(
                        (
                            one
                            for one in rec.p.controller.recordings.records()
                            if one.recording_id == recording_id
                            and one.state is not RecordingState.WRITING
                        ),
                        None,
                    )
                )
            assert (ended.state.value, ended.reason) == ("partial", "storage_full")
            again = await rec.begin(asked(FIRST, longest_s=1))
            await rec.until(again, "complete")

    run(check())


def test_a_file_that_cannot_be_finished_counts_and_is_tried_again(monkeypatch):
    seal = tapes.seal

    def no_room(*_, **__):
        raise OSError(errno.ENOSPC, "No space left on device")

    async def check():
        async with studio() as (p, _, _, rec, _):
            monkeypatch.setattr(tapes, "seal", no_room)
            one, other = [await rec.begin(asked(FIRST, longest_s=1)) for _ in range(2)]
            made = await rec.until(one, "partial", "storage_full")
            await rec.until(other, "partial", "storage_full")
            keeper = p.controller.recordings
            lying = sum(path.stat().st_size for path in p.paths.recordings.iterdir())
            assert made["size_bytes"] > 20_000
            assert keeper.room()[0] == lying
            assert (await rec.fetch(one))[0] == 404
            await keeper.clean()
            assert (await rec.fetch(one))[0] == 404
            # Somebody deletes the one, and the other is finished when there is room again.
            assert (await rec.ask("recordings.remove", recording_id=other)).status == 204
            monkeypatch.setattr(tapes, "seal", seal)
            await keeper.clean()
            status, _, data = await rec.fetch(one)
            assert status == 200
            assert (await rec.one(one))["sha256"] == hashlib.sha256(data).hexdigest()
            assert len(heard(data)[0]) > 0
            assert rec.files == [f"{one}.wav"]

    run(check())


def test_a_file_that_cannot_be_finished_is_tried_again_after_a_start(monkeypatch):
    seal = tapes.seal

    def broken(*_, **__):
        raise OSError(errno.EIO, "Input/output error")

    async def check():
        async with studio() as (p, _, _, rec, _):
            monkeypatch.setattr(tapes, "seal", broken)
            one = await rec.begin(asked(FIRST, longest_s=1))
            await until(lambda: p.controller.recordings._broken)
            await until(lambda: not p.controller.recordings._live)
            await p.controller.stop()
            monkeypatch.setattr(tapes, "seal", seal)
            await p.restart_controller()
            status, _, data = await rec.fetch(one)
            assert status == 200
            assert len(heard(data)[0]) > 0

    run(check())


def test_the_longest_file_has_an_end(monkeypatch):
    monkeypatch.setattr(tapes, "LARGEST", r._MOST_WAITING + tapes.ENDING + 50_000)

    async def check():
        async with studio() as (_, _, _, rec, _):
            recording_id = await rec.begin(asked(FIRST))
            made = await rec.until(recording_id, "partial", "largest_file")
            assert 50_000 < made["size_bytes"] < 150_000

    run(check())


# --- time, and what a stop leaves behind ---


def stored(p, change=None):
    """What the database knows of each recording, or change it there."""
    with contextlib.closing(sqlite3.connect(p.paths.state / DATABASE)) as on, on:
        rows = on.execute("SELECT recording_id, record FROM recordings").fetchall()
        found = {name: decode(Recording, text) for name, text in rows}
        for name, one in found.items() if change else ():
            new = change(one)
            on.execute(
                "UPDATE recordings SET record = ?, started_us = ?, delete_us = ? "
                "WHERE recording_id = ?",
                (encode(new).decode(), as_us(new.started_at), as_us(new.delete_after), name),
            )
    return found


def test_a_recording_is_deleted_when_its_time_is_over():
    async def check():
        async with studio() as (p, _, desk, rec, _):
            old, young = [await rec.begin(asked(FIRST, longest_s=1)) for _ in range(2)]
            await rec.until(old, "complete")
            await rec.until(young, "complete")

            def older(one):
                days = 8 if one.recording_id == old else 2
                return msgspec.structs.replace(
                    one,
                    started_at=one.started_at - dt.timedelta(days=days),
                    delete_after=one.delete_after - dt.timedelta(days=days),
                )

            stored(p, older)
            await p.controller.recordings.clean()
            assert rec.files == [f"{young}.wav"]
            assert (await rec.one(old))["state"] == "deleted"
            # A shorter time holds for those that there are already.
            changed = await p.ask("settings.change", {"recording_days": 1}, cookie=desk.cookie)
            assert changed.status == 200
            await until(lambda: p.controller.recordings._days == 1)
            await p.controller.recordings.clean()
            assert rec.files == []

    run(check())


def test_rights_do_not_wait_for_old_files(monkeypatch):
    remove = tapes.Tapes.remove
    monkeypatch.setattr(service, "CLEAN_EVERY_S", 0.1)

    def slowly(self, one):
        time.sleep(3)
        return remove(self, one)

    async def check():
        async with studio() as (p, _, desk, rec, _):
            old = [await rec.begin(asked(FIRST, longest_s=1)) for _ in range(2)]
            for one in old:
                await rec.until(one, "complete")
            monkeypatch.setattr(tapes.Tapes, "remove", slowly)
            going = await rec.begin(asked(FIRST))
            long_ago = dt.timedelta(days=9)
            stored(
                p,
                lambda one: (
                    msgspec.structs.replace(
                        one,
                        started_at=one.started_at - long_ago,
                        delete_after=one.delete_after - long_ago,
                    )
                    if one.recording_id in old
                    else one
                ),
            )
            await asyncio.sleep(0.5)
            gone = await p.ask(
                "notices.withdraw", cookie=desk.cookie, places={"notice": RECORDING.name}
            )
            assert gone.status in (200, 204), gone.data
            await rec.until(going, "partial", "notice_needed", 2.5)

    run(check())


def test_a_kill_right_after_the_beginning_leaves_a_whole_file():
    async def check():
        async with studio() as (p, _, _, rec, _):
            one = await rec.begin(asked(FIRST))
            file = p.paths.recordings / f"{one}.wav"
            await until(lambda: file.exists() and file.stat().st_size > 60_000)
            row, data = stored(p)[one], file.read_bytes()
            assert row.sample_rate_sps is not None
            await p.controller.stop()
            # What a kill at that moment would have left.
            stored(p, lambda _: row)
            file.write_bytes(data)
            await p.restart_controller()
            await rec.until(one, "partial", "interrupted")
            assert len(heard((await rec.fetch(one))[2])[0]) > 25_000

    run(check())


def test_a_stop_ends_recordings_and_a_crash_leaves_one_to_be_mended():
    async def check():
        async with studio() as (p, _, _, rec, _):
            stopped = await rec.begin(asked(FIRST))
            crashed = await rec.begin(asked(FIRST, longest_s=1))
            samples = await rec.begin({**IQ, "longest_s": 1})
            await rec.until(crashed, "complete")
            await rec.until(samples, "complete")
            await p.controller.stop()
            assert stored(p)[stopped].reason == "interrupted"
            folder = p.paths.recordings
            # As a power cut leaves them: no beginning, a part of a sample, no checksum.
            wav, sigmf = folder / f"{crashed}.wav", folder / f"{samples}.sigmf"
            wav.write_bytes(bytes(44) + wav.read_bytes()[44:-2_001])
            sigmf.write_bytes(bytes(512) + sigmf.read_bytes()[512 : 512 + 24_000 * 3])
            # One whose record a restored backup does not know, and one without its file.
            lost = folder / f"{new_id(IdKind.RECORDING)}.wav"
            lost.write_bytes(b"x")
            (folder / "notes.txt").write_text("not ours", "utf-8")
            (folder / f"{stopped}.wav").unlink()

            def broken(one):
                if one.recording_id == stopped:
                    return one
                return msgspec.structs.replace(
                    one,
                    state=RecordingState.WRITING,
                    reason=None,
                    sha256=None,
                )

            stored(p, broken)
            await p.restart_controller()
            assert rec.files == sorted(["notes.txt", wav.name, sigmf.name])
            assert (await rec.one(stopped))["state"] == "deleted"
            one = await rec.until(crashed, "partial", "interrupted")
            sound, rate = heard((await rec.fetch(crashed))[2])
            assert len(sound) == rate - 1_001
            assert one["length_s"] == pytest.approx(len(sound) / rate, abs=0.001)
            one = await rec.until(samples, "partial", "interrupted")
            data = (await rec.fetch(samples))[2]
            assert hashlib.sha256(data).hexdigest() == one["sha256"]
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                assert next(m.size for m in archive) == 24_000 * 3

    run(check())


# --- scans ---


def test_a_scan_records_the_signals_that_it_stays_with():
    async def check():
        async with scanning() as s:
            rec = Recorder(s.p, s.desk)
            profile = await s.profile(timing={"resume": "time", "resume_after_s": 1})
            refused = await s.start(profile, record=True)
            assert refused.code == "notice_needed"
            await open_ears(s.p, s.desk.cookie)
            await accept(s.p, s.desk.cookie)
            started = await s.start(profile, record=True)
            assert started.status == 200, started.data
            job_id = started.data["job_id"]
            assert started.data["records"]

            async def made():
                return [one for one in await rec.all() if one["job_id"] == job_id]

            first = (await until(made, 20))[0]
            assert first["started_by"].startswith("Scan: ")

            async def linked():
                events = await s.signals(job_id=job_id)
                return [one for one in events if one["recording_id"]]

            event = (await until(linked, 20))[0]
            recording = await rec.one(event["recording_id"])
            assert recording["event_id"] == event["event_id"]
            await s.act(job_id, "stop")
            await until(lambda: not rec.p.controller.recordings._live)
            assert (await rec.fetch(recording["recording_id"]))[0] == 200

    run(check())


@pytest.mark.parametrize("restarted", [False, True])
def test_a_scan_records_for_as_long_as_its_starter_may(restarted):
    async def check():
        async with scanning() as s:
            admin = s.desk.cookie
            rec = Recorder(s.p, s.desk)
            await open_ears(s.p, admin)
            await accept(s.p, admin)
            lee = await s.p.person(admin, "lee", "operator")
            wanted = {
                "profile_id": await s.profile(timing={"resume": "time", "resume_after_s": 1}),
                "device_id": s.device_id,
                "sample_rate_sps": 2_400_000,
                "record": True,
            }
            started = await s.ask("scan_jobs.start", wanted, cookie=lee)
            assert started.status == 200, started.data
            await until(rec.all, 20)
            if restarted:
                await s.p.restart_controller()
            users = (await s.ask("users.list")).data["users"]
            user_id = next(one["user_id"] for one in users if one["name"] == "lee")
            done = await s.ask("users.change", {"disabled": True}, places={"user_id": user_id})
            assert done.status == 200, done.data
            await until(lambda: not s.p.controller.recordings._look_soon)
            before = len(await rec.all())
            # The scan goes on, and meets one signal after the other.
            found = (await s.job(started.data["job_id"]))["signals"]

            async def more():
                return (await s.job(started.data["job_id"]))["signals"] > found + 1

            await until(more, 30)
            assert len(await rec.all()) == before
            assert not s.p.controller.recordings._live

    run(check())


def test_a_signal_whose_recording_somebody_has_ended_is_not_recorded_again():
    async def check():
        async with scanning() as s:
            rec = Recorder(s.p, s.desk)
            await open_ears(s.p, s.desk.cookie)
            await accept(s.p, s.desk.cookie)
            profile = await s.profile(timing={"resume": "silence", "resume_after_s": 2})
            started = await s.start(profile, record=True)
            assert started.status == 200, started.data
            first = (await until(rec.all, 20))[0]["recording_id"]
            scan = s.p.controller.scans._live[started.data["job_id"]]
            job, keeper = scan.job, s.p.controller.recordings
            assert (await rec.ask("recordings.remove", recording_id=first)).status == 204
            keeper._ended.clear()  # long after that
            keeper.follow(job, scan.user_id)
            assert not keeper._live
            later = msgspec.structs.replace(job, event_id=new_id(IdKind.EVENT))
            keeper.follow(later, scan.user_id)
            assert [one.record.event_id for one in keeper._live.values()] == [later.event_id]

    run(check())


# --- inside the app ---


def test_inside_the_app_a_file_goes_through_as_well(tmp_path):
    async def check():
        async with platform(in_house=True) as p:
            nobody = {"places": {"recording_id": new_id(IdKind.RECORDING)}}
            path = f"/recordings/{nobody['places']['recording_id']}/file"
            alone = await p.raw("GET", path)
            assert alone.code == "not_signed_in"
            someone = await p.raw(
                "GET", path, headers={"X-Sdr-Person": "a" * 32, "X-Sdr-Name": "Alex"}
            )
            assert someone.status in (401, 403, 404)

    run(check())


# --- the files ---


def a_recording(kind, rate=48_000):
    return Recording(
        recording_id=new_id(IdKind.RECORDING),
        kind=kind,
        content="speech",
        state="writing",
        device_id=new_id(IdKind.DEVICE),
        frequency_hz=100_000_000,
        bandwidth_hz=12_500,
        mode="nfm" if kind is RecordingKind.AUDIO else None,
        sample_rate_sps=rate,
        started_at=now(),
        started_by="alex",
        delete_after=now() + dt.timedelta(days=1),
    )


@pytest.mark.parametrize("kind", RecordingKind)
@pytest.mark.parametrize("samples", [1, 255, 256, 1000])
def test_a_file_is_whole_whatever_its_length(tmp_path, kind, samples):
    shelf = tapes.Tapes(tmp_path / "tapes")
    shelf.prepare()
    one = a_recording(kind)
    data = os.urandom(samples * (2 if kind is RecordingKind.AUDIO else 4))
    tape = shelf.begin(one)
    tape.write([data[:7], b"", data[7:]])
    tape.close()
    sealed = tapes.seal(shelf.path(one), one, [tapes.Hole(0, 1)])
    whole = shelf.path(one).read_bytes()
    assert (sealed.samples, sealed.size) == (samples, len(whole))
    assert sealed.sha256 == hashlib.sha256(whole).hexdigest()
    if kind is RecordingKind.AUDIO:
        with wave.open(io.BytesIO(whole)) as file:
            assert file.readframes(samples + 1) == data
    else:
        assert len(whole) % 512 == 0
        with tarfile.open(fileobj=io.BytesIO(whole)) as archive:
            assert archive.extractfile(archive.getnames()[0]).read() == data
    with pytest.raises(FileExistsError):
        shelf.begin(one)
    assert [(name, size) for name, _, size in shelf.files()] == [(one.recording_id, len(whole))]
    shelf.remove(one)
    shelf.remove(one)
    assert not list(shelf.files())


# --- a file on its way ---


async def _reading(p, rec, recording_id):
    where = urlsplit(p.address)
    reader, writer = await asyncio.open_connection(where.hostname, where.port, limit=2**16)
    request = (
        f"GET {BASE}/recordings/{recording_id}/file HTTP/1.1\r\n"
        f"Host: {where.netloc}\r\nCookie: {COOKIE}={rec.cookie}\r\n\r\n"
    )
    writer.write(request.encode())
    head = await reader.readuntil(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200")
    return reader, writer


def _troubles(caplog):
    return [one.getMessage() for one in caplog.records if one.levelname in ("ERROR", "WARNING")]


def test_a_reader_who_goes_is_no_fault(caplog):
    async def check():
        async with studio() as (p, _, _, rec, _):
            one = await rec.begin(asked(FIRST, longest_s=1))
            await rec.until(one, "complete")
            with (p.paths.recordings / f"{one}.wav").open("ab") as file:
                file.write(bytes(60_000_000))
            caplog.clear()
            reader, writer = await _reading(p, rec, one)
            await reader.read(100_000)
            writer.transport.abort()
            await until(lambda: "not sent to its end" in caplog.text)
            assert _troubles(caplog) == []

    caplog.set_level("INFO")
    run(check())


def test_a_file_that_breaks_off_ends_the_connection(caplog, monkeypatch):
    class Cut(web.StreamResponse):
        def __init__(self, _path, *, chunk_size, headers):
            super().__init__(headers={**headers, "Content-Length": "5000000"})

        async def prepare(self, request):
            writer = await super().prepare(request)
            await self.write(bytes(1_000_000))
            request.transport.close()
            return writer

    async def check():
        async with studio() as (p, _, _, rec, _):
            one = await rec.begin(asked(FIRST, longest_s=1))
            await rec.until(one, "complete")
            monkeypatch.setattr(r.web, "FileResponse", Cut)
            caplog.clear()
            reader, writer = await _reading(p, rec, one)
            got = b""
            with contextlib.suppress(ConnectionError):
                async with asyncio.timeout(5):
                    while piece := await reader.read(65_536):
                        got += piece
            writer.close()
            # A part of the file and nothing else: no second answer stands in it.
            assert len(got) <= 1_000_000
            assert not got.strip(b"\0")
            assert _troubles(caplog) == []

    run(check())
