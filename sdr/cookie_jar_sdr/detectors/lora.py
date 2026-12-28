"""Hears that somebody uses LoRa: Meshtastic, MeshCore, LoRaWAN and everything else with it.

Every LoRa transmission begins with the same thing at least eight times: a tone that rises
through the whole channel. A receiver finds it far below the noise by turning the rise back into
a level tone, and the length of the rise and the width of the channel are all that it needs for
that. This program does so for every combination that is in use, and says which one was there, at
what frequency and how strong.

It stops there. The data after the beginning is not read, so nothing here could be turned into a
receiver of messages by a setting.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from typing import Any, BinaryIO, Final, NamedTuple, TextIO

import numpy as np
import numpy.typing as npt

Samples = npt.NDArray[np.complex64]
Levels = npt.NDArray[np.float32]

WIDTHS_HZ: Final = (62_500, 125_000, 250_000)
#: The time of a rise is two to this power, divided by the width.
SPREADS: Final = (7, 8, 9, 10, 11, 12)
#: Rises that are looked at together. There are at least eight, and the first and the last may
#: be cut off.
_TOGETHER: Final = 6
#: The sum over them, each in parts of the noise beside it. In noise alone the largest of a
#: second is about 45, and was never 70 in the five minutes that were tried; how often it comes
#: to 100 is estimated from that, at far less than once a day. A receiver of messages needs a
#: signal of about the same strength.
_ENOUGH: Final = 100.0
#: No more than this from one of them.
_AT_MOST: Final = 30.0
#: In each of them the tone has to be the strongest far and wide, or nearly. In the data of a
#: strong transmission it is another one each time.
_NEARLY: Final = 0.7
#: And if the transmission is strong, this share of its power has to be in the tone. In the data
#: a part of a rise can agree with one before it, but never the whole.
_SHARE: Final = 0.5
#: How far noise alone can be off, in standard deviations.
_UNSURE: Final = 4.0
#: So long after a beginning, in rises, the same one can still be found by another combination.
_SAME: Final = 4
#: A narrower combination whose tone rises as fast fits into the data of a wider one now and
#: then. For so long after the beginning of a transmission it is not believed.
_DATA_S: Final = 2.0
_BLOCK_S: Final = 0.25
_FULL: Final = 32_768.0


class Found(NamedTuple):
    """The beginning of a transmission."""

    spreading_factor: int
    bandwidth_hz: int
    #: From the middle of what is heard here.
    offset_hz: float
    level_dbfs: float
    #: In samples since the start of the program.
    first: int
    last: int
    #: What of its energy is in the tones. The right combination has the most of it.
    energy: float


class _Search:
    """Looks for one combination."""

    def __init__(self, spread: int, width_hz: int, rate_sps: int) -> None:
        self.spread, self.width_hz, self._rate = spread, width_hz, rate_sps
        #: Steps of the frequency that make up the width of the channel.
        self._across = 1 << spread
        self.length = self._across * rate_sps // width_hz
        time = np.arange(self.length) / rate_sps
        slope = width_hz**2 / self._across
        turns = -width_hz / 2 * time + slope / 2 * time**2
        self._back = np.exp(-2j * np.pi * turns).astype(np.complex64)
        self._kept = np.zeros(0, np.complex64)
        self._place = 0
        zeros = np.zeros((_TOGETHER - 1, self.length), np.float32)
        self._clear, self._pairs, self._later = zeros, zeros, zeros

    def feed(self, samples: Samples) -> Iterator[Found]:
        whole = np.concatenate((self._kept, samples))
        rounds = len(whole) // self.length
        self._kept = whole[rounds * self.length :].copy()
        if rounds == 0:
            return
        rows = whole[: rounds * self.length].reshape(rounds, self.length)
        tones = np.abs(np.fft.fft(rows * self._back, axis=1)).astype(np.float32)
        # We do not know where a rise begins. So each piece holds the end of one and the
        # beginning of the next, and turned back they are two tones, a whole width apart.
        later = np.roll(tones, self._across, axis=1)
        pairs = tones + later
        clear = np.minimum(pairs**2 / self._noise(tones), np.float32(_AT_MOST))
        clear = np.concatenate((self._clear, clear))
        pairs = np.concatenate((self._pairs, pairs))
        later = np.concatenate((self._later, later))
        for last in range(_TOGETHER - 1, len(clear)):
            rises = slice(last - _TOGETHER + 1, last + 1)
            together = clear[rises].sum(axis=0)
            if together.max() >= _ENOUGH:
                at = int((pairs[rises].sum(axis=0) * (together >= _ENOUGH)).argmax())
                if self._is_beginning(pairs[rises], later[rises], at):
                    end = self._place + (last - _TOGETHER + 2) * self.length
                    yield self._found(at, pairs[rises, at], later[rises, at], end)
        keep = _TOGETHER - 1
        self._clear, self._pairs, self._later = clear[-keep:], pairs[-keep:], later[-keep:]
        self._place += rounds * self.length

    def _noise(self, tones: Levels) -> Levels:
        """The mean power beside every tone. A strong signal of another sort fills a whole
        part of the band after the turning back, and must not look like a tone."""
        size = self._across // 2
        parts = (tones**2).reshape(len(tones), -1, size).mean(axis=2)
        beside = np.maximum(
            parts, np.maximum(np.roll(parts, 1, axis=1), np.roll(parts, -1, axis=1))
        )
        # And that beside the second tone, or a strong first one would be a pair with nothing.
        both = np.maximum(beside, np.roll(beside, self._across // size, axis=1))
        return np.repeat(both, size, axis=1) + np.float32(1e-12)

    def _is_beginning(self, pairs: Levels, later: Levels, at: int) -> bool:
        """Whether it is the same whole rise each time."""
        there = pairs[:, np.arange(at - 1, at + 2) % self.length]
        round_it = np.arange(at - self._across, at + self._across + 1) % self.length
        if (there.max(axis=1) < _NEARLY * pairs[:, round_it].max(axis=1)).any():
            return False
        # All that the transmission can reach, and how much of that is noise.
        half = min(2 * self._across, self.length // 2)
        power = (pairs - later)[:, np.arange(at - half, at + half) % self.length] ** 2
        noise = np.median(power, axis=1) / np.log(2)
        most = power.shape[1] + _UNSURE * power.shape[1] ** 0.5
        signal = power.sum(axis=1) - most * noise
        return bool(((there**2).sum(axis=1) >= _SHARE * signal).all())

    def _inside(self, hertz: float) -> float:
        """What lies beyond one edge of the band comes in at the other one."""
        return (hertz + self._rate / 2) % self._rate - self._rate / 2

    def _found(self, at: int, pairs: Levels, later: Levels, end: int) -> Found:
        # The share of the second tone says where in the rise a piece begins.
        share = float(later.sum() / pairs.sum())
        middle = self._inside(at * self._rate / self.length - self.width_hz * share)
        if self._rate == 2 * self.width_hz:
            # Then nobody can tell which tone is the second one. A channel as wide as half of
            # all that is heard here cannot be far from the middle.
            other = self._inside(middle + 2 * self.width_hz * share)
            middle = min(middle, other, key=abs)
        level = float(pairs.mean()) / self.length
        return Found(
            spreading_factor=self.spread,
            bandwidth_hz=self.width_hz,
            offset_hz=middle,
            level_dbfs=20 * float(np.log10(max(level, 1e-9))),
            first=end - _TOGETHER * self.length,
            last=end,
            energy=level**2 * self.length,
        )


class Detector:
    """Looks for all combinations, and gives every transmission once."""

    def __init__(self, rate_sps: int) -> None:
        if rate_sps % WIDTHS_HZ[0] or rate_sps < 2 * WIDTHS_HZ[0]:
            raise ValueError("this rate is not a multiple of the channels")
        self._searches = [
            _Search(spread, width, rate_sps)
            for width in WIDTHS_HZ
            if 2 * width <= rate_sps
            for spread in SPREADS
        ]
        self._longest = (_TOGETHER + 1) * max(one.length for one in self._searches)
        self._place = 0
        #: Beginnings that others may still join, each as the best one, and how long it lasts.
        self._open: list[tuple[Found, int]] = []
        self._data = int(_DATA_S * rate_sps)
        self._recent: list[Found] = []

    def feed(self, samples: Samples) -> list[Found]:
        """The transmissions that nothing can be added to any more."""
        for search in self._searches:
            for found in search.feed(samples):
                self._join(found, _SAME * search.length)
        self._place += len(samples)
        return self._over(self._place - self._longest)

    def end(self) -> list[Found]:
        return self._over(self._place + 2 * self._longest)

    def _join(self, found: Found, near: int) -> None:
        """Another combination hears a part of the same rises, and never as much of them."""
        last = found.last + near
        rest = []
        for best, until in self._open:
            width = (best.bandwidth_hz + found.bandwidth_hz) / 2
            apart = abs(best.offset_hz - found.offset_hz)
            if apart < width and found.first <= until and best.first <= last:
                last = max(last, until)
                found = best if best.energy >= found.energy else found
            else:
                rest.append((best, until))
        self._open = [*rest, (found, last)]

    def _over(self, place: int) -> list[Found]:
        done = [found for found, until in self._open if until <= place]
        self._open = [one for one in self._open if one[1] > place]
        news = []
        for found in sorted(done, key=lambda found: found.first):
            self._recent = [one for one in self._recent if one.last + self._data > found.first]
            if not any(_is_part(found, one) for one in self._recent):
                self._recent.append(found)
                news.append(found)
        return news


def _is_part(small: Found, large: Found) -> bool:
    """Whether the small one can be a piece of the data of the large one."""
    times = large.bandwidth_hz // small.bandwidth_hz
    return (
        times > 1
        and 1 << (max(0, large.spreading_factor - small.spreading_factor)) == times**2
        and abs(large.offset_hz - small.offset_hz) < large.bandwidth_hz
    )


def _written(found: Found) -> str:
    return json.dumps(
        {
            "spreading_factor": found.spreading_factor,
            "bandwidth_hz": found.bandwidth_hz,
            # It is not known better than that.
            "offset_hz": round(found.offset_hz / 5_000) * 5_000,
            "level_dbfs": round(found.level_dbfs, 1),
        }
    )


def listen(source: BinaryIO, out: TextIO, rate_sps: int) -> None:
    """Read until the input ends. Samples are pairs of signed 16-bit numbers."""
    detector = Detector(rate_sps)

    def say(some: list[Found]) -> None:
        for found in some:
            print(_written(found), file=out, flush=True)

    while raw := source.read(4 * int(rate_sps * _BLOCK_S)):
        numbers: npt.NDArray[Any] = np.frombuffer(raw[: len(raw) // 4 * 4], "<i2")
        say(detector.feed((numbers.astype(np.float32) / _FULL).view(np.complex64)))
    say(detector.end())


if __name__ == "__main__":
    listen(sys.stdin.buffer, sys.stdout, int(sys.argv[1]))
