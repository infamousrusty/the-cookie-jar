"""Lines of a waterfall from a radio that does not hear without a break.

It delivers single bursts of samples, or spectra that it has worked out itself. Between two
of them it was deaf, or looked away. So a line says how much of its time went into it, and
nothing in between is made up: a line ends with a burst, and never without one.

Places are counted in samples as for a stream, by the time that each burst has. What the radio
leaves out on purpose is not lost. It is only not in the line.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Iterator
from typing import Final, NamedTuple

import numpy as np

from ..contracts.streaming import SpectrumView, Window
from ..link.samples import Drawn
from .convert import Samples
from .spectrum import Cut, Line, Pieces, Power

#: Fewer points are no spectrum.
_LEAST: Final = 16


class _Part(NamedTuple):
    """What one burst says about each frequency."""

    #: The mean of all its pieces, in the order of the transform.
    power: Power
    #: How many independent pieces that is worth.
    looks: float
    #: The samples that went into it.
    used: int
    window: Window


def _of_burst(samples: Samples, view: SpectrumView) -> _Part | None:
    """The power in the pieces of a burst. They overlap by half, because the window would
    leave out much of what little there is."""
    size = int(view.size)
    while size > len(samples):
        size //= 2
    if size < _LEAST:
        return None
    pieces = Pieces[None]((size, view.window, size // 2), 0, 1)
    count = (len(samples) - size) // pieces.step + 1
    power: Power = pieces.power(samples, count).mean(axis=0)
    alike = pieces.alike
    common = sum((count - lag) * alike[lag] for lag in range(1, min(count, len(alike))))
    return _Part(
        power=power,
        looks=count / (1 + 2 * common / count),
        used=size + (count - 1) * pieces.step,
        window=view.window,
    )


def _of_spectrum(drawn: Drawn) -> _Part:
    """The same from a spectrum that is finished."""
    levels = drawn.floor_dbfs + drawn.step_db * np.arange(256, dtype=np.float64)
    table = (10 ** (levels / 10)).astype(np.float32)
    power: Power = np.take(table, np.frombuffer(drawn.levels, np.uint8))
    middle = len(power) // 2
    return _Part(
        power=np.concatenate((power[middle:], power[:middle])),
        looks=float(drawn.transforms),
        used=min(drawn.spanned, drawn.transforms * len(power)),
        window=Window.HANN,
    )


class _Watcher:
    """What one of them has seen since the last line."""

    def __init__(self, view: SpectrumView, rate: int) -> None:
        self.view = view
        self._rate = rate
        self._from = round(view.settle_s * rate)
        #: Where the line begins, and the place that it has to reach. The first one is the
        #: first burst, so that whoever has just tuned the radio sees something at once.
        self._start = self._due = -1
        self._origin = 0
        self._begin()
        self._mean: Power | None = None
        self._empty = 1.0
        #: How far the mean is off, where one independent piece is 1.
        self._variance = 0.0

    def _begin(self) -> None:
        self._sum: Power | None = None
        self._looks = 0.0
        self._used = self._lost = 0
        self._overload = False

    def take(self, part: _Part, start: int, end: int, lost: int, *, overload: bool) -> Line | None:
        """Take in what was heard between these two places."""
        if start < self._from:
            return None
        if self._start < 0:
            # What was lost before the first one is in no line.
            self._start = self._origin = self._due = start
            lost = 0
        if self._sum is not None and len(self._sum) != len(part.power):
            self._begin()
        weighted: Power = part.power * np.float32(part.looks)
        self._sum = weighted if self._sum is None else self._sum + weighted
        self._looks += part.looks
        self._used += part.used
        self._lost += lost
        self._overload |= overload
        if end < self._due:
            return None
        line = self._line(self._sum, end, part.window)
        self._start = end
        self._begin()
        self._plan(end)
        return line

    def _plan(self, place: int) -> None:
        """The place that the next line has to reach. Lines come no faster than this watcher
        wants them, and no faster than the radio delivers."""
        number = (place - self._origin) * self.view.frames_per_s // self._rate + 1
        self._due = self._origin + -(-number * self._rate // self.view.frames_per_s)

    def _line(self, total: Power, end: int, window: Window) -> Line:
        fresh = total / np.float32(self._looks)
        share, length = 1.0, end - self._start
        if self.view.averaging_s > 0:
            left = math.exp(-length / self._rate / self.view.averaging_s)
            if self._mean is None or len(self._mean) != len(fresh):
                self._mean, self._empty = None, 1.0
            self._empty *= left
            share = (1 - left) / (1 - self._empty)
            if self._mean is not None:
                fresh = self._mean + np.float32(share) * (fresh - self._mean)
            self._mean = fresh
        self._variance = (1 - share) ** 2 * self._variance + share**2 / self._looks
        middle = len(fresh) // 2
        return Line(
            power=np.concatenate((fresh[middle:], fresh[:middle])),
            start=self._start,
            length=length,
            used=min(self._used, length),
            lost=self._lost,
            overload=self._overload,
            looks=1 / self._variance,
            window=window,
        )


class Moments[K: Hashable]:
    """The spectrum of one radio with one setting, from what it hears now and then. It is used
    as a :class:`~.spectrum.Spectrometer` is."""

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._watchers: dict[K, _Watcher] = {}
        #: Where the last burst has ended, and a place with its time.
        self._end = 0
        self._anchor: tuple[int, int] | None = None
        #: It is never too much work, so nothing is ever left out.
        self.slowed: dict[Cut, int] = {}

    @property
    def place(self) -> int:
        """Where the last burst has ended."""
        return self._end

    def arrive(self, lost: int, start_us: int) -> int:
        """The place of a burst that began at this time."""
        place = 0
        if self._anchor is not None:
            before, at_us = self._anchor
            place = before + (start_us - at_us) * self._rate // 1_000_000
        if place < self._end:
            # The clock is not that exact, or somebody has set it back.
            place = self._end
        self._anchor = (place, start_us)
        self._end = place
        return place

    def watch(self, key: K, view: SpectrumView) -> None:
        self._watchers[key] = _Watcher(view, self._rate)

    def unwatch(self, key: K) -> None:
        self._watchers.pop(key, None)

    def ease(self, share: float) -> None:
        """Nothing can be left out of so little."""

    def recover(self) -> None:
        """Nothing was left out."""

    def begin_count(self) -> None:
        """Nothing is counted."""

    def feed(
        self, heard: Samples | Drawn, lost: int = 0, *, overload: bool = False
    ) -> Iterator[tuple[K, Line]]:
        """Take in a burst, or a finished spectrum, that has arrived."""
        start = self._end
        self._end += heard.spanned if isinstance(heard, Drawn) else len(heard)
        parts: dict[tuple[int, Window], _Part | None] = {}
        for key, watcher in self._watchers.items():
            if isinstance(heard, Drawn):
                # It is what it is, whatever size and window somebody would like.
                kind = (0, Window.HANN)
            else:
                kind = (watcher.view.size, watcher.view.window)
            if kind not in parts:
                parts[kind] = (
                    _of_spectrum(heard)
                    if isinstance(heard, Drawn)
                    else _of_burst(heard, watcher.view)
                )
            part = parts[kind]
            if part is None:
                continue
            line = watcher.take(part, start, self._end, lost, overload=overload)
            if line is not None:
                yield key, line
