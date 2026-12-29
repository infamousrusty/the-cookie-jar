"""Single channels out of the band."""

from __future__ import annotations

import itertools

import numpy as np
import pytest
from signals import carrier, mean_level, noise

from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.dsp import channel as channel_module
from cookie_jar_sdr.dsp.channel import EDGE_HZ, Band, Channel

#: Rate of the radio, middle of the channel, its width, and its own rate.
CHANNELS = [
    (2_400_000, 300_013.7, 12_500, 48_000),
    (2_400_000, -700_000.0, 180_000, 240_000),
    (2_048_000, -987_654.3, 12_500, 48_000),
    (1_000_000, 1_234.5, 8_000, 24_000),
    (250_000, -50_000.0, 12_500, 48_000),
    (900_001, 100_000.0, 12_500, 48_000),
]


def through(rate, channel, samples, block=48_000):
    """What comes out of the channel, all pieces together."""
    band = Band(rate)
    middle, width, rate_sps = channel
    one = Channel(band, offset_hz=middle, width_hz=width, rate_sps=rate_sps)
    pieces = [
        one.cut(spectrum)
        for first in range(0, len(samples), block)
        for spectrum in band.feed(samples[first : first + block])
    ]
    return np.concatenate(pieces), one


@pytest.mark.parametrize(("rate", "middle", "width", "rate_sps"), CHANNELS)
@pytest.mark.parametrize("place", [0.0, 0.499, -0.499])
def test_what_belongs_to_a_channel_comes_out_as_it_went_in(rate, middle, width, rate_sps, place):
    beside = place * width
    samples = carrier(middle + beside, rate, rate // 5, dbfs=-10)
    out, one = through(rate, (middle, width, rate_sps), samples)
    out = out[len(out) // 4 :]
    assert one.rate_sps == pytest.approx(rate_sps, rel=1e-5)
    # One steady carrier, without a jump from piece to piece.
    turned = out * np.exp(-2j * np.pi * beside / one.rate_sps * np.arange(len(out)))
    steady = turned.mean()
    assert mean_level(steady) == pytest.approx(-10, abs=0.01)
    assert mean_level(turned - steady) < -110


@pytest.mark.parametrize(("rate", "middle", "width", "rate_sps"), CHANNELS)
def test_what_lies_beside_a_channel_does_not_come_out(rate, middle, width, rate_sps):
    edge = width / 2 + EDGE_HZ
    for beside in (edge, 1.5 * edge, rate_sps - width / 2, rate_sps, 2.5 * rate_sps):
        for hertz in (middle - beside, middle + beside):
            if abs(hertz) < rate / 2:
                out, _ = through(rate, (middle, width, rate_sps), carrier(hertz, rate, rate // 5))
                assert mean_level(out[len(out) // 4 :]) < -78, beside


def test_noise_in_a_channel_is_the_share_of_its_width():
    rate = 1_000_000
    out, _ = through(rate, (123_456.7, 100_000, 200_000), noise(rate, -20))
    # Half of each edge belongs to the channel.
    share = 10 * np.log10((100_000 + EDGE_HZ) / rate)
    assert mean_level(out) == pytest.approx(-20 + share, abs=0.1)


def test_the_size_of_the_blocks_changes_nothing():
    rate = 250_000
    samples = noise(rate // 4, -10) + carrier(30_000, rate, rate // 4, dbfs=-3)
    channel = (30_010.0, 12_500, 48_000)
    whole, _ = through(rate, channel, samples, block=len(samples))
    for block in (1_777, 5_000, 20_000):
        pieces, _ = through(rate, channel, samples, block=block)
        assert np.array_equal(pieces, whole)


@pytest.mark.parametrize(
    ("lost", "silence"),
    [
        (100_000, True),
        # Nobody wants to wait for minutes of silence after a standstill.
        (100_000_000, False),
    ],
)
def test_after_a_hole_the_time_is_right_again(lost, silence):
    rate, hertz = 1_000_000, 200_000.0
    band = Band(rate)
    one = Channel(band, offset_hz=hertz, width_hz=12_500, rate_sps=48_000)
    before = [one.cut(s) for s in band.feed(carrier(hertz, rate, 200_000))]
    first = 200_000 + lost
    spectra = list(band.feed(carrier(hertz, rate, 200_000, first=first), lost))
    after = [one.cut(s) for s in spectra]
    # The angle goes on as if nothing had been missing.
    assert np.angle(before[-1][-1]) == pytest.approx(0, abs=0.01)
    assert np.angle(after[-1][-1]) == pytest.approx(0, abs=0.01)
    silent = sum(mean_level(piece) < -80 for piece in after)
    assert silent == (6 if silence else 0)
    places = [s.place + band.overlap for s in spectra]
    assert {b - a for a, b in itertools.pairwise(places)} == {15_000}
    assert places[-1] + 2 * 15_000 > first + 200_000


def test_a_hole_is_no_work(monkeypatch):
    """Samples are lost when there is too much to do. If the hole took as long as they, it
    would never get better."""
    rate, hertz = 1_000_000, 200_000.0
    band = Band(rate)
    one = Channel(band, offset_hz=hertz, width_hz=12_500, rate_sps=48_000)
    list(band.feed(carrier(hertz, rate, 205_000)))
    worked, fft, zeros = [], np.fft.fft, []
    make = np.zeros
    monkeypatch.setattr(np.fft, "fft", lambda *a: worked.append(1) or fft(*a))
    monkeypatch.setattr(np, "zeros", lambda size, *a: zeros.append(size) or make(size, *a))
    spectra = list(band.feed(carrier(hertz, rate, 1, first=1_105_000), 900_000))
    monkeypatch.undo()
    assert len(spectra) == 60
    assert len(worked) <= 2
    assert sum(zeros) < 3 * band.length, "and it takes no room"
    assert {b.place - a.place for a, b in itertools.pairwise(spectra)} == {15_000}
    empty = [s for s in spectra if s.points is None]
    assert len(empty) >= 58
    assert not one.cut(empty[0]).any()
    assert len(one.cut(empty[0])) == one.piece
    # What follows is where it would be without the hole.
    after = list(band.feed(carrier(hertz, rate, 60_000, first=1_105_001)))
    assert np.angle(one.cut(after[-1])[-1]) == pytest.approx(0, abs=0.01)


def test_nothing_is_worked_out_of_nothing():
    """However a hole lies: a piece has points exactly if something of it was heard. And what
    is over is forgotten."""
    band = Band(1_000_000)
    step, empty = band.length - band.overlap, 0
    for lost in range(step, 3 * step, 1_234):
        for spectrum in band.feed(np.ones(2 * step + 777, np.complex64), lost):
            assert (spectrum.points is None) == ((0, step) in spectrum.missing)
            empty += spectrum.points is None
        assert len(band._holes) <= 1
    assert empty > 20


@pytest.mark.parametrize("rate", [240_000, 281_250, 2_400_000, 10_000_000])
@pytest.mark.parametrize(("width", "points"), [(500, 240), (12_500, 480), (200_000, 4_800)])
def test_a_filter_is_that_of_the_formula(rate, width, points):
    """It is worked out at a lower rate than that of the radio, which is no reason for it to
    be another one."""
    band, rest = Band(rate), 0.4
    places = np.arange(band.overlap + 1) - band.overlap / 2
    share = (width + EDGE_HZ) / rate
    taps = share * np.sinc(share * places) * np.kaiser(len(places), 0.1102 * (80 - 8.7))
    whole = np.fft.fft(
        taps / taps.sum() * np.exp(2j * np.pi * rest / band.length * places), band.length
    )
    wanted = whole[np.arange(-points // 2, points // 2) % band.length] * points / band.length
    made = channel_module._filter(band, width, points, rest / band.length)
    assert np.abs(made - wanted).max() < 1e-5 * np.abs(wanted).max()


@pytest.mark.parametrize(
    ("wanted", "field"),
    [
        ({"rate_sps": 48_050}, "rate_sps"),
        ({"rate_sps": 2_000_000}, "rate_sps"),
        ({"rate_sps": 14_000}, "width_hz"),
        ({"width_hz": 0}, "width_hz"),
        ({"offset_hz": 495_000.0}, "offset_hz"),
        ({"offset_hz": -495_000.0}, "offset_hz"),
    ],
)
def test_a_channel_that_cannot_be_is_refused(wanted, field):
    fields = {"offset_hz": 0.0, "width_hz": 12_500, "rate_sps": 48_000, **wanted}
    with pytest.raises(ContractError) as refused:
        Channel(Band(1_000_000), **fields)
    assert (refused.value.code, refused.value.detail) == ("out_of_range", field)


def test_a_band_that_is_too_narrow_is_refused():
    with pytest.raises(ContractError):
        Band(9_999)
