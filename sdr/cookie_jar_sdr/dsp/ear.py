"""What one listener hears of one radio: a channel, its mode, the squelch, and the frames.

An ear stays while the radio is tuned to other places. As long as its channel lies outside
of what the radio hears, or needs more than the radio gives, it says why it is silent.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Final, NamedTuple, Protocol

import numpy as np

from ..contracts import ContractError, ReceiveMode
from ..contracts.frames import AudioFrame, Flag, Stamp
from ..contracts.streaming import AudioChannel
from .channel import Band, Channel, Spectrum
from .demod import Demodulator, Sound, demodulator, rate_for
from .detect import level_dbfs

#: Pieces of 15 milliseconds that go together as one frame.
_PIECES: Final = 4
#: After so many pieces without a signal nothing is left in any filter and gain.
_RINGS: Final = 3
#: The squelch closes this much below the level at which it opens.
_CLOSES_BELOW_DB: Final = 2.0
#: How long it stays open without a signal. Between two words a sideband or a key is silent,
#: and the carrier of the others is not.
_PATIENCE_S: Final = 0.06
_PATIENCE_WITHOUT_CARRIER_S: Final = 1.0
#: So many independent pieces of noise make a level that is steady enough.
_STEADY: Final = 30
_WITHOUT_CARRIER: Final = frozenset({ReceiveMode.USB, ReceiveMode.LSB, ReceiveMode.CW})
#: What a channel in a band calls a value, and what the listener has chosen of it.
CHOSEN: Final = {
    "offset_hz": "frequency_hz",
    "width_hz": "bandwidth_hz",
    "rate_sps": "sample_rate_sps",
}
#: As long as it is not sure that a carrier has gone, what may be noise is this loud.
_IN_DOUBT: Final = 0.25


class Room(Protocol):
    """What the radio hears, for as long as it is not set differently."""

    @property
    def streams(self) -> bool:
        """Whether it hears without a break. Nothing else has a sound."""

    @property
    def band(self) -> Band:
        """All of it, cut into pieces."""

    def place_of(self, frequency_hz: int) -> float:
        """How far from the middle of the band this is, in its samples per second."""

    def stamp(self, place: int, length: int, *, frequency_hz: int, lost: int, flags: Flag) -> Stamp:
        """For a frame that begins at this sample of the band."""


class _Gate:
    """The squelch. It opens and closes over a whole piece, so that it is not heard."""

    def __init__(self) -> None:
        self._powers: deque[float] = deque(maxlen=1)
        self._open = False
        self._doubtful = False
        #: Pieces since it was opened.
        self._since = 0
        self._quiet_s = 0.0
        self._share = 0.0

    @property
    def is_shut(self) -> bool:
        """Whether nothing of the last piece is to be heard."""
        return not self._open and self._share == 0

    def feed(
        self, sound: Sound, power: float, wanted: AudioChannel, *, piece_s: float, late_s: float
    ) -> Sound:
        """The sound, as far as it is to be heard. ``power`` is that of the channel now, and
        the sound comes later than that. It is let through when it is there, without the
        crack with which a carrier begins."""
        steady = math.ceil(_STEADY / (wanted.bandwidth_hz * piece_s))
        if self._powers.maxlen != steady:
            self._powers = deque(self._powers, maxlen=steady)
        self._powers.append(power)
        self._judge(wanted, piece_s)
        self._since = self._since + 1 if self._open else 0
        # It may have begun at the end of the first piece.
        begin, self._share = self._share, float(self._since > 1 + late_s / piece_s)
        if self._doubtful:
            self._share *= _IN_DOUBT
        if begin == self._share == 1:
            return sound
        ramp = np.linspace(begin, self._share, len(sound), endpoint=False, dtype=np.float32)
        faded: Sound = sound * ramp
        return faded

    def _judge(self, wanted: AudioChannel, piece_s: float) -> None:
        self._doubtful = False
        if wanted.squelch_dbfs is None:
            self._open = True
            return
        level = level_dbfs(sum(self._powers) / len(self._powers))
        if level >= wanted.squelch_dbfs:
            self._open, self._quiet_s = True, 0.0
        elif level < wanted.squelch_dbfs - _CLOSES_BELOW_DB:
            patience = _PATIENCE_S
            if wanted.mode in _WITHOUT_CARRIER:
                patience = _PATIENCE_WITHOUT_CARRIER_S
            else:
                self._doubtful = True
            self._quiet_s += piece_s
            self._open = self._open and self._quiet_s < patience
        else:
            self._quiet_s = 0.0


class _Chain(NamedTuple):
    """The way of the samples, for one place in one band."""

    channel: Channel
    demodulator: Demodulator
    piece_s: float


class Ear:
    """A channel that somebody listens to."""

    def __init__(self, wanted: AudioChannel) -> None:
        self.wanted = wanted
        #: Why there is no sound.
        self.problem: ContractError | None = None
        self._room: Room | None = None
        self._chain: _Chain | None = None
        self._gate = _Gate()
        self._begin_frame()
        self._lost = 0
        self._flags = Flag.NONE
        #: The last sample that was heard, and what is left of it for the next piece.
        self._last = self._rest = 0.0
        #: So many pieces before this one had nothing in them at all.
        self._nothing = 0
        #: Where the way of the samples began.
        self._from_hz = wanted.frequency_hz

    def enter(self, room: Room) -> None:
        """From here on the radio is set like this."""
        self._room, self._chain = room, None
        # What the squelch knows is of the place before.
        self._gate = _Gate()
        self._begin_frame()
        self._begin_chain()

    def change(self, wanted: AudioChannel) -> None:
        """Listen to something else. If only the squelch is another one, or the frequency by
        a little, the sound goes on without a break."""
        before, self.wanted = self.wanted, wanted
        same = (before.mode, before.bandwidth_hz) == (wanted.mode, wanted.bandwidth_hz)
        if self._room is None or (same and before.frequency_hz == wanted.frequency_hz):
            return
        # Not from the step before: many small steps lead to another station as well.
        far = abs(self._from_hz - wanted.frequency_hz) > wanted.bandwidth_hz / 2
        if far or not same:
            # That is another station, and can be a thousand times weaker. How loud the one
            # before was says nothing about it.
            self._chain, self._gate = None, _Gate()
        if not same:
            # A frame has one rate, and what is heard now can have another.
            self._begin_frame()
        elif far:
            self._rest = self._last
        self._begin_chain()

    def _begin_chain(self) -> None:
        room, wanted, before = self._room, self.wanted, self._chain
        self.problem, self._chain = None, None
        if room is None:
            return
        if not room.streams:
            self.problem = ContractError("not_offered", "delivery")
            return
        low, high = wanted.band
        try:
            channel = Channel(
                room.band,
                offset_hz=room.place_of(low) / 2 + room.place_of(high) / 2,
                width_hz=wanted.bandwidth_hz,
                rate_sps=rate_for(wanted, room.band.rate),
            )
        except ContractError as exc:
            self.problem = ContractError(exc.code, CHOSEN.get(exc.detail, exc.detail))
            return
        length = channel.piece
        if before is None:
            way = demodulator(wanted, channel.rate_sps, length)
            self._from_hz = wanted.frequency_hz
        else:
            way = before.demodulator
        self._chain = _Chain(channel, way, length / channel.rate_sps)

    def _begin_frame(self) -> None:
        self._place: int | None = None
        self._sound: list[Sound] = []
        self._powers: list[float] = []
        self._shut = True

    def note(self, lost: int, *, overload: bool) -> None:
        """How the samples are that come next."""
        self._lost += lost
        if overload:
            self._flags |= Flag.OVERLOAD

    def feed(self, spectrum: Spectrum) -> bytes | None:
        """Take in a piece of the band. Now and then that completes a frame."""
        room, chain = self._room, self._chain
        if room is None or chain is None:
            return None
        band = room.band
        step = band.length - band.overlap
        if self._place is not None and spectrum.place != self._place + step * len(self._sound):
            # A long hole, or a while in which this channel could not be heard. What was
            # heard before it is not continued.
            self._begin_frame()
        if self._place is None:
            self._place = spectrum.place
        way = chain.demodulator
        if self._nothing >= _RINGS and spectrum.points is None:
            # Nothing comes of nothing. There may be much of it, and little time.
            power, sound = 0.0, np.zeros(round(chain.piece_s * way.sound_sps), np.float32)
        else:
            heard = way.heard(chain.channel.cut(spectrum))
            power = float(np.vdot(heard, heard).real) / len(heard)
            sound = way.feed(heard)
        self._nothing = self._nothing + 1 if spectrum.points is None else 0
        sound = self._gate.feed(
            sound, power, self.wanted, piece_s=chain.piece_s, late_s=way.delay_s
        )
        if self._rest:
            # The station before was cut off somewhere, and that would crack.
            sound = sound + np.linspace(self._rest, 0, len(sound), endpoint=False, dtype=np.float32)
            self._rest = 0.0
        self._last = float(sound[-1])
        self._sound.append(sound)
        self._powers.append(power)
        self._shut &= self._gate.is_shut
        if len(self._sound) < _PIECES:
            return None
        frame = self._frame(room, chain, self._place, step * _PIECES)
        self._begin_frame()
        return frame

    def _frame(self, room: Room, chain: _Chain, place: int, length: int) -> bytes:
        sound = np.concatenate(self._sound)
        flags, lost = self._flags, self._lost
        self._flags, self._lost = Flag.NONE, 0
        if lost:
            flags |= Flag.GAP
        if self._shut:
            flags |= Flag.SQUELCHED
        # What comes out now went into the filters so much earlier.
        band = room.band
        early = band.overlap // 2 - round(chain.demodulator.delay_s * band.rate)
        return AudioFrame(
            stamp=room.stamp(
                place + early,
                length,
                frequency_hz=self.wanted.frequency_hz,
                lost=lost,
                flags=flags,
            ),
            rate_sps=round(chain.demodulator.sound_sps),
            level_dbfs=level_dbfs(sum(self._powers) / len(self._powers)),
            channels=1,
            samples=np.rint(np.clip(sound, -1, 1) * 32_767).astype("<i2").tobytes(),
        ).encode()
