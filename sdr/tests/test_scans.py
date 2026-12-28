"""Scans through the whole platform, with simulated radios."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import itertools
import sqlite3
import time
from unittest.mock import Mock

import msgspec
import pytest
from air import a_job, configuration, places, profile
from bench import FakeScanner, PlayedSocket, Searching, platform, run, until
from desk import Desk, one_radio
from page import page

import cookie_jar_sdr.contracts as c
from cookie_jar_sdr.controller import feeds, keeping, leases, scans, signals, streams
from cookie_jar_sdr.interface import stream
from cookie_jar_sdr.interface.scans import EventQuery
from cookie_jar_sdr.link import scans as link
from cookie_jar_sdr.link.ways import Local, Unreachable
from cookie_jar_sdr.scanner import engine, service
from cookie_jar_sdr.store import History, StoreError
from cookie_jar_sdr.store import scans as stored
from cookie_jar_sdr.store import signals as history
from cookie_jar_sdr.store.times import DAY, as_us, now_us

ALWAYS = {"hz": 100_300_000, "dbfs": -30}
#: By the clock of the machine, so everybody knows when.
ON_S, EVERY_S = 1.5, 4
COMES_AND_GOES = {"hz": 100_600_000, "dbfs": -35, "on_s": ON_S, "every_s": EVERY_S}
BAND = {"low_hz": 100_000_000, "high_hz": 101_500_000}
#: Four tunings.
WIDE = {"low_hz": 100_000_000, "high_hz": 107_000_000}
PASSING = {"resume": "time", "resume_after_s": 0}


class Scanning:
    """An operator who scans with one radio."""

    def __init__(self, p, machine, desk, scanner):
        self.p, self.machine, self.desk, self.scanner = p, machine, desk, scanner
        self.device_id = desk.places["device_id"]

    async def ask(self, name, body=None, **options):
        return await self.p.ask(name, body, **{"cookie": self.desk.cookie, **options})

    async def profile(self, **fields):
        body = {"name": "Band", "mode": "activity", "ranges": [BAND], "timing": PASSING, **fields}
        made = await self.ask("scan_profiles.create", body)
        assert made.status == 200, made.data
        return made.data["profile_id"]

    async def start(self, profile_id=None, **fields):
        body = {
            "profile_id": profile_id or await self.profile(),
            "device_id": self.device_id,
            "sample_rate_sps": 2_400_000,
        }
        return await self.ask("scan_jobs.start", {**body, **fields})

    async def begin(self, **fields):
        """Start a scan with a profile like this. Its id."""
        started = await self.start(await self.profile(**fields))
        assert started.status == 200, started.data
        return started.data["job_id"]

    async def job(self, job_id):
        return (await self.ask("scan_jobs.read", places={"job_id": job_id})).data

    async def act(self, job_id, action, **more):
        return await self.ask(
            "scan_jobs.control", {"action": action, **more}, places={"job_id": job_id}
        )

    async def until(self, job_id, *states, reason=None, patience_s=10.0):
        async def there():
            job = await self.job(job_id)
            return job if (job["state"] in states and job["reason"] == reason) else None

        return await until(there, patience_s)

    async def rounds(self, job_id, more=2):
        """Wait until it has gone round so many times more."""
        before = (await self.job(job_id))["rounds"]

        async def there():
            job = await self.job(job_id)
            return job if job["rounds"] >= before + more else None

        return await until(there, 20)

    async def free(self):
        """Wait until nobody has the radio."""

        async def free():
            radio = await self.desk.look()
            return radio if radio["lease"] is None else None

        return await until(free)

    async def signals(self, **query):
        return (await self.ask("events.list", query=query)).data["events"]


@contextlib.asynccontextmanager
async def scanning(**description):
    async with (
        one_radio(**{"signals": [ALWAYS, COMES_AND_GOES], **description}) as (p, machine, desk),
        Searching(p.paths) as scanner,
    ):
        yield Scanning(p, machine, desk, scanner)


@contextlib.asynccontextmanager
async def played():
    """The same with a scanner that says what the test wants."""
    async with (
        one_radio(signals=[ALWAYS]) as (p, machine, desk),
        FakeScanner(p.paths.scanner_socket) as scanner,
    ):
        yield Scanning(p, machine, desk, scanner), scanner


def at(text):
    return dt.datetime.fromisoformat(text).timestamp()


# --- what it finds ---


def test_a_scan_finds_what_is_there_and_when():
    async def check():
        async with scanning() as s, page(s.p, s.desk.cookie) as one:
            job_id = await s.begin()

            async def three():
                over = [e for e in await s.signals(job_id=job_id) if e["ended_at"]]
                return over if len(over) >= 2 else None

            over = await until(three, 15)
            job = await s.job(job_id)
            assert (job["windows"], job["heard_share"], job["position_hz"]) == (1, 1.0, 100_750_000)
            assert job["rounds"] > 20
            assert {e["frequency_hz"] for e in over} == {COMES_AND_GOES["hz"]}
            # Whoever was there before the scan began is one that was cut.
            [event] = [e for e in over if not e["cut_start"]][:1]
            assert (at(event["started_at"]) + 1) % EVERY_S == pytest.approx(1, abs=0.02)
            assert at(event["ended_at"]) % EVERY_S == pytest.approx(ON_S, abs=0.02)
            assert event["heard_s"] == pytest.approx(ON_S, abs=0.04)
            # The radio has its own gain of 20 dB.
            assert event["peak_dbfs"] == pytest.approx(-15, abs=0.5)
            assert event["simulated"]
            assert (event["job_id"], event["device_id"]) == (job_id, s.device_id)
            [always] = [e for e in await s.signals() if e["frequency_hz"] == ALWAYS["hz"]]
            assert (always["cut_start"], always["ended_at"]) == (True, None)

            # Every page hears of all that without asking.
            told = {m.job.state for m in one.got(stream.ScanNow) if m.job.job_id == job_id}
            assert c.ScanState.MEASURING in told
            heard = [e for m in one.got(stream.SignalsHeard) for e in m.events]
            assert {always["event_id"], event["event_id"]} <= {e.event_id for e in heard}
            await one.told(
                stream.SignalsHeard,
                lambda m: any(e.event_id == event["event_id"] and e.ended_at for e in m.events),
            )
            assert not any(m.missed for m in one.got(stream.SignalsHeard))

            assert (await s.act(job_id, "stop")).status == 200
            ended = await s.until(job_id, "completed", reason="stopped", patience_s=3)
            assert ended["ended_at"]
            await one.told(stream.ScanNow, lambda m: m.job.state.ended)
            [always] = [e for e in await s.signals() if e["frequency_hz"] == ALWAYS["hz"]]
            assert (always["cut_end"], always["ended_at"]) == (True, always["last_heard_at"])
            # The radio is free, and closed.
            assert (await s.free())["session"]["state"] == "closed"
            log = [(e["action"], e["object_id"]) for e in await s.p.log(s.desk.cookie)]
            assert ("scan_jobs.start", job_id) in log
            assert ("scan_jobs.stop", job_id) in log

    run(check())


def test_a_scan_goes_through_channels_and_stays_with_a_signal():
    async def check():
        async with scanning() as s:
            ids = []
            for name, hertz in (("Empty", 145_500_000), ("Always", ALWAYS["hz"])):
                mark = {"name": name, "frequency_hz": hertz, "bandwidth_hz": 12_500, "mode": "nfm"}
                ids.append((await s.ask("bookmarks.create", mark)).data["bookmark_id"])
            # What this one hears begins above the station.
            mark |= {"frequency_hz": ALWAYS["hz"] + 1_000, "bandwidth_hz": 2_700, "mode": "usb"}
            ids.append((await s.ask("bookmarks.create", mark)).data["bookmark_id"])
            silence = {"resume": "silence", "resume_after_s": 1, "hold_limit_s": None}
            job_id = await s.begin(mode="bookmarks", ranges=[], bookmarks=ids, timing=silence)
            job = await s.until(job_id, "holding")
            assert (job["position_hz"], job["windows"]) == (ALWAYS["hz"], 2)
            [event] = await s.signals()
            assert event["event_id"] == job["event_id"]
            # It says how to hear the station, and is silent when that is gone.
            heard = job["channel"]
            assert (heard["frequency_hz"], heard["mode"], heard["bandwidth_hz"]) == (
                *(ALWAYS["hz"], "nfm"),
                12_500,
            )
            assert event["noise_dbfs"] < heard["squelch_dbfs"] < event["peak_dbfs"]
            # Whoever changes a bookmark now does not change the scan.
            assert (await s.act(job_id, "skip")).status == 200
            await s.rounds(job_id)
            assert (await s.job(job_id))["state"] != "holding"
            assert len(await s.signals()) == 1

    run(check())


def test_a_profile_that_does_not_repeat_ends_the_scan():
    async def check():
        async with scanning() as s:
            job_id = await s.begin(repeat=False, ranges=[WIDE])
            job = await s.until(job_id, "completed", patience_s=15)
            assert (job["rounds"], job["windows"]) == (1, 4)
            assert 0 < job["heard_share"] < 0.5
            await s.free()

    run(check())


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"lockouts": [BAND]}, "nothing_to_scan"),
        ({"ranges": [{"low_hz": 5_000_000_000, "high_hz": 5_001_000_000}]}, "out_of_range"),
    ],
)
def test_a_scan_that_cannot_be_done_says_why(fields, code):
    async def check():
        async with scanning() as s:
            # The first time that a radio is opened it says what it offers.
            await s.desk.open()
            await s.desk.ask("lease.give")
            job_id = await s.begin(**fields)
            job = await s.until(job_id, "failed", reason=code)
            assert job["ended_at"]
            assert (await s.act(job_id, "resume")).code == "not_running"

    run(check())


# --- who comes first ---


def test_a_scan_keeps_its_radio_for_longer_than_a_lease_lasts(monkeypatch):
    async def check():
        async with scanning() as s:
            job_id = await s.begin()
            await s.rounds(job_id)
            before = (await s.desk.look())["lease"]
            await asyncio.sleep(2.5)
            after = (await s.desk.look())["lease"]
            assert after["lease_id"] == before["lease_id"]
            assert at(after["expires_at"]) - at(before["expires_at"]) > 2
            # The same without anybody who renews it, or this would say nothing.
            monkeypatch.setattr(service, "_RENEW_S", 100)
            await s.act(job_id, "stop")
            await s.free()
            job_id = await s.begin()
            await s.rounds(job_id)
            before = (await s.desk.look())["lease"]
            await until(lambda: _another(s, before))

    monkeypatch.setattr(service, "_RENEW_S", 0.2)
    monkeypatch.setattr(leases, "LEASE_S", 1.0)
    run(check())


async def _another(s, lease):
    now = (await s.desk.look())["lease"]
    return now is None or now["lease_id"] != lease["lease_id"]


def test_a_person_gets_the_radio_at_once_and_the_scan_goes_on_afterwards(monkeypatch):
    monkeypatch.setattr(engine, "_KEEP_AWAY_S", 0.5)

    async def check():
        async with scanning() as s:
            job_id = await s.begin(ranges=[WIDE])
            await s.rounds(job_id)
            lease = (await s.desk.look())["lease"]
            assert (lease["purpose"], lease["holder_name"]) == ("scan", "Scan: Band")

            began = time.monotonic()
            assert (await s.desk.take()).status == 200
            tuned = await s.desk.change(centre_hz=145_500_000)
            assert time.monotonic() - began < 1
            assert tuned.data["centre_hz"] == 145_500_000
            job = await s.until(job_id, "acquiring_receiver", reason="taken_by_person")
            place = job["position_hz"]
            assert time.monotonic() - began < 1.5
            # Nothing of the scan moves it any more, and nothing is heard for it.
            await asyncio.sleep(1)
            seen = (await s.desk.session())["configuration"]
            assert (seen["centre_hz"], seen["revision"]) == (145_500_000, tuned.data["revision"])
            assert (await s.job(job_id))["rounds"] == job["rounds"]
            # So nothing goes on.
            heard = await s.signals()
            assert heard
            assert all(e["ended_at"] for e in heard)

            assert (await s.desk.ask("lease.give")).status == 204
            job = await s.rounds(job_id)
            assert job["position_hz"] is not None
            assert place is not None
            assert (await s.desk.look())["lease"]["holder_id"] == job_id

    run(check())


def test_a_scan_does_not_take_the_radio_of_a_person():
    async def check():
        async with scanning() as s:
            before = await s.desk.open()
            job_id = await s.begin()
            await s.until(job_id, "acquiring_receiver", reason="taken_by_person")
            await asyncio.sleep(1)
            session = await s.desk.session()
            assert session["session_id"] == before["session_id"]
            assert session["configuration"] == before["configuration"]
            assert (await s.act(job_id, "stop")).status == 200
            await s.until(job_id, "completed", reason="stopped")
            # The person keeps it.
            assert (await s.desk.session())["state"] == "running"

    run(check())


def test_the_scan_waits_for_a_radio_that_was_pulled_out():
    async def check():
        async with scanning() as s:
            job_id = await s.begin()
            await s.rounds(job_id)
            s.machine.unplug()
            await s.until(job_id, "acquiring_receiver", reason="radio_lost")
            s.machine.plug(signals=[ALWAYS])
            await s.rounds(job_id)
            assert (await s.ask("devices.change", {"enabled": False}, places=s.desk.places)).data
            await s.until(job_id, "acquiring_receiver", reason="not_enabled")

    run(check())


def test_one_radio_scans_while_somebody_listens_to_another():
    async def check():
        async with scanning() as s:
            s.machine.plug("two", signals=[ALWAYS])

            async def both():
                radios = (await s.ask("devices.list")).data["radios"]
                return radios if len(radios) == 2 else None

            [second] = [
                r["device"]["device_id"]
                for r in await until(both)
                if r["device"]["device_id"] != s.device_id
            ]
            other = Desk(s.p, s.desk.cookie, second)
            assert (await other.ask("devices.change", {"enabled": True})).status == 200
            session = await other.open()
            job_id = await s.begin(ranges=[WIDE])
            await s.rounds(job_id, 4)
            after = await other.session()
            assert after["configuration"] == session["configuration"]
            assert (after["state"], after["dropped_samples"]) == ("running", 0)
            # And both scan at once.
            await other.ask("lease.give")
            again = await s.start(device_id=second)
            await s.rounds(again.data["job_id"])
            await s.rounds(job_id)

    run(check())


# --- what people want ---


def test_a_scan_is_paused_and_goes_on():
    async def check():
        async with scanning() as s:
            job_id = await s.begin(ranges=[WIDE])
            await s.rounds(job_id)
            assert (await s.act(job_id, "pause")).status == 200
            await s.until(job_id, "holding", reason="paused")
            await asyncio.sleep(0.5)
            paused = await s.job(job_id)
            # It keeps the radio, for longer than a reservation lasts without a word.
            await asyncio.sleep(1)
            assert (await s.job(job_id)) == paused
            assert (await s.desk.look())["lease"]["holder_id"] == job_id
            assert (await s.act(job_id, "resume")).status == 200
            await s.rounds(job_id)

    run(check())


def test_what_is_locked_out_stays_so_after_every_restart():
    async def check():
        async with scanning() as s:
            job_id = await s.begin()
            await until(lambda: s.signals(), 10)
            lockout = {"low_hz": 100_290_000, "high_hz": 100_310_000}
            assert (await s.act(job_id, "lock_out", lockout=lockout)).status == 200

            async def over():
                found = [e for e in await s.signals() if e["frequency_hz"] == ALWAYS["hz"]]
                return found if all(e["ended_at"] for e in found) else None

            assert len(await until(over)) == 1
            await s.scanner.stop()
            await s.until(job_id, "acquiring_receiver", reason="no_scanner")
            s.scanner.start()
            await s.rounds(job_id)
            await s.p.restart_controller()
            await s.rounds(job_id)
            assert len(await over()) == 1
            # The profile is as it was.
            [saved] = (await s.ask("scan_profiles.list")).data["scan_profiles"]
            assert saved["lockouts"] == []

    run(check())


# --- what goes away and comes back ---


def test_a_scan_outlives_its_scanner():
    async def check():
        async with scanning() as s, page(s.p, s.desk.cookie) as one:
            job_id = await s.begin()
            await s.rounds(job_id, 4)
            await s.scanner.stop()
            job = await s.until(job_id, "acquiring_receiver", reason="no_scanner")
            await one.told(stream.ScanNow, lambda m: m.job.reason == "no_scanner")
            # Nobody listens any more, so nothing goes on.
            assert all(e["ended_at"] and e["cut_end"] for e in await s.signals())
            s.scanner.start()
            after = await s.rounds(job_id)
            assert after["rounds"] > job["rounds"]
            assert after["started_at"] == job["started_at"]

    run(check())


def test_a_scan_outlives_the_controller():
    async def check():
        async with scanning() as s:
            job_id = await s.begin(ranges=[WIDE])
            await s.rounds(job_id)
            before = await s.job(job_id)
            await s.p.restart_controller()
            after = await s.rounds(job_id)
            assert after["rounds"] > before["rounds"]
            assert (after["name"], after["started_at"]) == ("Band", before["started_at"])
            # A paused one is paused, whoever was away.
            await s.act(job_id, "pause")
            await s.until(job_id, "holding", reason="paused")
            await s.p.restart_controller()
            await asyncio.sleep(1)
            assert (await s.job(job_id))["reason"] == "paused"
            assert (await s.desk.look())["lease"] is None
            await s.act(job_id, "resume")
            await s.rounds(job_id)

    run(check())


def test_without_a_scanner_a_scan_can_be_started_paused_and_stopped():
    async def check():
        async with one_radio(signals=[ALWAYS]) as (p, machine, desk):
            s = Scanning(p, machine, desk, Searching(p.paths))
            job_id = await s.begin()
            await s.until(job_id, "acquiring_receiver", reason="no_scanner")
            await s.act(job_id, "pause")
            await s.until(job_id, "holding", reason="paused")
            async with s.scanner:
                await asyncio.sleep(1)
                assert (await s.job(job_id))["rounds"] == 0
            await s.act(job_id, "resume")
            await s.until(job_id, "acquiring_receiver", reason="no_scanner")
            await s.act(job_id, "skip")
            await s.act(job_id, "stop")
            await s.until(job_id, "completed", reason="stopped")
            assert (await s.start()).status == 200

    run(check())


def test_a_scanner_that_hangs_keeps_nobody_from_stopping_a_scan(monkeypatch):
    monkeypatch.setattr(scans, "_PATIENCE_S", 0.5)
    monkeypatch.setattr(scans, "_FAREWELL_S", 0.5)

    async def check():
        async with played() as (s, scanner), page(s.p, s.desk.cookie) as one:
            job_id = await s.begin()
            begin = await until(lambda: scanner.got(link.Begin))
            assert begin[0].job.job_id == job_id
            assert begin[0].work.profile.name == "Band"
            await s.act(job_id, "stop")
            await s.until(job_id, "completed", reason="stopped")
            await until(lambda: scanner.got(link.Forget))
            await one.told(stream.ScanNow, lambda m: m.job.state.ended)
            # What it says about it now changes nothing.
            scanner.say(link.JobIs(job=begin[0].job))
            await asyncio.sleep(0.6)
            assert (await s.job(job_id))["state"] == "completed"
            assert list(s.p.controller.scans.jobs()) == []

    run(check())


# --- what is refused ---


def test_what_cannot_be_started_or_done_is_refused():
    async def check():
        async with scanning() as s:
            profile_id = await s.profile()
            nobody = {"device_id": c.new_id(c.IdKind.DEVICE)}
            assert (await s.start(c.new_id(c.IdKind.PROFILE))).code == "not_found"
            assert (await s.start(profile_id, **nobody)).code == "not_found"
            await s.desk.open()
            await s.desk.ask("lease.give")
            assert (await s.start(profile_id, sample_rate_sps=5_000_000)).code == "out_of_range"
            assert (await s.start(profile_id, gain=11.0)).code == "out_of_range"
            both = {"gain": 10.0, "automatic_gain": True}
            assert (await s.start(profile_id, **both)).code == "bad_record"

            # One scan for each radio, also of two that come at the same moment.
            answers = await asyncio.gather(*[s.start(profile_id) for _ in range(4)])
            assert sorted(a.status for a in answers) == [200, 409, 409, 409]
            assert {a.code for a in answers if a.status == 409} == {"in_use"}
            [job_id] = [a.data["job_id"] for a in answers if a.status == 200]
            assert (await s.start(profile_id)).data["error"]["detail"] == "Band"
            assert (await s.act(job_id, "lock_out")).code == "bad_record"
            assert (await s.act(c.new_id(c.IdKind.JOB), "stop")).code == "not_found"

            viewer = await s.p.person(s.desk.cookie, "lee", "viewer")
            job = {"job_id": job_id}
            assert (await s.ask("scan_jobs.read", cookie=viewer, places=job)).status == 200
            assert (await s.ask("events.list", cookie=viewer)).status == 200
            stop = {"action": "stop"}
            refused = await s.ask("scan_jobs.control", stop, cookie=viewer, places=job)
            assert refused.code == "not_allowed"
            unknown = {"job_id": c.new_id(c.IdKind.JOB)}
            refused = await s.ask("scan_jobs.control", stop, cookie=viewer, places=unknown)
            assert refused.code == "not_allowed"

            await s.ask("devices.change", {"enabled": False}, places=s.desk.places)
            await s.act(job_id, "stop")
            await s.until(job_id, "completed", reason="stopped")
            assert (await s.start(profile_id)).code == "not_enabled"
            assert (await s.act(job_id, "stop")).code == "not_running"
            page_ = (await s.ask("scan_jobs.list", query={"limit": 1})).data
            assert (page_["jobs"][0]["job_id"], page_["next"]) == (job_id, job_id)
            page_ = (await s.ask("scan_jobs.list", query={"before": job_id})).data
            assert page_ == {"jobs": [], "next": None}

    run(check())


def test_a_scan_has_only_so_many_lockouts(monkeypatch):
    monkeypatch.setattr(scans, "_MOST_LOCKOUTS", 1)

    async def check():
        async with scanning() as s:
            job_id = await s.begin()
            lockout = {"low_hz": 100_290_000, "high_hz": 100_310_000}
            assert (await s.act(job_id, "lock_out", lockout=lockout)).status == 200
            assert (await s.act(job_id, "lock_out", lockout=lockout)).code == "too_many"

    run(check())


def test_only_the_scanner_gets_to_its_socket(monkeypatch, caplog):
    from cookie_jar_sdr.controller import service as controller

    async def check():
        async with platform() as p:
            async with FakeScanner(p.paths.scanner_socket) as scanner:
                await asyncio.sleep(0.1)
                assert not scanner.cut_off
            monkeypatch.setattr(controller, "connects_as", lambda _: 12345)
            async with Local(p.paths.scanner_socket) as way:
                with pytest.raises(Unreachable, match="403"):
                    await way.connect(path=link.SCANNER_PATH)

    run(check())
    assert "refused user 12345 at scanner/controller.sock" in caplog.text


def test_the_scanner_can_do_nothing_but_its_work(caplog):
    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            begin = (await until(lambda: scanner.got(link.Begin)))[0]
            assert (await until(lambda: scanner.got(link.RadioIs)))[0].blocked is None

            async def answer(message):
                scanner.say(message)

                def found():
                    return [a for a in scanner.got(link.Answer) if a.order == message.order]

                return (await until(found))[0]

            # Without having taken the radio it tunes nothing, and what it does not know of
            # it does not get.
            tune = link.Tune(order=1, job_id=job_id, centre_hz=100_000_000)
            assert (await answer(tune)).problem.code == "no_lease"
            other = c.new_id(c.IdKind.JOB)
            assert (await answer(link.Take(order=2, job_id=other))).problem.code == "not_found"
            assert (await answer(link.Take(order=3, job_id=job_id))).problem is None
            done = await answer(msgspec.structs.replace(tune, order=4))
            assert (done.problem, done.configuration.centre_hz) == (None, 100_000_000)
            far = await answer(link.Tune(order=5, job_id=job_id, centre_hz=1))
            assert far.problem.code == "out_of_range"

            # What it says about a scan is how it is, and never what it is.
            job = msgspec.structs.replace(
                begin.job, state=c.ScanState.MEASURING, name="Other", device_id=other_device()
            )
            scanner.say(link.JobIs(job=job))
            seen = await s.until(job_id, "measuring")
            assert (seen["name"], seen["device_id"]) == ("Band", s.device_id)
            strange = an_event(job_id=job_id, device_id=other_device())
            scanner.say(link.Heard(event=strange), link.Heard(event=an_event(job_id=other)))
            ours = an_event(job_id=job_id, device_id=s.device_id)
            scanner.say(link.Heard(event=ours))
            [heard] = await until(s.signals)
            assert heard["event_id"] == ours.event_id
            view = link.View(job_id=job_id, view=c.SpectrumView(size=256))
            scanner.say(view)
            await until(lambda: s.p.controller.feeds._feeds)
            scanner.say(link.Give(job_id=job_id))
            await until(lambda: s.p.controller.registry.leases.of(s.device_id) is None)
            assert not s.p.controller.feeds._feeds
            # Who has no radio sees nothing of it.
            scanner.say(view)
            assert (await answer(msgspec.structs.replace(tune, order=6))).problem is not None
            assert not s.p.controller.feeds._feeds

            # The newest connection counts.
            async with FakeScanner(s.p.paths.scanner_socket) as newer:
                await until(lambda: newer.got(link.Begin))
                await until(lambda: scanner.cut_off)
                assert not newer.cut_off
                newer.say(link.Take(order=1, job_id=job_id))
                await until(lambda: newer.got(link.Answer))
                newer.wire._waiting.append("[")
                newer.wire._news.set()
                await until(lambda: newer.cut_off)
            await s.until(job_id, "acquiring_receiver", reason="no_scanner")

    run(check())
    assert "tells of a signal of another scan" in caplog.text
    assert "the scanner is cut off" in caplog.text


def test_a_signal_that_makes_no_sense_cuts_nobody_off(monkeypatch, caplog):
    """What a machine says about its radio goes into it, and one connection is there for the
    scans on all radios."""
    record = engine.Signal.record

    def strange(signal, job):
        return msgspec.structs.replace(record(signal, job), peak_dbfs=500.0)

    async def check():
        async with scanning() as s:
            await until(lambda: s.p.controller.scans._link)
            link_then = s.p.controller.scans._link
            monkeypatch.setattr(engine.Signal, "record", strange)
            job_id = await s.begin()
            await until(lambda: "makes no sense" in caplog.text)
            await s.rounds(job_id)
            assert s.p.controller.scans._link is link_then
            assert await s.signals() == []

    run(check())


def test_a_scanner_that_says_too_much_is_cut_off(monkeypatch, caplog):
    """It reads what others send, so one day it may do what they want."""
    monkeypatch.setattr(scans, "_MOST_HEARD", 5)
    monkeypatch.setattr(scans, "_MOST_ORDERS", 5)

    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            await until(lambda: scanner.got(link.Begin))
            ours = [an_event(job_id=job_id, device_id=s.device_id) for _ in range(6)]
            scanner.say(*(link.Heard(event=one) for one in ours[:5]))
            # The same ones again are none more.
            scanner.say(*(link.Heard(event=one) for one in ours[:5]))
            await until(lambda: len(s.p.controller.scans._live[job_id].heard) == 5)
            assert not scanner.cut_off
            scanner.say(link.Heard(event=ours[5]))
            await until(lambda: scanner.cut_off)
            found = await s.signals()
            assert {e["event_id"] for e in found} == {one.event_id for one in ours[:5]}
            assert all(e["ended_at"] for e in found)

            async with FakeScanner(s.p.paths.scanner_socket) as newer:
                newer.say(link.Take(order=1, job_id=job_id))
                await until(lambda: newer.got(link.Answer))
                newer.say(
                    *(link.Tune(order=n, job_id=job_id, centre_hz=100_000_000) for n in range(2, 9))
                )
                await until(lambda: newer.cut_off)
            # Whoever comes next can work as usual.
            async with Searching(s.p.paths):
                await s.rounds(job_id)

    run(check())
    assert "the scanner is cut off: signals" in caplog.text
    assert "the scanner is cut off: orders" in caplog.text


def test_a_scanner_is_listened_to_no_faster_than_it_may_speak(monkeypatch):
    monkeypatch.setattr(scans, "_FROM_THE_SCANNER", 50)

    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            await until(lambda: scanner.got(link.Begin))
            heard = s.p.controller.scans._live[job_id].heard
            began = time.monotonic()
            for _ in range(3):
                scanner.say(
                    *(
                        link.Heard(event=an_event(job_id=job_id, device_id=s.device_id))
                        for _ in range(50)
                    )
                )
                await asyncio.sleep(0.05)
            await until(lambda: len(heard) == 150)
            assert 1.5 < time.monotonic() - began < 4
            # A long message counts as many.
            began = time.monotonic()
            scanner.wire._waiting += ['{"type": "%s"}' % ("x" * 60_000)] * 8
            scanner.say(link.Heard(event=an_event(job_id=job_id, device_id=s.device_id)))
            await until(lambda: len(heard) == 151)
            assert time.monotonic() - began > 1.5

    run(check())


def test_a_scan_changes_nothing_of_what_another_has_heard(caplog):
    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            await until(lambda: scanner.got(link.Begin))
            device, other = s.device_id, c.new_id(c.IdKind.JOB)
            theirs = an_event(job_id=other, device_id=device)
            await s.p.controller._history.run(lambda conn: history.save(conn, [theirs]))
            moment = c.now()
            over = an_event(moment, job_id=job_id, device_id=device, ended_at=moment)
            scanner.say(link.Heard(event=over))
            await until(lambda: scans_heard(s, over))
            scanner.say(
                *(
                    link.Heard(
                        event=an_event(
                            event_id=one.event_id,
                            job_id=job_id,
                            device_id=device,
                            frequency_hz=1,
                        )
                    )
                    for one in (theirs, over)
                )
            )
            # An id from the future would never be old enough to be removed.
            late_ms = round((time.time() + 2 * 86_400) * 1e3)
            late = c.first_id(c.IdKind.EVENT, late_ms)
            scanner.say(link.Heard(event=an_event(event_id=late, job_id=job_id, device_id=device)))
            last = an_event(job_id=job_id, device_id=device)
            scanner.say(link.Heard(event=last))
            await until(lambda: scans_heard(s, last))
            found = {e["event_id"]: e["frequency_hz"] for e in await s.signals()}
            assert found == dict.fromkeys(
                (theirs.event_id, over.event_id, last.event_id), 100_000_000
            )

    run(check())
    assert "an id from the future" in caplog.text


async def scans_heard(s, event):
    return event.event_id in {e["event_id"] for e in await s.signals()}


def test_whoever_takes_the_radio_is_not_watched_by_the_scan():
    async def check():
        async with scanning() as s:
            job_id = await s.begin()
            await s.rounds(job_id)
            assert s.p.controller.feeds._feeds
            await s.desk.open()
            await s.until(job_id, "acquiring_receiver", reason="taken_by_person")
            assert not s.p.controller.feeds._feeds
            assert (await s.desk.ask("lease.give")).status == 204
            await s.rounds(job_id)

    run(check())


# --- what a person wants outlasts everything ---


def test_a_pause_counts_from_the_answer_on():
    """Whatever the scanner still says, and whoever stops."""

    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            job = (await until(lambda: scanner.got(link.Begin)))[0].job
            event = an_event(job_id=job_id, device_id=s.device_id)
            channel = c.AudioChannel(
                frequency_hz=ALWAYS["hz"], mode=c.ReceiveMode.NFM, bandwidth_hz=12_500
            )
            busy = msgspec.structs.replace(
                job,
                state=c.ScanState.HOLDING,
                event_id=event.event_id,
                channel=channel,
                rounds=3,
            )
            scanner.say(link.JobIs(job=busy))
            told = await s.until(job_id, "holding")
            assert told["channel"]["frequency_hz"] == ALWAYS["hz"]
            # The scanner is told which signal was seen by whoever wants the scan to go on.
            assert (await s.act(job_id, "skip")).status == 200
            [skip] = await until(lambda: scanner.got(link.Wish))
            assert (skip.action, skip.event_id) == ("skip", event.event_id)
            answer = (await s.act(job_id, "pause")).data
            assert (answer["state"], answer["reason"]) == ("holding", "paused")
            # There is nothing that somebody could listen to.
            assert (answer["event_id"], answer["channel"]) == (None, None)
            # It is on the disk, too.
            read = s.p.controller._database.run
            kept = await read(lambda conn: stored.by_id(conn, job_id))
            assert kept.reason == "paused"
            scanner.say(link.JobIs(job=msgspec.structs.replace(busy, rounds=4)))
            await until(lambda: s.p.controller.scans._live[job_id].job.rounds == 4)
            seen = await s.job(job_id)
            assert (seen["state"], seen["reason"]) == ("holding", "paused")
            assert (seen["event_id"], seen["channel"]) == (None, None)
            await s.p.restart_controller()
            assert (await s.job(job_id))["reason"] == "paused"
            async with FakeScanner(s.p.paths.scanner_socket) as newer:
                [begin] = await until(lambda: newer.got(link.Begin))
                assert begin.job.reason == "paused"
                # The same holds in the other direction.
                assert (await s.act(job_id, "resume")).data["state"] == "resuming"
                newer.say(link.JobIs(job=msgspec.structs.replace(begin.job, rounds=5)))
                await until(lambda: s.p.controller.scans._live[job_id].job.rounds == 5)
                seen = await s.job(job_id)
                assert (seen["state"], seen["reason"]) == ("resuming", None)
                newer.say(link.JobIs(job=busy))
                await s.until(job_id, "holding")

    run(check())


def test_a_stop_counts_from_the_answer_on(monkeypatch):
    monkeypatch.setattr(scans, "_SAVE_S", 0.0)

    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            job = (await until(lambda: scanner.got(link.Begin)))[0].job
            assert (await s.act(job_id, "stop")).status == 200
            scanner.say(link.JobIs(job=msgspec.structs.replace(job, rounds=4)))
            await until(lambda: s.p.controller.scans._live[job_id].job.rounds == 4)
            await s.p.controller.scans.tick()
            await s.p.restart_controller()
            seen = await s.job(job_id)
            assert (seen["state"], seen["reason"]) == ("completed", "stopped")
            assert seen["ended_at"]

    run(check())


# --- the end of a scan, and that of a scanner ---


def test_a_radio_gets_one_scan_however_many_want_it_at_once():
    async def check():
        async with played() as (s, _):
            profile_id = await s.profile()
            answers = await asyncio.gather(*(s.start(profile_id) for _ in range(4)))
            assert sorted(one.status for one in answers) == [200, 409, 409, 409]
            assert {one.code for one in answers if one.status != 200} == {"in_use"}

    run(check())


def test_a_scan_that_ends_leaves_nothing_behind():
    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            job = (await until(lambda: scanner.got(link.Begin)))[0].job
            scanner.say(link.Take(order=1, job_id=job_id))
            await until(lambda: scanner.got(link.Answer))
            scanner.say(link.View(job_id=job_id, view=c.SpectrumView(size=256)))
            await until(lambda: s.p.controller.feeds._feeds)
            over, open_one = (an_event(job_id=job_id, device_id=s.device_id) for _ in range(2))
            ended = msgspec.structs.replace(over, ended_at=over.last_heard_at)
            # It never says that it gives the radio back.
            end = msgspec.structs.replace(job, state=c.ScanState.COMPLETED, ended_at=c.now())
            scanner.say(
                *(link.Heard(event=one) for one in (over, open_one, ended)), link.JobIs(job=end)
            )
            await s.until(job_id, "completed")
            await until(lambda: s.p.controller.registry.leases.of(s.device_id) is None)
            assert not s.p.controller.feeds._feeds
            await until(lambda: scanner.got(link.Forget))
            found = {e["event_id"]: e["cut_end"] for e in await s.signals()}
            # What was over was not cut.
            assert found == {over.event_id: False, open_one.event_id: True}

    run(check())


def test_a_second_scanner_takes_the_place_of_the_first():
    async def check():
        async with played() as (s, first):
            job_id = await s.begin()
            told = await until(lambda: first.got(link.RadioIs))
            first.say(link.Heard(event=an_event(job_id=job_id, device_id=s.device_id)))
            await until(s.signals)
            async with FakeScanner(s.p.paths.scanner_socket) as second:
                await until(lambda: first.cut_off)
                # It is told everything anew.
                assert await until(lambda: second.got(link.RadioIs)) == told
                [event] = await s.signals()
                assert event["cut_end"]
                await asyncio.sleep(0.3)
                assert not second.cut_off
                assert (await s.job(job_id))["reason"] == "no_scanner"

    run(check())


def other_device():
    return c.new_id(c.IdKind.DEVICE)


# --- what is kept ---


def an_event(moment=None, **fields):
    moment = moment or c.now()
    given = {
        "event_id": c.new_id(c.IdKind.EVENT),
        "device_id": other_device(),
        "started_at": moment,
        "last_heard_at": moment,
        "heard_s": 0,
        "frequency_hz": 100_000_000,
        "bandwidth_hz": 10_000,
        "peak_dbfs": -30,
        "mean_dbfs": -30,
        "noise_dbfs": -60,
    }
    return c.SignalEvent(**{**given, **fields})


@contextlib.asynccontextmanager
async def a_history(folder):
    store = History(folder)
    await store.open()
    try:
        yield store
    finally:
        await store.close()


def test_signals_are_found_by_what_they_are(tmp_path):
    base = c.now()
    device, job = other_device(), c.new_id(c.IdKind.JOB)

    def later(seconds):
        return base + dt.timedelta(seconds=seconds)

    kept = [
        an_event(later(0), ended_at=later(5), last_heard_at=later(5), device_id=device),
        an_event(later(10), ended_at=later(10), frequency_hz=200_000_000, job_id=job),
        an_event(later(20), frequency_hz=300_000_000, device_id=device),
    ]
    want = {
        (): [2, 1, 0],
        ("device_id", device): [2, 0],
        ("job_id", job): [1],
        ("low_hz", 200_000_000): [2, 1],
        ("high_hz", 200_000_000): [1, 0],
        ("since", later(5)): [2, 1, 0],
        ("since", later(6)): [2, 1],
        # One that goes on was heard last nobody knows when.
        ("since", later(99)): [2],
        ("until", later(20)): [1, 0],
        ("before", kept[1].event_id): [0],
        ("limit", 1): [2],
    }

    async def check():
        async with a_history(tmp_path) as store:
            await store.run(lambda conn: history.save(conn, kept))
            for query, places_ in want.items():
                asked = EventQuery(**dict([query] if query else []))
                found = await store.run(lambda conn, q=asked: history.page(conn, q))
                assert found == [kept[n] for n in places_], query
            # The same one again takes the place of what is known.
            over = msgspec.structs.replace(kept[2], ended_at=later(30), frequency_hz=1)
            await store.run(lambda conn: history.save(conn, [over]))
            assert (await store.run(lambda conn: history.page(conn, EventQuery())))[0] == over

    run(check())


def test_old_signals_go_and_so_do_those_that_are_too_many(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(history, "TABLE", history.TABLE._replace(most=3))
    caplog.set_level("INFO")

    async def check():
        async with a_history(tmp_path) as store:
            device, ours = other_device(), signals.Signals(store, time.monotonic)
            ages = [40, 35, 20, 10, 5, 1]
            moment = c.now()
            made_ms = [round((moment - dt.timedelta(days=n)).timestamp() * 1e3) for n in ages]
            ids = [c.first_id(c.IdKind.EVENT, ms + 1) for ms in made_ms]
            # The clock of the machine with the radio is wrong, now in this direction and
            # now in that one. What counts is when we have heard of it.
            wrong = itertools.cycle((-3000, 3000))
            kept = [
                an_event(moment + dt.timedelta(days=next(wrong)), device_id=device, event_id=i)
                for i in ids
            ]

            async def left(*devices):
                await ours.keeper.forget(now_us(), 30, devices)
                found = await store.run(lambda conn: history.page(conn, EventQuery()))
                return [ages[ids.index(event.event_id)] for event in found]

            await store.run(lambda conn: history.save(conn, kept[:3]))
            assert await left(device) == [20]
            await store.run(lambda conn: history.save(conn, kept[2:]))
            assert await left(device) == [1, 5, 10]
            # A radio that nobody knows any more takes its signals along.
            assert await left(other_device()) == []

    run(check())
    assert "2 signals were removed from the history" in caplog.text


def test_a_disk_that_takes_nothing_stops_no_scan(monkeypatch, caplog):
    monkeypatch.setattr(keeping, "_AGAIN_S", 0.3)
    monkeypatch.setattr(keeping, "_EVERY_S", 0.05)
    monkeypatch.setattr(keeping, "_MOST_WAITING", 3)

    async def check():
        async with platform() as p:
            ours, works = p.controller.signals, p.controller._history.run

            async def full(_):
                raise StoreError("the disk is full")

            monkeypatch.setattr(p.controller._history, "run", full)
            events = [an_event() for _ in range(4)]
            for event in events:
                ours.add(event)
            await until(lambda: "could not be stored" in caplog.text)
            over = msgspec.structs.replace(events[0], ended_at=events[0].last_heard_at)
            ours.add(over)
            assert len(ours.keeper._waiting) == 3
            admin = await p.administrator()
            assert (await p.ask("events.list", cookie=admin)).code == "unavailable"
            monkeypatch.setattr(p.controller._history, "run", works)
            await until(lambda: not ours.keeper._waiting)
            found = (await p.ask("events.list", cookie=admin)).data["events"]
            assert {e["event_id"] for e in found} == {e.event_id for e in events[:3]}
            assert [e["ended_at"] is not None for e in found] == [False, False, True]

    run(check())


def test_scans_that_cannot_be_stored_are_stored_later(monkeypatch, caplog):
    monkeypatch.setattr(scans, "_AGAIN_S", 0.3)
    monkeypatch.setattr(scans, "_SAVE_S", 0.1)

    async def check():
        async with played() as (s, scanner):
            job_id = await s.begin()
            await until(lambda: scanner.got(link.Begin))
            database = s.p.controller._database
            works = database.run

            async def full(_):
                raise StoreError("the disk is full")

            monkeypatch.setattr(database, "run", full)
            begin = scanner.got(link.Begin)[0].job
            scanner.say(link.JobIs(job=msgspec.structs.replace(begin, rounds=7)))
            await until(lambda: "the scans could not be stored" in caplog.text)
            monkeypatch.setattr(database, "run", works)
            await until(lambda: not s.p.controller.scans._unsaved)
            found = await works(lambda conn: stored.by_id(conn, job_id))
            assert found.rounds == 7

    run(check())


def test_a_radio_takes_its_scans_along():
    async def check():
        async with scanning() as s, page(s.p, s.desk.cookie) as one:
            job_id = await s.begin()
            await s.rounds(job_id)
            s.machine.unplug()
            await s.until(job_id, "acquiring_receiver", reason="radio_lost")
            await s.desk.ask("lease.take")
            assert (await s.desk.ask("devices.remove")).status == 204
            gone = await one.told(stream.ScanNow, lambda m: m.job.state.ended)
            assert (gone.job.state, gone.job.reason) == (c.ScanState.FAILED, "not_found")
            assert (await s.ask("scan_jobs.list")).data["jobs"] == []

    run(check())


def test_what_the_last_run_has_left_is_brought_in_order(caplog):
    """A power cut leaves signals open, and another version may leave a scan that nobody can
    read."""

    async def check():
        async with one_radio() as (p, _, desk):
            device_id = desk.places["device_id"]
            of = profile(ranges=(c.ScanRange(**BAND),))
            work = c.encode(
                link.Work(profile=of, places=places(1_000), configuration=configuration())
            ).decode()
            good, strange, broken = (a_job(of, device_id=device_id) for _ in range(3))
            database, signals_ = p.controller._database, p.controller._history

            def leave(connection: sqlite3.Connection) -> None:
                stored.add(connection, good, work, "nobody")
                stored.add(connection, strange, '{"profile": 1}', "nobody")
                stored.add(connection, broken, work, "nobody")
                connection.execute(
                    "UPDATE scans SET record = '{}' WHERE job_id = ?", (broken.job_id,)
                )

            await database.run(leave)
            open_one = an_event(device_id=device_id)
            await signals_.run(lambda conn: history.save(conn, [open_one]))
            await p.restart_controller()
            jobs = (await p.ask("scan_jobs.list", cookie=desk.cookie)).data["jobs"]
            assert {job["job_id"]: (job["state"], job["reason"]) for job in jobs} == {
                good.job_id: ("acquiring_receiver", "no_scanner"),
                strange.job_id: ("failed", "interrupted"),
            }
            [event] = (await p.ask("events.list", cookie=desk.cookie)).data["events"]
            assert (event["ended_at"], event["cut_end"]) == (event["last_heard_at"], True)

    run(check())
    assert "1 signal(s) were cut off by the last stop" in caplog.text
    assert "cannot go on" in caplog.text


def test_scans_that_ended_long_ago_are_forgotten():
    async def check():
        async with one_radio() as (p, _, desk):
            of = profile(ranges=(c.ScanRange(**BAND),))
            database = p.controller._database
            device_id = desk.places["device_id"]
            old, going = a_job(of, device_id=device_id), a_job(of, device_id=device_id)
            over = msgspec.structs.replace(old, state=c.ScanState.COMPLETED, ended_at=c.now())

            def work(connection: sqlite3.Connection) -> list[int]:
                for job in (old, going):
                    stored.add(connection, job, "{}", "nobody")
                stored.save(connection, over)
                [row] = connection.execute("SELECT work FROM scans WHERE job_id = ?", (old.job_id,))
                assert row["work"] is None
                ended = as_us(over.ended_at)
                return [stored.forget(connection, ended), stored.forget(connection, ended + DAY)]

            assert await database.run(work) == [0, 1]
            assert [job for job, *_ in await database.run(stored.unfinished)] == [going]

    run(check())


def test_what_is_deleted_is_gone_from_every_file(tmp_path):
    """Also from the log of the database, where it would lie for days if little is heard."""

    async def check():
        async with a_history(tmp_path) as store:
            ours, device = signals.Signals(store, time.monotonic), other_device()
            old_ms = round((time.time() - 40 * 86_400) * 1e3)
            kept = [
                an_event(event_id=c.first_id(c.IdKind.EVENT, old_ms + n), device_id=device)
                for n in range(300)
            ]
            for event in kept:
                ours.add(event)
            await ours.keeper.save()

            def seen():
                raw = b"".join(path.read_bytes() for path in tmp_path.iterdir())
                return sum(event.event_id.encode() in raw for event in kept)

            assert seen() == 300
            await ours.keeper.forget(now_us(), 30, [device])
            assert seen() == 0

    run(check())


def test_a_band_full_of_noise_does_not_fill_the_disk_until_somebody_tidies_up(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(history, "TABLE", history.TABLE._replace(most=50))
    monkeypatch.setattr(keeping, "_TRIM_AFTER", 100)

    async def check():
        async with a_history(tmp_path) as store:
            ours, most = signals.Signals(store, time.monotonic), 0
            for _ in range(50):
                last = [an_event() for _ in range(10)]
                for event in last:
                    ours.add(event)
                await ours.keeper.save()
                found = await store.run(
                    lambda conn: conn.execute("SELECT count(*) FROM signals").fetchone()[0]
                )
                most = max(most, found)
            assert 50 < most < 150
            [newest, *_] = await store.run(lambda conn: history.page(conn, EventQuery()))
            assert newest == last[-1]

    run(check())


def test_the_newest_word_about_a_signal_counts(tmp_path, monkeypatch):
    async def check():
        async with a_history(tmp_path) as store:
            ours, works = signals.Signals(store, time.monotonic), store.run
            first = an_event()
            second = msgspec.structs.replace(first, heard_s=1)
            third = msgspec.structs.replace(first, heard_s=2)
            slow = asyncio.Event()

            async def later(work):
                await slow.wait()
                monkeypatch.setattr(store, "run", works)
                raise StoreError("the disk is full")

            # The first attempt fails after there is something newer.
            monkeypatch.setattr(store, "run", later)
            ours.add(first)
            attempts = [asyncio.create_task(ours.keeper.save())]
            await asyncio.sleep(0)
            ours.add(second)
            attempts.append(asyncio.create_task(ours.keeper.save()))
            await asyncio.sleep(0)
            slow.set()
            failed, saved = await asyncio.gather(*attempts, return_exceptions=True)
            assert (type(failed), saved) == (StoreError, None)
            assert await works(lambda conn: history.page(conn, EventQuery())) == [second]
            ours.add(third)
            await ours.keeper.save()
            assert await works(lambda conn: history.page(conn, EventQuery())) == [third]

    run(check())


# --- the messages to a page ---


def test_a_page_that_is_too_slow_knows_that_it_missed_signals():
    async def check():
        slow = streams.PageStream(PlayedSocket(), None, None, time.monotonic)
        many = tuple(an_event() for _ in range(stream.MOST_SIGNALS + 1))
        news = streams.Streams(Mock(), Mock(), Mock(), time.monotonic)._signals
        tell = news.tell
        tell(slow, ())
        assert slow.waiting == 0
        tell(slow, many[:1])
        tell(slow, many)
        for _ in range(streams._ENOUGH):
            slow.send(stream.AllTold())
        tell(slow, ())
        assert slow not in news._missed
        tell(slow, many[:1])
        assert slow in news._missed
        sent = [msgspec.json.decode(text) for text in slow._waiting]
        sent = [message for message in sent if message["type"] == "signals"]
        assert [(len(m["events"]), m["missed"]) for m in sent] == [(1, False), (200, True)]
        assert sent[1]["events"][-1]["event_id"] == many[-1].event_id
        slow._waiting.clear()
        tell(slow, ())
        assert msgspec.json.decode(slow._waiting[0])["missed"] is True
        assert slow not in news._missed

    run(check())


# --- the process ---


def test_a_scan_that_asks_and_gets_no_answer_does_not_wait_for_ever(monkeypatch):
    monkeypatch.setattr(service, "_ORDER_S", 0.1)

    async def check():
        there = service._Link(PlayedSocket(), lambda _: None)

        def ask(number):
            return link.Take(order=number, job_id=c.new_id(c.IdKind.JOB))

        with pytest.raises(c.ContractError, match="no_answer"):
            await there.order(ask)
        there.answered(link.Answer(order=1))
        waiting = asyncio.create_task(there.order(ask))
        await asyncio.sleep(0)
        there.answered(link.Answer(order=2, problem=link.Refusal(code="from_the_future")))
        there.answered(link.Answer(order=2))
        with pytest.raises(c.ContractError, match="radio_failed"):
            await waiting

    run(check())


def test_nothing_of_a_scan_goes_on_without_its_connection():
    async def check():
        socket, scanner = PlayedSocket(), service.Scanner(time.monotonic)
        serving = asyncio.create_task(scanner.serve(socket))
        of = profile(ranges=(c.ScanRange(**BAND),))
        begins = [
            link.Begin(
                job=a_job(of), number=n, work=link.Work(profile=of, configuration=configuration())
            )
            for n in (1, 2)
        ]
        socket.hear(begins[0])
        await until(lambda: len(scanner._tasks) == 1)
        working = list(scanner._tasks.values())
        # The same one again, and one that ends before it has begun.
        socket.hear(begins[0], begins[0], begins[1], link.Forget(job_id=begins[1].job.job_id))
        await until(lambda: working[0].done())
        await asyncio.sleep(0.05)
        [(job_id, going)] = scanner._tasks.items()
        assert job_id == begins[0].job.job_id
        assert (len(scanner._hands), len(scanner._by_number)) == (1, 1)
        await socket.close()
        await serving
        assert going.done()
        assert (scanner._tasks, scanner._hands, scanner._by_number) == ({}, {}, {})

    run(check())


def test_the_limits_do_not_keep_a_scan_from_its_radio(monkeypatch):
    """However many views people have, a scan gets its own."""
    monkeypatch.setattr(feeds, "MOST_VIEWS", 1)
    monkeypatch.setattr(feeds, "MOST_FEEDS", 1)

    async def check():
        async with scanning() as s, page(s.p, s.desk.cookie) as one:
            await one.watch(s.device_id, size=256)
            job_id = await s.begin()
            await s.rounds(job_id)
            # And whoever looks at the same radio sees what the scan does with it.
            assert (await one.frame()).stamp.frequency_hz == 100_750_000

    run(check())
