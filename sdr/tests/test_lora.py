"""The detector for LoRa: every way to send that is in use, in noise and beside other senders."""

from __future__ import annotations

import io
import json

import numpy as np
import pytest
import senders
from bench import run, until
from decoding import Way, frames, nothing, work_of

from cookie_jar_sdr.decoders.readers import READERS
from cookie_jar_sdr.detectors import lora

RATE = 500_000
WAYS = [(spread, width) for width in lora.WIDTHS_HZ for spread in lora.SPREADS]
#: The signal beside the noise in its channel, in decibels, that a receiver of messages needs
#: (the data sheet of the SX1276).
NEEDS = {7: -7.5, 8: -10, 9: -12.5, 10: -15, 11: -17.5, 12: -20}


def sent(spread, width, offset, snr, *, rate=RATE, wait_s=0.2, seconds_of_data=0.4):
    """A transmission at -20 dBFS with noise round it."""
    made = senders.chirps(rate, spread=spread, width_hz=width, seconds_of_data=seconds_of_data)
    made = senders.around(made, wait_s, 0.2, rate)
    noise = nothing(len(made) / rate, rate, level_dbfs=-20 - snr + 10 * np.log10(rate / width))
    return senders.shifted(made, offset, rate, -20) + noise


def heard(air, rate=RATE, block=60_001):
    detector, found = lora.Detector(rate), []
    for first in range(0, len(air), block):
        found += detector.feed(air[first : first + block].astype(np.complex64))
    return found + detector.end()


@pytest.mark.parametrize(("spread", "width"), WAYS)
def test_every_way_is_heard_once_and_by_its_name(spread, width):
    # As wide as half of the band it can only lie in the middle.
    offset = 12_000 if width == 250_000 else -91_000
    for snr in (30, 3):
        (one,) = heard(sent(spread, width, offset, snr))
        assert (one.spreading_factor, one.bandwidth_hz) == (spread, width), snr
        assert one.offset_hz == pytest.approx(offset, abs=width / 12)
        assert one.level_dbfs == pytest.approx(-20, abs=3.5)
        assert one.first == pytest.approx(0.2 * RATE, abs=3 * (one.last - one.first))


@pytest.mark.parametrize("spread", lora.SPREADS)
def test_it_hears_what_a_receiver_of_messages_could_read(spread):
    found = heard(sent(spread, 125_000, 40_000, NEEDS[spread] + 1))
    assert [one.spreading_factor for one in found] == [spread]


def test_two_at_once_are_two_and_one_after_the_other_as_well():
    air = sent(8, 62_500, -120_000, 20)
    air += sent(10, 125_000, 100_000, 20)[: len(air)]
    assert {(one.spreading_factor, one.bandwidth_hz) for one in heard(air)} == {
        *((8, 62_500), (10, 125_000)),
    }
    again = np.concatenate([sent(9, 125_000, 0, 10, wait_s=0.05)] * 3)
    assert len(heard(again)) == 3


def test_nothing_else_is_taken_for_it():
    packet = senders.packet("N0CALL-9", "APRS", "!4903.50N/00114.25W>Hello", ["WIDE1-1"])
    ship = senders.ship_report(235_012_345, 50.1, -1.25, knots=12.3, course=88.5)
    others = (
        senders.thermometer(RATE),
        senders.packet_radio(packet, RATE),
        senders.ship(ship, RATE),
        np.ones(RATE, np.complex64),
        nothing(6, RATE, level_dbfs=0),
    )
    for one in others:
        air = senders.shifted(senders.around(one, 0.2, 0.2, RATE), 40_000, RATE, -20)
        assert heard(air + nothing(len(air) / RATE, RATE, level_dbfs=-60)) == []


def test_silence_and_a_strange_end_of_the_input_are_nothing():
    out = io.StringIO()
    lora.listen(io.BytesIO(bytes(4 * RATE + 3)), out, RATE)
    assert out.getvalue() == ""
    for rate in (62_500, 480_000):
        with pytest.raises(ValueError, match="multiple"):
            lora.Detector(rate)


def test_what_it_prints_is_what_its_reader_reads(tmp_path):
    air = sent(11, 250_000, 0, 10)
    raw = np.rint(air.astype(np.complex64).view(np.float32) * 32_767).astype("<i2").tobytes()
    out = io.StringIO()
    lora.listen(io.BytesIO(raw), out, RATE)
    (line,) = out.getvalue().splitlines()
    assert json.loads(line)["bandwidth_hz"] == 250_000
    channel = work_of("lora").channel
    (fact,) = READERS["lora"](channel, tmp_path).line(line.encode())
    assert (fact.subject_kind, fact.subject) == ("transmission", "")
    assert fact.fields == {"spreading_factor": 11, "bandwidth_hz": 250_000}
    assert fact.frequency_hz == pytest.approx(channel.frequency_hz, abs=15_000)
    for wrong in (b"", b"{}", b'{"spreading_factor": 99, "bandwidth_hz": 1, "offset_hz": 0}'):
        assert list(READERS["lora"](channel, tmp_path).line(wrong)) == []


@pytest.mark.parametrize("place", [0, 1])
def test_from_the_band_of_a_radio_to_the_word(tmp_path, place):
    """The program as it is started by the platform."""
    rate = 1_200_000
    work = work_of("lora", place)
    middle = work.channel.frequency_hz
    # MeshCore, and one of the three channels of LoRaWAN.
    spread, width, hertz = ((8, 62_500, 869_618_000), (7, 125_000, 868_100_000))[place]
    air = sent(spread, width, hertz - middle + 200_000, 15, rate=rate)
    pieces = frames(air, work.channel, rate, middle - 200_000, start_us=10**9)

    async def check():
        async with Way(tmp_path, "lora") as way:
            way.workers.begin(1, work)
            await until(lambda: way.state and way.state.reason is None)
            await way.send(pieces)
            await until(lambda: way.readings, 15)
            (one,) = way.readings
            assert one.fields == {"spreading_factor": spread, "bandwidth_hz": width}
            assert one.frequency_hz == pytest.approx(hertz, abs=10_000)
            assert one.level_dbfs == pytest.approx(-20, abs=3)
            assert way.state.restarts == 0

    run(check())
