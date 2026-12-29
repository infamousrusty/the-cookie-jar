"""One listener: the squelch, other channels, other places of the radio, holes, and what the
frames say."""

from __future__ import annotations

import numpy as np
import pytest
from sound import CENTRE, channel, noise, sent, tone_in

from cookie_jar_sdr.contracts import AudioFrame, Flag, Stamp, decode_frame
from cookie_jar_sdr.contracts import ReceiveMode as M
from cookie_jar_sdr.dsp.channel import EDGE_HZ, Band
from cookie_jar_sdr.dsp.ear import Ear, _Gate

RATE = 1_024_000
BLOCK = 20_480


class Hall:
    """A band whose first sample was heard at a known time."""

    def __init__(self, centre_hz=CENTRE, rate=RATE, revision=1):
        self.band, self.centre_hz, self.revision = Band(rate), centre_hz, revision
        self.streams = True

    def place_of(self, frequency_hz):
        return frequency_hz - self.centre_hz

    def stamp(self, place, length, *, frequency_hz, lost, flags):
        return Stamp(
            subscription=0,
            sequence=0,
            time_us=10_000_000 + round(place * 1e6 / self.band.rate),
            frequency_hz=frequency_hz,
            run=1,
            revision=self.revision,
            interval_us=round(length * 1e6 / self.band.rate),
            lost_samples=lost,
            flags=flags,
        )

    def play(self, ear, samples, lost=(), overload=()):
        """Everything that comes out for these samples."""
        frames = []
        for number, first in enumerate(range(0, len(samples), BLOCK)):
            gone = dict(lost).get(number, 0)
            ear.note(gone, overload=number in overload)
            for piece in self.band.feed(samples[first : first + BLOCK].astype(np.complex64), gone):
                frame = ear.feed(piece)
                if frame is not None:
                    frames.append(decode_frame(frame))
        return frames


def entered(wanted, hall=None):
    ear = Ear(wanted)
    hall = hall or Hall()
    ear.enter(hall)
    return ear, hall


def sound_of(frames):
    return np.concatenate([np.frombuffer(one.samples, "<i2") for one in frames]) / 32_767


def shut(frames):
    return [Flag.SQUELCHED in one.stamp.flags for one in frames]


def test_a_frame_says_everything_about_itself():
    ear, hall = entered(channel(M.NFM))
    frames = hall.play(ear, sent(M.NFM, 1.0, RATE, dbfs=-30))
    assert all(isinstance(one, AudioFrame) for one in frames)
    one = frames[5]
    assert (one.rate_sps, one.channels, len(one.samples)) == (12_000, 1, 2 * 720)
    assert one.level_dbfs == pytest.approx(-30, abs=0.05)
    assert one.stamp.frequency_hz == CENTRE + 300_000
    assert (one.stamp.interval_us, one.stamp.lost_samples) == (60_000, 0)
    assert one.stamp.flags == Flag.NONE
    times = [frame.stamp.time_us for frame in frames]
    assert np.diff(times).tolist() == [60_000] * (len(frames) - 1)
    # The filter of the channel has a delay of 2.5 ms, and that of speech one of 14.4.
    assert times[0] == pytest.approx(10_000_000 - 2_500 - 14_417, abs=5)


def test_the_pieces_of_sound_fit_together():
    ear, hall = entered(channel(M.WFM))
    sound = sound_of(hall.play(ear, sent(M.WFM, 1.0, RATE)))
    assert tone_in(sound[9_600:], 48_000, 1_000)[1] > 60


def test_the_squelch_opens_and_closes_with_the_station():
    ear, hall = entered(channel(M.NFM, squelch_dbfs=-45))
    samples = sent(M.NFM, 3.0, RATE, dbfs=-40)
    samples[:RATE] = samples[2 * RATE :] = 0
    samples = samples + noise(len(samples), -40)  # -59 in the channel
    frames = hall.play(ear, samples)
    closed = shut(frames)
    opened, over = closed.index(False), len(closed) - closed[::-1].index(False)
    assert opened * 0.06 == pytest.approx(1.0, abs=0.07)
    assert over * 0.06 == pytest.approx(2.0, abs=0.2)
    assert not any(closed[opened:over])
    sound = sound_of(frames)
    assert not sound[: opened * 720].any()
    assert not sound[over * 720 :].any()
    # Its level is told all the same.
    assert frames[2].level_dbfs == pytest.approx(-59, abs=1)
    # The noise after the end is cut short, and lowered as long as nobody knows.
    after = np.abs(sound[int(2.0 * 12_000) :])
    assert (after > 0.05).nonzero()[0].max() / 12_000 < 0.15
    assert after.max() < 1.3 * np.abs(sound[int(1.5 * 12_000) : int(1.9 * 12_000)]).max()


def test_the_squelch_does_not_flutter():
    """It closes 2 dB below the level at which it opens."""

    def play(*levels, squelch=-40.0, mode=M.AM):
        ear, hall = entered(channel(mode, squelch_dbfs=squelch))
        parts = [sent(M.CW, 0.6, RATE, dbfs=level) for level in levels]
        return shut(hall.play(ear, np.concatenate(parts)))

    assert not any(play(-39, -41.5, -39, -41.5)[1:])
    assert all(play(-41.5, -41.5))
    assert play(-39, -42.5)[-1]


@pytest.mark.parametrize("between", [-39.0, -41.0])
def test_only_a_whole_pause_closes_the_squelch(between):
    """Short ones do not add up, whether the station was strong or weak in between."""
    gate, wanted = _Gate(), channel(M.AM, squelch_dbfs=-40)
    open_ = []

    def hear(level):
        gate.feed(np.zeros(180, np.float32), 10 ** (level / 10), wanted, piece_s=0.015, late_s=0)
        open_.append(not gate.is_shut)

    hear(-39)
    for _ in range(5):
        for level in (-45, -45, -45, between):
            hear(level)
    assert all(open_[1:])
    for _ in range(5):
        hear(-45)
    assert not open_[-1]


def test_a_pause_between_two_words_does_not_close_the_squelch():
    def play(mode, pause_s):
        ear, hall = entered(channel(mode, squelch_dbfs=-45))
        word = sent(mode, 0.6, RATE, dbfs=-30)
        quiet = np.zeros(int(pause_s * RATE))
        frames = hall.play(ear, np.concatenate((word, quiet, word, np.zeros(2 * RATE))))
        closed = shut(frames)
        assert closed[-1]
        return any(closed[1 : int((1.1 + pause_s) / 0.06)])

    assert not play(M.USB, 0.8)
    assert not play(M.CW, 0.8)
    assert play(M.USB, 1.4)
    assert play(M.AM, 0.4)


@pytest.mark.parametrize("width_hz", [100, 500])
def test_the_noise_of_a_narrow_channel_does_not_open_the_squelch(width_hz):
    """What is so narrow goes up and down a lot from one moment to the next."""
    ear, hall = entered(channel(M.CW, width_hz=width_hz, squelch_dbfs=-56.5))
    samples = noise(20 * RATE, -60 + 10 * np.log10(RATE / width_hz))  # -60 in the channel
    assert all(shut(hall.play(ear, samples)))


def test_nothing_clicks_when_the_squelch_opens():
    ear, hall = entered(channel(M.AM, squelch_dbfs=-45))
    samples = sent(M.AM, 1.0, RATE, dbfs=-30, tone_hz=200)
    samples[: RATE // 2] = 0
    sound = sound_of(hall.play(ear, samples))
    steps = np.abs(np.diff(sound))
    # A tone of 200 Hz has no step larger than this.
    assert steps.max() < 1.3 * 0.48 * 2 * np.pi * 200 / 12_000


def test_another_frequency_or_squelch_takes_effect_without_a_break():
    ear, hall = entered(channel(M.USB))
    samples = sent(M.USB, 1.2, RATE)
    first = hall.play(ear, samples[: RATE // 2])
    ear.change(channel(M.USB, CENTRE + 299_900))
    after = hall.play(ear, samples[RATE // 2 : RATE])
    assert after[-1].stamp.frequency_hz == CENTRE + 299_900
    assert not any(shut(after))
    # The tone is 100 Hz higher now, and nothing was silent in between.
    assert tone_in(sound_of(after)[1_500:], 12_000, 1_100)[1] > 40
    whole = sound_of([*first[-2:], *after])
    assert min(np.abs(whole[i : i + 60]).max() for i in range(0, len(whole) - 60, 60)) > 0.5
    ear.change(channel(M.USB, CENTRE + 299_900, squelch_dbfs=-10))
    assert shut(hall.play(ear, samples[RATE:]))[-1] is False
    ear.change(channel(M.AM, CENTRE + 300_000))
    changed = hall.play(ear, sent(M.AM, 0.6, RATE))
    assert tone_in(sound_of(changed[-4:]), 12_000, 1_000)[1] > 30


def test_a_frame_has_sound_of_one_mode_only():
    """Another mode can have another rate, and it is chosen in the middle of a frame."""
    ear, hall = entered(channel(M.NFM))
    samples = sent(M.WFM, 1.0, RATE)
    hall.play(ear, samples[: 5 * BLOCK])
    assert ear._sound, "it is in the middle of one"
    ear.change(channel(M.WFM))
    for one in hall.play(ear, samples[5 * BLOCK :]):
        assert (one.rate_sps, len(one.samples)) == (48_000, 2 * 2_880)


def test_what_was_heard_before_a_long_hole_is_not_continued():
    ear, hall = entered(channel(M.AM))
    samples = sent(M.AM, 0.6, RATE)
    # The hole comes in the middle of a frame.
    first = hall.play(ear, samples[: 5 * BLOCK])
    assert ear._sound
    after = hall.play(ear, samples[5 * BLOCK :], lost={0: 3 * RATE})
    times = [one.stamp.time_us for one in (*first, *after)]
    assert np.diff(times[len(first) :]).tolist() == [60_000] * (len(after) - 1)
    begin = times[len(first)] - times[0]
    # The next frame begins with what came after the hole, and says how much was lost.
    assert begin >= 3_000_000 + 60_000 * len(first)
    assert after[0].stamp.lost_samples == 3 * RATE


def test_a_channel_that_cannot_be_heard_for_a_while_begins_anew():
    ear, hall = entered(channel(M.AM))
    samples = sent(M.AM, 1.2, RATE)
    first = hall.play(ear, samples[: 5 * BLOCK])
    assert ear._sound
    ear.change(channel(M.AM, CENTRE + 5_000_000))
    assert hall.play(ear, samples[5 * BLOCK : 25 * BLOCK]) == []
    ear.change(channel(M.AM))
    after = hall.play(ear, samples[25 * BLOCK :])
    begin = after[0].stamp.time_us - first[0].stamp.time_us
    assert begin == pytest.approx(25 * 20_000, abs=30_000)


def test_the_radio_is_tuned_to_another_place_and_comes_back():
    ear, hall = entered(channel(M.AM))
    assert ear.problem is None
    assert hall.play(ear, sent(M.AM, 0.3, RATE))
    away = Hall(CENTRE + 5_000_000, revision=2)
    ear.enter(away)
    assert (ear.problem.code, ear.problem.detail) == ("out_of_range", "frequency_hz")
    assert away.play(ear, noise(RATE, -20)) == []
    back = Hall(CENTRE + 100_000, revision=3)
    ear.enter(back)
    assert ear.problem is None
    frames = back.play(ear, sent(M.AM, 1.0, RATE, offset_hz=200_000))
    assert {one.stamp.revision for one in frames} == {3}
    # The squelch opens anew, so that the jump is not heard.
    first = sound_of(frames[:1])
    assert not first[: 2 * 180].any()
    assert np.abs(np.diff(first)).max() < 1.3 * 0.48 * 2 * np.pi * 1_000 / 12_000
    assert tone_in(sound_of(frames[-5:]), 12_000, 1_000)[1] > 40


def test_a_channel_that_the_radio_is_too_slow_for_is_silent_until_it_is_another_one():
    ear, _ = entered(channel(M.WFM, CENTRE), Hall(rate=200_000))
    assert (ear.problem.code, ear.problem.detail) == ("out_of_range", "sample_rate_sps")
    ear.change(channel(M.NFM, CENTRE + 50_000))
    assert ear.problem is None
    ear.change(channel(M.NFM, CENTRE + 50_000, width_hz=70_000))
    assert (ear.problem.code, ear.problem.detail) == ("out_of_range", "bandwidth_hz")

    # Slower than any channel.
    class Slow(Hall):
        band = property(lambda self: Band(5_000), lambda self, band: None)

    ear.enter(Slow(rate=RATE))
    assert ear.problem.code == "out_of_range"


@pytest.mark.parametrize("rate", [240_000, 250_100, 285_703, 300_000, 900_001, 1_199_999])
def test_a_broadcast_is_heard_at_every_rate_that_is_fast_enough(rate):
    ear, hall = entered(channel(M.WFM, CENTRE + 5_000), Hall(rate=rate))
    assert ear.problem is None
    frames = hall.play(ear, sent(M.WFM, 1, rate, offset_hz=5_000))
    # The rate in a frame is a whole number, so a long tone would seem to be another one.
    sound = sound_of(frames)[4_800:14_400]
    assert tone_in(sound, frames[0].rate_sps, 1_000)[1] > 45


def test_what_does_not_fit_has_the_name_that_the_listener_gave_it():
    """With this rate a channel is slower by a trace than the 240,000 that it is made for."""
    widest = int(240_000 - 2 * EDGE_HZ)
    ear, _ = entered(channel(M.WFM, CENTRE, width_hz=widest), Hall(rate=249_900))
    assert (ear.problem.code, ear.problem.detail) == ("out_of_range", "bandwidth_hz")
    ear.enter(Hall(rate=250_000))
    assert ear.problem is None


@pytest.mark.parametrize("mode", list(M))
@pytest.mark.parametrize("hole_s", [0.0001, 0.001, 0.005, 0.02, 0.2, 1.5])
def test_a_hole_is_not_louder_than_what_is_heard(mode, hole_s):
    """Neither where it begins and ends nor in between. The angle of nothing turns wildly."""
    ear, hall = entered(channel(mode))
    parts = 1.2 + hole_s
    samples = sent(mode, parts, RATE, dbfs=-30) + noise(int(parts * RATE), -90)
    lost, first = int(hole_s * RATE), 30 * BLOCK
    there = np.concatenate((samples[:first], samples[first + lost :]))
    sound = sound_of(hall.play(ear, there, {30: lost}))
    rate = len(sound) / ((len(there) + lost * (hole_s < 1)) / RATE)
    begin = int(0.2 * rate)
    loudest = np.abs(sound[begin : int(0.5 * rate)]).max()
    assert np.abs(sound[begin:]).max() < 1.25 * loudest
    if hole_s == 0.2:
        middle = int((first / RATE + 0.03 + hole_s / 2) * rate)
        assert np.abs(sound[middle : middle + 20]).max() < 0.001


@pytest.mark.parametrize("mode", list(M))
def test_what_is_left_out_would_have_been_silence(mode):
    """The work for a hole ends when the filters have rung out, and not before."""
    samples = sent(mode, 40 * BLOCK / RATE, RATE, dbfs=-30)

    def play(*, all_of_it):
        ear, hall = entered(channel(mode))
        feed, nothing = hall.band.feed, np.zeros(hall.band.length, np.complex64)

        def worked_out(*args):
            for spectrum in feed(*args):
                yield spectrum._replace(points=nothing) if spectrum.points is None else spectrum

        if all_of_it:
            hall.band.feed = worked_out
        return sound_of(hall.play(ear, samples, {12: RATE // 5, 26: RATE // 5}))

    assert play(all_of_it=False) == pytest.approx(play(all_of_it=True), abs=0.001)


@pytest.mark.parametrize("mode", list(M))
def test_nothing_is_made_of_nothing(mode):
    """After what is left in the filters there is no more work to a hole."""
    ear, hall = entered(channel(mode))
    hall.play(ear, sent(mode, 0.5, RATE))
    way = ear._chain.demodulator
    fed, feed = [], way.feed
    way.feed = lambda piece: fed.append(piece) or feed(piece)
    hole = hall.play(ear, sent(mode, BLOCK / RATE, RATE), {0: int(0.9 * RATE)})
    assert len(fed) <= 5
    assert len(hole) == 15
    lengths = {len(sound_of([one])) for one in hole}
    assert lengths == {round(0.06 * hole[0].rate_sps)}
    assert not sound_of(hole[2:-1]).any()


@pytest.mark.parametrize("mode", [M.AM, M.USB, M.CW])
def test_the_end_of_a_strong_neighbour_turns_nobody_down(mode):
    """Where it is cut off it is everywhere in the band, for as long as a filter rings."""

    def loudness(neighbour):
        ear, hall = entered(channel(mode))
        samples = sent(mode, 2.0, RATE, dbfs=-80)
        if neighbour:
            samples = samples + sent(M.CW, 2.0, RATE, offset_hz=320_000, dbfs=-20)
        frames = hall.play(ear, samples, {40: 20_480})
        return [float(np.sqrt(np.mean(sound_of([one]) ** 2))) for one in frames]

    alone, beside = loudness(False), loudness(True)
    assert len(alone) > 25
    # From the first frame on, and round the hole in the thirteenth.
    assert beside == pytest.approx(alone, rel=0.12)


@pytest.mark.parametrize("mode", [M.AM, M.USB, M.LSB, M.CW])
def test_a_weak_station_is_loud_at_once_after_a_strong_one(mode):
    strong, weak = channel(mode), channel(mode, CENTRE - 200_000)
    samples = sent(mode, 1.6, RATE, dbfs=-20) + sent(mode, 1.6, RATE, offset_hz=-200_000, dbfs=-80)
    ear, hall = entered(strong)
    before = sound_of(hall.play(ear, samples[: 40 * BLOCK]))
    ear.change(weak)
    after = sound_of(hall.play(ear, samples[40 * BLOCK :]))
    rate = 12_000
    loud = np.sqrt(np.mean(before[rate // 4 :] ** 2))
    assert np.sqrt(np.mean(after[rate // 10 : rate // 5] ** 2)) == pytest.approx(loud, rel=0.1)
    # What was cut off does not crack: it goes to nothing over a piece.
    both = np.concatenate((before[-rate // 20 :], after))
    assert np.abs(np.diff(both)).max() < 1.1 * np.abs(np.diff(before[rate // 4 :])).max()


def test_a_small_step_goes_on_without_a_break():
    """Half a channel is still the same station, and the gain that it has is right."""
    ear, hall = entered(channel(M.AM))
    samples = sent(M.AM, 1.6, RATE)
    hall.play(ear, samples[: 40 * BLOCK])
    way = ear._chain.demodulator
    ear.change(channel(M.AM, CENTRE + 304_500))
    assert ear._chain.demodulator is way
    # Many small steps lead to another station as well.
    ear.change(channel(M.AM, CENTRE + 304_501))
    assert ear._chain.demodulator is not way
    way = ear._chain.demodulator
    ear.change(channel(M.AM, CENTRE + 309_000))
    assert ear._chain.demodulator is way


def test_a_short_hole_is_silence_and_is_told():
    ear, hall = entered(channel(M.NFM))
    frames = hall.play(ear, sent(M.NFM, 1.0, RATE), lost={20: 2 * BLOCK}, overload={30})
    told = [one.stamp.lost_samples for one in frames]
    assert (sum(told), told.count(0)) == (2 * BLOCK, len(frames) - 1)
    (holed,) = [one for one in frames if one.stamp.lost_samples]
    assert Flag.GAP in holed.stamp.flags
    assert sum(Flag.OVERLOAD in one.stamp.flags for one in frames) == 1
    # The time goes on evenly, because the hole has its length.
    assert set(np.diff([one.stamp.time_us for one in frames]).tolist()) == {60_000}
    assert len(frames) == pytest.approx(1.04 / 0.06, abs=1)


def test_after_a_long_hole_it_goes_on_with_the_right_time():
    ear, hall = entered(channel(M.NFM))
    frames = hall.play(ear, sent(M.NFM, 1.0, RATE), lost={25: 3 * RATE})
    steps = np.diff([one.stamp.time_us for one in frames])
    assert sum(step > 60_000 for step in steps) == 1
    assert steps.max() == pytest.approx(3_000_000, abs=100_000)
    assert frames[-1].stamp.time_us == pytest.approx(14_000_000, abs=150_000)
    assert sum(one.stamp.lost_samples for one in frames) == 3 * RATE


def test_what_is_too_loud_is_cut_off_and_does_not_turn_over():
    """A number that is too large for 16 bits would become a small one, or a negative one."""
    ear, hall = entered(channel(M.NFM))
    times = np.arange(int(0.6 * RATE)) / RATE
    # At 400 Hz this station moves its carrier three times as far as it may.
    swing = 7_500 / 400 * np.cos(2 * np.pi * 400 * times)
    sound = sound_of(hall.play(ear, np.exp(1j * (2 * np.pi * 300_000 * times + swing))))[3_000:]
    assert 0.2 < np.mean(np.abs(sound) == 1) < 0.9
    assert (np.abs(np.diff(np.sign(sound))) == 2).sum() == pytest.approx(800 * 0.33, rel=0.15)
