"""A channel for a decoder: its samples, or the sound of a plain FM receiver.

It takes part in the work of a radio like somebody who listens (:mod:`.ear`), and what it gives
goes to a program instead of a loudspeaker. So nothing is made pleasant here: no squelch, no
gain that follows the signal, and no tones that are lowered.
"""

from __future__ import annotations

import math
from typing import Final

import numpy as np
import numpy.typing as npt

from ..contracts import ContractError
from ..contracts.frames import Flag
from ..link.decoders import DecoderChannel, written
from .channel import Channel, Spectrum
from .convert import Samples
from .ear import CHOSEN, Room

#: Pieces of 15 milliseconds that go together, if they fit into a frame.
_PIECES: Final = 4
_LONGEST: Final = 150_000
#: The rate at which the frequency is measured, and the one that the programs for sound want.
#: One is 160 and the other 147 times the same number.
_FM_SPS: Final = 24_000
SOUND_SPS: Final = 22_050
_UP, _DOWN = 147, 160
#: The loudest sound is a frequency this far from the middle.
_DEVIATION_HZ: Final = 5_000.0
_FULL: Final = 32_767


class _Resampler:
    """Gives 147 numbers for 160. Every piece must hold a multiple of 160."""

    #: Numbers that each new one is made of.
    _TAPS: Final = 32

    def __init__(self) -> None:
        # Where each new number lies between the old ones, and the filter there.
        places = np.arange(_UP) * _DOWN / _UP
        self._first = np.floor(places).astype(np.int64)
        steps = np.arange(self._TAPS) - self._TAPS // 2 + 1
        away = steps - (places - self._first)[:, None]
        # What is above half of the lower rate would come back as something else.
        share = 0.9 * _UP / _DOWN
        shape = np.kaiser(2 * 512 + 1, 7.0)
        window = np.interp(away / (self._TAPS / 2), np.linspace(-1, 1, len(shape)), shape)
        self._filter = (share * np.sinc(share * away) * window).astype(np.float32)
        self._filter /= self._filter.sum(axis=1, keepdims=True)
        self._kept = np.zeros(self._TAPS - 1, np.float32)

    def feed(self, piece: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
        whole = np.concatenate((self._kept, piece))
        rounds = np.arange(len(piece) // _DOWN) * _DOWN
        first = (rounds[:, None] + self._first).ravel()
        parts = whole[first[:, None] + np.arange(self._TAPS)]
        self._kept = whole[len(piece) :].copy()
        out: npt.NDArray[np.float32] = np.einsum(
            "ij,ij->i", parts, np.tile(self._filter, (len(rounds), 1))
        ).astype(np.float32)
        return out


class _Receiver:
    """Measures the frequency, from one sample to the next."""

    def __init__(self) -> None:
        self._last = np.complex64(0)
        self._resampler = _Resampler()

    def feed(self, heard: Samples) -> npt.NDArray[np.float32]:
        before = np.concatenate(([self._last], heard[:-1]))
        self._last = heard[-1]
        turns = np.angle(heard * np.conj(before)) / (2 * np.pi)
        moved: npt.NDArray[np.float32] = (turns * (_FM_SPS / _DEVIATION_HZ)).astype(np.float32)
        return self._resampler.feed(moved)


class Tap:
    """A channel that a decoder gets."""

    def __init__(self, wanted: DecoderChannel) -> None:
        self.wanted = wanted
        #: Why there is nothing.
        self.problem: ContractError | None = None
        self._room: Room | None = None
        self._channel: Channel | None = None
        self._receiver: _Receiver | None = None
        self._pieces = _PIECES
        #: Of the samples of the radio, since the last frame.
        self._lost = 0
        self._overload = False
        self._begin_frame()

    def _begin_frame(self) -> None:
        self._place: int | None = None
        self._heard: list[Samples] = []

    def enter(self, room: Room) -> None:
        """From here on the radio is set like this."""
        self._room, self._channel, self.problem = room, None, None
        self._begin_frame()
        wanted = self.wanted
        if not room.streams:
            self.problem = ContractError("not_offered", "delivery")
            return
        if wanted.sound and wanted.sample_rate_sps != SOUND_SPS:
            self.problem = ContractError("out_of_range", "sample_rate_sps")
            return
        rate = _FM_SPS if wanted.sound else wanted.sample_rate_sps
        try:
            self._channel = Channel(
                room.band,
                offset_hz=room.place_of(wanted.frequency_hz),
                width_hz=wanted.bandwidth_hz,
                rate_sps=rate,
            )
        except ContractError as exc:
            self.problem = ContractError(exc.code, CHOSEN.get(exc.detail, exc.detail))
            return
        self._receiver = _Receiver() if wanted.sound else None
        most = _LONGEST // (4 * self._channel.piece)
        # The sound comes out even only for all of them together.
        self._pieces = _PIECES if wanted.sound else min(_PIECES, max(1, most))

    def note(self, lost: int, *, overload: bool) -> None:
        """How the samples are that come next. A decoder has no use for that, because what is
        missing is silence or a hole in the places. A recording says it."""
        self._lost += lost
        self._overload |= overload

    def feed(self, spectrum: Spectrum) -> bytes | None:
        """Take in a piece of the band. Now and then that completes a frame."""
        room, channel = self._room, self._channel
        if room is None or channel is None:
            return None
        band = room.band
        step = band.length - band.overlap
        if self._place is not None and spectrum.place != self._place + step * len(self._heard):
            self._begin_frame()
        if self._place is None:
            self._place = spectrum.place
        self._heard.append(channel.cut(spectrum))
        if len(self._heard) < self._pieces:
            return None
        place, heard = self._place, np.concatenate(self._heard)
        self._begin_frame()
        numbers = heard.view(np.float32) if self._receiver is None else self._receiver.feed(heard)
        out = np.rint(np.clip(numbers, -1, 1) * _FULL).astype("<i2")
        stamp = room.stamp(
            place + band.overlap // 2,
            step * self._pieces,
            frequency_hz=self.wanted.frequency_hz,
            lost=0,
            flags=Flag.NONE,
        )
        # In samples of the channel. A piece holds a whole number of them.
        each = (len(out) if self._receiver else len(heard)) / (step * self._pieces)
        lost, overload = self._lost, self._overload
        self._lost, self._overload = 0, False
        return written(
            math.floor((place + band.overlap) * each + 0.5),
            stamp.time_us,
            out.tobytes(),
            lost=min(len(out), math.ceil(lost * each)),
            overload=overload,
        )
