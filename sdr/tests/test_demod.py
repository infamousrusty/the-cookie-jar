"""What each mode makes of a signal that is known."""

from __future__ import annotations

import math

import numpy as np
import pytest
from sound import CENTRE, WIDTHS, channel, heard, noise, sent, tone_in

from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.contracts import ReceiveMode as M
from cookie_jar_sdr.dsp.channel import Band, Channel
from cookie_jar_sdr.dsp.demod import TONE_HZ, _Gain, demodulator, rate_for

RATE = 1_024_000


def settled(sound, rate):
    return sound[int(0.7 * rate) :]


@pytest.mark.parametrize("rate", [1_024_000, 2_400_000])
@pytest.mark.parametrize(
    ("mode", "tone_hz", "loud", "clear_db"),
    [
        (M.AM, 1_000, 0.48, 34),
        (M.AM, 100, 0.47, 34),
        (M.AM, 4_000, 0.48, 34),
        # 60 % of 2.5 kHz, in a channel that has room for 3.25.
        (M.NFM, 1_000, 0.369, 40),
        (M.NFM, 400, 0.92, 40),
        (M.WFM, 1_000, 0.458, 50),
        (M.USB, 1_000, 0.8, 38),
        (M.LSB, 1_000, 0.8, 38),
        (M.USB, 2_600, 0.8, 38),
        (M.CW, TONE_HZ, 0.8, 38),
    ],
)
def test_a_tone_is_heard_as_it_was_sent(mode, tone_hz, loud, clear_db, rate):
    """The carrier is 40 dB above the noise in its channel."""
    samples = sent(mode, 1.6, rate, tone_hz=tone_hz)
    samples = samples + noise(len(samples), -60 + 10 * math.log10(rate / WIDTHS[mode]))
    sound, sound_rate, _ = heard(samples, channel(mode), rate)
    level, clear = tone_in(settled(sound, sound_rate), sound_rate, tone_hz)
    assert level == pytest.approx(loud, rel=0.03)
    assert clear > clear_db


@pytest.mark.parametrize("tone_hz", [400, 1_000, 7_500])
def test_broadcasting_is_not_distorted(tone_hz):
    samples = sent(M.WFM, 1.5, RATE, tone_hz=tone_hz)
    sound, rate, _ = heard(samples, channel(M.WFM), RATE)
    assert rate == 48_000
    assert tone_in(settled(sound, rate), rate, tone_hz)[1] > 40  # that is 1 %


def test_high_tones_are_lowered_as_far_as_they_were_lifted():
    def loud(mode, tone_hz):
        sound, rate, _ = heard(sent(mode, 1.2, RATE, tone_hz=tone_hz), channel(mode), RATE)
        return tone_in(settled(sound, rate), rate, tone_hz)[0]

    assert loud(M.NFM, 500) / loud(M.NFM, 2_000) == pytest.approx(4, rel=0.02)
    fall = math.hypot(1, 2 * math.pi * 10_000 * 50e-6)
    assert loud(M.WFM, 200) / loud(M.WFM, 10_000) == pytest.approx(fall, rel=0.02)


@pytest.mark.parametrize("mode", [M.USB, M.LSB])
@pytest.mark.parametrize("tone_hz", [300, 1_000, 2_500])
def test_the_other_sideband_is_not_heard(mode, tone_hz):
    other = {M.USB: M.LSB, M.LSB: M.USB}[mode]

    def power(of):
        wanted, band = channel(mode), Band(RATE)
        low, high = wanted.band
        cut = Channel(band, offset_hz=(low + high) / 2 - CENTRE, width_hz=2_800, rate_sps=12_000)
        way = demodulator(wanted, cut.rate_sps, cut.piece)
        samples = sent(of, 0.6, RATE, tone_hz=tone_hz).astype(np.complex64)
        parts = [way.heard(cut.cut(piece)) for piece in band.feed(samples)]
        return np.mean(np.abs(np.concatenate(parts[10:])) ** 2)

    assert 10 * math.log10(power(mode) / power(other)) > 60


@pytest.mark.parametrize("mode", [M.USB, M.LSB])
def test_a_carrier_at_the_frequency_of_a_sideband_is_not_heard(mode):
    """A sender that leaves a rest of it would hum otherwise."""
    samples = sent(mode, 1.2, RATE) + sent(M.CW, 1.2, RATE, dbfs=-20)
    sound, rate, _ = heard(samples, channel(mode), RATE)
    assert tone_in(settled(sound, rate), rate, 1_000)[1] > 60


def test_what_is_beside_speech_is_not_heard():
    """The tone below 300 Hz with which a radio opens the squelch of another one."""
    for tone_hz in (100, 5_000):
        sound, rate, _ = heard(sent(M.NFM, 1.2, RATE, tone_hz=tone_hz), channel(M.NFM), RATE)
        assert np.abs(settled(sound, rate)).max() < 0.003


@pytest.mark.parametrize("mode", [M.AM, M.USB, M.CW])
def test_weak_and_strong_stations_are_as_loud(mode):
    for dbfs in (-90, -10):
        sound, rate, _ = heard(sent(mode, 1.2, RATE, dbfs=dbfs), channel(mode), RATE)
        assert np.abs(settled(sound, rate)).max() == pytest.approx(
            0.48 if mode is M.AM else 0.8, rel=0.03
        )


@pytest.mark.parametrize("mode", [M.AM, M.USB])
def test_something_loud_after_something_quiet_does_not_hurt(mode):
    """The gain is lower before it comes, and rises slowly when it has gone."""
    quiet, loud = sent(mode, 2.0, RATE, dbfs=-70), sent(mode, 2.0, RATE, dbfs=-10)
    half = len(quiet) // 2
    samples = np.concatenate((quiet[:half], loud[half:]))
    sound, _, _ = heard(samples, channel(mode), RATE)
    assert np.abs(sound).max() < 1
    back, rate, _ = heard(np.concatenate((loud[:half], quiet[half:])), channel(mode), RATE)
    just_after = back[int(1.1 * rate) : int(1.15 * rate)]
    assert np.abs(just_after).max() < 0.05


def test_the_gain_never_makes_anything_too_loud():
    """Whatever follows what, and from the first piece on."""
    levels = 10 ** np.random.default_rng(1).uniform(-4, 0, 200)
    gain, piece = _Gain(180, 0.015, rises_db_per_s=60.0), np.ones(180, np.float32)
    assert not gain.feed(piece * levels[0], levels[0]).any()
    out = [gain.feed(piece * level, level) for level in levels[1:]]
    assert out[0][0] == pytest.approx(1)
    assert max(part.max() for part in out) <= 1 + 1e-6
    # And no quieter than the pieces round it ask for.
    assert np.mean([part.max() for part in out]) > 0.2


def test_a_narrow_station_is_not_louder_than_it_can_be():
    """Whoever makes the channel narrower to keep a neighbour out hears no roar."""
    sound, rate, _ = heard(sent(M.NFM, 1.2, RATE), channel(M.NFM, width_hz=7_000), RATE)
    # It moves its carrier by 1.5 kHz, and 2.5 are the least that is expected.
    assert tone_in(settled(sound, rate), rate, 1_000)[0] == pytest.approx(0.8 * 0.6, rel=0.05)


def test_noise_is_not_much_louder_than_speech():
    """An empty channel is what the console begins with."""
    empty, rate, _ = heard(noise(RATE, -40), channel(M.NFM), RATE)
    speech, _, _ = heard(sent(M.NFM, 1.0, RATE) + noise(RATE, -40), channel(M.NFM), RATE)
    level = [np.sqrt(np.mean(settled(sound, rate) ** 2)) for sound in (empty, speech)]
    assert level[0] < 1.05 * level[1]
    assert np.abs(settled(empty, rate)).max() < 1


@pytest.mark.parametrize("above_db", [12, 15, 40])
def test_a_weak_station_is_not_lowered_as_if_it_were_noise(above_db):
    air = noise(int(1.5 * RATE), -20 - above_db + 10 * np.log10(RATE / 13_500))
    station = sent(M.NFM, 1.5, RATE)
    weak, rate, _ = heard(station + air, channel(M.NFM), RATE)
    clean, _, _ = heard(station, channel(M.NFM), RATE)
    loud = [tone_in(settled(sound, rate), rate, 1_000)[0] for sound in (weak, clean)]
    assert loud[0] == pytest.approx(loud[1], rel=0.05)


def test_silence_is_silent():
    for mode in M:
        sound, rate, _ = heard(np.zeros(RATE), channel(mode), RATE)
        assert not sound.any(), mode
        assert len(sound) == pytest.approx(rate, rel=0.02)


@pytest.mark.parametrize("rate", [240_000, 240_050, 250_050, 281_250, 300_001, 967_777, 1_234_567])
@pytest.mark.parametrize("mode", list(M))
def test_no_rate_of_the_radio_is_an_odd_one(mode, rate):
    wanted = channel(
        mode, width_hz=150_000 if mode is M.WFM else None, frequency_hz=CENTRE + 20_000
    )
    samples = sent(mode, 1.0, rate, offset_hz=20_000)
    sound, sound_rate, _ = heard(samples, wanted, rate)
    hertz = 700 if mode is M.CW else 1_000
    assert tone_in(settled(sound, sound_rate), sound_rate, hertz)[1] > 40


@pytest.mark.parametrize("mode", [M.AM, M.USB, M.LSB])
def test_the_narrowest_channel_has_a_sound(mode):
    wanted = channel(mode, width_hz=500)
    sound, rate, _ = heard(sent(mode, 1.0, RATE, tone_hz=200), wanted, RATE)
    assert np.abs(settled(sound, rate)).max() > 0.1


@pytest.mark.parametrize("mode", list(M))
def test_the_sound_comes_as_late_as_it_says(mode):
    """A tone begins, and is heard so much later. With FM the carrier was there before."""
    samples = sent(mode, 0.8, RATE)
    begin = int(0.4 * RATE)
    carrier = np.exp(2j * np.pi * 300_000 / RATE * np.arange(-begin, 0)) * samples[begin]
    samples[:begin] = carrier if mode in (M.NFM, M.WFM) else 0
    sound, rate, way = heard(samples, channel(mode), RATE)
    # At its very first sample a carrier is a click.
    sound[: int(0.2 * rate)] = 0
    strong = np.abs(sound) > 0.5 * np.abs(sound).max()
    # The filter of the channel is 5 ms long, and the first piece begins that much early.
    late = strong.argmax() / rate - 0.4 - 0.0025
    assert late == pytest.approx(way.delay_s, abs=0.008)


@pytest.mark.parametrize(
    ("mode", "width_hz", "radio_sps", "rate"),
    [
        (M.AM, 9_000, 1_000_000, 12_000),
        (M.AM, 10_500, 1_000_000, 24_000),
        (M.NFM, 25_000, 1_000_000, 48_000),
        (M.WFM, 200_000, 1_000_000, 240_000),
        (M.WFM, 180_000, 200_000, 192_000),
        (M.USB, 2_800, 1_000_000, 12_000),
        (M.USB, 9_000, 1_000_000, 24_000),
        (M.CW, 500, 12_000, 12_000),
    ],
)
def test_the_samples_are_as_fast_as_the_mode_needs(mode, width_hz, radio_sps, rate):
    assert rate_for(channel(mode, width_hz=width_hz), radio_sps) == rate


@pytest.mark.parametrize(
    ("mode", "width_hz", "radio_sps", "field"),
    [
        (M.WFM, 200_000, 200_000, "sample_rate_sps"),
        (M.NFM, 12_500, 15_600, "sample_rate_sps"),
        (M.NFM, 60_000, 1_000_000, "bandwidth_hz"),
        (M.WFM, 300_000, 1_000_000, "bandwidth_hz"),
        (M.LSB, 30_000, 1_000_000, "bandwidth_hz"),
        # Nothing would be left between the lowest tone and the highest.
        (M.LSB, 499, 1_000_000, "bandwidth_hz"),
        (M.USB, 150, 1_000_000, "bandwidth_hz"),
        (M.AM, 100, 1_000_000, "bandwidth_hz"),
    ],
)
def test_what_cannot_be_made_audible_is_refused(mode, width_hz, radio_sps, field):
    with pytest.raises(ContractError) as refused:
        rate_for(channel(mode, width_hz=width_hz), radio_sps)
    assert (refused.value.code, refused.value.detail) == ("out_of_range", field)
