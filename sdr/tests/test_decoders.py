"""Decoders through the whole platform: who gets the radio, and what is kept."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re

import msgspec
from bench import Searching, run, until
from decoding import program
from desk import one_radio
from page import page

from cookie_jar_sdr.contracts import DecoderState, new_id
from cookie_jar_sdr.contracts import IdKind as K
from cookie_jar_sdr.controller import decoders as controller
from cookie_jar_sdr.controller import keeping
from cookie_jar_sdr.interface import stream
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.link.decoders import MOST_READINGS, Reading, Understood

#: A program that hears the same thermometer in every frame, and a car now and then.
HEARS = """
while data := sys.stdin.buffer.read(60_000):
    print(json.dumps({"model": "Thermo", "id": 42, "temperature_C": 20.5, "rssi": -9}))
    print(json.dumps({"model": "Tyre", "id": "0a1b2c", "type": "TPMS", "pressure_kPa": 220}),
        flush=True)
"""
SENSORS = {"kind": "rtl433", "name": "Garden", "frequency_hz": 433_920_000}


class Decoding:
    """An administrator with a radio, and the decoders of its machine."""

    def __init__(self, p, machine, desk):
        self.p, self.machine, self.desk = p, machine, desk
        self.device_id = desk.places["device_id"]

    async def ask(self, name, body=None, **options):
        return await self.p.ask(name, body, **{"cookie": self.desk.cookie, **options})

    async def accept(self):
        body = {"version": 1}
        done = await self.ask("notices.accept", body, places={"notice": "decoding"})
        assert done.status == 200, done.data

    async def create(self, **fields):
        return await self.ask("decoders.create", {**SENSORS, "device_id": self.device_id, **fields})

    async def begin(self, **fields):
        made = await self.create(**fields)
        assert made.status == 200, made.data
        return made.data["decoder_id"]

    async def change(self, decoder_id, **fields):
        return await self.ask("decoders.change", fields, places={"decoder_id": decoder_id})

    async def look(self, decoder_id):
        found = (await self.ask("decoders.list")).data["decoders"]
        return next(one for one in found if one["decoder_id"] == decoder_id)

    async def until(self, decoder_id, state, reason=None, patience_s=15.0):
        last = {}

        async def there():
            last.update(await self.look(decoder_id))
            return dict(last) if (last["state"], last["reason"]) == (state, reason) else None

        try:
            return await until(there, patience_s)
        except AssertionError:
            raise AssertionError(last) from None

    async def results(self, **query):
        return (await self.ask("decoder_results.list", query=query)).data["results"]


@contextlib.asynccontextmanager
async def decoding(tmp_path, monkeypatch, *, kinds=("rtl433",), accepted=True, **description):
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    for name in ("rtl_433", "AIS-catcher"):
        program(folder, name, HEARS)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(controller, "_AGAIN_S", 0.2)
    async with one_radio(**description) as (p, machine, desk):
        await machine.stop_relay()
        machine.decoders = kinds
        machine.start_relay()
        for kind in kinds:
            machine.start_decoder(kind)
        d = Decoding(p, machine, desk)
        if accepted:
            await d.accept()
        yield d


def test_from_the_radio_to_the_page(tmp_path, monkeypatch):
    async def check():
        async with (
            decoding(tmp_path, monkeypatch) as d,
            page(d.p, d.desk.cookie) as screen,
        ):
            ours = await d.begin()
            now = await d.until(ours, "running")
            assert now["error"] is None and now["enabled"]
            radio = await d.desk.look()
            assert radio["lease"]["purpose"] == "decoder"
            assert radio["lease"]["holder_name"] == "Decoders: Garden"
            assert radio["session"]["configuration"]["sample_rate_sps"] == 300_000

            [heard] = await until(lambda: screen.got(stream.ResultsHeard)[:1])
            told = {one.subject_kind: one for one in heard.results}
            sensor, tyre = told["sensor"], told["device"]
            assert sensor.fields == {"model": "Thermo", "temperature_c": 20.5}
            assert (sensor.id_mode, sensor.content, sensor.simulated) == (
                *("hashed", "identifier", True),
            )
            # The number of the thermometer goes nowhere, and of the tyre there is nothing.
            assert re.fullmatch("[0-9a-f]{16}", sensor.subject)
            assert (tyre.subject, tyre.id_mode, tyre.fields) == ("", "none", {"model": "Tyre"})
            stored = await d.results()
            assert {one["result_id"] for one in stored} == {sensor.result_id, tyre.result_id}
            assert not heard.missed

            # Now it is known what gain the radio has.
            assert (await d.change(ours, gain=123.5)).code in ("not_offered", "out_of_range")

            # The page knows the decoder, and hears of its end.
            await until(lambda: any(m.decoder.results for m in screen.got(stream.DecoderNow)))
            assert (await d.ask("decoders.remove", places={"decoder_id": ours})).status == 204
            await until(lambda: screen.got(stream.DecoderRemoved))
            await until(lambda: _is_free(d))
            assert (await d.ask("decoders.list")).data["decoders"] == []
            assert await d.results(decoder_id=ours, subject=sensor.subject) != []
            assert await d.results(subject_kind="device", limit=1) != []
            assert await d.results(before=stored[-1]["result_id"]) == []

            # A program reads on from where it was, the oldest first, and page by page.
            newest, oldest = (one["result_id"] for one in stored)
            first = (
                await d.ask("decoder_results.list", query={"after": "dr_" + "0" * 26, "limit": 1})
            ).data
            assert ([one["result_id"] for one in first["results"]], first["next"]) == (
                [oldest],
                oldest,
            )
            assert [one["result_id"] for one in await d.results(after=oldest)] == [newest]
            assert await d.results(after=newest) == []

    run(check())


async def _is_free(d):
    return (await d.desk.look())["lease"] is None


def test_what_cannot_be_set_up(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch, accepted=False) as d:
            assert (await d.create()).code == "notice_needed"
            await d.accept()
            assert (await d.create(kind="radar")).code == "not_found"
            assert (await d.create(kind="acars", frequency_hz=131_725_000)).code == "not_offered"
            assert (await d.create(frequency_hz=433_000_000)).code == "out_of_range"
            assert (await d.create(device_id=new_id(K.DEVICE))).code == "not_found"
            assert (await d.create(gain=7, automatic_gain=True)).code == "bad_record"
            ours = await d.begin(enabled=False)
            assert (await d.create()).code == "name_taken"
            other = await d.begin(enabled=False, frequency_hz=868_300_000)
            assert (await d.change(other, frequency_hz=433_920_000)).code == "name_taken"
            assert (await d.change(other)).code == "bad_record"
            assert (await d.change(new_id(K.DECODER), enabled=True)).code == "not_found"
            assert (await d.change(ours, name="Shed")).data["name"] == "Shed"
            gone = await d.ask("decoders.remove", places={"decoder_id": new_id(K.DECODER)})
            assert gone.code == "not_found"
            monkeypatch.setattr(controller, "MOST_OF_ONE_RADIO", 2)
            assert (await d.create(frequency_hz=315_000_000)).code == "too_many"
            monkeypatch.setattr(controller, "MOST_OF_ONE_RADIO", 8)
            monkeypatch.setattr(controller, "MOST_JOBS", 0)
            assert (await d.create(frequency_hz=315_000_000)).code == "too_many"
            assert (await d.change(ours, enabled=True)).code == "too_many"
            assert (await d.change(ours, enabled=False)).status == 200
            # Only administrators decide.
            operator = await d.p.person(d.desk.cookie, "olga", "operator")
            for name in ("decoder_kinds.list", "decoders.list", "decoder_results.list"):
                assert (await d.ask(name, cookie=operator)).status == 200
            assert (await d.ask("decoders.create", {}, cookie=operator)).code in (
                *("not_allowed", "bad_record"),
            )
            places = {"decoder_id": ours}
            for name, body in (("decoders.change", {"enabled": True}), ("decoders.remove", None)):
                refused = await d.ask(name, body, places=places, cookie=operator)
                assert refused.code == "not_allowed"
            kinds = (await d.ask("decoder_kinds.list")).data["kinds"]
            assert [one["kind"] for one in kinds] == list(KINDS)

    run(check())


def test_a_person_comes_before_a_decoder(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch) as d:
            ours = await d.begin()
            await d.until(ours, "running")
            # Somebody listens elsewhere.
            await d.desk.open()
            await d.until(ours, "paused", "taken_by_person")
            # And now to where the sensors are: the decoder rides along.
            await d.desk.change(centre_hz=434_100_000)
            await d.until(ours, "running")
            assert (await d.desk.look())["lease"]["purpose"] == "manual"
            await d.desk.change(centre_hz=100_000_000)
            await d.until(ours, "paused", "taken_by_person")
            await d.desk.ask("lease.give")
            await d.until(ours, "running")
            assert (await d.desk.look())["lease"]["purpose"] == "decoder"
            assert (await d.look(ours))["restarts"] == 0

    run(check())


def test_a_decoder_comes_before_a_scan(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch) as d, Searching(d.p.paths):
            band = {"low_hz": 100_000_000, "high_hz": 107_000_000}
            made = await d.ask(
                "scan_profiles.create", {"name": "Band", "mode": "activity", "ranges": [band]}
            )
            started = await d.ask(
                "scan_jobs.start",
                {
                    "profile_id": made.data["profile_id"],
                    "device_id": d.device_id,
                    "sample_rate_sps": 2_400_000,
                },
            )
            assert started.status == 200, started.data
            places = {"job_id": started.data["job_id"]}

            async def is_scanning():
                lease = (await d.desk.look())["lease"]
                return lease is not None and lease["purpose"] == "scan"

            await until(is_scanning)
            ours = await d.begin()
            await d.until(ours, "running")
            job = (await d.ask("scan_jobs.read", places=places)).data
            assert job["reason"] == "taken_by_decoder"
            assert (await d.change(ours, enabled=False)).data["state"] == "stopped"
            await until(is_scanning)

    run(check())


def test_several_decoders_share_a_radio(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=("rtl433", "ais")) as d:
            first = await d.begin()
            await d.until(first, "running")
            ships = {"kind": "ais", "name": "Ships", "frequency_hz": 162_000_000}
            second = await d.begin(**ships)
            # Both do not fit into the band, and the first one has it.
            await d.until(second, "paused", "taken_by_decoder")
            await d.change(first, enabled=False)
            await d.until(second, "running")
            assert (await d.look(first))["state"] == "stopped"
            session = await d.desk.session()
            assert abs(session["configuration"]["centre_hz"] - 162_000_000) < 500_000

    run(check())


def test_without_a_program_nothing_is_wrong_but_nothing_is_heard(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            ours = await d.begin()
            await d.until(ours, "paused", "no_decoder")

    run(check())


def test_a_radio_that_goes_away_and_comes_back(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch) as d:
            ours = await d.begin()
            await d.until(ours, "running")
            d.machine.unplug()
            await d.until(ours, "paused", "radio_lost")
            d.machine.plug()
            await d.until(ours, "running", patience_s=30)
            await d.machine.stop_relay()
            await d.until(ours, "paused", "node_offline")
            d.machine.start_relay()
            await d.until(ours, "running", patience_s=30)
            await d.desk.ask("devices.change", {"enabled": False})
            await d.until(ours, "paused", "not_enabled")

    run(check())


def test_a_decoder_that_has_failed_leaves_the_radio_alone(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch) as d:
            program(tmp_path / "bin", "rtl_433", "sys.exit(3)")
            ours = await d.begin(limits={"restarts_per_hour": 0})
            found = await d.until(ours, "failed", "too_many_restarts")
            assert found["error"] == "decoder_ended"
            await until(lambda: _is_free(d))
            await asyncio.sleep(1)
            assert await _is_free(d)
            program(tmp_path / "bin", "rtl_433", HEARS)
            await d.change(ours, enabled=True)
            await d.until(ours, "running")

    run(check())


def test_everything_stops_once_the_notice_is_withdrawn(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch) as d:
            ours = await d.begin()
            await d.until(ours, "running")
            await d.ask("notices.withdraw", places={"notice": "decoding"})
            await d.until(ours, "paused", "notice_needed")
            await until(lambda: _is_free(d))
            assert (await d.change(ours, enabled=True)).code == "notice_needed"
            assert (await d.change(ours, enabled=False)).data["enabled"] is False
            await d.until(ours, "stopped")
            count = len(await d.results())
            await asyncio.sleep(0.5)
            assert len(await d.results()) == count
            await d.accept()
            assert (await d.change(ours, enabled=True)).status == 200
            await d.until(ours, "running")

    run(check())


def test_it_goes_on_after_a_restart_with_the_same_codes(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch) as d:
            ours = await d.begin(correction_ppm=3)
            await d.until(ours, "running")

            async def codes():
                return {one["subject"] for one in await d.results(subject_kind="sensor")}

            [before] = await until(codes)
            await d.p.restart_controller()
            await d.until(ours, "running", patience_s=30)
            assert (await d.look(ours))["correction_ppm"] == 3

            async def more():
                return len(await d.results(subject_kind="sensor")) > 1

            await until(more)
            assert await codes() == {before}

    run(check())


def test_nothing_is_kept_but_what_the_list_says(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            await d.begin(enabled=False)
            ours = d.p.controller.decoders
            [one] = ours._live.values()
            told = []
            ours.tell = told.append

            def heard(**fields):
                del told[:]
                reading = {"subject_kind": "sensor", "subject": "a:1", "heard_us": 1, "fields": {}}
                one_reading = Reading(**{**reading, **fields})
                ours._understood(one, Understood(number=1, readings=(one_reading,)))
                return told[0] if told else None

            kept = heard(fields={"model": "T", "password": "x", "temperature_c": 1}, text_length=9)
            assert kept.fields == {"model": "T", "temperature_c": 1}
            assert (kept.text, kept.text_length) == (None, 9)
            assert kept.frequency_hz == 433_920_000
            # A clock that is wrong by years is not believed.
            assert abs(kept.heard_at.timestamp() - asyncio.get_running_loop().time()) > 1e6
            assert heard(subject="") is None
            assert heard(subject_kind="person") is None
            assert one.refused == 2
            # What has no name does not get one from the program.
            assert heard(subject_kind="device", subject="1234").subject == ""
            # The same thing with another name is another one, also for another kind.
            assert heard(subject="a:2").subject != kept.subject
            assert heard(subject="a:1").subject == kept.subject
            assert ours._code_for("x", "sensor", "a:1") != kept.subject
            assert one.record.results == 4
            # What cannot be is not believed either, and neither is the rest of it then.
            for name, value in (
                *(("temperature_c", 1e15), ("temperature_c", "warm"), ("battery_ok", 1)),
                *(("model", "a whole sentence"), ("model", 5), ("channel", "x" * 9)),
            ):
                assert heard(fields={"model": "T", name: value}) is None
            assert heard(frequency_hz=5) is None
            assert heard(frequency_hz=433_920_000 + 125_000) is not None
            assert one.record.results == 5

    run(check())


def test_of_the_same_thing_something_is_stored_once_in_a_while(tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "_MOST_KNOWN", 3)

    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            await d.begin(enabled=False)
            ours = d.p.controller.decoders
            [one] = ours._live.values()
            moment = [100.0]
            monkeypatch.setattr(ours, "_clock", lambda: moment[0])
            monkeypatch.setattr(ours.keeper, "_clock", lambda: moment[0])

            async def say(subject="a", at=0.0, **fields):
                moment[0] = 100 + at
                reading = Reading(
                    subject_kind="sensor", subject=subject, heard_us=1, fields={"model": "T"}
                )
                reading = msgspec.structs.replace(reading, fields={"model": "T", **fields})
                ours._understood(one, Understood(number=1, readings=(reading,)))
                return len(await d.results(limit=500))

            assert await say() == 1
            assert await say(at=30) == 1
            assert await say(at=30, humidity_percent=1) == 2
            assert await say("b", at=30) == 3
            assert await say(at=56) == 4
            for n in range(5):
                await say(f"c{n}", at=57)
            assert len(ours._stored) == 3

    run(check())


def test_results_do_not_fill_the_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(keeping, "_TRIM_AFTER", 100)

    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            await d.begin(enabled=False)
            ours = d.p.controller.decoders
            ours.keeper._table = ours.keeper._table._replace(most=50)
            [one] = ours._live.values()
            for first in range(0, 300, MOST_READINGS):
                some = tuple(
                    Reading(subject_kind="sensor", subject=f"n{first + n}", heard_us=1)
                    for n in range(MOST_READINGS)
                )
                ours._understood(one, Understood(number=1, readings=some))
                await ours.keeper.save()
            assert len(await d.results(limit=1000)) == 50

    run(check())


def test_a_kind_that_is_gone_is_left_out(tmp_path, monkeypatch, caplog):
    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            ours = await d.begin(enabled=False)
            kinds = {name: kind for name, kind in KINDS.items() if name != "rtl433"}
            monkeypatch.setattr(controller, "KINDS", kinds)
            await d.p.restart_controller()
            assert (await d.ask("decoders.list")).data["decoders"] == []
            assert f"the decoder {ours} is not offered any more" in caplog.text
            # It comes back with the next version that has it.
            monkeypatch.setattr(controller, "KINDS", KINDS)
            await d.p.restart_controller()
            assert (await d.look(ours))["state"] == DecoderState.STOPPED

    run(check())
