"""The calculations from samples to a line of the waterfall, against known signals."""

from __future__ import annotations

import time

import numpy as np
import pytest
from signals import as_bytes, carrier, decibels, mean_level, noise

from cookie_jar_sdr.contracts import SampleFormat, SpectrumView, Window
from cookie_jar_sdr.dsp import measure
from cookie_jar_sdr.dsp.convert import converter
from cookie_jar_sdr.dsp.detect import decibels as decibels_of
from cookie_jar_sdr.dsp.detect import level_dbfs, noise_floor, signals
from cookie_jar_sdr.dsp.spectrum import Spectrometer
from cookie_jar_sdr.dsp.windows import shape

RATE = 1_000_000


def cut_of(view, rate=RATE):
    """How the stream is cut for this view."""
    return view.size, view.window, min(view.size, rate // view.frames_per_s)


def lines(samples, *, rate=RATE, block=20_000, one_of=1, **view):
    """Every line for one watcher."""
    wanted = SpectrumView(**view)
    meter = Spectrometer(rate, {cut_of(wanted, rate): one_of})
    meter.watch(1, wanted)
    found = []
    for first in range(0, len(samples), block):
        found += [line for _, line in meter.feed(samples[first : first + block])]
    return found


def place_of(line, rate=RATE):
    """The frequency of the strongest point."""
    size = len(line.power)
    return (int(line.power.argmax()) - size / 2) * rate / size


# --- conversion ---


@pytest.mark.parametrize(
    ("sample_format", "kind", "middle", "scale"),
    [
        (SampleFormat.CU8, "u1", 127.5, 127.5),
        (SampleFormat.CS8, "i1", 0.0, 128.0),
        (SampleFormat.CS16, "<i2", 0.0, 32_768.0),
        (SampleFormat.CF32, "<f4", 0.0, 1.0),
    ],
)
def test_every_format_gives_the_same_samples(sample_format, kind, middle, scale):
    samples = carrier(123_000, RATE, 10_000, dbfs=-3)
    raw = as_bytes(samples, kind, middle, scale)
    read = converter(sample_format)(raw)
    assert read.dtype == np.complex64
    assert np.abs(read - samples).max() < 1.5 / scale
    assert mean_level(read) == pytest.approx(-3, abs=0.02)
    # A radio can name another full scale, such as 2,048 for a converter of 12 bits.
    half = converter(sample_format, scale / 2)(raw)
    assert mean_level(half) == pytest.approx(3.02, abs=0.02)


def test_a_radio_that_gives_nonsense_spoils_nothing():
    """What is not a number would make the level, the noise and every point one that is
    none. And a huge one would do that as soon as it is squared."""
    parts = np.zeros(8192, "<f4")
    parts[:4] = np.nan, np.inf, -np.inf, 3e38
    samples = converter(SampleFormat.CF32)(parts.tobytes())
    assert np.isfinite(samples).all()
    (line, *_) = lines(np.tile(samples, 12), size=1024)
    assert np.isfinite(line.power).all()
    # A driver that names a wrong full scale makes levels that no message can hold.
    assert level_dbfs(1e6) == 20
    assert (decibels_of(1e30), decibels_of(0)) == (200, -200)


def test_the_first_number_of_a_pair_is_the_real_part():
    read = converter(SampleFormat.CS16)(np.array([16_384, -8_192], "<i2").tobytes())
    assert read.tolist() == [0.5 - 0.25j]
    read = converter(SampleFormat.CU8)(bytes([255, 0]))
    assert read.tolist() == [1 - 1j]


# --- windows ---

#: The most that each window takes from a carrier between two points, in decibels, and how
#: many points of noise it collects: F. J. Harris, 1978, table 1; flat top from the paper
#: of G. Heinzel, A. Ruediger and R. Schilling, 2002, on spectra and windows.
WINDOWS = {
    Window.RECTANGULAR: (3.92, 1.00),
    Window.HANN: (1.42, 1.50),
    Window.HAMMING: (1.78, 1.36),
    Window.BLACKMAN_HARRIS: (0.83, 2.00),
    Window.FLAT_TOP: (0.01, 3.77),
}


@pytest.mark.parametrize("window", Window)
@pytest.mark.parametrize("size", [256, 4096, 65_536])
def test_a_carrier_has_its_level_and_its_place(window, size):
    point = RATE / size
    loss, noise_points = WINDOWS[window]
    assert shape(window, size).noise_points == pytest.approx(noise_points, abs=0.01)
    for beside, lost in ((0.0, 0.0), (0.5, loss), (-0.25, None)):
        hertz = (size // 8 + beside) * point
        (line, *_) = lines(carrier(hertz, RATE, 3 * 65_536, dbfs=-20), size=size, window=window)
        assert abs(place_of(line) - hertz) <= 0.5001 * point
        if lost is not None:
            assert float(decibels(line.power.max())) == pytest.approx(-20 - lost, abs=0.05)
        else:
            # Within the half decibel that is promised, for the window that is given
            # to whoever chooses none.
            level = float(decibels(line.power.max()))
            assert window is not Window.BLACKMAN_HARRIS or level == pytest.approx(-20, abs=0.5)


def test_the_lowest_frequency_comes_first():
    for hertz in (-400_000.0, 0.0, 300_000.0):
        (line, *_) = lines(carrier(hertz, RATE, 50_000), size=1024)
        assert abs(place_of(line) - hertz) <= RATE / 1024


# --- lines ---


@pytest.mark.parametrize("window", Window)
def test_a_signal_as_long_as_a_piece_is_in_a_line_wherever_it_falls(window):
    """And as strong as its share of the time."""
    for first in range(0, 40_000 - 1024, 1777):
        samples = np.zeros(40_960, np.complex64)
        samples[first : first + 1024] = carrier(125_000, RATE, 1024)
        (line,) = lines(samples, size=1024, window=window)
        assert (line.start, line.length, line.used) == (0, 40_960, 40_960)
        # Cut in two by the pieces it loses half of its power at most. And it gains a bit
        # where a part of the window is below zero.
        assert -3.1 < float(decibels(line.power.max())) - float(decibels(1024 / 40_960)) < 0.6


def test_a_shorter_signal_can_fall_between_two_pieces():
    """That is in the documentation, with the advice to choose a smaller size."""
    samples = np.zeros(40_960, np.complex64)
    samples[1024 - 256 : 1024 + 256] = carrier(125_000, RATE, 512)
    levels = [
        float(decibels(lines(samples, size=size)[0].power.max())) - float(decibels(512 / 40_960))
        for size in (1024, 512)
    ]
    assert levels[0] < -20
    assert levels[1] > -3.1


@pytest.mark.parametrize("size", [256, 4096, 65_536])
@pytest.mark.parametrize("frames_per_s", [1, 7, 25, 50])
def test_as_many_lines_come_as_were_wanted(size, frames_per_s):
    seconds = 4
    found = lines(
        np.zeros(seconds * 250_000, np.complex64),
        rate=250_000,
        size=size,
        frames_per_s=frames_per_s,
    )
    late = size / 250_000 * frames_per_s
    assert seconds * frames_per_s - late - 1 <= len(found) <= seconds * frames_per_s
    # Without a hole and without an overlap, unless one line is less than one piece.
    if size <= 250_000 // frames_per_s:
        ends = [line.start + line.length for line in found]
        assert ends[:-1] == [line.start for line in found[1:]]
    assert all(line.used == line.length for line in found)
    # So that the waterfall runs evenly.
    starts = np.diff([line.start for line in found])
    assert np.abs(starts - 250_000 / frames_per_s).max() <= size


@pytest.mark.parametrize("block", [2, 100])
def test_no_sample_counts_twice_where_pieces_overlap(block):
    """Now and then a line has two pieces, because no whole number of samples lies between
    two lines."""
    found = lines(noise(20_000, -30), rate=100, size=256, frames_per_s=48, block=block)
    assert {line.length for line in found} == {256, 258}
    assert all(line.used == line.length for line in found)
    looks = {line.length: line.looks for line in found}
    assert looks[256] == 1 < looks[258] < 1.01


def test_what_is_missing_is_said_and_never_bridged():
    meter = Spectrometer(RATE)
    meter.watch(1, SpectrumView(size=1024, frames_per_s=25))
    samples = carrier(100_000, RATE, 60_000)
    found = [line for _, line in meter.feed(samples)]
    # Another angle after the hole: a piece across it would show a second signal.
    found += [line for _, line in meter.feed(-samples, lost=5_000, overload=True)]
    found += [line for _, line in meter.feed(-samples)]
    assert [line.lost for line in found] == [0, 5_000, 0, 0]
    assert [line.overload for line in found] == [False, True, True, True]
    assert meter.place == 185_000
    for line in found:
        strong = np.flatnonzero(line.power > 1e-7)
        assert strong.max() - strong.min() < 10
        assert line.used <= line.length - line.lost
    # What the hole cut off is in no line, and is not claimed to be.
    assert found[1].used < found[1].length - 5_000
    assert [line.start for line in found] == sorted(line.start for line in found)


@pytest.mark.parametrize(("size", "frames_per_s"), [(4096, 27), (65_536, 10), (65_536, 50)])
def test_a_hole_belongs_to_the_line_that_it_is_in(size, frames_per_s):
    """And one before the first line to none."""
    meter = Spectrometer(RATE)
    meter.watch(1, SpectrumView(size=size, frames_per_s=frames_per_s))
    samples = carrier(100_000, RATE, 100_000)
    found = [line for _, line in meter.feed(samples, lost=30_000)]
    found += [line for _, line in meter.feed(samples, lost=20_000)]
    found += [line for _, line in meter.feed(samples)]
    assert sum(line.lost for line in found) == 20_000
    for line in found:
        assert 0 < line.used <= line.length - line.lost


def test_an_average_makes_noise_even_and_follows_a_change():
    quiet, loud = noise(1_000_000, -60), noise(1_000_000, -40, seed=2)
    options = {"size": 1024, "frames_per_s": 25}
    plain = lines(quiet, **options)
    even = lines(np.concatenate((quiet, loud)), averaging_s=0.5, **options)
    assert np.std(decibels(even[23].power)) < 0.6 * np.std(decibels(plain[23].power))
    assert even[23].looks > 5 * plain[23].looks
    # After its time an average has gone 63 percent of the way.
    before = float(np.mean(even[23].power))
    after = float(np.mean(next(e.power for e in even if e.start + e.length >= 1.5 * RATE)))
    target = float(np.mean(lines(loud, **options)[0].power))
    assert (after - before) / (target - before) == pytest.approx(0.67, abs=0.03)


@pytest.mark.parametrize(
    ("size", "frames_per_s"), [(1024, 25), (16_384, 50), (65_536, 50), (65_536, 10)]
)
def test_an_average_lasts_as_long_as_was_wanted(size, frames_per_s):
    """Also where each line has mostly the same samples as the one before."""
    heard_s = 5
    samples = np.zeros(9 * 250_000, np.complex64)
    samples[: heard_s * 250_000] = carrier(31_250, 250_000, heard_s * 250_000)
    found = lines(
        samples,
        rate=250_000,
        size=size,
        frames_per_s=frames_per_s,
        averaging_s=1.0,
    )
    # Lines with nothing of the signal, whose average still has it.
    after = [line for line in found if line.start >= heard_s * 250_000]
    levels = [float(line.power.max()) for line in after]
    begin = after[0].start
    gone = next(
        line.start for line, level in zip(after, levels, strict=True) if level < levels[0] / np.e
    )
    assert (gone - begin) / 250_000 == pytest.approx(1.0, abs=0.12)


@pytest.mark.parametrize("averaging_s", [0.0, 0.2, 2.0])
@pytest.mark.parametrize(("size", "frames_per_s"), [(1024, 25), (16_384, 50), (32_768, 50)])
def test_how_much_noise_still_varies_is_known(size, frames_per_s, averaging_s):
    """From the first line on, and also where pieces overlap. The noise floor and every
    signal are worked out from it."""
    found = lines(
        noise(600_000, -50),
        rate=250_000,
        size=size,
        frames_per_s=frames_per_s,
        averaging_s=averaging_s,
    )
    for line in (found[0], found[len(found) // 3], found[-1]):
        power = line.power.astype(np.float64)
        assert power.mean() ** 2 / power.var() == pytest.approx(line.looks, rel=0.25)


def test_every_watcher_has_a_view_of_their_own():
    meter = Spectrometer(RATE)
    meter.watch("a", SpectrumView(size=1024, frames_per_s=10))
    meter.watch("b", SpectrumView(size=1024, frames_per_s=10, averaging_s=1.0))
    meter.watch("c", SpectrumView(size=8192, window=Window.HANN, frames_per_s=50))
    samples = noise(RATE, -30)
    found = {"a": [], "b": [], "c": []}
    for first in range(0, RATE, 20_000):
        for key, line in meter.feed(samples[first : first + 20_000]):
            found[key].append(line)
        if first == 500_000:
            meter.unwatch("a")
            meter.watch("c", SpectrumView(size=256, frames_per_s=50))
    assert {key: len(ones) for key, ones in found.items()} == {"a": 5, "b": 9, "c": 49}
    assert {len(line.power) for line in found["c"]} == {8192, 256}
    alone = lines(samples[:520_000], size=1024, frames_per_s=10)
    assert all(np.array_equal(a.power, b.power) for a, b in zip(found["a"], alone, strict=True))
    meter.unwatch("b")
    meter.unwatch("c")
    meter.unwatch("nobody")
    assert list(meter.feed(samples)) == []


def test_a_slow_machine_leaves_pieces_out_and_says_how_much():
    samples = carrier(100_000, RATE, RATE, dbfs=-20) + noise(RATE, -40)
    for one_of, count in ((1, 24), (2, 24), (8, 24), (64, 15)):
        found = lines(samples, size=1024, frames_per_s=25, one_of=one_of)
        # A line has one piece at least. Where that is too much, there are fewer lines.
        assert abs(len(found) - count) <= 1
        for line in found:
            assert line.used / line.length == pytest.approx(1 / one_of)
            assert float(decibels(line.power.max())) == pytest.approx(-20, abs=0.9)


def left_out(meter, *views):
    return [meter.slowed.get(cut_of(view), 1) for view in views]


def test_what_costs_most_is_left_out_first():
    """Whoever wants much must not take it from the others."""
    dear = SpectrumView(size=65_536)
    fair = SpectrumView(size=4096)
    cheap = SpectrumView(size=1024)
    meter = Spectrometer(RATE)
    for number, (view, cost) in enumerate(((dear, 0.64), (fair, 0.12), (cheap, 0.04))):
        meter.watch(number, view)
        meter._cuts[cut_of(view)].cost = cost
    meter.ease(0.5)
    # 0.4 is left. The small ones have what they need, and 0.24 is for the dear one.
    assert left_out(meter, dear, fair, cheap) == [4, 1, 1]
    for view, cost in ((dear, 0.16), (fair, 0.12), (cheap, 0.04)):
        meter._cuts[cut_of(view)].cost = cost
    meter.ease(0.5)
    # Of 0.16 there are 0.04 for the last one and 0.06 for each of the others.
    assert left_out(meter, dear, fair, cheap) == [16, 2, 1]
    # Who comes back, or sees the same as another one, gets no more for that.
    meter.unwatch(0)
    meter.watch(0, dear)
    assert meter._cuts[cut_of(dear)].step == 16 * cut_of(dear)[2]
    meter.recover()
    assert left_out(meter, dear, fair, cheap) == [8, 1, 1]
    assert meter._cuts[cut_of(dear)].step == 8 * cut_of(dear)[2]
    meter.recover()
    meter.recover()
    assert left_out(meter, dear, fair, cheap) == [2, 1, 1]
    for one in meter._cuts.values():
        one.cost = 1000.0
    for _ in range(9):
        meter.ease(0.1)
    assert left_out(meter, dear, fair, cheap) == [64, 64, 64]


def test_the_work_of_each_view_is_measured():
    meter = Spectrometer(RATE)
    meter.ease(0.5)  # nothing to do, and nothing goes wrong
    few, many = SpectrumView(size=256, frames_per_s=1), SpectrumView(size=8192, frames_per_s=50)
    meter.watch(1, few)
    meter.watch(2, many)
    for _, line in meter.feed(noise(2 * RATE, -30)):
        # What is made of a line belongs to its cost.
        if len(line.power) == 8192:
            end = time.thread_time() + 0.002
            while time.thread_time() < end:
                pass
    costs = {cut[0]: one.cost for cut, one in meter._cuts.items()}
    assert costs[8192] > 0.15
    assert 0 < costs[256] < costs[8192]
    meter.begin_count()
    assert not any(one.cost for one in meter._cuts.values())


# --- noise and signals ---


@pytest.mark.parametrize("window", Window)
@pytest.mark.parametrize(("size", "frames_per_s"), [(256, 5), (4096, 25), (16_384, 50)])
def test_the_noise_floor_is_right_whatever_is_averaged(window, size, frames_per_s):
    found = lines(noise(500_000, -50), size=size, window=window, frames_per_s=frames_per_s)
    floors = [float(decibels(noise_floor(line.power, line.looks))) for line in found]
    true = -50 + float(decibels(shape(window, size).noise_points / size))
    assert np.mean(floors) == pytest.approx(true, abs=0.35)
    assert np.std(floors) < 0.6


@pytest.mark.parametrize("heard", [0.25, 0.6, 0.85])
def test_the_quiet_beside_a_filter_is_not_the_noise_floor(heard):
    (line, *_) = lines(noise(200_000, -50), size=1024)
    whole = noise_floor(line.power, line.looks)
    power = line.power.copy()
    edge = round(len(power) * (1 - heard) / 2)
    power[:edge] /= 300
    power[-edge:] /= 300
    assert decibels(noise_floor(power, line.looks, heard) / whole) == pytest.approx(0, abs=0.6)


def test_a_noise_floor_does_not_rise_with_what_is_heard():
    samples = noise(200_000, -50)
    for n in range(40):
        samples = samples + carrier(-480_000 + 9_000 * n, RATE, 200_000, dbfs=-20)
    (line, *_) = lines(samples, size=4096)
    true = -50 + float(decibels(shape(Window.BLACKMAN_HARRIS, 4096).noise_points / 4096))
    assert float(decibels(noise_floor(line.power, line.looks))) == pytest.approx(true, abs=1.0)


def heard(line, view):
    return signals(
        line.power,
        noise_floor(line.power, line.looks),
        line.looks,
        window=view.window,
        noise_points=shape(view.window, view.size).noise_points,
        most=view.peaks,
    )


@pytest.mark.parametrize("window", Window)
def test_three_signals_are_found_and_no_fourth(window):
    """The strong one leaves traces everywhere, and with some windows many."""
    view = SpectrumView(size=4096, window=window, peaks=20)
    wanted = {-300_100.0: -6.0, 50_050.0: -35.0, 400_000.0: -30.0}
    if window is Window.RECTANGULAR:
        # What this window leaves of the strong one would hide the others.
        wanted[-300_100.0] = -20.0
    samples = noise(400_000, -60)
    for hertz, dbfs in wanted.items():
        samples = samples + carrier(hertz, RATE, 400_000, dbfs=dbfs)
    for line in lines(samples, size=view.size, window=window):
        found = heard(line, view)
        assert len(found) == len(wanted)
        for one, (hertz, dbfs) in zip(
            found, sorted(wanted.items(), key=lambda item: -item[1]), strict=True
        ):
            assert (one.middle - 2048) * RATE / 4096 == pytest.approx(hertz, abs=RATE / 4096)
            assert float(decibels(one.power)) == pytest.approx(dbfs, abs=0.6)
            assert one.above_noise > 100


@pytest.mark.parametrize("window", Window)
def test_a_strong_carrier_is_one_signal_wherever_it_lies(window):
    view = SpectrumView(size=4096, window=window, peaks=20)
    for hertz in np.random.default_rng(5).uniform(-450_000, 450_000, 12):
        samples = carrier(hertz, RATE, 45_000, dbfs=-3) + noise(45_000, -75)
        (line,) = lines(samples, size=view.size, window=window)
        assert len(heard(line, view)) == 1


def test_the_edges_of_the_band_lie_beside_each_other():
    """A signal at one edge leaves its traces at the other, and they are no signals."""
    view = SpectrumView(size=1024, window=Window.RECTANGULAR, peaks=20)
    samples = carrier(RATE / 2 - 1.5 * RATE / 1024, RATE, 100_000, dbfs=-10) + noise(100_000, -60)
    for line in lines(samples, size=1024, window="rectangular"):
        assert len(heard(line, view)) == 1


def test_noise_alone_is_hardly_ever_a_signal():
    view = SpectrumView(size=4096, frames_per_s=50, peaks=20)
    found = lines(noise(20 * RATE, -50), size=4096, frames_per_s=50)
    assert len(found) >= 990
    assert sum(len(heard(line, view)) for line in found) <= 12


def test_a_wide_signal_has_a_middle_a_width_and_its_whole_power():
    spectrum = np.zeros(400_000, np.complex64)
    # From 80 to 140 kHz, at -10 dBFS altogether.
    spectrum[32_000:56_000] = noise(24_000, 0, seed=3)
    wide = np.fft.ifft(spectrum)
    wide *= 10 ** ((-10 - mean_level(wide)) / 20)
    samples = (wide + noise(400_000, -50)).astype(np.complex64)
    view = SpectrumView(size=2048, peaks=5)
    middles = []
    for line in lines(samples, size=2048):
        (one,) = heard(line, view)
        point = RATE / 2048
        middles.append((one.middle - 1024) * point)
        assert one.width * point == pytest.approx(60_000, abs=3_000)
        assert float(decibels(one.power)) == pytest.approx(-10, abs=0.5)
    # It is noise itself, and in one line more on one side than on the other.
    assert np.mean(middles) == pytest.approx(110_000, abs=800)


def test_the_load_is_measured_and_can_be_too_much(capsys):
    few = ["--rate", "250000", "--seconds", "0.2"]
    assert measure.main([*few, "--most", "100000"]) == 0
    table = capsys.readouterr().out.splitlines()[1:]
    shares = {line[10:]: float(line[:6]) for line in table}
    # The figures themselves are of no use after so short a time, or on a busy machine.
    assert len(shares) == 6 + 4 + 2
    assert min(shares.values()) >= 0 < sum(shares.values())
    assert shares["One radio in one console, 4,096 points, all of it"] > 0
    assert measure.main([*few, "--most", "0"]) == 1
    assert "more than 0.0 %" in capsys.readouterr().err


def test_only_as_many_signals_as_were_wanted():
    samples = noise(50_000, -60)
    for n in range(8):
        samples = samples + carrier(-400_000 + 100_000 * n, RATE, 50_000, dbfs=-10 - n)
    (line, *_) = lines(samples, size=4096)
    found = heard(line, SpectrumView(peaks=3))
    assert [round((one.middle - 2048) * RATE / 4096, -3) for one in found] == [
        -400_000,
        -300_000,
        -200_000,
    ]
    assert heard(line, SpectrumView(peaks=0)) == []
