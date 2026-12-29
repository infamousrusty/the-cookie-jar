"""Which frequencies a scan tunes to, and what it listens for at each of them.

A radio hears many channels at once, so they are not tuned to one after the other: a
window is everything that is judged from one frequency.
"""

from __future__ import annotations

import itertools
import math
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Sequence
from typing import Final, NamedTuple, get_args

from ..contracts import (
    ContractError,
    Detection,
    DeviceCapabilities,
    Lockout,
    ReceiveMode,
    ReceiverConfiguration,
    Resume,
    ScanMode,
    ScanProfile,
    ScanRange,
    SpectrumView,
    Timing,
    Window,
)
from ..contracts.streaming import Size
from ..link.scans import Place

#: The part of what a radio delivers that is judged. The filters of the radio make its
#: edges deaf, and signals from beyond them show up there.
USABLE: Final = 0.8
#: How far the radio is tuned aside for a second look, as a part of its sample rate. What
#: is judged is still heard then.
ASIDE: Final = 1 / 16
#: More than this many tunings nobody waits for.
_MOST_WINDOWS: Final = 20_000
#: Points across the narrowest channel, and across the narrowest signal that is reported.
_POINTS_ACROSS: Final = 16
_POINTS_TO_TELL: Final = 4
#: Pieces of the stream that make a line of the spectrum at least, so that noise in it is
#: not taken for a signal.
_LEAST_LOOKS: Final = 4
_SHORTEST_LINE_S: Final = 0.02
_LONGEST_LINE_S: Final = 0.1
_SIZES: Final[tuple[Size, ...]] = get_args(Size)
#: Silence that ends a signal, where the profile does not say it.
_GAP_S: Final = 1.0


def _joined(places: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """The same places without the overlaps, from low to high."""
    joined: list[tuple[int, int]] = []
    for low, high in sorted(places):
        if joined and low <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(high, joined[-1][1]))
        else:
            joined.append((low, high))
    return joined


class Locked:
    """What is locked out, ready to be asked about many channels."""

    def __init__(self, lockouts: Iterable[Lockout]) -> None:
        #: Its places from low to high, without overlaps.
        self.places = _joined((one.low_hz, one.high_hz) for one in lockouts)
        self._lows = [low for low, _ in self.places]

    def reaches(self, low_hz: float, high_hz: float) -> bool:
        """Whether a lockout reaches into this band."""
        before = bisect_left(self._lows, high_hz)
        return before > 0 and self.places[before - 1][1] > low_hz


class Channel(NamedTuple):
    """A place where one station can be."""

    frequency_hz: int
    low_hz: int
    high_hz: int
    mode: ReceiveMode

    @classmethod
    def at(cls, frequency_hz: int, mode: ReceiveMode, width_hz: int) -> Channel:
        low_hz, high_hz = mode.band(frequency_hz, width_hz)
        return cls(frequency_hz, max(0, low_hz), high_hz, mode)

    def distance(self, hz: float) -> tuple[float, int, int]:
        """How far this is from there, to be compared with others: of two that are as far
        the narrower one is nearer, and then the lower one."""
        middle_hz = (self.low_hz + self.high_hz) / 2
        return abs(middle_hz - hz), self.high_hz - self.low_hz, self.low_hz


class Stretch(NamedTuple):
    """A piece of a band in which a signal can be anywhere."""

    low_hz: int
    high_hz: int
    #: About as wide is a signal here, and this is what it is received as.
    width_hz: int
    mode: ReceiveMode


class Look(NamedTuple):
    """One tuning of the radio, and what is judged there: channels or stretches."""

    centre_hz: int
    channels: tuple[Channel, ...]
    stretches: tuple[Stretch, ...]
    #: All of it lies between these two.
    low_hz: int
    high_hz: int
    #: So much there is to hear, and so much of that counts as heard.
    wanted_hz: int
    heard_hz: int

    @classmethod
    def at(
        cls, centre_hz: int, channels: tuple[Channel, ...] = (), stretches: tuple[Stretch, ...] = ()
    ) -> Look:
        places = _joined(
            [(one.low_hz, one.high_hz) for one in channels]
            + [(one.low_hz, one.high_hz) for one in stretches]
        )
        wanted_hz = sum(high - low for low, high in places)
        low_hz, high_hz = places[0][0], places[-1][1]
        return cls(centre_hz, channels, stretches, low_hz, high_hz, wanted_hz, wanted_hz)


class Plan(NamedTuple):
    """A whole round."""

    looks: tuple[Look, ...]
    #: Looks of their own for the priority channels, and after how many seconds each. A
    #: round is what is heard without them.
    priority: tuple[tuple[Look, float], ...]
    view: SpectrumView
    #: So many lines without a signal make a place count as empty.
    lines: int
    #: One signal can fill about all that the radio hears.
    narrow: bool
    #: The widest channel or signal.
    widest_hz: int
    locked: Locked

    @property
    def wanted_hz(self) -> int:
        return sum(look.wanted_hz for look in self.looks)


def gap_s(timing: Timing) -> float:
    """After so much silence a signal is over."""
    return timing.resume_after_s if timing.resume is Resume.SILENCE else _GAP_S


def aside_hz(configuration: ReceiverConfiguration, offer: DeviceCapabilities | None) -> int:
    """How far to tune aside for a second look, in steps that the radio has."""
    width, step = configuration.sample_rate_sps, 1
    if offer is not None:
        width = min(width, offer.mode(configuration).widest_span_hz)
        step = offer.tuning_step_hz
    return max(1, round(ASIDE * width / step)) * step


class _Radio:
    """What the radio can be tuned to, and how much of it can be judged at once."""

    def __init__(
        self, configuration: ReceiverConfiguration, offer: DeviceCapabilities | None
    ) -> None:
        self.rate = configuration.sample_rate_sps
        span = USABLE * self.rate
        if offer is not None:
            span = min(span, offer.mode(configuration).widest_span_hz)
        #: So much can be judged at once.
        self.span = max(1, int(span))
        #: And so much of it without a gap between two tunings. A radio with wide steps can
        #: rarely be tuned to the middle of a place, and the second look, from aside, has to
        #: hear all of it as well.
        self.room = self.span
        #: As far from where the radio is tuned to can a place reach.
        self.half = self.span // 2
        if offer is not None and offer.tuning_step_hz > 1:
            step, reach = offer.tuning_step_hz, (USABLE + 2 * ASIDE) * self.rate
            reach = min(reach, offer.mode(configuration).widest_span_hz)
            reach -= 2 * aside_hz(configuration, offer)
            self.room = max(1, min(self.span, int(reach)) - step)
            self.half = (self.room + step) // 2
        self._offer = offer

    def _nearest(self, wanted: int, low: int, high: int) -> int | None:
        """The frequency between the two next to the wanted one that it can be tuned to."""
        ranges = [(low, high)]
        step = 1
        if self._offer is not None:
            step = self._offer.tuning_step_hz
            ranges = [
                (max(low, one.low_hz), min(high, one.high_hz)) for one in self._offer.frequency
            ]
        found = []
        for first, last in ranges:
            bottom, top = -(-first // step) * step, last // step * step
            if bottom <= top:
                found.append(min(max(round(wanted / step) * step, bottom), top))
        return min(found, key=lambda one: abs(one - wanted), default=None)

    def centre(self, low: int, high: int, gaps: Iterable[int] = ()) -> int:
        """Where to tune to, so that all between the two is heard. The middle of a radio is
        best in a gap, because many radios make a signal of their own there."""
        middle, half = (low + high) // 2, self.half
        first, last = min(high - half, middle), max(low + half, middle)
        for wanted in sorted(gaps, key=lambda gap: abs(gap - middle)):
            if first <= wanted <= last and self._nearest(wanted, wanted, wanted) is not None:
                return wanted
        found = self._nearest(middle, first, last)
        if found is None:
            raise ContractError("out_of_range", f"{low} to {high} Hz")
        return found


def _fitting(channels: Sequence[Channel], radio: _Radio) -> Iterator[Look]:
    """As few looks as possible for these channels."""
    rest = sorted(channels, key=lambda one: (one.low_hz, one.high_hz), reverse=True)
    while rest:
        # The first one alone if it is wider than all that can be judged.
        together, later = [rest.pop()], list[Channel]()
        low = together[0].low_hz
        while rest and rest[-1].low_hz - low < radio.room:
            one = rest.pop()
            (together if one.high_hz - low <= radio.room else later).append(one)
        rest.extend(reversed(later))
        yield _look(tuple(together), radio)


def _look(channels: tuple[Channel, ...], radio: _Radio) -> Look:
    taken = _joined((one.low_hz, one.high_hz) for one in channels)
    low, high = taken[0][0], max(high for _, high in taken)
    if high - low > radio.room:
        middle, half = (low + high) // 2, radio.room // 2
        look = Look.at(radio.centre(middle - half, middle + half), channels)
        # Nothing is said about what lies outside of it.
        return look._replace(heard_hz=min(look.heard_hz, radio.room))
    aside = max(1, radio.rate // 32)
    gaps = [(a[1] + b[0]) // 2 for a, b in itertools.pairwise(taken)]
    return Look.at(radio.centre(low, high, [low - aside, *gaps, high + aside]), channels)


def _believed(look: Look, offer: DeviceCapabilities | None) -> Look:
    """The same look, but a radio that takes a frequency and is not known to receive there
    has heard nothing there, whatever it delivers."""
    if offer is None:
        return look
    sure = _joined((one.low_hz, one.high_hz) for one in offer.frequency if one.verified)
    taken = _joined((one.low_hz, one.high_hz) for one in offer.frequency)
    places = [(one.low_hz, one.high_hz) for one in look.channels]
    places += [(one.low_hz, one.high_hz) for one in look.stretches]
    in_doubt = _common(places, taken) - _common(places, sure)
    return look._replace(heard_hz=max(0, look.heard_hz - in_doubt)) if in_doubt else look


def _common(some: Iterable[tuple[int, int]], others: Iterable[tuple[int, int]]) -> int:
    """How much lies in both, where neither overlaps itself after :func:`_joined`."""
    pairs = itertools.product(_joined(some), _joined(others))
    return sum(max(0, min(a[1], b[1]) - max(a[0], b[0])) for a, b in pairs)


def _open(one: ScanRange, locked: Locked) -> Iterator[Stretch]:
    """The pieces of a range that are not locked out."""
    place = one.low_hz
    for low, high in locked.places:
        if place < min(low, one.high_hz):
            yield Stretch(place, min(low, one.high_hz), one.bandwidth_hz, one.mode)
        place = max(place, high)
    if place < one.high_hz:
        yield Stretch(place, one.high_hz, one.bandwidth_hz, one.mode)


def _searching(pieces: list[Stretch], radio: _Radio) -> Iterator[Look]:
    """Looks that cover all of these, one beside the other."""
    place, last = 0, max((one.high_hz for one in pieces), default=0)
    while place < last:
        ahead = [one for one in pieces if one.high_hz > place]
        low = max(place, min(one.low_hz for one in ahead))
        high = low + radio.room
        stretches = tuple(
            one._replace(low_hz=max(low, one.low_hz), high_hz=min(high, one.high_hz))
            for one in ahead
            if one.low_hz < high
        )
        end = max(one.high_hz for one in stretches)
        yield Look.at(radio.centre(low, end), stretches=stretches)
        place = end


def _in_steps(profile: ScanProfile) -> Iterator[Channel]:
    for one in profile.ranges:
        for frequency in range(one.low_hz, one.high_hz + 1, one.step_hz or 1):
            yield Channel.at(frequency, one.mode, one.bandwidth_hz)


def _view(timing: Timing, detection: Detection, rate: int, width: int) -> tuple[SpectrumView, int]:
    """How the spectrum is wanted, and how many lines of it."""
    line_s = min(max(timing.measure_s, _SHORTEST_LINE_S), _LONGEST_LINE_S)
    frames_per_s = max(1, math.floor(1 / line_s + 1e-9))
    lines = max(1, math.ceil(timing.measure_s * frames_per_s - 1e-9))
    point = width / _POINTS_ACROSS
    if detection.narrowest_hz is not None:
        point = min(point, detection.narrowest_hz / _POINTS_TO_TELL)
    most = rate / frames_per_s / _LEAST_LOOKS
    fine = [size for size in _SIZES if size <= most] or [_SIZES[0]]
    size = next((size for size in fine if rate / size <= point), fine[-1])
    return (
        SpectrumView(
            size=size,
            window=Window.BLACKMAN_HARRIS,
            frames_per_s=frames_per_s,
            settle_s=timing.settle_s,
        ),
        lines,
    )


def make_plan(
    profile: ScanProfile,
    bookmarks: Iterable[Place],
    configuration: ReceiverConfiguration,
    offer: DeviceCapabilities | None,
    lockouts: Iterable[Lockout] = (),
) -> Plan:
    """A round through this profile with this radio, or the reason why there is none.

    As long as the radio has never been open, nobody knows what it offers.
    """
    radio = _Radio(configuration, offer)
    locked = Locked((*profile.lockouts, *lockouts))
    known = {
        one.bookmark_id: Channel.at(one.frequency_hz, one.mode, one.bandwidth_hz)
        for one in bookmarks
    }
    looks: Iterable[Look]
    if profile.mode is ScanMode.ACTIVITY:
        looks = _searching([piece for one in profile.ranges for piece in _open(one, locked)], radio)
        widths = [one.bandwidth_hz for one in profile.ranges]
    else:
        if profile.mode is ScanMode.BOOKMARKS:
            wanted = iter([known[one] for one in profile.bookmarks if one in known])
        else:
            wanted = _in_steps(profile)
        # Of two that take the same band the first one counts.
        bands: dict[tuple[int, int], Channel] = {}
        for one in wanted:
            bands.setdefault((one.low_hz, one.high_hz), one)
        channels = [one for band, one in bands.items() if not locked.reaches(*band)]
        looks = _fitting(channels, radio)
        widths = [one.high_hz - one.low_hz for one in channels]
    counted = []
    for look in looks:
        counted.append(_believed(look, offer))
        if len(counted) > _MOST_WINDOWS:
            raise ContractError("too_many", "tunings")
    if not counted:
        raise ContractError("nothing_to_scan")
    first = [
        (channel, one.every_s)
        for one in profile.priority
        if (channel := known.get(one.bookmark_id)) is not None
        and not locked.reaches(channel.low_hz, channel.high_hz)
    ]
    widths += [channel.high_hz - channel.low_hz for channel, _ in first]
    view, lines = _view(profile.timing, profile.detection, radio.rate, min(widths))
    return Plan(
        looks=tuple(counted),
        priority=tuple(
            (_look((channel,), radio)._replace(heard_hz=0), every_s) for channel, every_s in first
        ),
        view=view,
        lines=lines,
        narrow=2 * max(widths) >= radio.span,
        widest_hz=max(widths),
        locked=locked,
    )
