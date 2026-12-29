"""Radios that do not hear without a break: bursts, and spectra that they have made."""

from __future__ import annotations

import itertools
import socket
import struct
import time

import numpy as np
import pytest
from signals import carrier, noise
from test_pipeline import CENTRE, Listened, Side, place, tuned, until

from cookie_jar_sdr.contracts import (
    AudioChannel,
    ContractError,
    Delivery,
    Flag,
    ReceiveMode,
    SampleFormat,
    SpectrumView,
    Window,
)
from cookie_jar_sdr.drivers.base import Block, Finished
from cookie_jar_sdr.dsp.detect import noise_floor, signals
from cookie_jar_sdr.dsp.moments import Moments
from cookie_jar_sdr.dsp.windows import shape
from cookie_jar_sdr.link.decoders import DecoderChannel
from cookie_jar_sdr.link.samples import Drawn, SamplesReader, samples_head, spectrum_head

RATE = 16_000_000
BURST = 16_380
#: Between the beginnings of two bursts.
EVERY_US = 150_000


@pytest.fixture
def side(tmp_path):
    one = Side(tmp_path)
    yield one
    one.close()


def view(size=1024, **more):
    return SpectrumView(size=size, **more)


def bursts(meter, pieces, *, every_us=EVERY_US, first_us=5_000_000, lost=None):
    """Feed them, and give the lines of each."""
    given = []
    for number, piece in enumerate(pieces):
        missed = (lost or {}).get(number, 0)
        meter.arrive(missed, first_us + number * every_us)
        given.append([line for _, line in meter.feed(piece, missed)])
    return given


# --- the lines ---


def test_each_burst_is_a_line_that_says_how_little_of_the_time_was_heard():
    meter = Moments[int](RATE)
    meter.watch(1, view())
    given = bursts(meter, [carrier(1_000_000, RATE, BURST, -20)] * 4)
    assert [len(lines) for lines in given] == [1] * 4
    first, *rest = [line for (line,) in given]
    assert (first.start, first.length) == (0, BURST)
    # The pieces overlap by half, and what is left at the end is less than half a piece.
    assert BURST - 512 < first.used <= BURST
    for before, after in itertools.pairwise([first, *rest]):
        assert after.start == before.start + before.length, "the time in between belongs to it"
        assert after.length == EVERY_US * 16
        assert after.used == first.used
        assert after.lost == 0, "what a radio does not listen to is not lost"
    assert first.power.argmax() == 512 + 64
    assert 10 * np.log10(first.power.max()) == pytest.approx(-20, abs=0.01)


def test_no_more_lines_than_wanted_and_all_that_was_heard_is_in_one():
    meter = Moments[int](RATE)
    meter.watch(1, view(frames_per_s=2))
    given = bursts(meter, [noise(BURST, -30, seed) for seed in range(20)])
    lines = [line for lines in given for line in lines]
    assert [number for number, lines in enumerate(given) if lines][:4] == [0, 4, 7, 10]
    one = lines[0].used
    assert [round(line.used / one) for line in lines] == [1, 4, 3, 3, 4, 3]
    assert sum(line.length for line in lines) == lines[-1].start + lines[-1].length


def test_what_a_mean_is_worth_is_what_the_noise_says():
    """The scatter of the points is that of so many independent pieces."""
    for window, averaging_s in itertools.product(Window, (0.0, 0.5)):
        meter = Moments[int](RATE)
        meter.watch(1, view(256, window=window, averaging_s=averaging_s))
        given = bursts(meter, [noise(BURST, -30, seed) for seed in range(24)])
        line = given[-1][0]
        worth = np.mean(line.power) ** 2 / np.var(line.power)
        assert line.looks == pytest.approx(worth, rel=0.35), (window, averaging_s)
        level = noise_floor(line.power, line.looks) / shape(window, 256).noise_points * 256
        assert 10 * np.log10(level) == pytest.approx(-30, abs=0.4)


def test_a_burst_that_is_too_short_for_a_size_gives_the_largest_that_fits():
    meter = Moments[int](RATE)
    meter.watch(1, view(65_536))
    meter.watch(2, view(256))
    meter.arrive(0, 0)
    sizes = {key: len(line.power) for key, line in meter.feed(noise(8_190, -20))}
    assert sizes == {1: 4096, 2: 256}
    meter.arrive(0, 100_000)
    assert not list(meter.feed(noise(9, -20))), "that is no spectrum"


def test_another_length_of_the_bursts_begins_a_new_mean():
    meter = Moments[int](RATE)
    meter.watch(1, view(4096, averaging_s=10, frames_per_s=1))
    pieces = [noise(n, -20) for n in (8_190, 8_190, 1_000, 1_000, 1_000)]
    given = bursts(meter, pieces, every_us=600_000)
    sizes = [[len(line.power) for line in lines] for lines in given]
    assert sizes == [[4096], [], [512], [], [512]]


def test_the_time_goes_on_whatever_the_clock_does():
    meter = Moments[int](RATE)
    meter.watch(1, view())
    starts = []
    for start_us in (9_000_000, 9_100_000, 9_100_100, 2_000_000, 2_100_000):
        starts.append(meter.arrive(0, start_us))
        list(meter.feed(noise(BURST, -20)))
    second = 1_600_000 + BURST
    assert starts == [0, 1_600_000, second, second + BURST, second + BURST + 1_600_000]


def test_what_is_left_out_after_a_change_and_what_was_lost_before_the_first_line():
    meter = Moments[int](RATE)
    meter.watch(1, view(settle_s=0.2))
    given = bursts(meter, [noise(BURST, -20)] * 5, lost={2: 7, 4: 9})
    assert [len(lines) for lines in given] == [0, 0, 1, 1, 1]
    assert [lines[0].lost for lines in given[2:]] == [0, 0, 9]
    meter.unwatch(1)
    assert bursts(meter, [noise(BURST, -20)]) == [[]]


def test_nothing_is_ever_left_out_of_so_little():
    meter = Moments[int](RATE)
    meter.watch(1, view())
    meter.ease(0.1)
    meter.recover()
    meter.begin_count()
    assert meter.slowed == {}


# --- finished spectra ---


def drawn(levels, *, start_us=0, spanned=65_536, transforms=6, **more):
    fields = {"lost": 0, "overload": False, "floor_dbfs": -84.288, "step_db": 0.5, **more}
    return Drawn(
        levels=memoryview(bytes(levels)),
        start_us=start_us,
        spanned=spanned,
        transforms=transforms,
        **fields,
    )


def a_carrier(point, size=1024, noise_byte=20, dbfs=-20.0):
    """What a window of Hann makes of one: three points, those outside 6 dB lower."""
    top = round((dbfs + 84.288) * 2)
    levels = bytearray([noise_byte] * size)
    levels[point - 1 : point + 2] = (top - 12, top, top - 12)
    return levels


def test_a_finished_spectrum_is_shown_as_it_is_whatever_somebody_would_like():
    meter = Moments[int](RATE)
    meter.watch(1, view(256, window=Window.FLAT_TOP))
    meter.watch(2, view(4096))
    meter.arrive(0, 0)
    for _, line in meter.feed(drawn(a_carrier(700))):
        assert (len(line.power), line.window, line.looks) == (1024, Window.HANN, 6)
        assert (line.length, line.used) == (65_536, 6 * 1024)
        assert line.power.argmax() == 700
        assert 10 * np.log10(line.power[700]) == pytest.approx(-20, abs=0.3)


def test_spectra_are_averaged_by_what_they_are_worth():
    meter = Moments[int](RATE)
    meter.watch(1, view(frames_per_s=1))
    quiet, loud = [100] * 256, [160] * 256
    given = bursts(
        meter,
        [drawn(quiet), drawn(quiet, transforms=30), drawn(loud, transforms=10)],
        every_us=600_000,
    )
    # The second one does not end a line, and is in the third.
    assert [len(lines) for lines in given] == [1, 0, 1]
    line = given[2][0]
    assert line.looks == 40
    mean = (30 * 10 ** (100 / 20) + 10 * 10 ** (160 / 20)) / 40 * 10**-8.4288
    assert line.power == pytest.approx(np.full(256, mean), rel=1e-5)


def test_a_signal_in_a_finished_spectrum_has_its_level_and_its_place():
    meter = Moments[int](RATE)
    meter.watch(1, view())
    meter.arrive(0, 0)
    ((_, line),) = meter.feed(drawn(a_carrier(700), transforms=40))
    noise_power = noise_floor(line.power, line.looks)
    (found,) = signals(
        line.power, noise_power, line.looks, window=line.window, noise_points=1.5, most=5
    )
    assert found.strongest == 700
    assert 10 * np.log10(found.power) == pytest.approx(-20, abs=0.3)


# --- on the way ---


def burst_setting(**changes):
    return tuned(
        sample_rate_sps=RATE,
        delivery=Delivery.BURST,
        sample_format=SampleFormat.CS16,
        full_scale=512,
        **changes,
    )


def spectrum_setting(size=1024, **changes):
    return tuned(
        sample_rate_sps=RATE,
        delivery=Delivery.SPECTRUM,
        spectrum_size=size,
        sample_format=None,
        **changes,
    )


def burst(number, hertz=1_000_000):
    parts = carrier(hertz, RATE, BURST, -20).view(np.float32) * 512
    data = np.rint(parts).astype("<i2").tobytes()
    return Block(data=data, samples=BURST, start_us=7_000_000 + number * EVERY_US)


def spectrum(number, point=700):
    return Block(
        data=bytes(a_carrier(point)),
        samples=6 * 1024,
        start_us=7_000_000 + number * EVERY_US,
        finished=Finished(floor_dbfs=-84.288, step_db=0.5, spanned=65_536, transforms=6),
    )


@pytest.mark.parametrize(
    ("setting", "piece", "hertz", "heard"),
    [
        (burst_setting(), burst, 1_000_000, BURST),
        (spectrum_setting(), spectrum, (700 - 512) * RATE / 1024, 6 * 1024),
    ],
)
def test_the_frames_say_how_little_was_heard(side, setting, piece, hertz, heard):
    one = Listened(side.path)
    one.pipeline.watch(1, view(peaks=3))
    side.outlet.tune(setting)
    one.pipeline.start()
    side.listened()
    for number in range(4):
        side.outlet.send(piece(number))
        until(lambda number=number: len(one.shown.get(1, ())) == number + 1)
    frames = one.shown[1]
    for number, frame in enumerate(frames[1:], 1):
        stamp = frame.stamp
        assert stamp.lost_samples == 0
        assert Flag.GAP not in stamp.flags
        assert stamp.interval_us == pytest.approx(EVERY_US, abs=2)
        assert stamp.analysed == pytest.approx(heard / (EVERY_US * 16), rel=0.05)
        end_us = stamp.time_us + stamp.interval_us
        assert 0 <= end_us - (7_000_000 + number * EVERY_US) < 5_000
        assert place(frame) == CENTRE + hertz
    peak = one.peaks[1][0].peaks[0]
    assert peak.frequency_hz == pytest.approx(CENTRE + hertz, abs=RATE / 1024)
    assert peak.level_dbfs == pytest.approx(-20, abs=0.3)
    time.sleep(1.0)
    side.outlet.send(piece(4))
    until(lambda: one.pipeline.vitals.level_dbfs is not None)
    # A finished spectrum has the noise of all its points in it.
    assert one.pipeline.vitals.level_dbfs == pytest.approx(-20, abs=0.5)
    one.end()


def test_nothing_of_it_has_a_sound_and_everybody_is_told(side):
    one = Listened(side.path)
    one.pipeline.watch(
        1,
        AudioChannel(frequency_hz=CENTRE, mode=ReceiveMode.NFM, bandwidth_hz=12_500),
    )
    one.pipeline.watch(
        2, DecoderChannel(frequency_hz=CENTRE, sample_rate_sps=250_000, bandwidth_hz=200_000)
    )
    one.pipeline.start()
    side.outlet.tune(burst_setting())
    side.listened()
    side.outlet.send(burst(0))
    until(lambda: len(one.silent) == 2)
    side.outlet.tune(spectrum_setting(revision=2))
    side.outlet.send(spectrum(1))
    one.pipeline.watch(3, view())
    until(lambda: side.outlet.send(spectrum(2)) == 0 and one.shown.get(3))
    for told in one.silent.values():
        assert [(note.code, note.detail) for note in told] == [("not_offered", "delivery")]
    one.end()


@pytest.mark.parametrize(
    ("setting", "piece"),
    [(burst_setting(), spectrum(0)), (spectrum_setting(), burst(0))],
)
def test_what_does_not_fit_the_setting_is_refused(side, caplog, setting, piece):
    one = Listened(side.path)
    one.pipeline.start()
    side.outlet.tune(setting)
    side.listened()
    side.outlet.send(piece)
    until(lambda: not one.pipeline.works)
    assert "cannot be understood" in caplog.text


def _read(raw):
    ours, theirs = socket.socketpair()
    with ours, theirs:
        theirs.sendall(raw)
        return SamplesReader(ours).read()


GOOD = {
    "start_us": 5,
    "lost": 3,
    "overload": True,
    "spanned": 4096,
    "transforms": 2,
    "floor_dbfs": -84.5,
    "step_db": 0.5,
}


def test_a_finished_spectrum_arrives_as_it_was_sent():
    got = _read(spectrum_head(4, **GOOD) + b"\1\2\3\4")
    assert bytes(got.levels) == b"\1\2\3\4"
    assert got[1:] == (5, 3, True, 4096, 2, -84.5, 0.5)
    assert _read(spectrum_head(4, **{**GOOD, "spanned": 1}) + b"\1\2\3\4").spanned == 4


@pytest.mark.parametrize(
    "change",
    [
        {"transforms": 0},
        {"spanned": 0},
        {"step_db": 0.0},
        {"step_db": float("nan")},
        {"floor_dbfs": float("inf")},
        {"floor_dbfs": float("nan")},
    ],
)
def test_a_damaged_one_is_refused(change):
    with pytest.raises(ContractError):
        _read(spectrum_head(4, **{**GOOD, **change}) + b"\1\2\3\4")


def test_a_spectrum_without_points_is_refused():
    with pytest.raises(ContractError):
        _read(spectrum_head(0, **GOOD))
    short = samples_head(4, start_us=0, lost=0, overload=False)
    with pytest.raises(ContractError):
        _read(
            struct.pack("<4sBB2xIQQ", b"CJSQ", 3, *struct.unpack("<4sBB2xIQQ", short)[2:]) + b"1234"
        )
