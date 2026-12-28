"""The states of a scan, the places it goes to, and what it takes for a signal."""

from __future__ import annotations

import itertools

import numpy as np
import pytest
from air import RATE, configuration, offer, places, profile

import cookie_jar_sdr.contracts as c
from cookie_jar_sdr.contracts import ScanState as S
from cookie_jar_sdr.contracts.scanning import MOST_CHANNELS, REASONS
from cookie_jar_sdr.hardware import esp32
from cookie_jar_sdr.scanner.detect import (
    Bar,
    Found,
    Line,
    NoiseFloor,
    bar,
    is_trace,
    loudest_of,
    search,
    share_of,
    spread_db,
)
from cookie_jar_sdr.scanner.machine import Impossible, can_follow, step
from cookie_jar_sdr.scanner.plan import ASIDE, USABLE, Channel, aside_hz, make_plan

M = c.ScanMode

# --- states ---

#: Written by hand, so that a change of the program has to be meant.
FOLLOWS = {
    S.IDLE: {S.LOADING, S.COMPLETED, S.FAILED},
    S.LOADING: {S.ACQUIRING, S.HOLDING, S.COMPLETED, S.FAILED},
    S.ACQUIRING: {S.TUNING, S.HOLDING, S.COMPLETED, S.FAILED},
    S.TUNING: {S.SETTLING, S.ACQUIRING, S.HOLDING, S.COMPLETED, S.FAILED},
    S.SETTLING: {S.MEASURING, S.TUNING, S.ACQUIRING, S.HOLDING, S.COMPLETED, S.FAILED},
    S.MEASURING: {S.DETECTED, S.TUNING, S.ACQUIRING, S.HOLDING, S.COMPLETED, S.FAILED},
    S.DETECTED: {S.HOLDING, S.RESUMING, S.ACQUIRING, S.COMPLETED, S.FAILED},
    S.HOLDING: {S.RESUMING, S.TUNING, S.ACQUIRING, S.COMPLETED, S.FAILED},
    S.RESUMING: {
        *(S.TUNING, S.MEASURING, S.DETECTED, S.HOLDING, S.ACQUIRING),
        *(S.COMPLETED, S.FAILED),
    },
    S.COMPLETED: set(),
    S.FAILED: set(),
}


@pytest.mark.parametrize(("before", "after"), [*itertools.product(S, S)])
def test_a_state_follows_another_only_as_written_down(before, after):
    allowed = after in FOLLOWS[before] or (before is after and not before.ended)
    assert can_follow(before, after) is allowed
    if allowed:
        assert step(before, after) is after
    else:
        with pytest.raises(Impossible, match=f"{after} after {before}"):
            step(before, after)


def test_every_state_can_be_reached_and_left():
    reached = {S.IDLE}
    while more := {b for a in reached for b in S if can_follow(a, b)} - reached:
        reached |= more
    assert reached == set(S)
    assert {s for s in S if not FOLLOWS[s]} == {S.COMPLETED, S.FAILED}


def test_reasons_are_no_error_codes():
    assert not set(REASONS) & set(c.ERROR_CODES)
    assert all(text.endswith(".") for text in REASONS.values())


# --- the plan ---


def a_range(low_mhz, high_mhz, step_hz=None, **more):
    return c.ScanRange(
        low_hz=round(low_mhz * 1e6), high_hz=round(high_mhz * 1e6), step_hz=step_hz, **more
    )


def plan(of, known=(), rate=RATE, **changes):
    return make_plan(of, known, configuration(rate), changes.pop("offers", offer()), **changes)


def everything_is_heard(made, rate=RATE):
    for look in made.looks:
        assert look.low_hz >= look.centre_hz - USABLE * rate / 2 - 1
        assert look.high_hz <= look.centre_hz + USABLE * rate / 2 + 1


def test_a_search_covers_every_range_once():
    made = plan(profile(ranges=(a_range(430, 440), a_range(144, 146))))
    everything_is_heard(made)
    stretches = [(s.low_hz, s.high_hz) for look in made.looks for s in look.stretches]
    assert stretches[0][0] == 144_000_000
    assert stretches[-1][1] == 440_000_000
    ends = {high for _, high in stretches}
    assert {low for low, _ in stretches} - ends == {144_000_000, 430_000_000}
    assert made.wanted_hz == 12_000_000
    assert len(made.looks) == 2 + 6


def test_ranges_that_overlap_are_heard_once():
    made = plan(
        profile(ranges=(a_range(100, 101), a_range(100.5, 101.5, bandwidth_hz=180_000))), ()
    )
    assert len(made.looks) == 1
    assert made.wanted_hz == 1_500_000
    assert {one.width_hz for one in made.looks[0].stretches} == {12_500, 180_000}


def test_what_is_locked_out_is_not_tuned_to():
    whole = profile(ranges=(a_range(100, 110),))
    out = c.Lockout(low_hz=102_000_000, high_hz=108_000_000)
    assert len(plan(whole).looks) == 6
    made = plan(whole, lockouts=(out,))
    assert made.wanted_hz == 4_000_000
    assert len(made.looks) == 4
    everything_is_heard(made)
    with pytest.raises(c.ContractError) as refused:
        plan(whole, lockouts=(c.Lockout(low_hz=0, high_hz=200_000_000),))
    assert refused.value.code == "nothing_to_scan"


def test_a_range_has_a_channel_at_each_step():
    pmr = profile(M.RANGE, ranges=(a_range(446.00625, 446.19375, 12_500),))
    made = plan(pmr)
    (look,) = made.looks
    assert [one.frequency_hz for one in look.channels] == [
        446_006_250 + 12_500 * i for i in range(16)
    ]
    assert look.wanted_hz == 200_000
    # The middle of the radio is beside them, where its own signal disturbs nobody.
    assert not look.low_hz <= look.centre_hz <= look.high_hz
    everything_is_heard(made)
    made = plan(pmr, lockouts=(c.Lockout(low_hz=446_018_750, high_hz=446_018_750),))
    assert len(made.looks[0].channels) == 15


def test_a_channel_of_two_ranges_is_one():
    both = (a_range(446, 446.1, 12_500), a_range(446.05, 446.15, 12_500))
    [look] = plan(profile(M.RANGE, ranges=both)).looks
    assert [one.frequency_hz for one in look.channels] == [
        446_000_000 + 12_500 * i for i in range(13)
    ]


def test_a_plan_knows_whether_one_signal_can_fill_the_radio():
    [wide] = places(100_000_000, width_hz=1_000_000)
    for of, rate, narrow in (
        (profile(ranges=(a_range(100, 101),)), RATE, False),
        (profile(ranges=(a_range(100, 101, bandwidth_hz=1_000_000),)), RATE, True),
        (profile(ranges=(a_range(100, 100.01),)), 15_600, True),
        # Also one that is heard only from time to time.
        (
            profile(
                ranges=(a_range(100, 101),),
                priority=(c.PriorityChannel(bookmark_id=wide.bookmark_id, every_s=5),),
            ),
            RATE,
            True,
        ),
    ):
        assert plan(of, (wide,), rate=rate).narrow is narrow


def test_bookmarks_that_are_near_share_a_tuning():
    known = places(100_000_000, 145_000_000, 100_900_000, 145_500_000, 98_900_000)
    made = plan(profile(M.BOOKMARKS, bookmarks=tuple(one.bookmark_id for one in known)), known)
    assert [[one.frequency_hz for one in look.channels] for look in made.looks] == [
        [98_900_000, 100_000_000],
        [100_900_000],
        [145_000_000, 145_500_000],
    ]
    for look in made.looks:
        assert not any(one.low_hz <= look.centre_hz <= one.high_hz for one in look.channels)
    everything_is_heard(made)


def test_channels_of_different_width_all_get_a_place():
    known = (
        *places(100_000_000, 100_100_000, 101_850_000),
        *places(101_000_000, width_hz=1_900_000),
        *places(100_500_000, width_hz=5_000_000),
    )
    made = plan(profile(M.BOOKMARKS, bookmarks=tuple(one.bookmark_id for one in known)), known)
    heard = [one.frequency_hz for look in made.looks for one in look.channels]
    assert sorted(heard) == sorted(one.frequency_hz for one in known)
    lows = [look.channels[0].low_hz for look in made.looks]
    assert lows == sorted(lows)
    # Each is heard whole, except the one that is wider than all that can be heard at once.
    for look in made.looks:
        for one in look.channels:
            if one.high_hz - one.low_hz < 5_000_000:
                assert abs(one.low_hz - look.centre_hz) <= USABLE * RATE / 2 + 1
                assert abs(one.high_hz - look.centre_hz) <= USABLE * RATE / 2 + 1


def test_a_radio_is_tuned_only_to_what_it_offers():
    low, high = 24_000_000, 1_766_000_000
    made = plan(profile(ranges=(a_range(24, 24.5), a_range(1765.5, 1766))))
    assert all(low <= look.centre_hz <= high for look in made.looks)
    with pytest.raises(c.ContractError) as refused:
        plan(profile(ranges=(a_range(1, 2),)))
    assert refused.value.code == "out_of_range"
    # As long as nobody knows what it offers, nothing is refused.
    assert plan(profile(ranges=(a_range(1, 2),)), offers=None).looks
    coarse = offer(tuning_step_hz=100_000)
    made = plan(profile(ranges=(a_range(100, 101.23),)), offers=coarse)
    assert all(look.centre_hz % 100_000 == 0 for look in made.looks)
    # Also at an end of its band that is no such step.
    uneven = offer(
        tuning_step_hz=100_000,
        frequency=(c.FrequencyRange(low_hz=100_030_000, high_hz=101_070_000),),
    )
    for low, high, centre in ((99.5, 99.6, 100_100_000), (101.4, 101.5, 101_000_000)):
        [look] = plan(profile(ranges=(a_range(low, high),)), offers=uneven).looks
        assert look.centre_hz == centre


def test_a_radio_with_a_narrow_filter_has_more_places():
    mode = offer().modes[0]
    narrow = offer(modes=(c.DeliveryMode(**{**_fields(mode), "widest_span_hz": 1_000_000}),))
    wide = profile(ranges=(a_range(100, 104),))
    assert len(plan(wide, offers=narrow).looks) == 4 > len(plan(wide).looks) == 3


BOARDS = [
    (chip, transport)
    for chip in esp32.CHIPS.values()
    for transport in (c.Transport.USB, c.Transport.SERIAL)
    if chip.native_usb or transport is c.Transport.SERIAL
]


@pytest.mark.parametrize(("chip", "transport"), BOARDS, ids=lambda one: getattr(one, "name", one))
def test_every_board_can_scan_at_every_rate_and_hears_all_of_it(chip, transport):
    """They are tuned in steps of a megahertz, and some of them hear little more at once."""
    board = esp32.ordinary(chip, transport, configuration().device_id, c.now())
    band = 2_400_000_000, 2_480_000_000
    profiles = {
        "search": profile(ranges=(a_range(2400, 2480, bandwidth_hz=1_000_000),)),
        "channels": profile(
            M.RANGE, ranges=(a_range(2400.5, 2479.5, 1_000_000, bandwidth_hz=1_000_000),)
        ),
    }
    ways = [
        (mode, rate.high_sps, size)
        for mode in board.modes
        for rate in mode.sample_rate
        for size in mode.sizes
        if mode.widest_span_hz > 4_000_000
    ]
    assert ways
    for (mode, rate, size), wanted in itertools.product(ways, profiles.values()):
        settings = c.ReceiverConfiguration(
            **{
                **_fields(configuration(rate)),
                "delivery": mode.delivery,
                "spectrum_size": size,
                "centre_hz": 2_442_000_000,
            }
        )
        made = make_plan(wanted, (), settings, board)
        reach, aside = min(rate, mode.widest_span_hz) / 2, aside_hz(settings, board)
        for look in made.looks:
            assert board.tunes(look.centre_hz)
            assert any(board.tunes(look.centre_hz + away) for away in (aside, -aside))
            for centre in (look.centre_hz - aside, look.centre_hz, look.centre_hz + aside):
                assert centre - reach <= look.low_hz
                assert look.high_hz <= centre + reach
        places = sorted(
            (one.low_hz, one.high_hz) for look in made.looks for one in look[1] + look[2]
        )
        assert (places[0][0], places[-1][1]) == band
        assert all(a[1] == b[0] for a, b in itertools.pairwise(places))


def test_where_nobody_has_heard_anything_nothing_is_called_heard():
    board = esp32.ordinary(
        esp32.CHIPS["ESP32-S3"], c.Transport.USB, configuration().device_id, c.now()
    )

    def share(low_mhz, high_mhz):
        settings = c.ReceiverConfiguration(
            **{**_fields(configuration(80_000_000)), "delivery": c.Delivery.BURST}
        )
        made = make_plan(profile(ranges=(a_range(low_mhz, high_mhz),)), (), settings, board)
        return sum(look.heard_hz for look in made.looks) / made.wanted_hz

    assert share(863, 870) == 0
    assert share(2400, 2480) == 1
    # Its measured range ends at 2750 MHz.
    assert share(2740, 2760) == 0.5


def _fields(record):
    return {name: getattr(record, name) for name in record.__struct_fields__}


@pytest.mark.parametrize(
    ("measure_s", "frames_per_s", "lines"),
    [(0.01, 50, 1), (0.03, 33, 1), (0.06, 16, 1), (0.1, 10, 1), (0.25, 10, 3), (2.0, 10, 20)],
)
def test_a_place_is_listened_to_for_as_long_as_is_wanted(measure_s, frames_per_s, lines):
    made = plan(profile(ranges=(a_range(100, 101),), timing=c.Timing(measure_s=measure_s)))
    assert (made.view.frames_per_s, made.lines) == (frames_per_s, lines)
    assert made.lines / made.view.frames_per_s >= min(measure_s, 0.0999)


def test_the_spectrum_is_as_fine_as_the_channels_need():
    def size(rate=RATE, narrowest_hz=None, **more):
        of = profile(
            ranges=(a_range(100, 101, **more),), detection=c.Detection(narrowest_hz=narrowest_hz)
        )
        return plan(of, rate=rate).view.size

    assert size() == 4096
    assert size(bandwidth_hz=180_000) == 256
    assert size(bandwidth_hz=2_000) == 32_768
    # Finer than this there would be too few pieces to tell noise from a signal.
    assert size(bandwidth_hz=10) == 32_768
    assert size(rate=15_600) == 256
    assert size(narrowest_hz=1_000) == 16_384


def test_a_plan_has_a_limit():
    with pytest.raises(ValueError, match="too many channels"):
        a_range(100, 200, 1_000)
    most = c.ScanRange(
        low_hz=100_000_000, high_hz=100_000_000 + 10 * (MOST_CHANNELS - 1), step_hz=10
    )
    other = c.ScanRange(low_hz=200_000_000, high_hz=200_000_010, step_hz=10)
    assert len(plan(profile(M.RANGE, ranges=(most,))).looks[0].channels) == MOST_CHANNELS
    with pytest.raises(ValueError, match="too many channels"):
        profile(M.RANGE, ranges=(most, other))
    with pytest.raises(c.ContractError, match="tunings") as refused:
        plan(profile(ranges=(a_range(24, 1766),)), rate=10_000)
    assert refused.value.code == "too_many"


def test_a_priority_channel_has_a_tuning_of_its_own():
    known = places(145_500_000, 433_500_000)
    of = profile(
        ranges=(a_range(144, 146),),
        priority=tuple(c.PriorityChannel(bookmark_id=one.bookmark_id, every_s=5) for one in known),
    )
    made = plan(of, known)
    assert [(look.channels[0].frequency_hz, every_s) for look, every_s in made.priority] == [
        (145_500_000, 5),
        (433_500_000, 5),
    ]
    assert made.wanted_hz == 2_000_000
    # What is locked out is not listened to, also if it comes before everything else.
    made = plan(of, known, lockouts=(c.Lockout(low_hz=433_000_000, high_hz=434_000_000),))
    assert [look.channels[0].frequency_hz for look, _ in made.priority] == [145_500_000]


@pytest.mark.parametrize(
    ("mode", "low_hz", "high_hz"),
    [
        (c.ReceiveMode.USB, 100_000_000, 100_002_700),
        (c.ReceiveMode.LSB, 99_997_300, 100_000_000),
        (c.ReceiveMode.AM, 99_998_650, 100_001_350),
    ],
)
def test_a_sideband_lies_beside_its_frequency(mode, low_hz, high_hz):
    known = places(100_000_000, width_hz=2_700, mode=mode)
    stepped = c.ScanRange(
        low_hz=100_000_000, high_hz=100_000_001, step_hz=5_000, bandwidth_hz=2_700, mode=mode
    )
    for of in (
        profile(M.BOOKMARKS, bookmarks=(known[0].bookmark_id,)),
        profile(M.RANGE, ranges=(stepped,)),
    ):
        [look] = plan(of, known).looks
        assert look.channels == (Channel(100_000_000, low_hz, high_hz, mode),)


def test_two_bookmarks_of_one_band_are_one_channel():
    known = (
        *places(100_000_000, 100_000_000, width_hz=6_000),
        *places(99_997_000, width_hz=6_000, mode=c.ReceiveMode.USB),
    )
    [look] = plan(
        profile(M.BOOKMARKS, bookmarks=tuple(one.bookmark_id for one in known)), known
    ).looks
    assert [one.mode for one in look.channels] == [c.ReceiveMode.NFM]


def test_a_second_look_from_aside_still_hears_everything():
    assert USABLE / 2 + ASIDE < 0.5


# --- what is a signal ---


def line(levels, *, noise_dbfs=-100.0, seconds=0.1, rate=RATE, lost=0, **more):
    """A line of these levels in dBFS."""
    floor = -130.0
    raw = np.clip(np.rint((np.asarray(levels) - floor) / 0.5), 0, 255).astype(np.uint8).tobytes()
    return Line(
        c.SpectrumFrame(
            stamp=c.Stamp(
                subscription=0,
                sequence=0,
                time_us=1_000_000,
                frequency_hz=100_000_000,
                run=1,
                revision=1,
                interval_us=round(seconds * 1e6),
                lost_samples=lost,
                **more,
            ),
            span_hz=rate,
            floor_dbfs=floor,
            step_db=0.5,
            noise_dbfs=noise_dbfs,
            point_width_hz=2 * rate / len(raw),
            levels=raw,
        )
    )


def quiet(size=1024, level=-100.0):
    return np.full(size, level)


def test_a_line_knows_its_frequencies():
    one = line(quiet())
    assert one.hertz(512) == 100_000_000
    assert one.middle == 512
    assert one.places(100_000_000, 100_000_000) == (512, 513)
    first, last = one.places(100_010_000, 100_020_000)
    assert one.hertz(first) == pytest.approx(100_010_000, abs=one.point_hz)
    assert one.hertz(last - 1) == pytest.approx(100_020_000, abs=one.point_hz)
    assert one.places(0, 1_000_000_000) == (0, 1024)
    for nowhere in ((0, 1_000), (98_790_000, 98_795_000), (101_300_000, 101_400_000)):
        first, last = one.places(*nowhere)
        assert first == last
    assert one.looks == pytest.approx(0.1 * RATE / 1024)
    assert one.powers(0, 2) == pytest.approx([1e-10, 1e-10])
    assert one.whole
    assert not line(quiet(), lost=5).whole
    assert not line(quiet(), flags=c.Flag.GAP).whole


def test_the_bar_is_where_the_profile_wants_it():
    one = line(quiet())
    level = bar(one, c.Detection(above_noise_db=20, hysteresis_db=5), -100.0)
    assert (level.opens, level.closes) == (one.byte(-80), one.byte(-85))
    # A fixed level is that of the whole signal, and in a point it must only be no noise.
    fixed = c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=-60.0, hysteresis_db=2)
    level = bar(one, fixed, -100.0)
    assert (level.whole_opens, level.whole_closes) == (-60, -62)
    assert level.opens == bar(one, c.Detection(above_noise_db=1), -100.0).opens
    assert one.byte(50) == 256
    assert one.byte(-200) == 1


@pytest.mark.parametrize("seconds", [0.001, 0.01, 0.1])
def test_the_bar_is_never_within_the_noise(seconds):
    """However low a profile sets it. With few pieces the noise reaches higher."""
    one = line(quiet(), seconds=seconds)
    for detection in (
        c.Detection(above_noise_db=1, hysteresis_db=40),
        c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=-150.0),
    ):
        level = bar(one, detection, -100.0)
        assert (
            -100 + spread_db(one.looks, 6) < level.opens / 2 - 130 < -99 + spread_db(one.looks, 6)
        )
        assert -100 + spread_db(one.looks, 4) < level.closes / 2 - 130 <= level.opens / 2 - 130


def found_in(levels, width_hz=12_500, detection=None, **more):
    one = line(levels, **more)
    return one, search(one, bar(one, detection or c.Detection(), one.noise_dbfs), width_hz)


def test_signals_are_found_from_low_to_high():
    levels = quiet()
    levels[100:104] = -85
    levels[700] = -60
    _, found = found_in(levels)
    assert [(one.first, one.last) for one in found] == [(100, 104), (700, 701)]
    assert found[1].loudest == 700
    assert found_in(quiet())[1] == []


def test_what_is_only_loud_enough_to_go_on_does_not_begin():
    levels = quiet()
    level = bar(line(levels), c.Detection(above_noise_db=20, hysteresis_db=8), -100.0)
    levels[100:104] = -85
    levels[700:704] = -79
    one = line(levels)
    assert level.closes < one.levels[100] < level.opens < one.levels[700]
    assert [a.first for a in search(one, level, 12_500)] == [700]


def test_the_noise_within_a_wide_signal_does_not_divide_it():
    """Broadcasting looks like noise itself. The fewer pieces a line is made of, the deeper
    are the holes in it."""
    chance = np.random.default_rng(7)
    for looks in (4, 16, 240):
        levels = quiet(4096)
        power = chance.gamma(looks, 1 / looks, 300) * 1e-5
        levels[1000:1300] = 10 * np.log10(power)
        _, found = found_in(levels, seconds=looks * 4096 / RATE)
        assert len(found) == 1, looks


def test_a_signal_holds_together_and_two_do_not():
    """Of 4.7 kHz between two points nothing is known. A fourth of a signal's width may be
    a pause in it, and more is a gap between two."""
    levels = quiet(4096)
    point = RATE / 4096
    near, far = round(12_500 / 4 / point), round(12_500 / 4 / point) + 1
    levels[1000:1005] = levels[1005 + near : 1010 + near] = -80
    assert len(found_in(levels)[1]) == 1
    levels = quiet(4096)
    levels[1000:1005] = levels[1005 + far : 1010 + far] = -80
    assert len(found_in(levels)[1]) == 2


def test_neighbours_without_a_quiet_point_between_them_are_told_apart():
    places_ = np.arange(4096)
    one = -60 - 0.05 * (places_ - 2000) ** 2
    two = -62 - 0.05 * (places_ - 2040) ** 2
    levels = np.maximum(-90, np.maximum(one, two))
    levels[:1900] = levels[2150:] = -100
    _, found = found_in(levels)
    assert [a.loudest for a in found] == pytest.approx([2000, 2040], abs=3)
    assert found[0].last == found[1].first
    # Those of one signal are not.
    assert len(found_in(levels, width_hz=100_000)[1]) == 1


def test_what_a_strong_signal_leaves_around_itself_is_none():
    levels = quiet(4096)
    levels[2000] = -20

    def fall(place):
        return 20 * np.log10((place - 2000) * RATE / 4096 / 12_500)

    for place in (2100, 2300):
        levels[place] = -20 - 30 - fall(place) - 2
    assert [one.loudest for one in found_in(levels)[1]] == [2000]
    levels[2300] += 4
    one, found = found_in(levels)
    assert [a.loudest for a in found] == [2000, 2300]
    assert is_trace(one, Found(2100, 2101, 2100), found, 12_500)
    # Fast switching leaves more, and the same on both sides.
    levels[2300] = -20 - 12 - fall(2300) - 6
    assert [one.loudest for one in found_in(levels)[1]] == [2000, 2300]
    levels[1701] = levels[2300] + 3
    assert [one.loudest for one in found_in(levels)[1]] == [2000]
    levels[1701] = levels[2300] + 5
    assert [one.loudest for one in found_in(levels)[1]] == [1701, 2000, 2300]
    levels[1701], levels[2300] = -20 - 12 - fall(2300) + 2, -20 - 12 - fall(2300) + 2
    assert [one.loudest for one in found_in(levels)[1]] == [1701, 2000, 2300]
    # At the edge there is no other side.
    levels[:] = -100
    levels[100], levels[500] = -20, -50
    assert [one.loudest for one in found_in(levels)[1]] == [100, 500]


def test_a_line_that_is_full_of_signals_ends_somewhere():
    levels = quiet(65_536)
    levels[::20] = -60
    _, found = found_in(levels, width_hz=100, detection=c.Detection())
    assert len(found) == 100


def test_a_bar_above_the_line_finds_nothing():
    one = line(quiet() + 60)
    assert search(one, Bar(opens=256, closes=250, valley=10, noise_dbfs=-100), 12_500) == []


def channel_of(one, first, last):
    return Channel(0, round(one.hertz(first)), round(one.hertz(last)), c.ReceiveMode.NFM)


def test_the_slope_of_a_neighbour_is_no_signal_in_a_channel():
    places_ = np.arange(4096)
    levels = np.maximum(-100, -30 - 1.5 * abs(places_ - 2000)).astype(float)
    one = line(levels)
    level = bar(one, c.Detection(), -100.0)
    assert loudest_of(one, channel_of(one, 1990, 2010), level).loudest == 2000
    for first in (2011, 1969):
        assert loudest_of(one, channel_of(one, first, first + 20), level) is None
    assert loudest_of(one, channel_of(one, 2300, 2320), level) is None
    # Something of its own stands out of the slope.
    levels[2024] = levels[2025] = -55
    one = line(levels)
    found = loudest_of(one, channel_of(one, 2011, 2031), level)
    assert found is not None
    levels = np.maximum(-100, -30 - 1.5 * abs(places_ - 2000)).astype(float)
    levels[1975] = levels[1976] = -55
    one = line(levels)
    assert loudest_of(one, channel_of(one, 1969, 1989), level) is not None


def test_what_is_at_the_middle_of_the_radio_can_be_its_own():
    levels = quiet(4096)
    levels[2047:2050] = -60
    one, (found,) = found_in(levels)
    assert found.is_of_radio(one)
    levels[2040:2060] = -60
    one, (found,) = found_in(levels)
    assert not found.is_of_radio(one)


def test_the_floor_follows_at_once_where_much_is_heard():
    floor = NoiseFloor(5.0, narrow=False)
    detection = c.Detection()
    for level in (-100.0, -70.0, -90.0):
        assert (
            floor.follow(line(quiet(level=level), noise_dbfs=level), detection).noise_dbfs == level
        )


def test_the_floor_waits_where_a_signal_can_fill_everything():
    """A rise of everything is a signal at first, and noise if it stays."""
    detection, seconds = c.Detection(), 1.0
    floor = NoiseFloor(5.0, narrow=True)
    assert floor.follow(line(quiet(), seconds=seconds), detection).noise_dbfs == -100

    def later(number, level):
        one = line(quiet(level=level), noise_dbfs=level, seconds=seconds)
        one.end_us += number * 1_000_000
        return floor.follow(one, detection)

    levels = [later(i, -80.0) for i in range(1, 40)]
    one = line(quiet(level=-80), noise_dbfs=-80, seconds=seconds)
    assert one.byte(-80) >= levels[0].opens
    assert levels[0].noise_dbfs == pytest.approx(-100 + 20 * (1 - np.exp(-0.2)))
    assert one.byte(-80) < levels[-1].closes
    # Down it goes at once.
    assert later(41, -95.0).noise_dbfs == -95


def test_the_floor_is_that_of_a_quiet_part_if_there_is_one():
    floor, detection = NoiseFloor(5.0, narrow=True), c.Detection()
    floor.follow(line(quiet()), detection)
    levels = quiet(level=-92)
    levels[:600] = -60
    assert floor.follow(line(levels, noise_dbfs=-92.0), detection).noise_dbfs == -92


def test_a_share_of_the_power():
    assert share_of([0, 0, 1, 5, 1, 0], 0.99) == (2, 4)
    assert share_of([0.001, 0, 1, 5, 1, 0, 0.001], 0.99) == (2, 4)
    assert share_of([0.0, 0.0], 0.99) == (0, 1)


def test_other_steps_than_half_a_decibel_are_read():
    one = line(quiet())
    one.step_db, one.floor_dbfs = 1.0, -160.0
    assert one.powers(0, 1) == pytest.approx([1e-10])
