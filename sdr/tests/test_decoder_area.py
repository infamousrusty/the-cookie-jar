"""The area of a decoder: what is in it, what is not, and what nobody can know."""

from __future__ import annotations

import pytest
from bench import run
from msgspec import structs
from samples import records
from test_decoders import decoding

from cookie_jar_sdr.contracts import Area, DecoderState, ReceptionReport
from cookie_jar_sdr.controller import area as module
from cookie_jar_sdr.controller.area import Fence, distance_km
from cookie_jar_sdr.link.decoders import Reading, Understood, WorkerIs

HERE = Area(latitude=51.5, longitude=-0.12, radius_km=50)
SHIPS = {"kind": "ais", "name": "Ships", "frequency_hz": 162_000_000}
NEAR = {"latitude": 51.6, "longitude": 0.0}
FAR = {"latitude": 50.0, "longitude": -1.0}


def test_a_distance_along_the_ground():
    assert distance_km(HERE, 51.5, -0.12) == 0
    assert distance_km(HERE, 52.5, -0.12) == pytest.approx(111.2, abs=0.1)
    # Across the line where the days change, and to the other side of the earth.
    east = Area(latitude=0, longitude=179.9, radius_km=50)
    assert distance_km(east, 0, -179.9) == pytest.approx(22.2, abs=0.1)
    assert distance_km(east, 0, -0.1) == pytest.approx(20_015, abs=1)


def test_what_does_not_say_where_it_is_stays_where_it_was(monkeypatch):
    monkeypatch.setattr(module, "_MOST_KNOWN", 2)
    moment = [0.0]
    fence = Fence(HERE, lambda: moment[0])

    def passes(subject, **fields):
        one = structs.replace(records()["decoder-result"], subject=subject, fields=fields)
        return fence.lets_through(one)

    assert not passes("a", name="A")  # it was never seen anywhere
    assert passes("a", **NEAR)
    assert passes("a", name="A")
    assert not passes("b", name="B")
    moment[0] = 601
    assert not passes("a", name="A")
    assert passes("a", **NEAR)
    assert not passes("a", **FAR)
    assert not passes("a", name="A"), "it has left"
    # No more is remembered than there is room for.
    assert all(passes(who, **NEAR) for who in "abc")
    assert [passes(who, name="x") for who in "abc"] == [False, True, True]


def test_an_area_from_the_page_to_the_results(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            area = {"latitude": 51.5, "longitude": -0.12, "radius_km": 50.0}
            assert (await d.create(area=area)).code == "not_offered", "a thermometer has no place"
            for wrong in ({"radius_km": 0}, {"latitude": 91}, {"radius_km": 1001}):
                assert (await d.create(**SHIPS, area={**area, **wrong})).code == "bad_record"
            ours = await d.begin(**SHIPS, enabled=False, area=area)
            assert (await d.look(ours))["area"] == area
            decoders = d.p.controller.decoders
            told = []
            decoders.tell = told.append

            def hear(**fields):
                del told[:]
                reading = Reading(
                    subject_kind="ship", subject="235012345", heard_us=1, fields=fields
                )
                one = decoders._live[ours]
                decoders._understood(one, Understood(number=1, readings=(reading,)))
                decoders._look_at(one)
                return len(told)

            assert (hear(**FAR), hear(**NEAR), hear(name="EXAMPLE")) == (0, 1, 1)
            now = await d.look(ours)
            assert (now["outside"], now["results"], now["refused"]) == (1, 2, 0)
            assert len(await d.results()) == 2, "what is outside is not stored either"

            both = await d.change(ours, area=area, anywhere=True)
            assert both.code == "bad_record"
            # Another change leaves it as it is.
            assert (await d.change(ours, name="Harbour")).data["area"] == area
            assert (await d.change(ours, anywhere=True)).data["area"] is None
            assert hear(**FAR) == 1

    run(check())


def test_how_well_it_receives_is_told_while_it_works(tmp_path, monkeypatch):
    async def check():
        async with decoding(tmp_path, monkeypatch, kinds=()) as d:
            ours = await d.begin(**SHIPS, enabled=False)
            decoders = d.p.controller.decoders
            one = decoders._live[ours]
            report = ReceptionReport(
                seconds=60, messages=120, positions=30, senders=4, signal_dbfs=-18, too_strong=2
            )
            one.worker = WorkerIs(number=1, state=DecoderState.RUNNING, reception=report)
            state = [DecoderState.RUNNING]
            monkeypatch.setattr(decoders, "_state_of", lambda _: (state[0], None))
            decoders._look_at(one)
            assert (await d.look(ours))["reception"]["messages"] == 120
            numbers = (await d.ask("metrics.read")).data
            assert f'cookie_jar_sdr_decoder_reception_messages{{decoder="{ours}"' in numbers
            assert "reception_signal_dbfs{" in numbers
            assert "reception_noise_dbfs{" not in numbers, "nobody has measured that"
            state[0] = DecoderState.PAUSED
            decoders._look_at(one)
            assert (await d.look(ours))["reception"] is None
            assert "decoder_reception_messages{" not in (await d.ask("metrics.read")).data

    run(check())
