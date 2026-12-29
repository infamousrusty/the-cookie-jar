"""A whole scan in a band whose signals are known, with a clock that jumps."""

from __future__ import annotations

import dataclasses
import itertools
import math
from collections import Counter

import msgspec
import numpy as np
import pytest
from air import (
    RATE,
    START_US,
    Air,
    Station,
    a_job,
    configuration,
    offer,
    places,
    profile,
    seconds_of,
    since_start,
)

import cookie_jar_sdr.contracts as c
from cookie_jar_sdr.dsp.windows import shape
from cookie_jar_sdr.interface.scans import ScanAction
from cookie_jar_sdr.link.scans import RadioIs, Wish
from cookie_jar_sdr.scanner import engine
from cookie_jar_sdr.scanner.detect import Bar, Line
from cookie_jar_sdr.scanner.plan import make_plan
from cookie_jar_sdr.scanner.signals import News, Signal

S, M, R = c.ScanState, c.ScanMode, c.Resume
JOB = c.new_id(c.IdKind.JOB)
#: One tuning is enough for this one, and four for the other.
SMALL = c.ScanRange(low_hz=100_000_000, high_hz=101_500_000)
LARGE = c.ScanRange(low_hz=100_000_000, high_hz=107_000_000)
PASSING = c.Timing(resume=R.TIME, resume_after_s=0)


def wish(action, **more):
    return Wish(job_id=JOB, action=action, **more)


def radio(blocked=None):
    return RadioIs(job_id=JOB, blocked=blocked, capabilities=offer())


def at(air, moment):
    """The job as it was at this time."""
    return [job for when, job in air.jobs if when <= moment][-1]


# --- what is found ---


def test_a_signal_is_found_followed_and_ended():
    air = Air(Station(100_500_000, -60, 8_000, ((1.03, 6.41),)))
    [event] = air.run(profile(ranges=(SMALL,)), stop_at=12)
    assert since_start(event.started_at) == pytest.approx(1.03, abs=0.1)
    assert since_start(event.last_heard_at) == pytest.approx(6.41, abs=0.1)
    assert event.ended_at == event.last_heard_at
    assert event.heard_s == pytest.approx(5.4, abs=0.2)
    assert event.frequency_hz == pytest.approx(100_500_000, abs=600)
    assert event.bandwidth_hz == pytest.approx(8_000, rel=0.2)
    assert event.mean_dbfs == pytest.approx(-60, abs=1)
    assert event.noise_dbfs == pytest.approx(-80 + 10 * math.log10(8_000 / RATE), abs=1)
    assert not (event.cut_start or event.cut_end or event.overload)
    assert air.job.signals == 1
    assert air.job.state is S.COMPLETED
    assert (air.job.reason, air.has, air.job.event_id) == ("stopped", False, None)
    first = [("loading_profile", None), ("acquiring_receiver", None), ("tuning", None)]
    found = [("measuring", None), ("signal_detected", None), ("holding", None)]
    assert air.states()[:7] == [*first, ("settling", None), *found]
    holding = at(air, 5)
    assert (holding.state, holding.event_id) == (S.HOLDING, event.event_id)
    assert holding.position_hz == pytest.approx(100_500_000, abs=600)
    # Two seconds of silence, and on it goes.
    assert at(air, 8.3).state is S.HOLDING
    assert at(air, 8.8).state is S.MEASURING


def truth(count, seed, *, low_db=3.0):
    """Signals one after the other, and how far each is above the bar."""
    random = np.random.default_rng(seed)
    rate, noise_dbfs = 500_000, -60.0
    of = profile(ranges=(c.ScanRange(low_hz=100_000_000, high_hz=100_300_000),), timing=PASSING)
    view = make_plan(of, (), configuration(rate), offer()).view
    points, point_hz = shape(view.window, view.size).noise_points, rate / view.size
    # The noise in one point, which the profile speaks of.
    noise = noise_dbfs + 10 * math.log10(points / view.size)
    made, begin = [], 1.0
    for _ in range(count):
        width = float(random.choice([0, 0, 2_500, 6_000, 8_000, 11_000]))
        level = noise + of.detection.above_noise_db + float(random.choice([low_db, 6, 10, 25]))
        if width:
            level += 10 * math.log10(width / point_hz / points)
        end = begin + float(random.uniform(0.2, 1.0))
        made.append(
            Station(float(random.uniform(100_010_000, 100_290_000)), level, width, ((begin, end),))
        )
        begin = end + 1.3
    return of, made, noise_dbfs, rate, point_hz, begin


@pytest.mark.parametrize(("real", "count"), [(False, 400), (True, 25)])
def test_signals_that_are_strong_enough_are_found_and_nothing_else(real, count):
    """The conditions of the plan: 99 of 100 that are 3 dB above the bar, a false one in
    10,000 spectra at most, the frequency within a point, the time within a spectrum."""
    of, made, noise_dbfs, rate, point_hz, end = truth(count, seed=11)
    air = Air(*made, noise_dbfs=noise_dbfs, rate=rate, real=real)
    events = {one.event_id: one for one in air.run(of, stop_at=end)}
    line_s, missed = 1 / air.view.frames_per_s, []
    for one in made:
        [(begin, over)] = one.on
        reach = max(one.width_hz / 2, 2 * point_hz)
        mine = [
            event
            for event in events.values()
            if abs(event.frequency_hz - one.hz) <= reach
            and since_start(event.started_at) < over
            and since_start(event.last_heard_at) > begin
        ]
        if not mine:
            missed.append(one)
            continue
        assert len(mine) == 1, one
        [event] = mine
        del events[event.event_id]
        if not one.width_hz:
            assert abs(event.frequency_hz - one.hz) <= point_hz
        # At the middle of the radio a second look is needed first.
        aside = 2.5 if abs(one.hz - 100_150_000) < 15_000 else 1.05
        assert since_start(event.started_at) == pytest.approx(begin, abs=aside * line_s), one
        assert since_start(event.last_heard_at) == pytest.approx(over, abs=aside * line_s), one
    assert len(missed) <= count / 100
    assert len(events) <= air.lines / 10_000


@pytest.mark.parametrize("dbfs", [-50, -90])
def test_the_noise_is_not_counted_as_signal(dbfs):
    """The weaker one is 18 dB below all the noise that the radio hears, and 6 dB above
    the noise in its own band."""
    air = Air(Station(100_500_000, dbfs, 10_000, ((1.0, 11.0),)))
    detection = c.Detection(above_noise_db=3, hysteresis_db=2)
    [event] = air.run(profile(ranges=(SMALL,), detection=detection), stop_at=12)
    assert event.mean_dbfs == pytest.approx(dbfs, abs=0.4)


def test_a_weak_carrier_is_as_strong_and_as_narrow_as_it_is():
    """In the band that is looked at round it there is as much noise as signal."""
    air = Air(Station(100_500_000, -103, 0, ((1.0, 11.0),)))
    [event] = air.run(profile(ranges=(SMALL,)), stop_at=12)
    assert event.mean_dbfs == pytest.approx(-103, abs=0.7)
    assert event.bandwidth_hz < 6_000


def test_noise_alone_is_nothing():
    air = Air(noise_dbfs=-55)
    assert air.run(profile(ranges=(SMALL,), timing=PASSING), stop_at=1_100) == []
    assert air.lines > 10_000
    # Also when the bar is as low as a profile can put it.
    for detection in (
        c.Detection(above_noise_db=1, hysteresis_db=40),
        c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=-150),
    ):
        air = Air(noise_dbfs=-55)
        timing = c.Timing(measure_s=0.02, resume=R.TIME, resume_after_s=0)
        assert (
            air.run(profile(ranges=(SMALL,), detection=detection, timing=timing), stop_at=60) == []
        )
        assert air.lines > 2_500


@pytest.mark.parametrize("rate", [RATE, 25_000])
def test_noise_that_rises_slowly_is_no_signal(rate):
    """By 30 dB in five minutes, as when somebody switches one machine after another on."""
    band = c.ScanRange(low_hz=100_000_000, high_hz=100_000_000 + rate // 2)
    air = Air(rate=rate, noise_dbfs=lambda now: -80 + min(30, now / 10))
    detection = c.Detection(above_noise_db=6)
    assert air.run(profile(ranges=(band,), detection=detection), stop_at=400) == []


def test_a_signal_that_fills_all_that_is_heard_is_one_and_not_noise():
    """With a narrow radio everything becomes louder when somebody speaks."""
    band = c.ScanRange(low_hz=100_000_000, high_hz=100_012_000)
    voice = Station(100_006_250, -50, 11_000, ((3.0, 9.0),))
    [event] = Air(voice, rate=15_600).run(profile(ranges=(band,)), stop_at=15)
    assert since_start(event.started_at) == pytest.approx(3.0, abs=0.1)
    assert since_start(event.last_heard_at) == pytest.approx(9.0, abs=0.3)


def test_a_signal_that_becomes_a_little_weaker_is_still_the_same():
    """It opens at one level and closes at another one."""
    of = profile(
        ranges=(SMALL,), detection=c.Detection(above_noise_db=20, hysteresis_db=6), timing=PASSING
    )
    noise = -80 + 10 * math.log10(shape(c.Window.BLACKMAN_HARRIS, 4096).noise_points / 4096)

    def heard(*levels):
        steps = [
            Station(100_500_000, noise + level, 0, ((n + 1.0, n + 2.0),))
            for n, level in enumerate(levels)
        ]
        return Air(*steps).run(of, stop_at=len(levels) + 4)

    assert len(heard(24, 16, 24, 17)) == 1
    assert len(heard(24, 11, 11, 24)) == 2
    assert heard(17, 17, 17) == []


def test_a_remote_control_is_one_signal():
    """Its carrier is switched on and off thousands of times in a second, and can be seen
    far around."""

    class Keyed(Air):
        def _samples(self, centre, count):
            times = self._begin + (self._fed + np.arange(count)) / self.rate
            bits = (np.floor(times / self.bit_s).astype(np.int64) * 2654435761 % 2**32) >> 31
            wave = np.exp(2j * np.pi * (433_920_000 - centre) * times)
            total = super()._samples(centre, count) + bits * 10 ** (self.dbfs / 20) * wave
            return total.astype(np.complex64)

    band = c.ScanRange(low_hz=433_500_000, high_hz=434_250_000)
    steps = c.ScanRange(
        low_hz=433_570_000, high_hz=434_245_000, step_hz=25_000, bandwidth_hz=25_000
    )
    for of in (profile(ranges=(band,)), profile(M.RANGE, ranges=(steps,), timing=PASSING)):
        for bit_s in (0.0005, 0.0002):
            for dbfs in (-20, -45):
                air = Keyed(noise_dbfs=-50, rate=1_000_000, real=True)
                air.bit_s, air.dbfs = bit_s, dbfs
                [event] = air.run(of, stop_at=0.8)
                assert abs(event.frequency_hz - 433_920_000) < 100


@pytest.mark.parametrize("own_dbfs", [-40, -65])
def test_what_the_radio_makes_at_its_middle_is_no_signal(own_dbfs):
    of = profile(ranges=(SMALL, LARGE), timing=PASSING)
    air = Air(own_dbfs=own_dbfs)
    assert air.run(of, stop_at=60) == []
    # It is not doubted anew in every round.
    assert air.job.rounds > 50


def test_a_signal_at_the_middle_of_the_radio_is_found_from_aside():
    of = profile(ranges=(SMALL,), timing=PASSING)
    [look] = make_plan(of, (), configuration(), offer()).looks
    air = Air(Station(look.centre_hz, -50, 0, ((2.0, 9.0),)), own_dbfs=-70)
    [event] = air.run(of, stop_at=12)
    assert abs(event.frequency_hz - look.centre_hz) < 600
    assert since_start(event.started_at) == pytest.approx(2, abs=0.3)
    assert seconds_of(event) == pytest.approx(7, abs=0.4)
    assert len(set(air.centres)) == 2


def test_a_radio_that_cannot_be_tuned_aside_is_not_believed_at_its_middle():
    of = profile(ranges=(SMALL,), timing=PASSING)
    [look] = make_plan(of, (), configuration(), offer()).looks
    fixed = c.FrequencyRange(low_hz=look.centre_hz - 1000, high_hz=look.centre_hz + 1000)
    air = Air(Station(look.centre_hz, -50), offers=offer(frequency=(fixed,)))
    assert air.run(of, stop_at=5) == []
    assert set(air.centres) == {look.centre_hz}


def test_what_is_narrower_than_wanted_is_left_out():
    voice = Station(100_300_000, -50, 9_000)
    of = profile(ranges=(SMALL,), timing=PASSING, detection=c.Detection(narrowest_hz=4_000))
    [event] = Air(ALWAYS, voice).run(of, stop_at=5)
    assert abs(event.frequency_hz - voice.hz) < 1_000


def test_spectra_can_come_before_the_answer_of_the_radio():
    class Late(Air):
        async def tune(self, centre_hz):
            settings = await super().tune(centre_hz)
            self.now += 0.2
            return settings

    air = Late(ALWAYS)
    [event] = air.run(profile(ranges=(LARGE,), timing=PASSING), stop_at=20)
    assert abs(event.frequency_hz - ALWAYS.hz) < 600
    assert air.job.rounds > 10
    assert not [job for _, job in air.jobs if job.reason == "no_answer"]


def test_two_that_send_at_the_same_time_are_two():
    pair = [
        Station(100_500_000, -40, 8_000, ((1.0, 5.0),)),
        Station(100_525_000, -65, 8_000, ((2.0, 7.0),)),
    ]
    events = Air(*pair).run(profile(ranges=(SMALL,)), stop_at=12)
    assert sorted(one.frequency_hz for one in events) == [
        pytest.approx(want, abs=1_500) for want in (100_500_000, 100_525_000)
    ]
    assert sorted(round(seconds_of(one)) for one in events) == [4, 5]


# --- how it goes round ---


def test_a_scan_that_moves_never_says_that_it_hears_everything():
    still, moving = Air(), Air()
    still.run(profile(ranges=(SMALL,)), stop_at=20)
    assert (still.job.windows, still.job.heard_share, len(still.centres)) == (1, 1.0, 1)
    moving.run(profile(ranges=(LARGE,)), stop_at=60)
    assert moving.job.windows == 4
    # A tenth of a second each, and as much again to get there and to settle.
    assert 0.05 < moving.job.heard_share < 0.25
    assert moving.job.round_s == pytest.approx(4 * 0.195, abs=0.05)
    assert moving.job.rounds == pytest.approx(60 / moving.job.round_s, abs=2)


def test_lost_spectra_are_no_silence():
    air = Air(Station(100_500_000, -50, 0, ((2.0, 30.0),)))
    air.lost = {40, 41, 42, 90}
    air.holed = {60}
    [event] = air.run(profile(ranges=(SMALL,), timing=PASSING), stop_at=35)
    assert since_start(event.last_heard_at) == pytest.approx(30, abs=0.2)
    assert event.heard_s == pytest.approx(28 - 0.4, abs=0.2)
    shares = [job.heard_share for _, job in air.jobs if job.heard_share is not None]
    assert Counter(share == 1 for share in shares)[False] == 3
    assert air.job.heard_share == 1


def test_a_scan_that_hears_only_parts_of_the_time_says_so():
    """As when there is not enough computing power for all spectra."""

    class Hurried(Air):
        def _frame(self, number, seconds):
            frame = super()._frame(number, seconds)
            stamp = dataclasses.replace(frame.stamp, analysed=0.5)
            return dataclasses.replace(frame, stamp=stamp)

    air = Hurried(ALWAYS)
    [event] = air.run(profile(ranges=(SMALL,), timing=PASSING), stop_at=20)
    assert air.job.heard_share == pytest.approx(0.5, abs=0.01)
    assert event.heard_s == pytest.approx(10, abs=0.2)


def test_one_round_is_enough_if_the_profile_says_so():
    air = Air(Station(105_000_000, -50))
    [event] = air.run(profile(ranges=(LARGE,), repeat=False, timing=PASSING))
    assert (air.job.state, air.job.reason, air.job.rounds) == (S.COMPLETED, None, 1)
    # Nobody heard it begin, and it had not ended when the radio left.
    assert event.cut_start
    assert event.cut_end


def test_the_channels_of_a_range_are_stayed_with_one_after_the_other():
    pmr = c.ScanRange(low_hz=446_006_250, high_hz=446_193_750, step_hz=12_500)
    both = [
        Station(446_031_250, -50, 8_000, ((1.0, 4.0),)),
        Station(446_106_250, -40, 8_000, ((1.0, 8.0),)),
    ]
    air = Air(*both)
    events = air.run(profile(M.RANGE, ranges=(pmr,)), stop_at=15)
    assert [one.frequency_hz for one in events] == [446_031_250, 446_106_250]
    assert at(air, 3).position_hz == 446_031_250
    assert at(air, 7).position_hz == 446_106_250


def test_bookmarks_are_heard_in_the_width_that_they_have():
    known = places(100_000_000, 145_500_000, width_hz=12_500)
    stations = [
        Station(100_010_000, -40, 0, ((1.0, 9.0),)),
        Station(145_501_000, -50, 0, ((3.0, 5.0),)),
    ]
    of = profile(M.BOOKMARKS, bookmarks=tuple(one.bookmark_id for one in known), timing=PASSING)
    [event] = Air(*stations).run(of, known=known, stop_at=10)
    assert event.frequency_hz == 145_500_000


# --- how long it stays ---


ALWAYS = Station(100_500_000, -50)


def stays(air):
    """How long the scan stayed with a signal each time."""
    found, since = [], None
    for when, job in air.jobs:
        if job.state is S.HOLDING and since is None:
            since = when
        elif job.state is not S.HOLDING and since is not None:
            found.append(when - since)
            since = None
    return found


def channels(air):
    """What there was to listen to, one after the other."""
    for _, job in air.jobs:
        assert (job.channel is None) == (job.event_id is None)
    told = [job.channel for _, job in air.jobs if job.channel]
    return [one for one, _ in itertools.groupby(told)]


def test_somebody_can_listen_along():
    """The squelch keeps the noise away that comes after the signal. It closes 2 dB below, and
    that is more than the noise even if the signal is as weak as that."""
    noise_dbfs = -80 + 10 * math.log10(12_500 / RATE)
    for dbfs, above_db in ((-60, 6), (-97.5, 3.2), (-102.5, 3.0)):
        air = Air(Station(100_500_000, dbfs, 8_000, ((1.0, 5.0),)))
        air.plans += [(3.0, wish(ScanAction.PAUSE)), (3.5, wish(ScanAction.RESUME))]
        air.run(profile(ranges=(SMALL,), detection=c.Detection(above_noise_db=6)), stop_at=10)
        for one in channels(air):
            assert one.frequency_hz == pytest.approx(100_500_000, abs=600)
            assert (one.mode, one.bandwidth_hz) == (c.ReceiveMode.NFM, 12_500)
            assert one.squelch_dbfs == pytest.approx(noise_dbfs + above_db, abs=0.7)
        assert channels(air)


def test_a_radio_that_is_louder_than_can_be_still_gives_a_channel():
    """A machine can say anything about its radio, as long as it is a number."""
    air = Air(Station(100_500_000, 80, 8_000), noise_dbfs=45)
    air.run(profile(ranges=(SMALL,)), stop_at=5)
    assert channels(air)
    for one in channels(air):
        assert c.checked(one).squelch_dbfs == 20


@pytest.mark.parametrize(("mode", "side"), [(c.ReceiveMode.USB, 1), (c.ReceiveMode.LSB, -1)])
def test_a_sideband_is_listened_to_from_its_side(mode, side):
    """What a search finds is the middle of a voice. A bookmark says where it lies."""
    voice = Station(100_000_000 + side * 1_350, -60, 2_600)
    band = {"low_hz": 99_900_000, "high_hz": 100_100_000, "mode": mode, "bandwidth_hz": 2_700}
    air = Air(voice)
    air.run(profile(ranges=(c.ScanRange(**band),)), stop_at=2)
    [found] = channels(air)
    assert (found.mode, found.bandwidth_hz) == (mode, 2_700)
    assert found.frequency_hz == pytest.approx(100_000_000, abs=200)
    known = places(100_000_000, width_hz=2_700, mode=mode)
    air = Air(voice)
    air.run(profile(M.BOOKMARKS, bookmarks=(known[0].bookmark_id,)), known=known, stop_at=2)
    [found] = channels(air)
    assert (found.mode, found.frequency_hz, found.bandwidth_hz) == (mode, 100_000_000, 2_700)


def test_the_scan_goes_on_after_the_longest_stay():
    of = profile(ranges=(SMALL,), timing=c.Timing(hold_limit_s=3))
    air = Air(ALWAYS)
    [event] = air.run(of, stop_at=40)
    # Once, because it goes on all the time and nobody wants to hear it again and again.
    assert stays(air) == [pytest.approx(3, abs=0.2)]
    assert seconds_of(event) == pytest.approx(40, abs=0.3)
    on = Station(100_500_000, -50, 0, ((1.0, 6.0), (15.0, 20.0)))
    air = Air(on)
    assert len(air.run(of, stop_at=30)) == 2
    assert stays(air) == [pytest.approx(3, abs=0.2)] * 2
    air = Air(ALWAYS)
    air.run(profile(ranges=(SMALL,), timing=c.Timing(hold_limit_s=None)), stop_at=200)
    assert stays(air)[0] > 199


def test_the_scan_stays_for_a_time_or_not_at_all():
    timing = c.Timing(resume=R.TIME, resume_after_s=5)
    air = Air(Station(100_500_000, -50, 0, ((1.0, 2.0),)))
    [event] = air.run(profile(ranges=(SMALL,), timing=timing), stop_at=20)
    assert stays(air) == [pytest.approx(5, abs=0.2)]
    assert seconds_of(event) == pytest.approx(1, abs=0.1)
    # But never longer than the longest stay, and not one spectrum longer than either.
    for resume, after_s, limit_s in ((R.TIME, 5, 2), (R.TIME, 2, 5), (R.PERSON, 5, 2)):
        air = Air(ALWAYS)
        timing = c.Timing(resume=resume, resume_after_s=after_s, hold_limit_s=limit_s)
        air.run(profile(ranges=(SMALL,), timing=timing), stop_at=20)
        [stay] = stays(air)
        assert 1.85 < stay < 2.01
    air = Air(ALWAYS)
    air.run(profile(ranges=(SMALL,), timing=PASSING), stop_at=20)
    assert stays(air) == []
    assert air.job.rounds > 150


def test_a_person_sends_the_scan_on():
    air = Air(ALWAYS)
    air.plans.append((5.0, wish(ScanAction.SKIP)))
    [_] = air.run(profile(ranges=(SMALL,)), stop_at=20)
    assert stays(air) == [pytest.approx(4.8, abs=0.3)]


@pytest.mark.parametrize(
    "next_wish",
    [
        [RadioIs(job_id=JOB, capabilities=offer())],
        [wish(ScanAction.PAUSE), wish(ScanAction.RESUME)],
        [radio("taken_by_person"), radio()],
    ],
    ids=["first word of the radio", "pause", "person"],
)
def test_the_scan_is_sent_on_although_something_else_happens_at_once(next_wish):
    air = Air(ALWAYS)
    air.plans += [(5.0, one) for one in (wish(ScanAction.SKIP), *next_wish)]
    timing = c.Timing(resume=R.PERSON, hold_limit_s=None)
    air.run(profile(ranges=(SMALL,), timing=timing), tells_offer=False, stop_at=20)
    assert stays(air) == [pytest.approx(4.8, abs=0.3)]
    assert at(air, 19).rounds > at(air, 10).rounds


def test_a_person_means_the_signal_that_they_saw():
    """Also if the scan has just been interrupted, or has gone on to another one."""
    air = Air(ALWAYS)
    seen = []
    air.plans += [
        (4.9, lambda: seen.append(air.job.event_id)),
        (5.0, RadioIs(job_id=JOB, capabilities=offer())),
        (5.0, lambda: wish(ScanAction.SKIP, event_id=seen[0])),
    ]
    timing = c.Timing(resume=R.PERSON, hold_limit_s=None)
    air.run(profile(ranges=(SMALL,), timing=timing), tells_offer=False, stop_at=20)
    assert stays(air) == [pytest.approx(4.8, abs=0.3)]
    other = Station(100_900_000, -60, 0, ((8.0, 30.0),))
    air = Air(Station(100_500_000, -50, 0, ((1.0, 30.0),)), other)
    seen.clear()
    air.plans += [
        (4.9, lambda: seen.append(air.job.event_id)),
        (5.0, wish(ScanAction.SKIP)),
        (10.0, lambda: wish(ScanAction.SKIP, event_id=seen[0])),
    ]
    air.run(profile(ranges=(SMALL,), timing=timing), stop_at=20)
    assert (at(air, 19).state, at(air, 19).position_hz) == (
        S.HOLDING,
        pytest.approx(100_900_000, abs=300),
    )


def test_what_a_person_locks_out_is_not_reported_again():
    other = Station(101_000_000, -50, 0, ((8.0, 9.0),))
    air = Air(ALWAYS, other)
    out = c.Lockout(low_hz=100_490_000, high_hz=100_510_000)
    air.plans.append((5.0, wish(ScanAction.LOCK_OUT, lockout=out)))
    events = air.run(profile(ranges=(SMALL,)), stop_at=20)
    assert [round(one.frequency_hz, -5) for one in events] == [100_500_000, 101_000_000]
    assert since_start(events[0].ended_at) == pytest.approx(5, abs=0.2)
    assert at(air, 7).state is S.MEASURING
    # If nothing is left, there is nothing to do.
    air = Air(ALWAYS)
    air.plans.append((5.0, wish(ScanAction.LOCK_OUT, lockout=c.Lockout(low_hz=0, high_hz=10**9))))
    [_] = air.run(profile(ranges=(SMALL,)))
    assert (air.job.state, air.job.reason) == (S.FAILED, "nothing_to_scan")


def test_a_long_signal_is_told_of_again_and_again():
    air = Air(ALWAYS)
    air.run(profile(ranges=(SMALL,)), stop_at=200)
    told = [since_start(one.last_heard_at) for one in air.events]
    assert len({one.event_id for one in air.events}) == 1
    assert told == [pytest.approx(want, abs=0.3) for want in (0.2, 60.2, 120.2, 180.2, 200)]


def test_priority_channels_come_in_time_whatever_else_is_there():
    known = places(145_500_000)
    of = profile(
        ranges=(LARGE,),
        priority=(c.PriorityChannel(bookmark_id=known[0].bookmark_id, every_s=2),),
        timing=c.Timing(hold_limit_s=None),
    )
    [(first, _)] = make_plan(of, known, configuration(), offer()).priority
    air = Air(ALWAYS)
    air.run(of, known=known, stop_at=30)
    visits = [when for when, job in air.jobs if job.reason == "priority" and job.state is S.TUNING]
    assert len(visits) == pytest.approx(30 / 2.4, abs=2)
    assert max(b - a for a, b in itertools.pairwise(visits)) < 3
    assert air.centres.count(first.centre_hz) == len(visits)
    # In between it goes back to the signal that it stays with.
    [event] = list(air.last_records())
    assert at(air, 29).event_id == event.event_id or at(air, 29).reason == "priority"
    assert event.heard_s > 15
    # A signal there is stayed with, too.
    air = Air(Station(145_500_000, -50, 0, ((5.0, 9.0),)))
    [event] = air.run(of, known=known, stop_at=20)
    assert event.frequency_hz == 145_500_000
    assert (at(air, 9).state, at(air, 9).reason) == (S.HOLDING, "priority")
    # Whoever sends the scan on from there sends it back to the signal it had before.
    air = Air(ALWAYS, Station(145_500_000, -50, 0, ((5.0, 30.0),)))
    air.plans.append((10.0, wish(ScanAction.SKIP)))
    heard = air.run(of, known=known, stop_at=20)
    events = {one.event_id: round(one.frequency_hz, -3) for one in heard}
    held = [(when, events[job.event_id]) for when, job in air.jobs if job.event_id]
    assert {hertz for when, hertz in held if 7.5 < when < 10} <= {145_500_000}
    assert {hertz for when, hertz in held if when > 10.5} == {100_500_000}


# --- others want the radio, and it goes away ---


@pytest.mark.parametrize("reason", ["taken_by_person", "taken_by_decoder", "disconnected"])
def test_the_scan_waits_while_the_radio_is_not_there_and_goes_on_at_its_place(reason):
    air = Air(Station(105_000_000, -50))
    air.plans += [(10.0, radio(reason)), (100.0, radio())]
    [before, after] = air.run(profile(ranges=(LARGE,), timing=PASSING), stop_at=110)
    assert (at(air, 10.1).state, at(air, 10.1).reason) == (S.ACQUIRING, reason)
    assert at(air, 99) is at(air, 10.1)
    assert air.taken == 2
    # Whoever gave it back may want it again at once.
    assert (at(air, 101.9).state, at(air, 102.2).state is S.ACQUIRING) == (S.ACQUIRING, False)
    assert at(air, 102.1).position_hz == at(air, 10.1).position_hz != 101_200_000
    assert air.job.rounds > at(air, 10).rounds
    # Nobody knows what was in between, and nothing goes on that nobody listens to.
    assert before.cut_end and since_start(before.last_heard_at) < 10
    assert before.ended_at is not None
    told = next(when for when, one in air.told if one == before)
    assert told == pytest.approx(since_start(before.last_heard_at) + 10, abs=1)
    assert after.cut_start and since_start(after.started_at) > 100
    shares = [job.heard_share for when, job in air.jobs if 100 < when < 105]
    assert min(share for share in shares if share is not None) < 0.02


def test_a_radio_that_is_lost_in_the_middle_is_waited_for_longer_and_longer():
    air = Air()
    air.refusals["take"] = [None, *["in_use"] * 7, None]
    air.refusals["tune"] = [None, "interrupted"]
    air.run(profile(ranges=(LARGE,)), stop_at=200)
    waits = [when for when, job in air.jobs if job.state is S.ACQUIRING and job.reason is not None]
    assert air.taken == 2
    assert {job.reason for _, job in air.jobs if job.state is S.ACQUIRING} == {
        None,
        "interrupted",
        "in_use",
    }
    gaps = [b - a for a, b in itertools.pairwise(waits) if b - a > 0.5]
    assert gaps == [pytest.approx(want, abs=0.1) for want in (1, 2, 4, 8, 16, 30, 30)]


def test_a_radio_that_says_nothing_is_not_measuring():
    air = Air()
    air.lost = set(range(20, 200))
    air.run(profile(ranges=(SMALL,)), stop_at=40)
    [reason, *_] = [
        job.reason for _, job in air.jobs if job.state is S.ACQUIRING and job.reason is not None
    ]
    assert reason == "no_answer"
    assert air.job.state is S.COMPLETED


def test_what_the_radio_cannot_do_ends_the_scan():
    for code in ("out_of_range", "not_offered", "not_found"):
        air = Air()
        air.refusals["tune"] = [None, code]
        air.run(profile(ranges=(LARGE,)))
        assert (air.job.state, air.job.reason) == (S.FAILED, code)
        assert not air.has
    air = Air()
    air.run(profile(ranges=(c.ScanRange(low_hz=1, high_hz=2_000_000),)))
    assert (air.job.state, air.job.reason) == (S.FAILED, "out_of_range")


def test_a_mistake_in_the_program_ends_the_scan_and_says_so(monkeypatch, caplog):
    monkeypatch.setattr(engine, "search", lambda *_: 1 / 0)
    air = Air(ALWAYS)
    air.run(profile(ranges=(SMALL,)))
    assert (air.job.state, air.job.reason, air.has) == (S.FAILED, "internal_error", False)
    assert "ZeroDivisionError" in caplog.text


def test_a_scan_that_makes_no_sense_ends_alone(monkeypatch):
    """What is told of it could not be read by anybody, and would end the connection on which
    all scans are told of."""
    monkeypatch.setattr(engine._Round, "share", lambda *_: float("nan"))
    air = Air(ALWAYS)
    air.run(profile(ranges=(SMALL,)))
    assert (air.job.state, air.job.reason, air.has) == (S.FAILED, "bad_record", False)
    assert all(c.encode(job) for _, job in air.jobs)


# --- pause ---


def test_a_pause_leaves_everything_as_it_is():
    air = Air(ALWAYS)
    air.plans += [
        (5.0, wish(ScanAction.PAUSE)),
        (6.0, wish(ScanAction.PAUSE)),
        (50.0, wish(ScanAction.RESUME)),
    ]
    air.run(profile(ranges=(LARGE,)), stop_at=90)
    assert (at(air, 5).state, at(air, 5).reason) == (S.HOLDING, "paused")
    assert at(air, 49.9) is at(air, 5)
    # The radio stays reserved.
    assert air.taken == 1
    assert [reason for _, reason in air.states()].count("paused") == 1
    assert air.job.rounds > at(air, 5).rounds


def test_somebody_takes_the_radio_during_a_pause():
    air = Air()
    air.plans += [
        (5.0, wish(ScanAction.PAUSE)),
        (10.0, radio("taken_by_person")),
        (20.0, wish(ScanAction.RESUME)),
        (30.0, radio()),
    ]
    air.run(profile(ranges=(LARGE,)), stop_at=40)
    assert (at(air, 19).state, at(air, 19).reason) == (S.HOLDING, "paused")
    assert (at(air, 29).state, at(air, 29).reason) == (S.ACQUIRING, "taken_by_person")
    assert air.job.rounds > at(air, 29).rounds


def test_after_a_restart_the_scan_goes_on_where_it_was():
    before = Air()
    of = profile(ranges=(LARGE,))
    before.run(of, stop_at=10)
    job = msgspec.structs.replace(at(before, 9.7), event_id=None)
    air = Air()
    air.run(of, job=job, stop_at=10)
    assert air.centres[0] == job.position_hz
    assert air.job.rounds > job.rounds
    # One that was paused is paused.
    paused = msgspec.structs.replace(job, state=S.HOLDING, reason="paused")
    air = Air()
    air.run(of, job=paused, stop_at=10)
    assert (air.taken, air.lines) == (0, 0)
    assert (at(air, 9).state, at(air, 9).reason) == (S.HOLDING, "paused")


@pytest.mark.parametrize("moment", [n / 23 for n in range(0, 60, 3)])
def test_a_scan_can_be_stopped_and_paused_at_any_moment(moment):
    air = Air(ALWAYS, Station(100_000_000 + 600_000, -50, 0, ((0.4, 0.8),)))
    air.plans += [
        (moment, wish(ScanAction.PAUSE)),
        (moment + 0.01, wish(ScanAction.RESUME)),
        (moment + 0.3, radio("taken_by_person")),
        (moment + 0.31, wish(ScanAction.SKIP)),
        (moment + 0.4, radio()),
    ]
    air.run(profile(ranges=(LARGE,)), stop_at=moment + 3)
    assert (air.job.state, air.job.reason) == (S.COMPLETED, "stopped")
    assert all(one.ended_at for one in air.last_records())


def test_the_first_word_of_the_radio_makes_a_plan():
    """Before the radio has been open for the first time nobody knows what it offers."""
    air = Air()
    narrow = offer(frequency=(c.FrequencyRange(low_hz=100_800_000, high_hz=200_000_000),))
    air.plans.append((3.0, RadioIs(job_id=JOB, capabilities=narrow)))
    air.run(profile(ranges=(LARGE,)), tells_offer=False, stop_at=10)
    assert min(air.centres) < 100_800_000 or air.job.windows == 4
    later = [job.position_hz for when, job in air.jobs if when > 3.2 and job.state is S.TUNING]
    assert min(later) >= 100_800_000


def test_more_signals_than_anybody_reads_are_not_followed(monkeypatch):
    monkeypatch.setattr(engine, "_MOST_SIGNALS", 5)
    many = [Station(100_000_000 + 100_000 * n, -50) for n in range(1, 12)]
    events = Air(*many).run(profile(ranges=(SMALL,), timing=PASSING), stop_at=3)
    assert len(events) == 5


def test_overload_and_simulation_are_passed_on():
    class Loud(Air):
        def _frame(self, number, seconds):
            frame = super()._frame(number, seconds)
            flags = c.Flag.OVERLOAD | c.Flag.SIMULATED
            stamp = dataclasses.replace(frame.stamp, flags=flags)
            return dataclasses.replace(frame, stamp=stamp)

    [event] = Loud(ALWAYS).run(profile(ranges=(SMALL,), timing=PASSING), stop_at=3)
    assert event.overload
    assert event.simulated
    assert event.started_at.timestamp() >= START_US / 1e6


# --- one signal ---

BAR = Bar(opens=80, closes=60, valley=6, noise_dbfs=-100.0)


def a_line(number, dbfs, *, centre=100_000_000, wide=9, seconds=0.1):
    """A spectrum with one signal at its 500th point, so loud and so many points wide."""
    levels = bytearray([40] * 1024)
    half = wide // 2
    for place in range(500 - half, 500 + half + 1):
        levels[place] = round((dbfs + 120) / 0.5)
    return Line(
        c.SpectrumFrame(
            stamp=c.Stamp(
                subscription=1,
                sequence=number,
                time_us=START_US + round(number * seconds * 1e6),
                frequency_hz=centre,
                run=1,
                revision=1,
                interval_us=round(seconds * 1e6),
            ),
            span_hz=1_024_000,
            floor_dbfs=-120.0,
            step_db=0.5,
            noise_dbfs=-100.0,
            point_width_hz=1_000.0,
            levels=bytes(levels),
        )
    )


def signal_of(*lines, cut_start=False):
    """A signal that was heard in these lines, and is over."""
    place = News(
        99_970_000, 100_005_000, (99_980_000, 99_990_000), c.ReceiveMode.NFM, width_hz=35_000
    )
    one = Signal(lines[0], BAR, place, 0.0)
    one.cut_start = cut_start
    for line in lines[1:]:
        one.add(line, BAR, 0.0)
    one.over = True
    return one


def times(signal):
    event = signal.record(a_job(profile(ranges=(SMALL,))))
    return since_start(event.started_at), since_start(event.last_heard_at)


def test_a_line_that_a_signal_does_not_fill_says_when_it_began_and_ended():
    """It is as much weaker there as it was shorter."""
    half = -63.0103
    assert times(signal_of(a_line(0, -60), a_line(1, -60))) == (0.0, pytest.approx(0.2))
    begun = signal_of(a_line(0, half), a_line(1, -60), a_line(2, -60), a_line(3, half))
    assert times(begun) == (pytest.approx(0.05, abs=0.001), pytest.approx(0.35, abs=0.001))
    # One that becomes weaker did not begin before its first line.
    weaker = signal_of(a_line(0, -60), a_line(1, half), a_line(2, half), a_line(3, -60))
    assert times(weaker) == (0.0, pytest.approx(0.4))
    # What lies far apart says nothing about the ends.
    apart = signal_of(a_line(0, half), a_line(7, -60), a_line(20, half))
    assert times(apart) == (0.0, pytest.approx(2.1))
    # And nobody knows how long one was there that was heard in the middle.
    cut = signal_of(a_line(0, half), a_line(1, -60), a_line(2, -60), cut_start=True)
    assert times(cut) == (0.0, pytest.approx(0.3))
    cut = signal_of(a_line(0, -60), a_line(1, half))
    cut.cut_end = True
    assert times(cut) == (0.0, pytest.approx(0.2))


def test_a_signal_that_is_heard_again_was_not_cut():
    one = signal_of(a_line(0, -60), a_line(1, -60))
    one.cut_end = True
    one.add(a_line(5, -60), BAR, 0.0)
    assert not one.record(a_job(profile(ranges=(SMALL,)))).cut_end


def test_a_signal_has_a_highest_and_a_mean_level():
    event = signal_of(a_line(0, -50), a_line(1, -60), a_line(2, -60)).record(
        a_job(profile(ranges=(SMALL,)))
    )
    beside = 10 * math.log10(9)
    assert event.peak_dbfs == pytest.approx(-50 + beside, abs=0.01)
    assert event.mean_dbfs == pytest.approx(10 * math.log10(1.2e-5 / 3) + beside, abs=0.01)


def test_a_signal_is_as_wide_as_where_it_was_heard_longest():
    """In another tuning it lies in other points, and a short look there says less."""
    long = [a_line(number, -60) for number in range(5)]
    short = a_line(7, -60, centre=100_000_300, wide=21)
    assert signal_of(*long, short).record(a_job(profile(ranges=(SMALL,)))).bandwidth_hz == 9_000
    assert signal_of(short, *long).record(a_job(profile(ranges=(SMALL,)))).bandwidth_hz == 9_000
    assert (
        signal_of(*long[:1], short).record(a_job(profile(ranges=(SMALL,)))).bandwidth_hz == 21_000
    )


# --- details of the way ---


def test_whoever_sends_the_scan_on_means_the_signal_it_stays_with():
    """And not one that it had to leave because somebody took the radio."""
    air = Air(Station(100_500_000, -60, 8_000))
    air.plans = [
        (3.0, radio("taken_by_person")),
        (4.0, wish(ScanAction.SKIP)),
        (5.0, radio()),
        (9.0, wish(ScanAction.SKIP)),
    ]
    air.run(profile(ranges=(SMALL,)), stop_at=12)
    assert at(air, 2).state is S.HOLDING
    assert at(air, 8.9).state is S.HOLDING
    assert at(air, 9.5).state is S.MEASURING


def test_after_a_success_the_next_trouble_is_tried_again_soon():
    air = Air()
    air.refusals["take"] = ["unavailable"] * 4
    air.refusals["tune"] = [None, "unavailable"]
    air.run(profile(ranges=(LARGE,)), stop_at=40)
    begins = [when for when, job in air.jobs if job.state is S.TUNING]
    # Four attempts with 1, 2, 4 and 8 seconds between them, and after that one of 1 again.
    assert begins[0] == pytest.approx(15, abs=0.2)
    troubled = next(when for when, job in air.jobs if job.reason == "unavailable" and when > 15.1)
    again = next(when for when in begins if when > troubled)
    assert again - troubled == pytest.approx(1.0, abs=0.1)


def test_a_spectrum_from_before_the_radio_was_tuned_counts_for_nothing():
    """It can still be on its way when the answer of the radio has come."""
    air = Air()

    def late():
        air.stations.append(Station(100_500_000, -30, 8_000))
        frame = air._frame(0, 1 / air.view.frames_per_s)
        air.stations.clear()
        return msgspec.structs.replace(
            frame, stamp=msgspec.structs.replace(frame.stamp, revision=frame.stamp.revision - 1)
        )

    air.plans = [(moment, late) for moment in (2.0, 3.0, 4.0)]
    assert air.run(profile(ranges=(SMALL,)), stop_at=6) == []


def test_a_place_is_listened_to_longer_where_samples_are_lost_but_not_for_ever():
    timing = c.Timing(measure_s=0.3, resume=R.TIME, resume_after_s=0)

    def lines(holed):
        air = Air()
        air.holed = holed
        air.run(profile(ranges=(LARGE,), timing=timing), stop_at=30)
        assert air.job.rounds > 2
        return air.lines / len(air.centres), make_plan(
            profile(ranges=(LARGE,), timing=timing), (), configuration(), offer()
        ).lines

    given, wanted = lines(set())
    assert given == pytest.approx(wanted, abs=0.1)
    given, wanted = lines({1})
    assert given == pytest.approx(wanted + 1, abs=0.1)
    given, wanted = lines(set(range(10_000)))
    assert given == pytest.approx(3 * wanted, abs=0.3)


def test_a_signal_at_the_middle_of_the_radio_is_heard_from_aside_from_then_on():
    of = profile(ranges=(SMALL,), timing=PASSING)
    [look] = make_plan(of, (), configuration(), offer()).looks
    air = Air(Station(look.centre_hz, -50, 0))
    [event] = air.run(of, stop_at=20)
    assert event.frequency_hz == pytest.approx(look.centre_hz, abs=600)
    assert len(air.centres) == 2, "tuned to its middle once, and then aside for good"
    assert not event.cut_end or since_start(event.last_heard_at) == pytest.approx(20, abs=0.2)


def test_a_signal_at_each_of_the_two_middles_is_followed_from_the_other_one():
    of = profile(ranges=(SMALL,), timing=PASSING)
    [look] = make_plan(of, (), configuration(), offer()).looks
    both = [Station(look.centre_hz + aside, -50) for aside in (0, RATE // 16)]
    events = Air(*both).run(of, stop_at=150)
    assert len(events) == 2
    for event in events:
        assert since_start(event.last_heard_at) == pytest.approx(150, abs=1)
        assert event.heard_s > 40


@pytest.mark.parametrize("end", [4.0, 5.0, 6.0, 6.75])
def test_what_the_radio_makes_itself_does_not_keep_a_signal_alive(end):
    """The band of the signal reaches over the middle of the radio."""
    of = profile(ranges=(SMALL,), timing=PASSING)
    [look] = make_plan(of, (), configuration(), offer()).looks
    voice = Station(look.centre_hz + 5_000, -40, 9_000, ((3.0, end),))
    air = Air(voice, own_dbfs=-65)
    events = [e for e in air.run(of, stop_at=20) if e.bandwidth_hz > 4_000]
    assert len(events) == 1
    assert since_start(events[0].last_heard_at) == pytest.approx(end, abs=0.3)


def test_the_time_with_a_signal_begins_anew_when_the_scan_comes_back_to_it():
    timing = c.Timing(resume=R.TIME, resume_after_s=3)
    air = Air(Station(100_500_000, -60, 8_000, ((1.0, 30.0),)))
    air.plans = [(3.0, wish(ScanAction.PAUSE)), (3.5, wish(ScanAction.RESUME))]
    air.run(profile(ranges=(SMALL,), timing=timing), stop_at=12)
    assert at(air, 6.3).state is S.HOLDING
    assert at(air, 7.0).state is S.MEASURING


def test_signals_that_began_together_share_the_time():
    """They are followed at the same time, so three seconds are enough for both."""
    timing = c.Timing(resume=R.TIME, resume_after_s=3)
    on = ((1.0, 30.0),)
    air = Air(Station(100_500_000, -60, 8_000, on), Station(100_900_000, -66, 8_000, on))
    air.run(profile(ranges=(SMALL,), timing=timing), stop_at=12)
    held = {job.event_id for _, job in air.jobs if job.state is S.HOLDING}
    assert len(held) == 2
    assert at(air, 4.6).state is S.MEASURING


def test_the_scan_stays_only_with_what_is_there_now():
    timing = c.Timing(resume=R.TIME, resume_after_s=1)
    first = Station(100_500_000, -50, 8_000, ((1.0, 5.0),))
    second = Station(100_900_000, -60, 8_000, ((1.0, 1.7),))
    air = Air(first, second)
    events = air.run(profile(ranges=(SMALL,), timing=timing), stop_at=8)
    [gone] = [one for one in events if one.frequency_hz > 100_800_000]
    assert {job.event_id for _, job in air.jobs if job.state is S.HOLDING}.isdisjoint(
        {gone.event_id}
    )


# --- the edges of what is judged ---


@pytest.mark.parametrize("beside_hz", [-1_500, -300, 0, 300, 1_500])
def test_a_signal_at_the_edge_of_a_range_is_followed_like_any_other(beside_hz):
    """Its middle may lie a little outside, and is not measured the same each time."""
    air = Air(Station(101_500_000 + beside_hz, -50, 0, ((1.0, 5.0),)))
    [event] = air.run(profile(ranges=(SMALL,)), stop_at=30)
    assert (since_start(event.started_at), since_start(event.last_heard_at)) == (
        pytest.approx(1.0, abs=0.15),
        pytest.approx(5.0, abs=0.15),
    )
    told = next(when for when, one in air.told if one.ended_at)
    assert told < 8
    assert at(air, 4.5).event_id == event.event_id


def test_what_begins_outside_of_a_range_is_not_reported():
    outside = Station(101_503_000, -50)
    assert Air(outside).run(profile(ranges=(SMALL,)), stop_at=5) == []


def test_a_lockout_silences_what_it_reaches_into():
    """For a channel that is all of its width, and for what a search has found its inner half."""
    known = places(100_000_000, 100_100_000)
    channels = profile(M.BOOKMARKS, bookmarks=tuple(one.bookmark_id for one in known))
    anywhere = profile(ranges=(c.ScanRange(low_hz=99_900_000, high_hz=100_100_000),))
    for of, low, high, silenced in (
        (channels, 100_005_000, 100_010_000, True),
        (channels, 100_006_500, 100_010_000, False),
        (anywhere, 100_002_000, 100_010_000, True),
        (anywhere, 100_004_500, 100_010_000, False),
    ):
        air = Air(Station(100_000_000, -50))
        out = c.Lockout(low_hz=low, high_hz=high)
        air.plans.append((3.0, wish(ScanAction.LOCK_OUT, lockout=out)))
        events = air.run(of, known=known, stop_at=20)
        assert (at(air, 19.9).event_id is None) == silenced, (low, high)
        assert len(events) == 1


# --- how much was heard ---


def test_a_visit_to_a_priority_channel_is_not_the_scan():
    """However long the scan stays there, that much of the band it did not hear."""
    known = places(145_500_000)
    first = c.PriorityChannel(bookmark_id=known[0].bookmark_id, every_s=1)
    long = Station(145_500_000, -50, 0, ((2.0, 40.0),))
    air = Air(long)
    timing = c.Timing(hold_limit_s=20)
    air.run(profile(ranges=(SMALL,), priority=(first,), timing=timing), known=known, stop_at=60)
    shares = [job.heard_share for _, job in air.jobs if job.heard_share is not None]
    # In one round it was away for 20 seconds, and heard one line or two.
    assert min(shares) < 0.02
    # What it hears there is no part of what it should hear, however small that is.
    known = places(100_000_000, 145_500_000)
    first = c.PriorityChannel(bookmark_id=known[1].bookmark_id, every_s=1)
    of = profile(M.BOOKMARKS, bookmarks=(known[0].bookmark_id,), priority=(first,), timing=PASSING)
    air = Air()
    air.run(of, known=known, stop_at=20)
    shares = {round(job.heard_share, 1) for _, job in air.jobs if job.heard_share is not None}
    # A tenth of a second here and as much there, and twice about 0.09 on the way.
    assert shares == {1.0, 0.3}


def test_a_channel_that_is_wider_than_what_can_be_judged_is_not_heard_whole():
    known = places(100_000_000, width_hz=3_000_000)
    of = profile(M.BOOKMARKS, bookmarks=(known[0].bookmark_id,), timing=PASSING)
    air = Air()
    air.run(of, known=known, stop_at=5)
    assert air.job.heard_share == pytest.approx(0.8 * RATE / 3_000_000, abs=0.01)
    whole = places(100_000_000, width_hz=1_900_000)
    of = profile(M.BOOKMARKS, bookmarks=(whole[0].bookmark_id,), timing=PASSING)
    air = Air()
    air.run(of, known=whole, stop_at=5)
    assert air.job.heard_share == 1.0


# --- how long it stays, once more ---


def test_a_stay_until_the_first_silence_ends_with_the_signal():
    known = places(145_500_000)
    first = c.PriorityChannel(bookmark_id=known[0].bookmark_id, every_s=2)
    timing = c.Timing(resume=R.SILENCE, resume_after_s=0, hold_limit_s=None)
    air = Air(Station(100_500_000, -50, 0, ((1.0, 9.0),)))
    of = profile(ranges=(SMALL,), priority=(first,), timing=timing)
    [event] = air.run(of, known=known, stop_at=20)
    assert seconds_of(event) == pytest.approx(8.0, abs=0.2)
    assert at(air, 9.5).state is not S.HOLDING
    visits = [when for when, job in air.jobs if job.reason == "priority" and job.state is S.TUNING]
    assert max(b - a for a, b in itertools.pairwise(visits)) < 3
    # And its limit holds, too.
    air = Air(ALWAYS)
    timing = c.Timing(resume=R.SILENCE, resume_after_s=0, hold_limit_s=3)
    air.run(profile(ranges=(SMALL,), timing=timing), stop_at=20)
    assert stays(air) == [pytest.approx(3, abs=0.2)]


def test_a_priority_channel_can_be_where_the_scan_stays_already():
    # The channel itself.
    known = places(100_500_000)
    first = c.PriorityChannel(bookmark_id=known[0].bookmark_id, every_s=1)
    of = profile(
        M.BOOKMARKS,
        bookmarks=(known[0].bookmark_id,),
        priority=(first,),
        timing=c.Timing(hold_limit_s=None),
    )
    air = Air(Station(100_500_000, -50, 0, ((1.0, 30.0),)))
    [event] = air.run(of, known=known, stop_at=20)
    assert stays(air) == [pytest.approx(19, abs=0.3)]
    assert event.heard_s == pytest.approx(19, abs=0.3)
    # And another one that is heard in the same tuning.
    [look] = make_plan(profile(ranges=(SMALL,)), (), configuration(), offer()).looks
    beside = places(look.centre_hz + RATE // 32 + 6_250)
    first = c.PriorityChannel(bookmark_id=beside[0].bookmark_id, every_s=1)
    of = profile(ranges=(SMALL,), priority=(first,), timing=c.Timing(hold_limit_s=None))
    [(there, _)] = make_plan(of, beside, configuration(), offer()).priority
    assert there.centre_hz == look.centre_hz
    air = Air(ALWAYS, Station(beside[0].frequency_hz, -50, 0, ((5.0, 7.0),)))
    air.run(of, known=beside, stop_at=20)
    assert (air.job.state, air.job.reason) == (S.COMPLETED, "stopped")
    assert at(air, 6.5).position_hz == pytest.approx(beside[0].frequency_hz, abs=300)
    assert round(at(air, 15).position_hz, -5) == 100_500_000
    assert len(air.centres) == 1
    # What began in the band while only that channel was judged can have begun earlier.
    halves = (
        c.ScanRange(low_hz=100_000_000, high_hz=100_700_000),
        c.ScanRange(low_hz=100_900_000, high_hz=101_500_000),
    )
    air = Air(
        Station(beside[0].frequency_hz, -50, 0, ((5.0, 9.0),)),
        Station(100_500_000, -50, 0, ((7.0, 20.0),)),
    )
    events = air.run(profile(ranges=halves, priority=(first,)), known=beside, stop_at=20)
    assert len(air.centres) == 1
    [late] = [one for one in events if one.frequency_hz == pytest.approx(100_500_000, abs=600)]
    assert since_start(late.started_at) > 9
    assert late.cut_start


# --- what nobody listens to does not go on ---


def test_a_signal_is_over_when_nobody_has_listened_to_it_for_a_minute():
    """Whether it goes on, nobody knows."""
    other = Station(106_000_000, -50, 0, ((3.5, 1e9),))
    air = Air(ALWAYS, other)
    air.plans.append((3.0, wish(ScanAction.SKIP)))
    timing = c.Timing(resume=R.PERSON, hold_limit_s=None)
    air.run(profile(ranges=(LARGE,), timing=timing), stop_at=200)
    first = [(when, one) for when, one in air.told if one.frequency_hz < 101_000_000]
    when, last = first[-1]
    assert last.cut_end
    assert last.ended_at == last.last_heard_at
    assert when == pytest.approx(since_start(last.last_heard_at) + 60, abs=0.5)
    # In a scan that comes back in time it is one all the while.
    air = Air(ALWAYS)
    [event] = air.run(profile(ranges=(LARGE,), timing=PASSING), stop_at=200)
    assert seconds_of(event) > 190


def test_a_round_that_takes_long_does_not_end_signals():
    """They get the time of two rounds."""
    wide = c.ScanRange(low_hz=100_000_000, high_hz=400_000_000)
    timing = c.Timing(measure_s=0.6, resume=R.TIME, resume_after_s=0)
    of = profile(ranges=(wide,), timing=timing)
    air = Air(ALWAYS)
    [event] = air.run(of, stop_at=400)
    assert air.job.round_s > 90
    assert seconds_of(event) > 250


def test_a_signal_is_over_soon_after_a_pause_has_begun():
    air = Air(ALWAYS)
    air.plans += [(5.0, wish(ScanAction.PAUSE)), (50.0, wish(ScanAction.RESUME))]
    before, after = air.run(profile(ranges=(SMALL,)), stop_at=60)
    assert before.cut_end and since_start(before.ended_at) == pytest.approx(5, abs=0.2)
    assert after.cut_start and since_start(after.started_at) == pytest.approx(50, abs=0.3)
    assert next(when for when, one in air.told if one == before) == pytest.approx(15, abs=0.2)
    assert at(air, 49) is at(air, 5)
    # A short one leaves it as it is.
    air = Air(ALWAYS)
    air.plans += [(5.0, wish(ScanAction.PAUSE)), (12.0, wish(ScanAction.RESUME))]
    [event] = air.run(profile(ranges=(SMALL,)), stop_at=20)
    assert seconds_of(event) > 19


# --- channels that overlap ---


@pytest.mark.parametrize(
    ("hz", "nearest"),
    [(100_500_000, 100_500_000), (100_501_900, 100_500_000), (100_503_200, 100_505_000)],
)
@pytest.mark.parametrize("width_hz", [0, 8_000])
def test_a_station_in_channels_that_overlap_is_reported_once(hz, nearest, width_hz):
    of = c.ScanRange(low_hz=100_400_000, high_hz=100_600_000, step_hz=5_000)
    air = Air(Station(hz, -50, width_hz, ((1.0, 3.0), (6.0, 8.0))))
    events = air.run(profile(M.RANGE, ranges=(of,)), stop_at=15)
    assert [one.frequency_hz for one in events] == [nearest, nearest]
    assert [seconds_of(one) for one in events] == [pytest.approx(2, abs=0.2)] * 2


def test_two_stations_in_channels_that_overlap_are_two():
    of = c.ScanRange(low_hz=100_400_000, high_hz=100_600_000, step_hz=6_250)
    both = [Station(100_500_000 + n * 12_500, -50 - 3 * n, 8_000, ((1.0, 5.0),)) for n in (0, 1)]
    events = Air(*both).run(profile(M.RANGE, ranges=(of,), timing=PASSING), stop_at=8)
    assert sorted(one.frequency_hz for one in events) == [100_500_000, 100_512_500]


def test_a_station_wider_than_the_channels_that_overlap_is_reported_once():
    of = c.ScanRange(low_hz=100_400_000, high_hz=100_600_000, step_hz=5_000)
    air = Air(Station(100_500_000, -40, 60_000, ((1.0, 5.0),)))
    [event] = air.run(profile(M.RANGE, ranges=(of,), timing=PASSING), stop_at=8)
    assert event.frequency_hz == pytest.approx(100_500_000, abs=5_000)
    # One that is a little wider than its channel is not in the ones beside it.
    apart = c.ScanRange(low_hz=100_400_000, high_hz=100_600_000, step_hz=12_500)
    air = Air(Station(100_500_000, -40, 15_000, ((1.0, 5.0),)))
    [event] = air.run(profile(M.RANGE, ranges=(apart,), timing=PASSING), stop_at=8)
    assert event.frequency_hz == 100_500_000


def test_the_loudest_part_of_a_station_can_be_beside_its_channel():
    """It is in the channel all the same, and not in the one that this part lies in."""
    of = c.ScanRange(low_hz=100_400_000, high_hz=100_600_000, step_hz=12_500)
    on = ((1.0, 5.0),)
    both = [Station(100_500_500, -50, 12_000, on), Station(100_507_200, -60, 0, on)]
    [event] = Air(*both).run(profile(M.RANGE, ranges=(of,), timing=PASSING), stop_at=8)
    assert event.frequency_hz == 100_500_000


def test_a_station_that_drifts_stays_in_the_channel_where_it_was_found():
    of = c.ScanRange(low_hz=100_000_000, high_hz=100_100_000, step_hz=12_500, bandwidth_hz=25_000)
    border = 100_050_000 + 6_250
    drifting = [
        Station(border + 600, -50, 8_000, ((1.0, 3.0),)),
        Station(border - 600, -50, 8_000, ((3.0, 6.0),)),
    ]
    [event] = Air(*drifting).run(profile(M.RANGE, ranges=(of,), timing=PASSING), stop_at=10)
    assert event.frequency_hz == 100_062_500
    assert seconds_of(event) == pytest.approx(5, abs=0.2)


def test_a_station_begins_while_another_one_goes_on():
    of = c.ScanRange(low_hz=100_000_000, high_hz=100_100_000, step_hz=6_250)
    both = [
        Station(100_025_000, -50, 8_000, ((1.0, 6.0),)),
        Station(100_050_000, -50, 8_000, ((3.0, 8.0),)),
    ]
    events = Air(*both).run(profile(M.RANGE, ranges=(of,), timing=PASSING), stop_at=12)
    assert [(one.frequency_hz, round(seconds_of(one))) for one in events] == [
        (100_025_000, 5),
        (100_050_000, 5),
    ]


def test_a_station_that_has_just_ended_does_not_hide_the_next_one():
    """That one is so far beside the channel of the first that too little of it is heard
    there."""
    of = c.ScanRange(low_hz=100_000_000, high_hz=100_100_000, step_hz=12_500, bandwidth_hz=25_000)
    fixed = c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=-61, hysteresis_db=0)
    both = [
        Station(100_054_000, -50, 0, ((1.0, 2.0),)),
        Station(100_038_800, -60, 8_000, ((2.3, 6.0),)),
    ]
    scan = profile(M.RANGE, ranges=(of,), detection=fixed, timing=PASSING)
    first, second = Air(*both).run(scan, stop_at=10)
    assert (first.frequency_hz, second.frequency_hz) == (100_050_000, 100_037_500)
    assert since_start(second.started_at) == pytest.approx(2.3, abs=0.15)


def test_a_nearer_channel_that_does_not_hear_a_station_does_not_get_it():
    wide, narrow = places(100_000_000, width_hz=25_000), places(100_004_000, width_hz=2_000)
    known = (*wide, *narrow)
    of = profile(M.BOOKMARKS, bookmarks=tuple(one.bookmark_id for one in known), timing=PASSING)
    air = Air(Station(100_007_000, -50, 2_000, ((1.0, 5.0),)))
    [event] = air.run(of, known=known, stop_at=8)
    assert event.frequency_hz == 100_000_000


def test_two_stations_side_by_side_without_a_gap_are_reported_in_both_channels():
    of = c.ScanRange(low_hz=100_000_000, high_hz=100_100_000, step_hz=12_500)
    both = [Station(100_050_000 + n * 12_500, -50, 12_500, ((1.0, 5.0),)) for n in (0, 1)]
    events = Air(*both).run(profile(M.RANGE, ranges=(of,), timing=PASSING), stop_at=8)
    assert sorted(one.frequency_hz for one in events) == [100_050_000, 100_062_500]


@pytest.mark.parametrize(("mode", "side"), [(c.ReceiveMode.USB, 1), (c.ReceiveMode.LSB, -1)])
def test_a_sideband_is_heard_beside_its_frequency(mode, side):
    known = places(100_000_000, width_hz=2_700, mode=mode)
    of = profile(M.BOOKMARKS, bookmarks=(known[0].bookmark_id,), timing=PASSING)
    voice, other = (
        Station(100_000_000 + way * side * 1_500, -50, 2_000, on)
        for way, on in ((1, ((1.0, 4.0),)), (-1, ((6.0, 9.0),)))
    )
    [event] = Air(voice, other).run(of, known=known, stop_at=12)
    assert event.frequency_hz == 100_000_000
    assert since_start(event.started_at) == pytest.approx(1.0, abs=0.15)
    assert since_start(event.last_heard_at) == pytest.approx(4.0, abs=0.15)


def test_a_station_between_two_tunings_is_reported_once():
    of = c.ScanRange(low_hz=100_000_000, high_hz=104_000_000, step_hz=5_000)
    scan = profile(M.RANGE, ranges=(of,), timing=PASSING)
    first, second, *_ = make_plan(scan, (), configuration(), offer()).looks
    assert first.high_hz > second.low_hz
    for hz in range(second.low_hz - 5_000, first.high_hz + 5_000, 2_500):
        events = Air(Station(hz, -50, 6_000, ((1.0, 6.0),))).run(scan, stop_at=10)
        assert [one.frequency_hz for one in events] == [pytest.approx(hz, abs=6_250)], hz


# --- levels ---


@pytest.mark.parametrize("width_hz", [0, 8_000])
def test_a_fixed_level_is_that_of_the_whole_signal(width_hz):
    """It is the one that is told of the signal, however fine the spectrum is."""
    of = c.ScanRange(low_hz=100_000_000, high_hz=101_000_000, step_hz=None if width_hz else 12_500)
    mode = M.ACTIVITY if width_hz else M.RANGE

    def found(level, **more):
        detection = c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=level, **more)
        air = Air(Station(100_500_000, -60, width_hz, ((1.0, 4.0),)))
        return air.run(profile(mode, ranges=(of,), detection=detection), stop_at=8)

    assert found(-58.5) == []
    [event] = found(-61.5)
    assert event.peak_dbfs == pytest.approx(-60, abs=1)
    assert seconds_of(event) == pytest.approx(3, abs=0.25)


def test_a_signal_under_a_fixed_level_ends_as_far_below_as_the_profile_says():
    class Falling(Air):
        def _heard(self, centre, begin, seconds):
            for one, level in super()._heard(centre, begin, seconds):
                yield one, level * 10 ** (-max(0.0, begin - 2) / 10)

    fixed = c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=-61, hysteresis_db=6)
    of = profile(ranges=(SMALL,), detection=fixed, timing=PASSING)
    [event] = Falling(Station(100_500_000, -60, 0, ((1.0, 30.0),))).run(of, stop_at=30)
    # One decibel less each second, from -60 at 2 to -67 at 9.
    assert since_start(event.last_heard_at) == pytest.approx(9, abs=0.6)


def test_noise_does_not_keep_a_signal_alive_that_is_over():
    """Even if the profile lets it fall far below where it began."""
    timing = c.Timing(resume_after_s=5, hold_limit_s=None)
    of = profile(
        ranges=(c.ScanRange(low_hz=100_000_000, high_hz=101_500_000, bandwidth_hz=200_000),),
        detection=c.Detection(above_noise_db=12, hysteresis_db=40),
        timing=timing,
    )
    for seed in range(10):
        air = Air(Station(100_500_000, -50, 150_000, ((1.0, 3.0),)), seed=seed)
        [event] = air.run(of, stop_at=30)
        assert since_start(event.last_heard_at) == pytest.approx(3.0, abs=0.3), seed
    # The longer the silence that is waited for, and the more points a signal has, the more
    # chances there are in the noise.
    long = c.Timing(resume_after_s=60, hold_limit_s=None)
    fine = c.Detection(above_noise_db=12, hysteresis_db=40, narrowest_hz=1_000)
    air = Air(Station(100_500_000, -50, 150_000, ((1.0, 3.0),)))
    [event] = air.run(msgspec.structs.replace(of, detection=fine, timing=long), stop_at=100)
    assert since_start(event.last_heard_at) == pytest.approx(3.0, abs=0.3)


# --- the clock of the machine with the radio ---


@pytest.mark.parametrize("jump_s", [-3_600, 3_600])
def test_somebody_sets_the_clock(jump_s):
    timing = c.Timing(hold_limit_s=10)
    air = Air(ALWAYS)

    def jump():
        air.ahead_s = jump_s

    air.plans.append((5.0, jump))
    before, after = air.run(profile(ranges=(SMALL,), timing=timing), stop_at=40)
    assert before.cut_end and since_start(before.ended_at) == pytest.approx(5, abs=0.2)
    assert since_start(after.started_at) == pytest.approx(jump_s + 5, abs=0.3)
    assert after.cut_start
    # The scan stays with each of the two as long as it should, by its own clock.
    assert sum(stays(air)) == pytest.approx(15, abs=0.5)
    assert at(air, 20).state is S.MEASURING
    assert air.job.rounds > 50
    shares = [job.heard_share for when, job in air.jobs if when < 20 and job.heard_share]
    assert min(shares) < 1


def test_the_noise_is_still_known_after_the_clock_was_set_back():
    """Where one signal can fill all that the radio hears, what is taken for noise depends
    on how much time has passed."""
    band = c.ScanRange(low_hz=100_000_000, high_hz=100_012_000)
    air = Air(Station(100_006_250, -50, 13_000, ((3.0, 9.0),)), rate=15_600)
    air.plans.append((5.0, lambda: setattr(air, "ahead_s", -3_600)))
    of = profile(ranges=(band,), detection=c.Detection(noise_time_s=60), timing=PASSING)
    events = air.run(of, stop_at=60)
    assert air.job.reason == "stopped"
    assert [since_start(one.last_heard_at) for one in events] == [
        pytest.approx(5.0, abs=0.4),
        pytest.approx(9.0 - 3_600, abs=0.4),
    ]
