"""The windows, and what each does to a level."""

from __future__ import annotations

import functools
from typing import Final, NamedTuple

import numpy as np
import numpy.typing as npt

from ..contracts.streaming import Window

#: Each is a sum of cosines: a0 - a1 cos(x) + a2 cos(2x) - a3 cos(3x) + a4 cos(4x).
#: Blackman-Harris is the one with four terms of F. J. Harris, "On the use of windows for
#: harmonic analysis with the discrete Fourier transform", 1978. Flat top has the terms
#: that SciPy and MATLAB use as well.
_TERMS: Final[dict[Window, tuple[float, ...]]] = {
    Window.RECTANGULAR: (1.0,),
    Window.HANN: (0.5, 0.5),
    Window.HAMMING: (0.54, 0.46),
    Window.BLACKMAN_HARRIS: (0.35875, 0.48829, 0.14128, 0.01168),
    Window.FLAT_TOP: (0.21557895, 0.41663158, 0.277263158, 0.083578947, 0.006947368),
}


class Shape(NamedTuple):
    """A window for a transform of one size."""

    #: Its sum is 1, so a carrier of full scale has the level 0 dBFS.
    weights: npt.NDArray[np.float32]
    #: How many points wide the noise is that one point collects.
    noise_points: float


@functools.cache  # all sizes of all windows together are less than 3 MB
def shape(window: Window, size: int) -> Shape:
    """The weights, periodic as a transform wants them."""
    turn = 2 * np.pi * np.arange(size) / size
    weights = sum(
        (-1) ** order * term * np.cos(order * turn) for order, term in enumerate(_TERMS[window])
    )
    whole = np.asarray(weights, dtype=np.float64)
    whole /= whole.sum()
    fixed = whole.astype(np.float32)
    fixed.flags.writeable = False
    return Shape(fixed, float(size * np.sum(whole**2)))
