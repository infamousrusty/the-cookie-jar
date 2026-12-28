"""From samples to lines of a waterfall, for several watchers at once.

The stream is cut into pieces of the size of the transform, one after the other, and
the power of each piece is worked out once for all watchers who want the same size and
window. A line is the mean power of all pieces since the line before. So a signal that is
as long as a piece is in a line wherever it falls, and not only when it meets one of a few
snapshots. A shorter one can fall between two pieces, where the window lets little through.

If a line is shorter than one transform, the pieces overlap, and a line is one piece.

Places in the stream are counted in samples since the beginning, lost ones included.
"""

from __future__ import annotations

import math
import time
from collections.abc import Hashable, Iterator, Mapping
from typing import Final, NamedTuple

import numpy as np
import numpy.typing as npt

from ..contracts.streaming import SpectrumView, Window
from .convert import Samples
from .windows import shape

Power = npt.NDArray[np.float32]
#: How the stream is cut: the size, the window, and the samples between two beginnings.
Cut = tuple[int, Window, int]

#: Samples in one go. More than fit into the cache of a processor take longer.
_AT_ONCE: Final = 65_536
#: However slow the machine is, one piece of so many is worked out.
_FEWEST: Final = 64


class Line(NamedTuple):
    """The power at each frequency over some time, 1.0 being a carrier of full scale."""

    #: The lowest frequency first.
    power: Power
    #: Where the time begins, and how long it is.
    start: int
    length: int
    #: The samples of this time that went into the line, and those that were lost.
    used: int
    lost: int
    #: Whether the radio was at its limit in this time.
    overload: bool
    #: How many independent pieces the mean is worth.
    looks: float
    #: How the samples of each piece were weighted.
    window: Window


class _Doubt:
    """How far a mean of noise can be off: its variance, where that of one piece is 1.

    Pieces that overlap have heard partly the same. So the mean of two of them is worth
    less than two, within a line and from one line to the next.
    """

    def __init__(self) -> None:
        self.variance = 0.0
        #: How much the mean has in common with each of the pieces that come next.
        self._ahead: list[float] = []

    def add(self, pieces: int, share: float, alike: tuple[float, ...]) -> None:
        """The mean of these pieces becomes this share of the mean. ``alike`` says how much
        a piece has in common with itself, the next one, the one after that, and so on."""
        within = sum((pieces - lag) * alike[lag] for lag in range(1, min(pieces, len(alike))))
        line = (1 + 2 * within / pieces) / pieces
        common = sum(self._ahead[:pieces]) / pieces
        rest = 1 - share
        self.variance = rest**2 * self.variance + share**2 * line + 2 * share * rest * common
        later = self._ahead[pieces:] + [0.0] * len(alike)
        self._ahead = [
            rest * later[lag - 1] + share * sum(alike[lag : lag + pieces]) / pieces
            for lag in range(1, len(alike))
        ]


class _Watcher:
    """What one of them has seen since the last line."""

    def __init__(self, view: SpectrumView, rate: int) -> None:
        self.view = view
        self._rate = rate
        self._sum: Power | None = None
        self._pieces = self._used = self._lost = 0
        self._start = self._end = self._origin = self._due = -1
        #: Nothing before this place counts. The setting began at the place 0.
        self._from = round(view.settle_s * rate)
        #: Where the line before has ended, and the last piece.
        self._line_end = self._piece_end = -1
        #: In this line, and in the samples that come now.
        self._overload = self._overload_now = False
        self._mean: Power | None = None
        #: The share of the mean that belongs to the time before there was any line.
        self._empty = 1.0
        self._doubt = _Doubt()

    def expect(self, lost: int, overload: bool) -> None:
        """What there is to know of the samples that come now."""
        self._lost += lost
        self._overload_now = overload
        self._overload |= overload

    def take(self, power: Power, start: int, step: int, alike: tuple[float, ...]) -> Iterator[Line]:
        """Take in pieces that begin so many samples apart."""
        if start < self._from:
            early = min(len(power), -(-(self._from - start) // step))
            power, start = power[early:], start + early * step
        if not len(power):
            return
        size = power.shape[1]
        # A piece stands for those that are left out after it.
        cover = max(step, size)
        if self._origin < 0:
            self._origin = self._end = start
            self._plan(start)
            # What was lost before the first piece is in no line.
            self._lost = 0
        row = 0
        while row < len(power):
            first = start + row * step
            # The piece with which the line reaches its end belongs to it.
            before_end = max(0, -(-(self._due - first - cover) // step))
            part = power[row : row + before_end + 1]
            total: Power = part.sum(axis=0)
            if self._sum is None:
                self._start = min(first, self._end)
            else:
                total += self._sum
                # What two pieces share went into the line once.
                self._used -= max(0, self._piece_end - first)
            self._sum = total
            self._pieces += len(part)
            self._used += (len(part) - 1) * min(step, size) + size
            row += len(part)
            last = start + (row - 1) * step
            self._piece_end, self._end = last + size, last + cover
            if self._end >= self._due:
                yield self._line(total, alike)
                self._plan(self._end)

    def _plan(self, place: int) -> None:
        """The end of the line that begins here. Lines keep their distance on average,
        although a piece seldom ends exactly where a line should."""
        number = (place - self._origin) * self.view.frames_per_s // self._rate + 1
        self._due = self._origin + -(-number * self._rate // self.view.frames_per_s)

    def _line(self, total: Power, alike: tuple[float, ...]) -> Line:
        fresh = total / np.float32(self._pieces)
        share = 1.0
        if self.view.averaging_s > 0:
            if self._mean is None:
                self._line_end = self._start
            # Lines can overlap, so the time since the last one counts, and not how long
            # this one is.
            passed = (self._end - self._line_end) / self._rate
            left = math.exp(-passed / self.view.averaging_s)
            self._empty *= left
            # So the first lines count as much as they should, and not more because there
            # was nothing before them.
            share = (1 - left) / (1 - self._empty)
            if self._mean is not None:
                fresh = self._mean + np.float32(share) * (fresh - self._mean)
            self._mean = fresh
        self._doubt.add(self._pieces, share, alike)
        middle = len(total) // 2
        line = Line(
            power=np.concatenate((fresh[middle:], fresh[:middle])),
            start=self._start,
            length=self._end - self._start,
            used=self._used,
            lost=self._lost,
            overload=self._overload,
            looks=1 / self._doubt.variance,
            window=self.view.window,
        )
        self._line_end = self._end
        self._sum, self._pieces, self._used, self._lost = None, 0, 0, 0
        self._overload = self._overload_now
        return line


class Pieces[K: Hashable]:
    """The stream cut in one way, for all watchers who want that."""

    def __init__(self, cut: Cut, place: int, one_of: int) -> None:
        self.size, window, self._hop = cut
        self.next = place
        self.watchers: dict[K, _Watcher] = {}
        #: The seconds of work that this has taken, with what is made of the lines.
        self.cost = 0.0
        self._weights = shape(window, self.size).weights
        self.leave_out(one_of)

    def leave_out(self, one_of: int) -> None:
        """Work out one piece of so many from now on. If that is less than one for each
        line, there are fewer lines."""
        self.step = self._hop * one_of
        self.alike = _alike(self._weights, self.step)

    def power(self, samples: Samples, count: int) -> Power:
        """The power of each piece at each frequency."""
        cut = np.lib.stride_tricks.sliding_window_view(samples, self.size)[:: self.step][:count]
        turned = cut * self._weights
        np.fft.fft(turned, axis=1, out=turned)
        parts = turned.view(np.float32).reshape(count, self.size, 2)
        power: Power = np.einsum("ijk,ijk->ij", parts, parts)
        return power


def _alike(weights: npt.NDArray[np.float32], step: int) -> tuple[float, ...]:
    """How much the power of noise in a piece has in common with that in the pieces that
    begin one step later, two steps later, and so on, as far as they overlap."""
    own = float(np.dot(weights, weights))
    return tuple(
        (float(np.dot(weights[place:], weights[: len(weights) - place])) / own) ** 2
        for place in range(0, len(weights), step)
    )


class Spectrometer[K: Hashable]:
    """The spectrum of one radio with one setting. Another setting needs another one, so
    nothing that was heard before a change can be in a line after it."""

    def __init__(self, rate: int, slowed: Mapping[Cut, int] | None = None) -> None:
        self._rate = rate
        self._cuts: dict[Cut, Pieces[K]] = {}
        self._kept: Samples = np.empty(0, np.complex64)
        self._first = 0
        #: Of what pieces are left out: one of so many is worked out. This is kept when
        #: nobody watches any more, or a new view would begin with all the work again.
        self.slowed: dict[Cut, int] = dict(slowed or {})

    @property
    def place(self) -> int:
        """Where the next sample belongs."""
        return self._first + len(self._kept)

    def watch(self, key: K, view: SpectrumView) -> None:
        """Begin to give lines to a watcher, or other lines from now on."""
        self.unwatch(key)
        hop = max(1, min(view.size, self._rate // view.frames_per_s))
        cut = (view.size, view.window, hop)
        if cut not in self._cuts:
            self._cuts[cut] = Pieces(cut, self.place, self.slowed.get(cut, 1))
        self._cuts[cut].watchers[key] = _Watcher(view, self._rate)

    def unwatch(self, key: K) -> None:
        for cut, pieces in list(self._cuts.items()):
            pieces.watchers.pop(key, None)
            if not pieces.watchers:
                del self._cuts[cut]

    def arrive(self, lost: int, start_us: int) -> int:
        """The place of samples that come now, after so many lost ones."""
        return self.place + lost

    # --- on a machine that is too slow ---

    def ease(self, share: float) -> None:
        """Do with this share of the work of late. What takes little goes on as it is, and
        pieces are left out of what takes the most, so a view that is dear is no burden
        for whoever has another one."""
        costs = sorted(one.cost for one in self._cuts.values())
        left, each = share * sum(costs), 0.0
        for place, cost in enumerate(costs):
            each = left / (len(costs) - place)
            if cost > each:
                break
            left -= cost
        for cut, one in self._cuts.items():
            if one.cost > each > 0:
                more = 2 ** math.ceil(math.log2(one.cost / each))
                self.slowed[cut] = min(_FEWEST, self.slowed.get(cut, 1) * more)
                one.leave_out(self.slowed[cut])

    def recover(self) -> None:
        """There is time for twice the work."""
        self.slowed = {cut: one_of // 2 for cut, one_of in self.slowed.items() if one_of > 2}
        for cut, one in self._cuts.items():
            one.leave_out(self.slowed.get(cut, 1))

    def begin_count(self) -> None:
        """Forget what the work has taken so far."""
        for one in self._cuts.values():
            one.cost = 0.0

    # --- the work ---

    def feed(
        self, samples: Samples, lost: int = 0, *, overload: bool = False
    ) -> Iterator[tuple[K, Line]]:
        """Take in what follows, after so many lost samples, and give every line that is
        complete with it."""
        if lost:
            # No piece can have a hole. What was kept for the next one is left out.
            self._first = self.place + lost
            self._kept = samples
        elif len(self._kept):
            self._kept = np.concatenate((self._kept, samples))
        else:
            self._kept = samples
        for pieces in self._cuts.values():
            pieces.next = max(pieces.next, self._first)
            for watcher in pieces.watchers.values():
                watcher.expect(lost, overload)
        needed = self.place
        for pieces in self._cuts.values():
            begun = time.thread_time()
            yield from self._work(pieces)
            pieces.cost += time.thread_time() - begun
            needed = min(needed, pieces.next)
        self._kept = self._kept[needed - self._first :].copy()
        self._first = needed

    def _work(self, pieces: Pieces[K]) -> Iterator[tuple[K, Line]]:
        step, at_once = pieces.step, max(1, _AT_ONCE // pieces.size)
        while (count := (self.place - pieces.next - pieces.size) // step + 1) > 0:
            count = min(count, at_once)
            start = pieces.next
            power = pieces.power(self._kept[start - self._first :], count)
            pieces.next += count * step
            for key, watcher in pieces.watchers.items():
                for line in watcher.take(power, start, step, pieces.alike):
                    yield key, line
