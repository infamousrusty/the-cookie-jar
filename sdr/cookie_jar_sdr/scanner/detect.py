"""What is a signal in a line of the spectrum, and what is noise.

The levels come as bytes in steps of half a decibel. So a level is compared as a byte, and
a line of 4,096 points is searched by the functions that Python has for text.
"""

from __future__ import annotations

import functools
import math
import re
from collections.abc import Iterable, Sequence
from statistics import NormalDist
from typing import Final, NamedTuple

from ..contracts import Detection, Flag, SpectrumFrame
from .plan import Channel

#: So many deviations above its mean does noise come once in a thousand million points: a
#: signal has to begin above that. It goes on as long as it is above the second one, or a
#: higher one if there are many chances for noise to look like it.
_CERTAIN_Z: Final = 6.0
_LIKELY_Z: Final = 4.0
#: So seldom does noise keep a signal alive that is over.
_LATE_ENDS: Final = 1e-3
#: How deep the valley between two signals is at least, besides what noise does to it.
_VALLEY_DB: Final = 6.0
_VALLEY_Z: Final = 3.0
#: If more of the line than this is loud, its quietest quarter may be signal as well.
_FULL: Final = 0.75
#: A signal of the radio itself is at its middle, and no wider than a carrier.
MIDDLE: Final = 2
_CARRIER: Final = 8
#: So far below a strong signal is what it leaves one signal's width beside itself. The
#: spectrum of hard switching falls with the square of the distance from there.
_TRACE_DB: Final = 30.0
#: Fast switching leaves more. Then the same is seen on the other side of the signal, and
#: two stations are hardly ever that alike.
_TWIN_DB: Final = 12.0
_ALIKE_DB: Final = 4.0
_ABOUT: Final = 2
#: More signals in one line are not looked at. That many are the work of one machine.
_MOST: Final = 100

#: The step between two bytes in every line of this platform, and what they stand for.
_STEP_DB: Final = 0.5
_POWERS: Final = tuple(10 ** (byte * _STEP_DB / 10) for byte in range(256))


def decibels(ratio: float) -> float:
    return 10 * math.log10(ratio) if ratio > 0 else -math.inf


def spread_db(looks: float, z: float) -> float:
    """How far above its mean the power of noise comes, ``z`` deviations out.

    The mean of ``looks`` pieces has a gamma distribution; this is the approximation of
    Wilson and Hilferty, 1931.
    """
    part = 1 / (9 * looks)
    return 30 * math.log10(1 - part + z * math.sqrt(part))


class Line:
    """A spectrum as the scanner reads it."""

    def __init__(self, frame: SpectrumFrame) -> None:
        stamp = frame.stamp
        self.levels = frame.levels
        self.point_hz = frame.span_hz / len(frame.levels)
        #: The frequency of the first point.
        self.low_hz = stamp.frequency_hz - len(frame.levels) / 2 * self.point_hz
        self.floor_dbfs = frame.floor_dbfs
        self.step_db = frame.step_db
        self.noise_dbfs = frame.noise_dbfs
        #: So many points of noise make the power of one carrier.
        self.noise_points = max(1.0, frame.point_width_hz / self.point_hz)
        self.start_us = stamp.time_us
        self.end_us = stamp.time_us + stamp.interval_us
        self.length_us = stamp.interval_us
        #: What was listened to of this time.
        self.heard_us = stamp.interval_us * stamp.analysed
        self.sequence = stamp.sequence
        #: Nothing is missing in it, and nothing between it and the line before.
        self.whole = not stamp.lost_samples and Flag.GAP not in stamp.flags
        self.overload = Flag.OVERLOAD in stamp.flags
        self.simulated = Flag.SIMULATED in stamp.flags
        #: How many independent pieces were averaged.
        self.looks = max(1.0, self.heard_us / 1e6 * self.point_hz)

    @property
    def middle(self) -> int:
        """The point to which the radio is tuned."""
        return len(self.levels) // 2

    @property
    def centre(self) -> range:
        """The points in which a signal of the radio itself is seen."""
        middle = self.middle
        return range(max(0, middle - MIDDLE), min(len(self.levels), middle + MIDDLE + 1))

    def places(self, low_hz: float, high_hz: float) -> tuple[int, int]:
        """The points of this band, as far as they are in the line."""
        first = math.ceil((low_hz - self.low_hz) / self.point_hz - 0.5)
        end = math.floor((high_hz - self.low_hz) / self.point_hz + 0.5) + 1
        first = min(max(0, first), len(self.levels))
        return first, max(first, min(end, len(self.levels)))

    def hertz(self, place: float) -> float:
        return self.low_hz + place * self.point_hz

    def byte(self, dbfs: float) -> int:
        """The least byte that stands for this level or more. Above 255 there is none."""
        return min(256, max(1, math.ceil((dbfs - self.floor_dbfs) / self.step_db - 1e-6)))

    def powers(self, first: int, last: int) -> list[float]:
        """The power of each of these points, 1.0 being full scale."""
        whole = 10 ** (self.floor_dbfs / 10)
        if self.step_db == _STEP_DB:
            return [_POWERS[byte] * whole for byte in self.levels[first:last]]
        return [10 ** (byte * self.step_db / 10) * whole for byte in self.levels[first:last]]


class Bar(NamedTuple):
    """How loud a signal must be, as bytes of one line."""

    opens: int
    #: Below this it is over.
    closes: int
    #: The fall and rise that lie between two signals.
    valley: int
    #: The noise that this follows from, for one point.
    noise_dbfs: float
    #: The same two for all the power of a signal, where the profile wants that.
    whole_opens: float = -math.inf
    whole_closes: float = -math.inf


def still_z(chances: float) -> float:
    """How far above the noise a signal still is, if so many points of so many spectra are
    waited for before it is over."""
    seldom = _LATE_ENDS / max(1.0, chances)
    return min(_CERTAIN_Z, max(_LIKELY_Z, -NormalDist().inv_cdf(seldom)))


def bar(line: Line, detection: Detection, noise_dbfs: float, still: float = _LIKELY_Z) -> Bar:
    """Where the bar is in this line. Whatever a profile wants, it is above what noise does
    by itself."""
    whole_opens = whole_closes = opens = closes = -math.inf
    if detection.fixed_dbfs is not None:
        whole_opens = detection.fixed_dbfs
        whole_closes = whole_opens - detection.hysteresis_db
    else:
        opens = noise_dbfs + detection.above_noise_db
        closes = opens - detection.hysteresis_db
    half = line.step_db / 2
    opens = max(opens, noise_dbfs + spread_db(line.looks, _CERTAIN_Z) + half)
    closes = max(closes, noise_dbfs + spread_db(line.looks, still) + half)
    valley = _VALLEY_DB + 2 * spread_db(line.looks, _VALLEY_Z)
    return Bar(
        opens=line.byte(opens),
        closes=line.byte(closes),
        valley=math.ceil(valley / line.step_db),
        noise_dbfs=noise_dbfs,
        whole_opens=whole_opens,
        whole_closes=whole_closes,
    )


def power_of(line: Line, powers: Sequence[float], noise_dbfs: float) -> float:
    """All the power that a signal has in these points, without that of the noise."""
    noise = len(powers) * 10 ** (noise_dbfs / 10)
    # A carrier is seen in several points, and this is what they add up to.
    return max(0.0, sum(powers) - noise) / line.noise_points


class NoiseFloor:
    """The noise at one tuning of the radio.

    Every line says how loud its quietest quarter is. That is the noise, unless signals
    fill more than three quarters. Then all may have become louder, or a signal may be
    there: a radio that hears much more than one channel has more noise, and one that hears
    little more is believed to have a signal, for a while.
    """

    def __init__(self, time_s: float, *, narrow: bool, still: float = _LIKELY_Z) -> None:
        self._time_us = time_s * 1e6
        self._narrow = narrow
        self._still = still
        self._level: float | None = None
        self._at_us = 0

    def follow(self, line: Line, detection: Detection) -> Bar:
        """Take this line in, and say where the bar is."""
        heard, before = line.noise_dbfs, self._level
        # Somebody can have set the clock back.
        self._level, passed = heard, max(0, line.end_us - self._at_us)
        self._at_us = line.end_us
        if before is not None and heard > before and self._narrow:
            old = bar(line, detection, before)
            loud = len(line.levels) - len(line.levels.translate(None, _from(old.opens)))
            if loud >= _FULL * len(line.levels):
                rise = -math.expm1(-passed / self._time_us)
                self._level = before + (heard - before) * rise
        return bar(line, detection, self._level, self._still)


@functools.lru_cache(256)
def _from(byte: int) -> bytes:
    """All bytes from this one on."""
    return bytes(range(byte, 256))


@functools.lru_cache(256)
def _runs(byte: int) -> re.Pattern[bytes]:
    return re.compile(b"[" + re.escape(bytes((byte,))) + rb"-\xff]+")


class Found(NamedTuple):
    """A signal in a line: its points, the last one not included, and the loudest."""

    first: int
    last: int
    loudest: int

    def middle_hz(self, line: Line) -> float:
        """The frequency in the middle of its points."""
        return line.hertz((self.first + self.last - 1) / 2)

    def is_of_radio(self, line: Line) -> bool:
        """Whether it can be what the radio itself makes at its middle."""
        return abs(self.loudest - line.middle) <= MIDDLE and self.last - self.first <= _CARRIER


def search(line: Line, level: Bar, width_hz: float) -> list[Found]:
    """All signals of a line, from low to high, where one is about this wide."""
    if level.opens > 255:
        return []
    width = width_hz / line.point_hz
    near, wide = max(2, round(width / 4)), max(_CARRIER, round(1.5 * width))
    groups: list[tuple[int, int]] = []
    for run in _runs(level.closes).finditer(line.levels):
        first, last = run.span()
        if groups and first - groups[-1][1] <= near:
            groups[-1] = (groups[-1][0], last)
        else:
            groups.append((first, last))
    found: list[Found] = []
    for first, last in groups:
        if len(found) >= _MOST:
            break
        if last - first <= wide:
            top = max(line.levels[first:last])
            if top >= level.opens:
                found.append(Found(first, last, line.levels.index(top, first)))
        else:
            found += _split(line.levels, first, last, level, max(2, round(width / 2)))
    real: list[Found] = []
    for one in sorted(found, key=lambda one: line.levels[one.loudest], reverse=True):
        if not is_trace(line, one, real, width_hz):
            real.append(one)
    return sorted(real)


def is_trace(line: Line, one: Found, others: Iterable[Found], width_hz: float) -> bool:
    """Whether this is only what one of the others leaves beside itself. A signal that is
    switched on and off, as a remote control does it, is seen far around it, and the weaker
    the farther."""
    here = line.levels[one.loudest]
    for strong in others:
        aside = one.loudest - strong.loudest
        distance = max(1.0, abs(aside) * line.point_hz / width_hz)
        below = (line.levels[strong.loudest] - here) * line.step_db
        fall = 20 * math.log10(distance)
        if below > _TRACE_DB + fall:
            return True
        if below > _TWIN_DB + fall:
            twin = strong.loudest - aside
            there = max(line.levels[max(0, twin - _ABOUT) : max(0, twin + _ABOUT + 1)], default=0)
            if abs(there - here) * line.step_db <= _ALIKE_DB:
                return True
    return False


def _split(levels: bytes, first: int, last: int, level: Bar, reach: int) -> list[Found]:
    """The signals in a piece that is loud throughout: hills with valleys in between."""
    found, rest = list[Found](), [(first, last)]
    while rest and len(found) < _MOST:
        first, last = rest.pop()
        top = max(levels[first:last], default=0)
        if top < level.opens:
            continue
        loudest = levels.index(top, first)
        low = _foot(levels, range(loudest - reach, first - 1, -1), level.valley, first)
        high = _foot(levels, range(loudest + reach, last), level.valley, last - 1) + 1
        found.append(Found(low, high, loudest))
        rest += [(first, low), (high, last)]
    return sorted(found)


def _foot(levels: bytes, way: range, valley: int, end: int) -> int:
    """Where a hill ends on this way down from it: at the lowest place before the next
    rise, or at the end."""
    lowest, foot = 256, end
    for place in way:
        here = levels[place]
        if here < lowest:
            lowest, foot = here, place
        elif here >= lowest + valley:
            return foot
    return end


def loudest_of(line: Line, channel: Channel, level: Bar) -> Found | None:
    """The signal in a channel. The slope of a strong neighbour is none."""
    first, last = line.places(channel.low_hz, channel.high_hz)
    part = line.levels[first:last]
    top = max(part, default=0)
    if top < level.opens:
        return None
    place, edge = part.index(top), max(1, len(part) // 4)
    beside = max(1, len(part) // 2)
    if place < edge:
        outside, inside = line.levels[max(0, first - beside) : first], part[place:]
    elif place >= len(part) - edge:
        outside, inside = line.levels[last : last + beside], part[place::-1]
    else:
        outside, inside = b"", b""
    if max(outside, default=0) <= top or _has_hill(inside, level):
        closes = [i for i, byte in enumerate(part) if byte >= level.closes]
        return Found(first + closes[0], first + closes[-1] + 1, first + place)
    return None


def _has_hill(slope: bytes, level: Bar) -> bool:
    """Whether something of its own rises behind the slope that begins here."""
    foot = _foot(slope, range(len(slope)), level.valley, -1)
    return foot >= 0 and max(slope[foot:]) >= level.opens


def share_of(powers: list[float], share: float) -> tuple[int, int]:
    """The first and the last of these points that together hold this share."""
    edge = sum(powers) * (1 - share) / 2

    def beyond(places: range) -> int:
        total = 0.0
        for place in places:
            total += powers[place]
            if total > edge:
                return place
        return places[0]

    return beyond(range(len(powers))), beyond(range(len(powers) - 1, -1, -1))
