"""The binary frames of a stream (contract v1).

Spectrum and audio travel as binary WebSocket messages. A frame is one header of
96 bytes, little-endian, and the data. ``docs/sdr/DATA_SCHEMAS.md`` has the table
and :data:`RULES` what a table cannot say.

Raw samples have no frame here, on purpose: they stay on the node.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from enum import IntEnum, IntFlag
from typing import Final

from .errors import ContractError

MAGIC: Final = b"CJSF"
FRAME_VERSION: Final = 1
HEADER_BYTES: Final = 96
#: A frame larger than this is damaged or hostile.
MAX_BODY_BYTES: Final = 131_072
MAX_POINTS: Final = 65_536
#: Sound comes at one of a few usual rates, which can be off a little, and in short pieces.
#: Whoever plays it works it out at the rate of the loudspeaker, and could be kept busy with
#: that for ever.
LEAST_SOUND_SPS: Final = 8_000
MOST_SOUND_SPS: Final = 50_000
MOST_SOUND_S: Final = 0.25
#: A console reads a 64-bit number into one that is exact up to here.
_EXACT: Final = 2**53 - 1

#: What a reader must know besides the places of the fields. Published with them.
RULES: Final[dict[str, str]] = {
    "points": "lowest frequency first; point i is at "
    "frequency_hz + (i - points / 2) * span_hz / points",
    "samples": "interleaved, the left channel first",
    "rate_sps": "from 8000 to 50000, with at most a quarter of a second in a frame",
    "sequence": "counted for each subscription; 0 follows after 4294967295",
    "header_bytes": "a multiple of 8, so that the data can be read in place",
}

_Fields = tuple[tuple[str, str], ...]

#: The header, field by field, in the letters of :mod:`struct`. The published
#: layout is made from these three.
COMMON_FIELDS: Final[_Fields] = (
    ("magic", "4s"),
    ("version", "B"),
    ("kind", "B"),
    ("header_bytes", "H"),
    ("subscription", "I"),
    ("sequence", "I"),
    ("time_us", "Q"),
    ("frequency_hz", "Q"),
    ("run", "I"),
    ("revision", "I"),
    ("interval_us", "I"),
    ("lost_samples", "I"),
    ("flags", "I"),
    ("analysed", "f"),
)
SPECTRUM_FIELDS: Final[_Fields] = (
    ("span_hz", "I"),
    ("points", "I"),
    ("floor_dbfs", "f"),
    ("step_db", "f"),
    ("noise_dbfs", "f"),
    ("point_width_hz", "f"),
    ("encoding", "B"),
)
AUDIO_FIELDS: Final[_Fields] = (
    ("rate_sps", "I"),
    ("samples", "I"),
    ("level_dbfs", "f"),
    ("channels", "B"),
    ("encoding", "B"),
)


def _struct(fields: _Fields, size: int) -> struct.Struct:
    """The fields in this order, little-endian, filled up with zeros."""
    letters = "<" + "".join(letter for _, letter in fields)
    return struct.Struct(f"{letters}{size - struct.calcsize(letters)}x")


_COMMON: Final = _struct(COMMON_FIELDS, 56)
_SPECTRUM: Final = _struct(SPECTRUM_FIELDS, HEADER_BYTES - _COMMON.size)
_AUDIO: Final = _struct(AUDIO_FIELDS, HEADER_BYTES - _COMMON.size)
#: Where the number of the subscription is, and behind it that of the frame.
_SUBSCRIPTION: Final = 8


class FrameKind(IntEnum):
    """What a frame holds."""

    SPECTRUM = 1
    AUDIO = 2


class Encoding(IntEnum):
    """How the data is written."""

    U8 = 0  # spectrum: level = floor + step * byte
    S16 = 1  # audio: signed 16 bit, little-endian


class Flag(IntFlag):
    """What the console must tell the person."""

    NONE = 0
    #: Something is missing between this frame and the one before.
    GAP = 1
    #: The radio's converter was at its limit: levels are too low, and signals
    #: may be shown that do not exist.
    OVERLOAD = 2
    #: The level is relative. True for every radio until it has been calibrated.
    UNCALIBRATED = 4
    SIMULATED = 8
    #: Audio only: the squelch is closed and the data is silence.
    SQUELCHED = 16


@dataclass(frozen=True, slots=True)
class Stamp:
    """What every frame says about itself, whatever it holds."""

    subscription: int
    sequence: int
    #: Time of the first sample, in microseconds since 1970, UTC.
    time_us: int
    #: Centre of the spectrum, or the frequency that is listened to.
    frequency_hz: int
    #: The opening of the radio, and the settings that were in force for every
    #: sample of this frame.
    run: int
    revision: int
    #: The time that the frame stands for.
    interval_us: int
    #: Samples of that time that are known to be missing.
    lost_samples: int = 0
    flags: Flag = Flag.NONE
    #: Share of the samples of that time that went into the frame.
    analysed: float = 1.0

    def _pack(self, kind: FrameKind) -> bytes:
        self._check()
        try:
            return _COMMON.pack(
                MAGIC,
                FRAME_VERSION,
                kind,
                HEADER_BYTES,
                self.subscription,
                self.sequence,
                self.time_us,
                self.frequency_hz,
                self.run,
                self.revision,
                self.interval_us,
                self.lost_samples,
                self.flags,
                self.analysed,
            )
        except struct.error as exc:
            raise ContractError("bad_frame", str(exc)) from None

    def _check(self) -> None:
        # A comparison with "not a number" is false, so this refuses that too.
        if not 0 <= self.analysed <= 1:
            raise ContractError("bad_frame", "analysed")
        if max(self.time_us, self.frequency_hz) > _EXACT:
            raise ContractError("bad_frame", "a number is too large")


@dataclass(frozen=True, slots=True)
class SpectrumFrame:
    """One line of the waterfall."""

    stamp: Stamp
    span_hz: int
    floor_dbfs: float
    step_db: float
    noise_dbfs: float
    #: Bandwidth of noise that one point collects. The window decides it; without it
    #: a level of noise cannot be compared between two settings.
    point_width_hz: float
    levels: bytes

    def encode(self) -> bytes:
        """The frame as bytes."""
        self._check()
        head = self.stamp._pack(FrameKind.SPECTRUM)
        try:
            tail = _SPECTRUM.pack(
                self.span_hz,
                len(self.levels),
                self.floor_dbfs,
                self.step_db,
                self.noise_dbfs,
                self.point_width_hz,
                Encoding.U8,
            )
        except (struct.error, OverflowError) as exc:
            raise ContractError("bad_frame", str(exc)) from None
        return head + tail + self.levels

    def _check(self) -> None:
        if not 0 < len(self.levels) <= MAX_POINTS:
            raise ContractError("bad_frame", "size")
        _check_numbers(self.floor_dbfs, self.noise_dbfs)
        _check_positive(self.span_hz, self.step_db, self.point_width_hz)


@dataclass(frozen=True, slots=True)
class AudioFrame:
    """A short piece of sound from one channel."""

    stamp: Stamp
    rate_sps: int
    level_dbfs: float
    channels: int
    samples: bytes

    def encode(self) -> bytes:
        """The frame as bytes."""
        self._check()
        head = self.stamp._pack(FrameKind.AUDIO)
        try:
            tail = _AUDIO.pack(
                self.rate_sps,
                len(self.samples) // (2 * self.channels),
                self.level_dbfs,
                self.channels,
                Encoding.S16,
            )
        except (struct.error, OverflowError) as exc:
            raise ContractError("bad_frame", str(exc)) from None
        return head + tail + self.samples

    def _check(self) -> None:
        if not 0 < len(self.samples) <= MAX_BODY_BYTES:
            raise ContractError("bad_frame", "size")
        if self.channels not in (1, 2) or len(self.samples) % (2 * self.channels):
            raise ContractError("bad_frame", "channels")
        _check_numbers(self.level_dbfs)
        if not LEAST_SOUND_SPS <= self.rate_sps <= MOST_SOUND_SPS:
            raise ContractError("bad_frame", "rate_sps")
        if len(self.samples) // (2 * self.channels) > MOST_SOUND_S * self.rate_sps:
            raise ContractError("bad_frame", "size")


Frame = SpectrumFrame | AudioFrame


def _check_numbers(*values: float) -> None:
    if not all(math.isfinite(value) for value in values):
        raise ContractError("bad_frame", "a number is not finite")


def _check_positive(*values: float) -> None:
    _check_numbers(*values)
    # Below this a 32-bit float is zero or no longer exact.
    if min(values) < 1e-30:
        raise ContractError("bad_frame", "a number must be above zero")


def numbered(raw: bytes, subscription: int, sequence: int | None = None) -> bytes:
    """The same frame for another reader, who has another number for it."""
    fresh = bytearray(raw)
    struct.pack_into("<I", fresh, _SUBSCRIPTION, subscription % 2**32)
    if sequence is not None:
        struct.pack_into("<I", fresh, _SUBSCRIPTION + 4, sequence % 2**32)
    return bytes(fresh)


def decode_frame(raw: bytes) -> Frame:
    """Read a frame, or refuse it."""
    if len(raw) < HEADER_BYTES:
        raise ContractError("bad_frame", "too short")
    (
        magic,
        version,
        kind,
        header,
        subscription,
        sequence,
        time_us,
        frequency,
        run,
        revision,
        interval,
        lost,
        flags,
        analysed,
    ) = _COMMON.unpack_from(raw)
    if magic != MAGIC:
        raise ContractError("bad_frame", "not a frame")
    if version > FRAME_VERSION:
        raise ContractError("newer_schema", f"frame has version {version}")
    # A longer header is how a later release of version 1 adds fields.
    if version != FRAME_VERSION or header % 8 or not HEADER_BYTES <= header <= len(raw):
        raise ContractError("bad_frame", "header")
    stamp = Stamp(
        subscription=subscription,
        sequence=sequence,
        time_us=time_us,
        frequency_hz=frequency,
        run=run,
        revision=revision,
        interval_us=interval,
        lost_samples=lost,
        flags=Flag(flags),
        analysed=analysed,
    )
    stamp._check()
    body = bytes(raw[header:])
    if kind == FrameKind.SPECTRUM:
        return _read_spectrum(raw, body, stamp)
    if kind == FrameKind.AUDIO:
        return _read_audio(raw, body, stamp)
    raise ContractError("bad_frame", "kind")


def _read_spectrum(raw: bytes, body: bytes, stamp: Stamp) -> SpectrumFrame:
    span, points, floor, step, noise, width, encoding = _SPECTRUM.unpack_from(raw, _COMMON.size)
    if encoding != Encoding.U8 or points != len(body):
        raise ContractError("bad_frame", "points")
    frame = SpectrumFrame(
        stamp=stamp,
        span_hz=span,
        floor_dbfs=floor,
        step_db=step,
        noise_dbfs=noise,
        point_width_hz=width,
        levels=body,
    )
    frame._check()
    return frame


def _read_audio(raw: bytes, body: bytes, stamp: Stamp) -> AudioFrame:
    rate, samples, level, channels, encoding = _AUDIO.unpack_from(raw, _COMMON.size)
    if encoding != Encoding.S16 or samples * 2 * channels != len(body):
        raise ContractError("bad_frame", "samples")
    frame = AudioFrame(
        stamp=stamp, rate_sps=rate, level_dbfs=level, channels=channels, samples=body
    )
    frame._check()
    return frame
