"""Single channels out of the band that a radio hears.

The band is transformed once, however many channels are wanted: a channel is the part of
the transform round its frequency, times its filter, transformed back. That is the filter
itself, and no approximation of it (overlap-save). What a further channel costs depends on
how wide it is, and not on how fast the radio is.

The transform is as long as a fiftieth of a second. So every channel has a rate that is a
multiple of 200 samples per second, 48,000 included, and nothing needs to be resampled.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import Final, NamedTuple

import numpy as np
import numpy.typing as npt

from ..contracts import ContractError
from .convert import Samples

#: Transforms in a second, if they did not overlap. Also the distance of their points.
_POINT_HZ: Final = 50
#: This part of a transform repeats the one before, and is as long as the filter.
_OVERLAP: Final = 4
#: How far a filter keeps down what is beside its channel.
_STOP_DB: Final = 80.0
#: Between what a filter lets through and what it stops. A filter of 5 milliseconds needs
#: this much, by the formula of J. F. Kaiser, 1974.
EDGE_HZ: Final = (_STOP_DB - 7.95) / (2 * math.pi * 2.285) * _POINT_HZ * _OVERLAP
#: A longer hole is left out, a shorter one is silence.
_LONGEST_HOLE_S: Final = 1.0
_SLOWEST: Final = 10_000
#: A filter is worked out at so many times the rate of its channel.
_FINER: Final = 4


class Spectrum(NamedTuple):
    """A piece of the band. ``place`` counts samples from the first one of all. There are
    no points if nothing of it has been heard."""

    points: Samples | None
    place: int
    #: Where samples are missing: from ... to, in samples of what this piece is good for.
    #: The filters still ring there with what was before.
    missing: tuple[tuple[int, int], ...] = ()


class Band:
    """All that one radio hears with one setting."""

    def __init__(self, rate: int) -> None:
        if rate < _SLOWEST:
            raise ContractError("out_of_range", "sample_rate_sps")
        self.rate = rate
        #: With rates that are no multiple of 200 this is not exactly a fiftieth of a
        #: second, and the rates of the channels are off by as much: 0.04 % at most at
        #: 250,000 samples a second. A channel says which rate it has.
        self.length = _OVERLAP * round(rate / (_OVERLAP * _POINT_HZ))
        self.overlap = self.length // _OVERLAP
        self._place = -self.overlap
        self._kept: Samples = np.zeros(self.overlap, np.complex64)
        #: Places without samples, from ... to. Before the first one there are none.
        self._holes = [(self._place, 0)]

    def feed(self, samples: Samples, lost: int = 0) -> Iterator[Spectrum]:
        """Take in what follows, after so many lost samples."""
        if lost > _LONGEST_HOLE_S * self.rate:
            self._place += len(self._kept) + lost - self.overlap
            self._kept = np.zeros(self.overlap, np.complex64)
            self._holes = [(self._place, self._place + self.overlap)]
        elif lost:
            yield from self._leave_out(lost)
        yield from self._take(samples)

    def _leave_out(self, lost: int) -> Iterator[Spectrum]:
        """Go on after a hole. It is cheap, because samples are lost when there is too much
        to do, and nothing would be won if the hole took as long as they."""
        step = self.length - self.overlap
        begin = self._place + len(self._kept)
        self._holes.append((begin, begin + lost))
        while lost:
            if self._place >= begin and lost >= step:
                yield Spectrum(None, self._place, ((0, step),))
                self._place += step
                lost -= step
            else:
                more = min(lost, self.length - len(self._kept))
                yield from self._take(np.zeros(more, np.complex64))
                lost -= more

    def _take(self, samples: Samples) -> Iterator[Spectrum]:
        self._kept = np.concatenate((self._kept, samples))
        step = self.length - self.overlap
        first = 0
        while first + self.length <= len(self._kept):
            place = self._place + first
            missing = self._missing(place)
            whole = (0, step) in missing
            points = None if whole else np.fft.fft(self._kept[first : first + self.length])
            yield Spectrum(points, place, missing)
            first += step
        self._kept = self._kept[first:].copy()
        self._place += first
        self._holes = [hole for hole in self._holes if hole[1] > self._place]

    def _missing(self, place: int) -> tuple[tuple[int, int], ...]:
        """What the holes spoil of the piece that begins at this place."""
        first, size = place + self.overlap, self.length - self.overlap
        # Whatever a filter gives is made of the samples of one overlap before it.
        spoilt = ((low - first, high + self.overlap - first) for low, high in self._holes)
        return tuple(
            (max(0, low), min(size, high)) for low, high in spoilt if low < size and high > 0
        )


class Channel:
    """One channel. It gives its samples with its middle at zero."""

    def __init__(self, band: Band, *, offset_hz: float, width_hz: int, rate_sps: int) -> None:
        """``width_hz`` passes without loss, and :data:`EDGE_HZ` beyond it on either side
        nothing does."""
        points = rate_sps // _POINT_HZ
        if rate_sps % (_OVERLAP * _POINT_HZ) or points > band.length:
            raise ContractError("out_of_range", "rate_sps")
        if width_hz <= 0 or width_hz + 2 * EDGE_HZ > points * band.rate / band.length:
            raise ContractError("out_of_range", "width_hz")
        if abs(offset_hz) + width_hz / 2 > band.rate / 2:
            raise ContractError("out_of_range", "offset_hz")
        self._band = band
        self._points = points
        self._middle = round(offset_hz * band.length / band.rate)
        #: What the middle point is off by, in turns for each sample of the band.
        self._rest = offset_hz / band.rate - self._middle / band.length
        self._where = np.arange(self._middle - points // 2, self._middle - points // 2 + points)
        self._where %= band.length
        self._filter = _filter(band, width_hz, points, self._rest)
        self.rate_sps = points * band.rate / band.length
        #: So many samples come out for each piece.
        self.piece = points - points // _OVERLAP

    def cut(self, spectrum: Spectrum) -> Samples:
        """The samples of this piece. They follow those of the piece before. Where samples of
        the radio are missing there is nothing at all: neither what a filter makes of the
        end of a signal, nor what the end of a strong one beside it leaves in every channel."""
        band = self._band
        if spectrum.points is None:
            return np.zeros(self.piece, np.complex64)
        part = np.fft.ifft(np.fft.ifftshift(spectrum.points[self._where] * self._filter))
        # The beginning lacks what came before it. The piece before had it all.
        part = part[self._points // _OVERLAP :]
        # Each piece begins at its own angle. Whole numbers keep it right for ever.
        begin = (self._middle * spectrum.place % band.length) / band.length
        begin += self._rest * (spectrum.place + band.overlap) % 1.0
        step = self._rest * band.length / self._points
        turns = begin + step * np.arange(len(part))
        turned: Samples = part * np.exp(-2j * np.pi * turns).astype(np.complex64)
        for low, high in spectrum.missing:
            share = self._points / band.length
            turned[math.floor(low * share) : math.ceil(high * share)] = 0
        return turned


def _filter(band: Band, width_hz: int, points: int, rest: float) -> npt.NDArray[np.complex64]:
    """The filter in the points of the channel, for a transform back of that size. Its
    middle lies where the channel is, which is ``rest`` beside a point.

    It is worked out at a few times the rate of the channel and not at that of the radio.
    That is the same to 100 dB, and whoever turns the knob costs a fast radio no more than a
    slow one."""
    length = min(band.length, _FINER * points)
    overlap = length // _OVERLAP
    # Of these samples there are ``length`` in a transform, as there are of the band.
    rate, rest = band.rate * length / band.length, rest * band.length / length
    places = np.arange(overlap + 1) - overlap / 2
    # The edge is half way down in the middle between passing and stopping.
    share = (width_hz + EDGE_HZ) / rate
    beta = 0.1102 * (_STOP_DB - 8.7)
    taps = share * np.sinc(share * places) * np.kaiser(overlap + 1, beta)
    taps /= taps.sum()
    whole = np.fft.fft(taps * np.exp(2j * np.pi * rest * places), length)
    near = np.arange(-(points // 2), points - points // 2) % length
    scaled: npt.NDArray[np.complex64] = (whole[near] * points / band.length).astype(np.complex64)
    return scaled
