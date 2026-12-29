"""The real programs, with signals that are worked out from the published formats."""

from __future__ import annotations

import asyncio
import os
import shutil

import numpy as np
import pytest
import senders
from bench import run, until
from decoding import PROGRAMS, Way, frames, nothing, work_of

from cookie_jar_sdr.contracts import DecoderState

pytestmark = pytest.mark.skipif(
    not PROGRAMS, reason="SDR_TEST_DECODERS is not set (sdr/native/build-decoders.sh)"
)
RATE = 2_400_000


@pytest.fixture(autouse=True)
def programs(monkeypatch):
    monkeypatch.setenv("PATH", f"{PROGRAMS}/bin{os.pathsep}{os.environ['PATH']}")


def understood(tmp_path, kind, sent, *, offset_hz, wanted=1, at=0, dbfs=-20.0, after=None):
    """What the decoder says to this signal, that stands in a band beside the middle, next to a
    strong station that does not belong to it."""
    work, found = work_of(kind, at), []
    air = nothing(len(sent) / RATE, RATE)
    air += senders.shifted(sent, offset_hz, RATE, dbfs)
    if offset_hz:
        far = np.ones(len(sent), np.complex64)
        air += senders.shifted(far, offset_hz + work.channel.bandwidth_hz, RATE, -15)
    pieces = frames(air, work.channel, RATE, work.channel.frequency_hz - offset_hz, start_us=10**9)

    async def check():
        async with Way(tmp_path, kind) as way:
            way.workers.begin(1, work)
            await until(lambda: way.state and way.state.reason is None)
            await way.send(pieces)
            await until(lambda: len(way.readings) >= wanted, 15)
            assert way.state.restarts == 0
            found.extend(way.readings)
            if after is not None:
                await after(way)

    run(check())
    return found


def test_a_thermometer(tmp_path):
    sent = senders.around(senders.thermometer(RATE), 0.2, 0.6, RATE)
    one = understood(tmp_path, "rtl433", sent, offset_hz=600_000)[0]
    assert one.subject_kind == "sensor"
    assert one.subject == "Nexus-TH:92:2"
    assert one.fields == {
        "model": "Nexus-TH",
        "device_class": "climate_sensor",
        "modulation": "ASK",
        "channel": "2",
        "battery_ok": True,
        "temperature_c": -4.2,
        "humidity_percent": 55,
    }
    assert one.level_dbfs == pytest.approx(-20, abs=1.5)
    assert 20 < one.snr_db < 80
    assert 10**9 < one.heard_us < 10**9 + 1_500_000


def test_an_aircraft(tmp_path):
    address, some = 0x4CA123, np.random.default_rng(3).random(80)
    parts = []
    for wait in some:
        for message in (
            senders.call_sign(address, "TEST123"),
            senders.position(address, 51.5, -0.45, 12_000, odd=0),
            senders.position(address, 51.5, -0.45, 12_000, odd=1),
        ):
            parts.append(senders.around(senders.mode_s(message, RATE), 0.01 + wait / 1e3, 0, RATE))
    sent = np.concatenate([*parts, senders.silence(1.5, RATE)])

    async def after(way):
        """The radio is elsewhere for longer than readsb would wait by itself."""
        await until(lambda: way.state.state is DecoderState.PAUSED, 20)
        told = len(way.readings)
        await asyncio.sleep(12)
        assert (way.state.restarts, way.state.error) == (0, None)
        assert len(way.readings) == told

    found = understood(tmp_path, "adsb", sent, offset_hz=0, wanted=1, after=after)
    one = next(one for one in found if "latitude" in one.fields)
    assert (one.subject_kind, one.subject) == ("aircraft", "4ca123")
    assert one.fields["call_sign"] == "TEST123"
    assert one.fields["altitude_ft"] == 12_000
    assert one.fields["latitude"] == pytest.approx(51.5, abs=1e-3)
    assert one.fields["longitude"] == pytest.approx(-0.45, abs=1e-3)


def test_how_well_an_aircraft_is_received(tmp_path):
    """readsb counts anew every ten seconds, by the clock on the wall."""
    address, parts = 0x4CA123, []
    for odd in [0, 1] * 60:
        message = senders.position(address, 51.5, -0.45, 12_000, odd=odd)
        parts.append(senders.around(senders.mode_s(message, RATE), 0.01, 0, RATE))
    work = work_of("adsb")
    sent = np.concatenate(parts)
    air = nothing(len(sent) / RATE, RATE) + senders.shifted(sent, 0, RATE, -20)
    pieces = frames(air, work.channel, RATE, work.channel.frequency_hz, start_us=10**9)

    async def check():
        async with Way(tmp_path, "adsb") as way:
            way.workers.begin(1, work)
            await until(lambda: way.state and way.state.reason is None)

            async def counted():
                await way.send(pieces)
                report = way.state.reception
                return report if report and report.messages else None

            report = await until(counted, 25)
            assert 0 < report.seconds <= 60
            assert 0 < report.positions <= report.messages
            assert report.senders == 1
            # The mean of pulses that are there half of the time.
            assert report.signal_dbfs == pytest.approx(-23.5, abs=2.5)
            assert report.noise_dbfs < report.signal_dbfs - 10
            assert report.too_strong == 0
            await until(lambda: way.state.state is DecoderState.PAUSED, 20)
            assert way.state.reception is None, "that was how it was, and not how it is"

    run(check())


def test_a_ship(tmp_path):
    where = senders.ship_report(235_012_345, 50.1, -1.25, knots=12.3, course=88.5)
    name = senders.ship_name(235_012_345, "EXAMPLE ONE")
    sent = np.concatenate(
        (
            senders.around(senders.shifted(senders.ship(where, RATE), -25e3, RATE), 0.2, 0.2, RATE),
            senders.around(senders.shifted(senders.ship(name, RATE), 25e3, RATE), 0.2, 1, RATE),
        )
    )
    first, second = understood(tmp_path, "ais", sent, offset_hz=400_000, wanted=2)
    assert first.subject == second.subject == "235012345"
    assert first.fields["latitude"] == pytest.approx(50.1, abs=1e-4)
    assert first.fields["longitude"] == pytest.approx(-1.25, abs=1e-4)
    assert (first.fields["speed_kn"], first.fields["course_deg"]) == (12.3, 88.5)
    assert first.frequency_hz == 161_975_000
    assert second.fields == {"name": "EXAMPLE_ONE"}
    assert second.frequency_hz == 162_025_000


def test_the_beacon_of_an_amateur(tmp_path):
    packet = senders.packet("N0CALL-9", "APRS", "!4903.50N/00114.25W>Hello there", ["WIDE1-1"])
    sent = senders.around(senders.packet_radio(packet, RATE), 0.3, 0.8, RATE)
    one = understood(tmp_path, "aprs", sent, offset_hz=300_000)[0]
    assert (one.subject_kind, one.subject) == ("station", "N0CALL-9")
    assert one.fields == {
        "sort": "position",
        "symbol": "car",
        "latitude": pytest.approx(49.05833),
        "longitude": pytest.approx(-1.2375),
    }
    assert one.text_length == len("Hello there")


@pytest.mark.skipif(not shutil.which("acarsdec", path=f"{PROGRAMS}/bin"), reason="not built")
def test_a_message_to_an_aircraft_is_counted_and_not_told(tmp_path):
    sent = senders.acars("5U", "A TEXT THAT STAYS HERE", rate=RATE)
    sent = senders.around(sent, 0.3, 1, RATE)
    one = understood(tmp_path, "acars", sent, offset_hz=300_000)[0]
    assert (one.subject_kind, one.subject) == ("aircraft", "G-TEST")
    assert one.fields == {"label": "5U", "block": "1"}
    assert one.text_length > 0
    assert "STAYS" not in repr(one)
