"""What ``dsp`` and the decoders of the same machine say to each other.

A decoder connects to a socket of its own. ``dsp`` says what to work on and sends the samples
of that channel as binary frames. A frame is one header and the samples: I and Q, or the sound
of an FM receiver, as signed 16-bit numbers, little-endian. The decoder confirms a frame once
its program has taken it in. One that is too slow misses whole frames, and sees by the places
in them how much.

**Down** go :class:`Begin`, :class:`End` and the frames. **Up** go :class:`Took`,
:class:`WorkerIs` and :class:`Understood`.
"""

from __future__ import annotations

import struct
from typing import Annotated, Final, NamedTuple

import msgspec
from msgspec import Meta

from ..contracts import ContractError, DecoderLimits, DecoderState, Part, ReceptionReport
from ..contracts.activity import FieldName, FieldValue
from ..contracts.base import (
    PLAIN,
    Code,
    Count,
    Dbfs,
    Decibels,
    Hertz,
    Label,
    SampleRate,
    Slug,
    Width,
)
from .wire import Numbered, Took

DECODER_PATH: Final = "/decoder"
#: Radios that the decoder of one kind on one machine works for at the same time.
MOST_JOBS: Final = 8
#: Readings in one message.
MOST_READINGS: Final = 100
#: Between two of these messages about the same work.
EVERY_S: Final = 0.25

_MAGIC: Final = b"CJSD"
#: Magic, number, sequence, how many samples are missing in it, whether the converter was at
#: its limit, place of the first sample, its time in microseconds since 1970.
_HEAD: Final = struct.Struct("<4sIIHHQQ")
_MOST_LOST: Final = 2**16 - 1
_Micros = Annotated[int, Meta(ge=0, le=2**53 - 1)]


class DecoderChannel(Part, frozen=True, kw_only=True):
    """The part of the band that a decoder gets."""

    frequency_hz: Hertz
    bandwidth_hz: Width
    sample_rate_sps: SampleRate
    #: The sound of an FM receiver, and not the samples.
    sound: bool = False


class DecoderWork(Part, frozen=True, kw_only=True):
    """What a decoder shall do."""

    kind: Slug
    channel: DecoderChannel
    limits: DecoderLimits = DecoderLimits()
    #: Of the same thing something new is told once within this time.
    every_s: Annotated[float, Meta(ge=0, le=3600)] = 10.0
    #: The program says everything that it knows of a thing each time, so other values are no
    #: other news.
    tells_all: bool = False


class Begin(Part, frozen=True, kw_only=True, tag_field="type", tag="begin"):
    """Work on this. The frames of it have this number."""

    number: Numbered
    work: DecoderWork


class End(Part, frozen=True, kw_only=True, tag_field="type", tag="end"):
    """That is over."""

    number: Numbered


class WorkerIs(Part, frozen=True, kw_only=True, tag_field="type", tag="worker"):
    """How the program is. Sent at every change."""

    number: Numbered
    state: DecoderState
    reason: Code | None = None
    version: Label = ""
    restarts: Count = 0
    refused: Count = 0
    lost_samples: Count = 0
    reception: ReceptionReport | None = None
    error: Code | None = None


class Reading(Part, frozen=True, kw_only=True):
    """One thing that a program has understood, as it says it. The controller decides what
    of this is kept."""

    subject_kind: Slug
    subject: Annotated[str, Meta(max_length=80, pattern=PLAIN)] = ""
    #: About when it was heard.
    heard_us: _Micros
    frequency_hz: Hertz | None = None
    level_dbfs: Dbfs | None = None
    snr_db: Decibels | None = None
    fields: Annotated[dict[FieldName, FieldValue], Meta(max_length=64)] = msgspec.field(
        default_factory=dict
    )
    #: How long a text was that came with it. The text itself stays where it was.
    text_length: Count = 0


class Understood(Part, frozen=True, kw_only=True, tag_field="type", tag="understood"):
    """What was understood since the last message."""

    number: Numbered
    readings: Annotated[tuple[Reading, ...], Meta(max_length=MOST_READINGS)]


ToDecoder = Begin | End
FromDecoder = Took | WorkerIs | Understood
TO_DECODER: Final[dict[str, type[ToDecoder]]] = {"begin": Begin, "end": End}
FROM_DECODER: Final[dict[str, type[FromDecoder]]] = {
    "took": Took,
    "worker": WorkerIs,
    "understood": Understood,
}


class Piece(NamedTuple):
    """The samples of one frame."""

    number: int
    sequence: int
    #: Samples of this channel since a beginning that can change at any time.
    place: int
    time_us: int
    data: memoryview
    #: So many of these samples nobody has heard, and there is silence in their place.
    lost: int = 0
    #: The converter of the radio was at its limit.
    overload: bool = False


def written(
    place: int, time_us: int, data: bytes, *, lost: int = 0, overload: bool = False
) -> bytes:
    """A frame that has no numbers yet."""
    return _HEAD.pack(_MAGIC, 0, 0, min(lost, _MOST_LOST), overload, place, time_us) + data


def renumbered(frame: bytes, number: int, sequence: int) -> bytes:
    """The same frame with its numbers."""
    return b"".join((frame[:4], struct.pack("<II", number, sequence), memoryview(frame)[12:]))


def is_piece(raw: bytes) -> bool:
    """Whether this is such a frame, and not one for a person."""
    return raw.startswith(_MAGIC)


def read_piece(raw: bytes) -> Piece:
    if len(raw) <= _HEAD.size:
        raise ContractError("bad_frame", "samples")
    magic, number, sequence, lost, overload, place, time_us = _HEAD.unpack_from(raw)
    if magic != _MAGIC:
        raise ContractError("bad_frame", "samples")
    data = memoryview(raw)[_HEAD.size :]
    return Piece(number, sequence, place, time_us, data, lost, bool(overload))
