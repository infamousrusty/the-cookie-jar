"""Samples on their way from the process that has a radio open to ``dsp``.

They go over a Unix socket of their own, and never leave the machine. The stream is a
row of pieces, each with a short header. First comes how the radio is set, and again
whenever that has changed; all samples after it were heard with that setting.

A radio can also deliver bursts. Then each piece is one of them, and says when it began. Or
it delivers spectra that it has worked out itself, and each piece is one of those.
"""

from __future__ import annotations

import socket
import struct
from enum import IntEnum
from typing import Annotated, Final, NamedTuple

from msgspec import Meta

from ..contracts import ContractError, Part, ReceiverConfiguration, decode, encode
from ..contracts.capabilities import SampleFormat

_MAGIC: Final = b"CJSQ"
#: Magic, kind, overload, length of what follows, lost samples before it, time of the
#: first sample in microseconds since 1970.
_HEAD: Final = struct.Struct("<4sBB2xIQQ")
#: What stands before the points of a finished spectrum: the samples from the first to the
#: last one that went into it, the transforms, the level of byte 0 and the step.
_FINISHED: Final = struct.Struct("<QIff")
#: 50 milliseconds of the fastest radio that there is a driver for are less than this.
LONGEST_PIECE: Final = 16 << 20
_FURTHEST_DB: Final = 400.0


class _Kind(IntEnum):
    TUNED = 1
    SAMPLES = 2
    SPECTRUM = 3


class Tuned(Part, frozen=True, kw_only=True):
    """How the radio is set for everything that follows."""

    configuration: ReceiverConfiguration
    #: The part of the frequency correction that the radio has applied itself.
    applied_ppm: Annotated[float, Meta(ge=-1000, le=1000)] = 0.0
    #: Not given for a radio that delivers finished spectra.
    sample_format: SampleFormat | None = None
    full_scale: Annotated[float, Meta(gt=0, le=2**31)] | None = None
    simulated: bool = False
    #: The filter of the radio, where it is narrower than the sample rate. Outside of it
    #: there is less noise, and nothing to be heard.
    filter_hz: Annotated[int, Meta(ge=1)] | None = None


class Heard(NamedTuple):
    """Samples. ``data`` is good until the next piece is read."""

    data: memoryview
    start_us: int
    lost: int
    overload: bool


class Drawn(NamedTuple):
    """A finished spectrum. ``levels`` is good until the next piece is read."""

    #: One byte for each point, the lowest frequency first.
    levels: memoryview
    start_us: int
    #: Samples that were lost before it. What the radio left out on purpose is not lost.
    lost: int
    overload: bool
    spanned: int
    #: So many transforms were averaged. The window of each was that of Hann.
    transforms: int
    floor_dbfs: float
    step_db: float


def tuned_piece(tuned: Tuned) -> tuple[bytes, bytes]:
    data = encode(tuned)
    return _HEAD.pack(_MAGIC, _Kind.TUNED, 0, len(data), 0, 0), data


def samples_head(length: int, *, start_us: int, lost: int, overload: bool) -> bytes:
    return _HEAD.pack(_MAGIC, _Kind.SAMPLES, overload, length, lost, start_us)


def spectrum_head(
    points: int,
    *,
    start_us: int,
    lost: int,
    overload: bool,
    spanned: int,
    transforms: int,
    floor_dbfs: float,
    step_db: float,
) -> bytes:
    length = _FINISHED.size + points
    head = _HEAD.pack(_MAGIC, _Kind.SPECTRUM, overload, length, lost, start_us)
    return head + _FINISHED.pack(spanned, transforms, floor_dbfs, step_db)


def _drawn(data: memoryview, start_us: int, lost: int, overload: bool) -> Drawn:
    if len(data) <= _FINISHED.size:
        raise ContractError("bad_frame", "spectrum")
    spanned, transforms, floor_dbfs, step_db = _FINISHED.unpack_from(data)
    points = len(data) - _FINISHED.size
    if not (transforms and spanned and step_db > 0 and abs(floor_dbfs) <= _FURTHEST_DB):
        raise ContractError("bad_frame", "spectrum")
    return Drawn(
        levels=data[_FINISHED.size :].toreadonly(),
        start_us=start_us,
        lost=lost,
        overload=overload,
        # What went into it is a part of what was heard.
        spanned=max(spanned, points),
        transforms=transforms,
        floor_dbfs=floor_dbfs,
        step_db=step_db,
    )


class SamplesReader:
    """The end in ``dsp``, on a thread that may wait."""

    def __init__(self, end: socket.socket) -> None:
        self._end = end
        self._head = memoryview(bytearray(_HEAD.size))
        self._data = memoryview(bytearray(1 << 16))

    def read(self) -> Tuned | Heard | Drawn | None:
        """The next piece, or ``None`` at the end."""
        if not self._fill(self._head):
            return None
        magic, kind, overload, length, lost, start_us = _HEAD.unpack(self._head)
        if magic != _MAGIC or length > LONGEST_PIECE:
            raise ContractError("bad_frame", "samples")
        if length > len(self._data):
            self._data = memoryview(bytearray(length))
        data = self._data[:length]
        if not self._fill(data):
            return None
        if kind == _Kind.TUNED:
            return decode(Tuned, bytes(data))
        if kind == _Kind.SAMPLES:
            return Heard(data.toreadonly(), start_us, lost, bool(overload))
        if kind == _Kind.SPECTRUM:
            return _drawn(data, start_us, lost, bool(overload))
        raise ContractError("bad_frame", "samples")

    def _fill(self, place: memoryview) -> bool:
        have = 0
        while have < len(place):
            got = self._end.recv_into(place[have:])
            if not got:
                return False
            have += got
        return True
