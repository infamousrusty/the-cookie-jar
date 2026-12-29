"""The signals that a scan knows of, from their first to their last moment."""

from __future__ import annotations

import datetime as dt
import math
from typing import Final, NamedTuple

from ..contracts import AudioChannel, IdKind, ReceiveMode, ScanJob, SignalEvent, new_id
from .detect import MIDDLE, Bar, Line, decibels, power_of, share_of

#: A signal holds this part of its power within its width, as in ITU-R SM.328.
OCCUPIED: Final = 0.99
_LOUDEST_DBFS: Final = 20.0
_QUIETEST_DBFS: Final = -200.0
#: The squelch of whoever listens along is no farther above the noise than this. The noise
#: itself comes up to it once in a while at a third of that.
_SQUELCH_DB: Final = 6.0
#: And no nearer than this. A squelch closes 2 dB lower, and that still has to be more than
#: the noise.
_LEAST_SQUELCH_DB: Final = 3.0
_1970: Final = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _time(us: int) -> dt.datetime:
    return _1970 + dt.timedelta(microseconds=us)


def _dbfs(power: float) -> float:
    return min(_LOUDEST_DBFS, max(_QUIETEST_DBFS, decibels(power)))


class _Shape:
    """The spectrum of a signal, for as long as it was heard in the same points."""

    def __init__(self, line: Line, first: int, last: int) -> None:
        self.grid = (line.low_hz, line.point_hz, first, last)
        self.heard_us = 0.0
        self._sum = [0.0] * (last - first)

    def add(self, powers: list[float], heard_us: float) -> None:
        self.heard_us += heard_us
        self._sum = [a + b * heard_us for a, b in zip(self._sum, powers, strict=True)]

    def measured(self) -> tuple[float, float]:
        """Its middle and its width, in hertz."""
        low_hz, point_hz, begin, _ = self.grid
        # Where there is only noise, less than its mean is as frequent as more, and the
        # longer it is heard, the less is left of both.
        powers = [max(0.0, power) for power in self._sum]
        first, last = share_of(powers, OCCUPIED)
        part = powers[first : last + 1]
        whole = sum(part)
        middle = sum(i * power for i, power in enumerate(part)) / whole if whole else 0.0
        return low_hz + (begin + first + middle) * point_hz, len(part) * point_hz


def _missing_us(one: tuple[Line, float], beside: tuple[Line, float]) -> int:
    """How much of the first line is empty, if the signal fills the one beside it."""
    line, power = one
    if not power < beside[1] or abs(line.start_us - beside[0].start_us) > 1.5 * line.length_us:
        return 0
    return round((1 - power / beside[1]) * line.length_us)


class News(NamedTuple):
    """A signal that nobody knew of, and where it is."""

    #: The band that is listened to.
    low_hz: float
    high_hz: float
    #: A lockout that reaches into this part of it silences it.
    core: tuple[float, float]
    #: What it is received as, and how wide that is.
    mode: ReceiveMode
    width_hz: int
    #: That of its channel. Without a channel it is measured.
    frequency_hz: int | None = None


class Signal:
    """One signal, as far as it was heard. ``at`` is the time on the clock of the scan."""

    def __init__(self, line: Line, level: Bar, place: News, at: float) -> None:
        self.event_id = new_id(IdKind.EVENT)
        self.low_hz, self.high_hz, self.core = place.low_hz, place.high_hz, place.core
        self._place = place
        self.last_us = line.end_us
        #: The first two and the last two lines in which it was, each with its power.
        self._begin: list[tuple[Line, float]] = []
        self._end: list[tuple[Line, float]] = []
        self._heard_us = self._energy = self._noise = self._peak = 0.0
        #: The noise in the last line, for each hertz.
        self._noise_now = 0.0
        self._shape = self._longest = _Shape(line, *self._places(line))
        self._overload = self._simulated = False
        self.cut_start = False
        self.cut_end = False
        self.over = False
        #: Since when it is heard without the radio being tuned to another place, and when
        #: it was heard last.
        self.here_at = self.heard_at = at
        #: The scan has stayed with it for as long as it should.
        self.had = False
        #: Up to when others have been told of it.
        self.told_us = line.end_us
        self.add(line, level, at)

    @property
    def middle_hz(self) -> float:
        """That of its band. It does not change with what is heard."""
        return (self.low_hz + self.high_hz) / 2

    @property
    def frequency_hz(self) -> int:
        if self._place.frequency_hz is not None:
            return self._place.frequency_hz
        return max(0, round(self._longest.measured()[0]))

    @property
    def level(self) -> float:
        """The highest power that it had."""
        return self._peak

    @property
    def channel(self) -> AudioChannel:
        """What it is received as."""
        mode, width_hz, frequency_hz = self._place.mode, self._place.width_hz, self.frequency_hz
        if self._place.frequency_hz is None:
            # What was found is its middle, and a sideband lies beside its frequency.
            aside_hz = sum(mode.band(width_hz, width_hz)) // 2 - width_hz
            frequency_hz = max(0, frequency_hz - aside_hz)
        noise = self._noise_now * width_hz
        above_db = decibels(1 + self._end[-1][1] / noise)
        above_db = max(_LEAST_SQUELCH_DB, min(_SQUELCH_DB, above_db / 2))
        return AudioChannel(
            frequency_hz=frequency_hz,
            mode=mode,
            bandwidth_hz=width_hz,
            squelch_dbfs=min(_LOUDEST_DBFS, round(_dbfs(noise) + above_db, 1)),
        )

    def _places(self, line: Line) -> tuple[int, int]:
        return line.places(self.low_hz, self.high_hz)

    def is_hidden(self, line: Line) -> bool:
        """Whether the loudest point of its band is the middle of the radio. Then this could
        be what the radio makes there itself."""
        first, last = self._places(line)
        part = line.levels[first:last]
        return bool(part) and abs(first + part.index(max(part)) - line.middle) <= MIDDLE

    def is_on(self, line: Line, level: Bar) -> bool:
        first, last = self._places(line)
        if max(line.levels[first:last], default=0) < level.closes:
            return False
        if level.whole_closes == -math.inf:
            return True
        whole = power_of(line, line.powers(first, last), level.noise_dbfs)
        return decibels(whole) >= level.whole_closes

    def add(self, line: Line, level: Bar, at: float) -> None:
        """It is in this line."""
        self.heard_at = at
        first, last = self._places(line)
        noise = 10 ** (level.noise_dbfs / 10)
        powers = line.powers(first, last)
        whole = power_of(line, powers, level.noise_dbfs)
        if len(self._begin) < 2:
            self._begin.append((line, whole))
        self._end = [*self._end[-1:], (line, whole)]
        self._peak = max(self._peak, whole)
        self._energy += whole * line.heard_us
        self._noise_now = noise / line.noise_points / line.point_hz
        self._noise += self._noise_now * line.heard_us
        self._heard_us += line.heard_us
        self.last_us = line.end_us
        self._overload |= line.overload
        self._simulated |= line.simulated
        self.cut_end = False
        if self._shape.grid != (line.low_hz, line.point_hz, first, last):
            self._shape = _Shape(line, first, last)
        self._shape.add([power - noise for power in powers], line.heard_us)
        if self._shape.heard_us >= self._longest.heard_us:
            self._longest = self._shape

    def _times(self) -> tuple[int, int]:
        """When it began and when it ended. A line that it does not fill shows it weaker
        than the one beside it, and by so much it began later or ended earlier."""
        begin, end = self._begin[0][0].start_us, self.last_us
        if len(self._begin) == 2 and not self.cut_start:
            begin += _missing_us(self._begin[0], self._begin[1])
        if self.over and not self.cut_end and len(self._end) == 2:
            end -= _missing_us(self._end[1], self._end[0])
        return begin, max(begin, end)

    def record(self, job: ScanJob) -> SignalEvent:
        """What there is to say about it now."""
        self.told_us = self.last_us
        begin_us, end_us = self._times()
        width = max(1, round(self._longest.measured()[1]))
        heard, last = self._heard_us or 1.0, _time(end_us)
        mean = _dbfs(self._energy / heard)
        return SignalEvent(
            event_id=self.event_id,
            device_id=job.device_id,
            started_at=_time(begin_us),
            ended_at=last if self.over else None,
            last_heard_at=last,
            # In whole lines, and those at both ends it does not fill.
            heard_s=min(self._heard_us, end_us - begin_us) / 1e6,
            cut_start=self.cut_start,
            cut_end=self.cut_end,
            frequency_hz=self.frequency_hz,
            bandwidth_hz=width,
            peak_dbfs=max(mean, _dbfs(self._peak)),
            mean_dbfs=mean,
            noise_dbfs=_dbfs(self._noise / heard * width),
            overload=self._overload,
            job_id=job.job_id,
            simulated=self._simulated,
        )
