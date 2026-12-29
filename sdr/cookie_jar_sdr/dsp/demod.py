"""From the samples of a channel to sound.

The channel comes in pieces of 15 milliseconds, and each gives as long a piece of sound.
Everything that a filter or a gain has to remember between two pieces is kept here, so the
pieces fit together without a seam.

The strongest sound is 1.0. What is louder is cut off later, when it is written as whole
numbers.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, Final

import numpy as np
import numpy.typing as npt

from ..contracts import ContractError, ReceiveMode
from ..contracts.streaming import AudioChannel
from .channel import EDGE_HZ
from .convert import Samples

Sound = npt.NDArray[np.float32]
_Numbers = npt.NDArray[np.float64]
#: Real numbers or complex ones, for what works with both.
_Any = npt.NDArray[Any]

#: How far a filter here keeps down what it stops.
_STOP_DB: Final = 70.0
#: The sound of speech and of broadcasting begins here.
_SPEECH_FROM_HZ: Final = 300.0
_SPEECH_TO_HZ: Final = 3_400.0
_MUSIC_FROM_HZ: Final = 60.0
_MUSIC_TO_HZ: Final = 15_000.0
_SIDEBAND_FROM_HZ: Final = 150.0
#: Two-way radios lift the high tones before they send, by 6 dB for each octave from 300 Hz
#: on (ETSI EN 300 086), and broadcasting does it from 3.2 kHz on, in Europe.
_EMPHASIS_S: Final = 50e-6
#: The deviation of broadcasting, and the highest tone that the rule of Carson counts with
#: for speech.
_BROADCAST_HZ: Final = 75_000.0
_SPEECH_HZ: Final = 3_000.0
_LEAST_DEVIATION_HZ: Final = 2_500.0
#: Noise alone is much louder in a two-way radio than speech, and is lowered to this. The
#: strength of a carrier is steady, and that of noise is not: the square of its mean is this
#: part of the mean of its square. In between lies what is half a signal.
_NOISE: Final = 0.3
_STEADY_FROM: Final = 0.82
_STEADY: Final = 0.92
#: The tone at which Morse is heard.
TONE_HZ: Final = 700.0
#: How loud something is that is as strong as it can be.
_FULL: Final = 0.8


class _Filter:
    """A filter for pieces that all have the same length. ``response`` gives the wanted
    gain for each frequency, the negative ones included."""

    def __init__(
        self,
        response: Callable[[_Numbers], _Numbers],
        rate: float,
        *,
        edge_hz: float,
        piece: int,
        real: bool = True,
    ) -> None:
        # By the formula of J. F. Kaiser, 1974, as in the channel's own filter.
        half = math.ceil((_STOP_DB - 7.95) / (2.285 * 2 * math.pi * edge_hz / rate) / 2)
        taps = 2 * half + 1
        self.delay_s = half / rate
        self._size = 2 ** math.ceil(math.log2(taps - 1 + piece))
        grid = 8 * self._size
        wanted = response(np.fft.fftfreq(grid, 1 / rate))
        whole = np.roll(np.fft.ifft(wanted), half)[:taps]
        whole *= np.kaiser(taps, 0.1102 * (_STOP_DB - 8.7))
        self._real = real
        self._kept: _Any
        if real:
            self._points = np.fft.rfft(whole.real, self._size).astype(np.complex64)
            self._kept = np.zeros(taps - 1, np.float32)
        else:
            self._points = np.fft.fft(whole, self._size).astype(np.complex64)
            self._kept = np.zeros(taps - 1, np.complex64)

    def feed(self, piece: _Any) -> _Any:
        whole = np.concatenate((self._kept, piece))
        known = len(self._kept)
        self._kept = whole[-known:].copy()
        out: _Any
        if self._real:
            out = np.fft.irfft(np.fft.rfft(whole, self._size) * self._points, self._size)
        else:
            out = np.fft.ifft(np.fft.fft(whole, self._size) * self._points)
        return out[known : known + len(piece)]


def _band(low_hz: float, high_hz: float) -> Callable[[_Numbers], _Numbers]:
    """Lets these frequencies through, and the same ones below zero."""

    def response(hertz: _Numbers) -> _Numbers:
        size = np.abs(hertz)
        return np.where((low_hz <= size) & (size <= high_hz), 1.0, 0.0)

    return response


class _Gain:
    """Makes everything about as loud, whatever its strength.

    The gain falls before something loud comes and not after it. So each piece waits until
    the next one is there.
    """

    #: Where nothing is, there is nothing to make loud.
    _MOST: Final = 1e7

    def __init__(self, piece: int, piece_s: float, rises_db_per_s: float) -> None:
        self.delay_s = piece_s
        self._rise = 10 ** (rises_db_per_s * piece_s / 20)
        self._ramp = np.arange(piece, dtype=np.float32) / piece
        self._waiting: _Any | None = None
        self._most = self._MOST
        #: The gain at the end of the piece before the one that waits.
        self._now = self._MOST

    def feed(self, piece: _Any, level: float) -> _Any:
        """The piece before this one. ``level`` is how loud this one is."""
        most = min(self._MOST, 1 / level) if level > 0 else self._MOST
        before, self._waiting = self._waiting, piece
        begin = self._now
        end = min(self._most, most, begin * self._rise)
        self._now, self._most = end, most
        if before is None:
            return np.zeros_like(piece)
        ramped: _Any = before * (begin + (end - begin) * self._ramp)
        return ramped


class Demodulator(ABC):
    """What makes one mode audible."""

    #: The rate of the sound, and how much later it comes than what it is made of.
    sound_sps: float
    delay_s: float

    def heard(self, piece: Samples) -> Samples:
        """The part of the channel that counts for its level."""
        return piece

    @abstractmethod
    def feed(self, piece: Samples) -> Sound:
        """The sound of the next piece."""


class _Am(Demodulator):
    """The strength of the carrier, without its mean."""

    #: The carrier is followed with this share of the difference for each piece, and at
    #: once if it is a different one.
    _FOLLOW: Final = 0.1
    _JUMP: Final = 2.0

    def __init__(self, rate: float, width_hz: int, piece: int) -> None:
        self.sound_sps = rate
        self._filter = _Filter(
            _band(_MUSIC_FROM_HZ, width_hz / 2), rate, edge_hz=100.0, piece=piece
        )
        self._gain = _Gain(piece, piece / rate, rises_db_per_s=60.0)
        self._carrier = 0.0
        self.delay_s = self._filter.delay_s + self._gain.delay_s

    def feed(self, piece: Samples) -> Sound:
        strength = np.abs(piece)
        there = strength > 0
        # A hole has no carrier. It is no reason to lower the gain, nor to hear a crack.
        mean = float(strength[there].mean()) if there.any() else self._carrier
        strength = np.where(there, strength, np.float32(mean))
        if not self._carrier / self._JUMP <= mean <= self._carrier * self._JUMP:
            self._carrier = mean
        self._carrier += (mean - self._carrier) * self._FOLLOW
        # The strongest carrier with a tone in it doubles its strength at most.
        level = max(self._carrier, float(strength.max()) / 2)
        steady = self._gain.feed(strength, level)
        return _sound(self._filter.feed(steady))


class _Fm(Demodulator):
    """How fast the angle turns."""

    def __init__(
        self,
        rate: float,
        piece: int,
        *,
        response: Callable[[_Numbers], _Numbers],
        deviation_hz: float,
        edge_hz: float,
        one_of: int,
        lowers_noise: bool = False,
    ) -> None:
        self.sound_sps = rate / one_of
        self._one_of = one_of
        self._scale = np.float32(rate / (2 * math.pi) / deviation_hz)
        self._last = np.zeros(1, np.complex64)
        self._filter = _Filter(response, rate, edge_hz=edge_hz, piece=piece)
        self.delay_s = self._filter.delay_s
        self._lowers_noise = lowers_noise
        self._steady = _STEADY_FROM
        self._loud = _NOISE

    def feed(self, piece: Samples) -> Sound:
        whole = np.concatenate((self._last, piece))
        self._last = whole[-1:].copy()
        # Where nothing is, nothing turns.
        turned = np.angle(whole[1:] * np.conj(whole[:-1])) * self._scale
        if self._lowers_noise:
            turned = turned * self._share(np.abs(piece))
        return _sound(self._filter.feed(turned)[:: self._one_of])

    def _share(self, strength: _Any) -> _Any:
        """How much is let through of this piece: less if it is noise."""
        there = strength[strength > 0]
        if len(there):
            steady = float(there.mean()) ** 2 / float(np.square(there).mean())
            self._steady += (steady - self._steady) / 2
        sure = (self._steady - _STEADY_FROM) / (_STEADY - _STEADY_FROM)
        begin, self._loud = self._loud, _NOISE + (1 - _NOISE) * min(1.0, max(0.0, sure))
        return np.linspace(begin, self._loud, len(strength), endpoint=False, dtype=np.float32)


def _speech(rate: float, width_hz: int, piece: int, one_of: int) -> _Fm:
    """Two-way radio. The high tones are taken back as far as they were lifted, with 1 kHz
    left as it is."""

    def response(hertz: _Numbers) -> _Numbers:
        size = np.maximum(np.abs(hertz), 1.0)
        return _band(_SPEECH_FROM_HZ, _SPEECH_TO_HZ)(hertz) * 1_000.0 / size

    return _Fm(
        rate,
        piece,
        response=response,
        deviation_hz=max(_LEAST_DEVIATION_HZ, width_hz / 2 - _SPEECH_HZ),
        edge_hz=150.0,
        one_of=one_of,
        lowers_noise=True,
    )


def _broadcast(rate: float, piece: int, one_of: int) -> _Fm:
    """Broadcasting, both sides as one. The signals for the second side lie above 15 kHz."""

    def response(hertz: _Numbers) -> _Numbers:
        return _band(0.0, _MUSIC_TO_HZ)(hertz) / np.hypot(1, 2 * np.pi * hertz * _EMPHASIS_S)

    return _Fm(
        rate,
        piece,
        response=response,
        deviation_hz=_BROADCAST_HZ,
        edge_hz=3_000.0,
        one_of=one_of,
    )


class _Moved(Demodulator):
    """A sideband, or the carrier of Morse: the samples themselves, moved to where they are
    heard. A finer filter than that of the channel keeps the other sideband away."""

    def __init__(
        self, rate: float, piece: int, *, low_hz: float, high_hz: float, by_hz: float
    ) -> None:
        """``by_hz`` is where the middle of the channel is heard. A band below zero is one
        that lies upside down."""
        self.sound_sps = rate

        def response(hertz: _Numbers) -> _Numbers:
            return np.where((low_hz <= hertz) & (hertz <= high_hz), 1.0, 0.0)

        self._filter = _Filter(response, rate, edge_hz=150.0, piece=piece, real=False)
        self._gain = _Gain(piece, piece / rate, rises_db_per_s=20.0)
        self._by = by_hz / rate
        self._place = 0
        self.delay_s = self._filter.delay_s + self._gain.delay_s

    def heard(self, piece: Samples) -> Samples:
        turns = self._by * (self._place + np.arange(len(piece))) % 1.0
        self._place += len(piece)
        moved = piece * np.exp(2j * np.pi * turns).astype(np.complex64)
        return self._filter.feed(moved).astype(np.complex64)

    def feed(self, piece: Samples) -> Sound:
        return _sound(self._gain.feed(piece.real, float(np.abs(piece).max())))


def _sound(numbers: _Any) -> Sound:
    sound: Sound = (numbers * np.float32(_FULL)).astype(np.float32)
    return sound


#: What a channel can be cut out at, for sound of 12,000, 24,000 or 48,000 numbers a second.
_RATES: Final = (12_000, 24_000, 48_000)
_SOUND_OF_SPEECH: Final = 12_000
_SOUND_OF_MUSIC: Final = 48_000
_MOST_MUSIC: Final = 5
#: A narrower channel has nothing left between the lowest tone and the highest.
_NARROWEST: Final = {ReceiveMode.AM: 500, ReceiveMode.USB: 500, ReceiveMode.LSB: 500}


def rate_for(wanted: AudioChannel, radio_sps: int) -> int:
    """How fast the samples of this channel have to be, or the reason why this radio cannot
    give it."""
    need = wanted.bandwidth_hz + 2 * EDGE_HZ
    rates: tuple[int, ...] = _RATES
    if wanted.mode is ReceiveMode.WFM:
        rates = tuple(_SOUND_OF_MUSIC * n for n in range(1, _MOST_MUSIC + 1))
    elif wanted.mode in (ReceiveMode.USB, ReceiveMode.LSB):
        # The highest tone is as high as the band is wide.
        need = max(need, 2.2 * wanted.bandwidth_hz)
    rate = next((rate for rate in rates if rate >= need), None)
    if rate is None or wanted.bandwidth_hz < _NARROWEST.get(wanted.mode, 0):
        raise ContractError("out_of_range", "bandwidth_hz")
    if rate > radio_sps:
        raise ContractError("out_of_range", "sample_rate_sps")
    return rate


def demodulator(wanted: AudioChannel, rate: float, piece: int) -> Demodulator:
    """For samples of this channel, with their middle at zero, in pieces of this length."""
    mode, width = wanted.mode, wanted.bandwidth_hz
    if mode is ReceiveMode.AM:
        return _Am(rate, width, piece)
    if mode is ReceiveMode.NFM:
        return _speech(rate, width, piece, round(rate / _SOUND_OF_SPEECH))
    if mode is ReceiveMode.WFM:
        return _broadcast(rate, piece, round(rate / _SOUND_OF_MUSIC))
    if mode is ReceiveMode.CW:
        low, high = TONE_HZ - width / 2, TONE_HZ + width / 2
        return _Moved(rate, piece, low_hz=low, high_hz=high, by_hz=TONE_HZ)
    if mode is ReceiveMode.USB:
        return _Moved(rate, piece, low_hz=_SIDEBAND_FROM_HZ, high_hz=width, by_hz=width / 2)
    return _Moved(rate, piece, low_hz=-width, high_hz=-_SIDEBAND_FROM_HZ, by_hz=-width / 2)
