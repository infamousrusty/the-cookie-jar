"""The three ways in which a board delivers, each from its order to a finished block.

Whatever arrives has a checksum, and what does not fit it is left out. The numbers of a board
are mirrored: what lies above the frequency comes as if it lay below. That is undone here.
"""

from __future__ import annotations

import abc
import logging
import re
import struct
import time
import zlib
from typing import Any, Final

import numpy as np
import numpy.typing as npt

from ...contracts import as_plain
from ...hardware import esp32, rtl2832u
from ..base import Block, Finished, RadioError
from .line import NoWords
from .words import Profile, Talk, rate_code, refusal

log = logging.getLogger(__name__)

#: So many things in a row that go wrong are a fault of the board or of the line.
_ENOUGH: Final = 10
_SHORT_S: Final = 2.0
_BLOCK_S: Final = 0.02
#: Codes of the spectra: steps of half a decibel, and the level of 0. That follows from the
#: arithmetic of the chip: a carrier of full scale has the amplitude 16,384 in its numbers.
_STEP_DB: Final = 0.5
_FLOOR_DBFS: Final = -84.288
#: In a stream the board is tuned below the wanted band by a quarter of the 16 MS/s that it
#: takes, so that what it makes itself at its own frequency is outside.
S3_RAW_SPS: Final = 16_000_000
S3_ASIDE_HZ: Final = 4_000_000

_Numbers = npt.NDArray[np.int16]


class Clock:
    """Our time of what the board counts.

    A block says how many samples the board had heard, and arrives a little after that, now
    sooner and now later. So the soonest counts. The clock of the board goes a little faster or
    slower than ours, and that is why the soonest is forgotten again within some minutes.
    """

    _FORGET: Final = 1e-3

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._ahead_us: float | None = None

    def time_us(self, first: int, end: int) -> int:
        """When the sample ``first`` was heard, if all up to ``end`` has arrived just now."""
        late = time.time_ns() / 1000 - end * 1e6 / self._rate
        if self._ahead_us is None or late < self._ahead_us or late > self._ahead_us + 1e6:
            self._ahead_us = late
        else:
            self._ahead_us += (late - self._ahead_us) * self._FORGET
        return max(0, round(self._ahead_us + first * 1e6 / self._rate))


class Capture(abc.ABC):
    """One way to deliver, with one setting. It begins with the first :meth:`read`."""

    def __init__(self, talk: Talk) -> None:
        self._talk = talk
        self._line = talk.line
        self._wrong = 0

    @abc.abstractmethod
    def read(self, end: float) -> Block | None:
        """The next block, or ``None`` if it is not complete by then."""

    def _went_wrong(self, what: str) -> None:
        """Once is nothing. It is the serial line that loses a byte now and then."""
        self._wrong += 1
        if self._wrong == 1:
            log.warning("from the board: %s", what)
        if self._wrong >= _ENOUGH:
            raise RadioError("radio_failed", "too much of what the board sends is damaged")


def _overload(loud: int, numbers: int) -> bool:
    return loud > rtl2832u.OVERLOAD * numbers


def unpacked(data: bytes, samples: int) -> _Numbers:
    """Pairs of numbers with ten bits each, packed without gaps, the lowest bit first."""
    # Two samples are five bytes.
    pairs = (samples + 1) // 2
    raw = np.zeros((pairs, 8), np.uint8)
    raw[:, :5].flat[: len(data)] = np.frombuffer(data, np.uint8)
    words = raw.view("<u8")
    parts = (words >> np.array([0, 10, 20, 30], np.uint64)) & np.uint64(1023)
    signed = (parts.astype(np.int16) ^ 512) - 512
    numbers: _Numbers = signed.astype(np.int16).ravel()[: 2 * samples]
    numbers[1::2] *= -1
    return numbers


class Bursts(Capture):
    """Single bursts, one after the other as fast as the line carries them."""

    _HEAD: Final = re.compile(r"DATA (\d{1,6}) ([0-9a-f]{8}) (\d{1,9})\Z")

    def __init__(self, talk: Talk, samples: int, rate: int) -> None:
        super().__init__(talk)
        self._samples, self._rate = samples, rate
        self._asked = 0.0
        #: Checksum of the data that is on its way, and when the burst began.
        self._coming: tuple[int, int] | None = None
        self._length = (20 * samples + 7) // 8
        #: Samples that were lost since the last sound burst.
        self._lost = 0

    def read(self, end: float) -> Block | None:
        moment = time.monotonic()
        if not self._asked:
            self._talk.tell(f"CAP20 {self._samples} {rate_code(self._rate)}")
            self._asked = moment
        if self._coming is None and not self._head(end):
            return None
        if self._coming is None:
            return None
        checksum, start_us = self._coming
        data = self._line.take(self._length, end)
        if data is None:
            self._still_waiting()
            return None
        self._asked, self._coming = 0.0, None
        if zlib.crc32(data) != checksum:
            # A byte is missing or changed. After a missing one nobody knows where we are.
            self._spoiled("a damaged burst")
            return None
        self._wrong = 0
        lost, self._lost = self._lost, 0
        numbers = unpacked(data, self._samples)
        loud = int(np.count_nonzero(np.abs(numbers) >= 511))
        return Block(
            data=numbers.astype("<i2").tobytes(),
            samples=self._samples,
            start_us=start_us,
            dropped=lost,
            overload=_overload(loud, len(numbers)),
        )

    def _spoiled(self, what: str) -> None:
        """This burst is lost, and the next one begins from a known place. The board can have
        started again in the meantime, so it is told its settings anew."""
        self._asked, self._coming = 0.0, None
        self._lost += self._samples
        self._went_wrong(what)
        self._talk.find_again()

    def _head(self, end: float) -> bool:
        """The line before the data. Gives whether one came."""
        try:
            line = self._line.take_line(80, end)
        except NoWords:
            # The end of the line is missing, or the board talks about its start.
            self._spoiled("something else than the beginning of a burst")
            return True
        if line is None:
            self._still_waiting()
            return False
        said = line.decode("ascii", "replace")
        match = self._HEAD.match(said)
        if match and int(match[1]) == self._samples:
            took_us = min(int(match[3]), 1_000_000)
            self._coming = int(match[2], 16), time.time_ns() // 1000 - took_us
            return True
        if said.startswith("ERR capture"):
            self._asked = 0.0
            self._went_wrong(as_plain(said))
        elif said.startswith("ERR "):
            raise refusal(said)
        else:
            self._spoiled("something else than the beginning of a burst")
        return True

    def _still_waiting(self) -> None:
        """Some adapters lose bytes. Then the rest never comes, and we ask again."""
        if time.monotonic() - self._asked > _SHORT_S:
            self._spoiled("a burst that did not come whole")


class _Running(Capture):
    """A capture that goes on until it is told to end."""

    #: How a frame and the last line begin, and how long the header is.
    _BEGIN: bytes
    _LAST: bytes
    _HEADER: int

    def __init__(self, talk: Talk) -> None:
        super().__init__(talk)
        self._runs = False
        self._lost_track = False

    @abc.abstractmethod
    def _order(self) -> str:
        """What starts it. The answer begins with the same word."""

    @abc.abstractmethod
    def _length(self, header: bytes) -> int | None:
        """How long the frame with this header is, or ``None`` if it is none of ours."""

    @abc.abstractmethod
    def _block(self, frame: bytes) -> Block | None:
        """What is in a sound frame."""

    def _started(self) -> None:
        """The count of the board begins again."""

    def read(self, end: float) -> Block | None:
        if not self._runs:
            order = self._order()
            self._talk.tell(order)
            said = self._talk.answer(_SHORT_S)
            word, *_, megahertz = said.split(" ")
            if word != order.split(" ")[0]:
                raise refusal(said)
            if megahertz != self._talk.is_set("FREQ"):
                raise RadioError("radio_lost", "the board has forgotten its settings")
            self._runs = True
            self._started()
        frame = self._next(end)
        if frame is None:
            return None
        self._wrong = 0
        return self._block(frame)

    def _next(self, end: float) -> bytes | None:
        """The next sound frame. What is between two of them is left out."""
        while len(waiting := self._line.peek(self._HEADER, end)) >= self._HEADER:
            whole = False
            if waiting.startswith(self._BEGIN):
                length = self._length(bytes(waiting[: self._HEADER]))
                if length is not None:
                    if len(self._line.peek(length, end)) < length:
                        return None
                    frame = bytes(waiting[:length])
                    if zlib.crc32(frame[:-4]) == int.from_bytes(frame[-4:], "little"):
                        self._line.drop(length)
                        self._lost_track = False
                        return frame
                    whole = True
            elif waiting.startswith(self._LAST):
                self._ended(end)
                return None
            if whole or not self._lost_track:
                self._lost_track = True
                self._went_wrong("a damaged frame")
            self._skip(waiting)
        return None

    def _skip(self, waiting: bytearray) -> None:
        """Go to where the next frame can begin."""
        places = [waiting.find(word, 1) for word in (self._BEGIN, self._LAST)]
        there = [place for place in places if place > 0]
        self._line.drop(min(there, default=max(1, len(waiting) - len(self._LAST) + 1)))

    def _ended(self, end: float) -> None:
        """The board has stopped by itself. That can be begun again."""
        line = self._line.take_line(400, end + _SHORT_S)
        self._runs = False
        self._went_wrong(as_plain((line or b"").decode("ascii", "replace")))


class Spectra(_Running):
    """Spectra that the chip works out itself."""

    _BEGIN, _LAST = b"SPC1", b"SPECEND "
    #: Mark, number, first sample, samples spanned, transforms, flags, gain, frames that the
    #: board could not send until now, size as a power of two, steps in a decibel.
    _FIELDS: Final = struct.Struct("<4sIQIHBBHBB")
    _HEADER = _FIELDS.size

    def __init__(self, talk: Talk, size: int, rate: int, profile: Profile) -> None:
        super().__init__(talk)
        self._size, self._rate, self._profile = size, rate, profile
        # The lowest frequency first, which is the highest one of the mirrored transform.
        self._places = (size // 2 - np.arange(size)) % size
        self._started()

    def _started(self) -> None:
        self._clock = Clock(self._rate)
        self._next_number = 0

    def _order(self) -> str:
        code, stride, units = self._profile
        return f"SPEC 0 {stride} {units} 0 {code} {self._size}"

    def _length(self, header: bytes) -> int | None:
        fields = self._FIELDS.unpack(header)
        sound = 1 << min(fields[8], 16) == self._size and fields[9] == 2 and fields[4]
        return self._HEADER + self._size + 4 if sound else None

    def _block(self, frame: bytes) -> Block:
        _, number, first, spanned, transforms, *_ = self._FIELDS.unpack_from(frame)
        # The board counts those as well that it could not send.
        missed = max(0, number - self._next_number)
        self._next_number = number + 1
        levels = np.frombuffer(frame, np.uint8, self._size, self._HEADER)
        spanned = max(spanned, self._size)
        return Block(
            data=levels[self._places].tobytes(),
            samples=min(spanned, transforms * self._size),
            start_us=self._clock.time_us(first, first + spanned),
            dropped=missed * spanned,
            finished=Finished(
                floor_dbfs=_FLOOR_DBFS, step_db=_STEP_DB, spanned=spanned, transforms=transforms
            ),
        )


class Stream(_Running):
    """The narrow stream of the ESP32-S3: every sample, one after the other."""

    _BEGIN, _LAST = b"IQS1", b"IQSEND "
    #: Mark, number, first sample, samples, bits, flags, decimation, gain, shift.
    _FIELDS: Final = struct.Struct("<4sIQHBBHBB")
    _HEADER = _FIELDS.size
    _MOST: Final = 1024

    def __init__(self, talk: Talk, rate: int) -> None:
        super().__init__(talk)
        self._rate = rate
        self._bits = 8 if rate == esp32.S3_STREAM_SPS[-1] else 16
        self._started()

    def _started(self) -> None:
        self._clock = Clock(self._rate)
        self._place: int | None = None
        #: What belongs into the next block. A frame is only two milliseconds.
        self._parts: list[Block] = []
        self._have = 0

    def read(self, end: float) -> Block | None:
        while (part := super().read(end)) is not None:
            # A block has no hole, so one with a loss before it is the first of the next.
            before = self._whole() if part.dropped else None
            self._parts.append(part)
            self._have += part.samples
            if before is not None:
                return before
            if self._have >= self._rate * _BLOCK_S:
                return self._whole()
        return None

    def _whole(self) -> Block | None:
        """Everything that has come, as one."""
        parts, self._parts, self._have = self._parts, [], 0
        if not parts:
            return None
        return parts[0]._replace(
            data=b"".join(part.data for part in parts),
            samples=sum(part.samples for part in parts),
            overload=any(part.overload for part in parts),
        )

    def _order(self) -> str:
        return (
            f"IQS 0 {S3_RAW_SPS // self._rate} {self._bits} {rate_code(S3_RAW_SPS)} "
            f"{15 - self._bits if self._bits < 16 else 0} 2"
        )

    def _length(self, header: bytes) -> int | None:
        _, _, _, samples, bits, *_ = self._FIELDS.unpack(header)
        bytes_ = samples * bits // 4
        sound = bits == self._bits and 0 < bytes_ <= self._MOST
        return self._HEADER + bytes_ + 4 if sound else None

    def _block(self, frame: bytes) -> Block | None:
        _, _, first, samples, *_ = self._FIELDS.unpack_from(frame)
        expected = first if self._place is None else self._place
        if first < expected:
            self._went_wrong("samples that had come already")
            return None
        self._place = first + samples
        kind, most = ("i1", 127) if self._bits == 8 else ("<i2", 32_767)
        raw = np.frombuffer(frame, kind, 2 * samples, self._HEADER)
        numbers: npt.NDArray[np.signedinteger[Any]] = raw.copy()
        # The lowest number has no counterpart above zero.
        np.negative(np.maximum(numbers[1::2], -most), out=numbers[1::2])
        limit = most if self._bits == 8 else int(esp32.S3_STREAM_FULL_SCALE) - 1
        loud = int(np.count_nonzero((numbers >= limit) | (numbers <= -limit)))
        return Block(
            data=numbers.tobytes(),
            samples=samples,
            start_us=self._clock.time_us(first, first + samples),
            dropped=first - expected,
            overload=_overload(loud, len(numbers)),
        )
