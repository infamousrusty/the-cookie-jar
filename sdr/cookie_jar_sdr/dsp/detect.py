"""Noise and signals in a line of a spectrum.

Noise is not one level: every point of it varies, and the less the more pieces were
averaged. How much is known, and both functions here use it. So the same noise has the
same level whatever is averaged, and one threshold gives the same few false signals.
"""

from __future__ import annotations

import math
from typing import Final, NamedTuple

import numpy as np

from ..contracts.streaming import Window
from .spectrum import Power

#: The part of the points that is taken for noise at least. It is less than half, so
#: that a band with many signals still has a noise floor, and more than what the
#: filters of a radio darken at its edges.
_QUARTER: Final = 0.25
_QUARTER_Z: Final = -0.6745
#: So far out does noise come once in 3.5 million points.
_CERTAIN_Z: Final = 5.0
#: Below this there is nothing, and its logarithm would be endless.
_NOTHING: Final = 1e-20
#: As far as levels and differences of them go in a message.
_LOUDEST_DBFS: Final = 20.0
_FURTHEST_DB: Final = 200.0
#: A signal holds this part of its power within its width, as in ITU-R SM.328.
_OCCUPIED: Final = 0.99

#: What a window lets a carrier leave at other frequencies: this many decibels below it
#: up to so many points beside it, and so many fewer with each doubling of the distance.
_LEAKAGE: Final[dict[Window, tuple[float, float, float]]] = {
    Window.RECTANGULAR: (13.0, 1.4, 5.8),
    Window.HANN: (31.0, 2.3, 17.5),
    Window.HAMMING: (41.0, 2.0, 3.0),
    Window.BLACKMAN_HARRIS: (91.0, 4.0, 3.0),
    Window.FLAT_TOP: (92.0, 20.0, 3.0),
}
#: The traces of several signals can add up to more than their mean.
_MARGIN_DB: Final = 3.0


def _spread(looks: float, z: float) -> float:
    """What the power of noise is above or below its mean, ``z`` deviations out.

    The mean of ``looks`` pieces has a gamma distribution; this is the approximation of
    Wilson and Hilferty, 1931.
    """
    part = 1 / (9 * looks)
    return max(0.0, 1 - part + z * math.sqrt(part)) ** 3


def decibels(ratio: float) -> float:
    return max(-_FURTHEST_DB, min(_FURTHEST_DB, 10 * math.log10(max(ratio, _NOTHING))))


def level_dbfs(power: float) -> float:
    """The level of a power. A radio can be louder than its own full scale, if that is
    not what its driver believes, and beyond some point the number says nothing."""
    return min(_LOUDEST_DBFS, decibels(power))


def noise_floor(power: Power, looks: float, heard: float = 1.0) -> float:
    """The mean power of the noise in one point. ``heard`` is the part of the line, round its
    middle, that the filter of the radio lets through: the quiet edges beside it are no
    noise floor, or everything between them would stand out."""
    if heard < 1:
        edge = min(round(len(power) * (1 - heard) / 2), len(power) // 2 - 8)
        power = power[edge : len(power) - edge]
    place = int(len(power) * _QUARTER)
    quarter = float(np.partition(power, place)[place])
    return max(quarter / _spread(looks, _QUARTER_Z), _NOTHING)


class Found(NamedTuple):
    """A signal, in points of the line."""

    middle: float
    width: float
    #: Its whole power, 1.0 being full scale, and that of its strongest point over the
    #: noise.
    power: float
    above_noise: float
    #: The point where it is strongest.
    strongest: int


def signals(
    power: Power, noise: float, looks: float, *, window: Window, noise_points: float, most: int
) -> list[Found]:
    """The strongest signals, the strongest first."""
    heard = np.flatnonzero(power > noise * _spread(looks, _CERTAIN_Z))
    if not len(heard) or most < 1:
        return []
    # A signal is a run of points. A hole of two points is noise in the signal.
    breaks = np.flatnonzero(np.diff(heard) > 3)
    firsts = heard[np.concatenate(([0], breaks + 1))]
    lasts = heard[np.concatenate((breaks, [len(heard) - 1]))]
    found = [
        _measure(power, noise, noise_points, int(a), int(b))
        for a, b in zip(firsts, lasts, strict=True)
    ]
    found.sort(key=lambda one: one.power, reverse=True)
    real: list[Found] = []
    for one in found:
        if len(real) == most:
            break
        traces = sum(_trace(other, one, window, len(power)) for other in real)
        if decibels(noise * (one.above_noise - 1)) > decibels(traces) + _MARGIN_DB:
            real.append(one)
    return real


def _measure(power: Power, noise: float, noise_points: float, first: int, last: int) -> Found:
    """How strong and wide the signal in these points is, without the noise."""
    # Its feet are below the threshold, and still belong to it.
    first, last = max(0, first - 1), min(len(power) - 1, last + 1)
    part = np.maximum(power[first : last + 1].astype(np.float64) - noise, 0)
    whole = float(part.sum())
    places = np.arange(first, last + 1)
    middle = float((part * places).sum() / whole)
    share = np.cumsum(part) / whole
    edge = (1 - _OCCUPIED) / 2
    low, high = np.searchsorted(share, (edge, 1 - edge))
    strongest = first + int(power[first : last + 1].argmax())
    return Found(
        middle=middle,
        width=float(high - low + 1),
        # A carrier is seen in several points, and this is what they add up to.
        power=whole / noise_points,
        above_noise=float(power[strongest]) / noise,
        strongest=strongest,
    )


def _trace(strong: Found, weak: Found, window: Window, size: int) -> float:
    """The most that the strong one leaves at the place of the weak one."""
    below, at, slope = _LEAKAGE[window]
    distance = float(abs(strong.strongest - weak.strongest))
    # To a transform its last point lies beside its first one. And a carrier can lie half
    # a point beside its strongest one.
    distance = max(at, min(distance, size - distance) - 0.5)
    return strong.power * 10 ** (-(below + slope * math.log2(distance / at)) / 10)
