"""What somebody who watches a radio can choose, and what they are told (contract v1).

The spectrum itself travels as a frame: see :mod:`.frames`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from msgspec import Meta

from .base import Dbfs, Decibels, Hertz, Part, Width
from .catalogue import ReceiveMode


class Window(StrEnum):
    """How the samples of a transform are weighted.

    What helps to see a weak signal beside a strong one makes every signal wider.
    ``docs/sdr/DSP_PIPELINE.md`` has the figures of each.
    """

    BLACKMAN_HARRIS = "blackman_harris"
    HANN = "hann"
    HAMMING = "hamming"
    #: The level of a carrier is right wherever it lies between two points.
    FLAT_TOP = "flat_top"
    RECTANGULAR = "rectangular"


#: Points of a spectrum.
Size = Literal[256, 512, 1024, 2048, 4096, 8192, 16_384, 32_768, 65_536]


class SpectrumView(Part, frozen=True, kw_only=True):
    """How one watcher wants to see the spectrum. It changes nothing for another one,
    and nothing at the radio."""

    size: Size = 4096
    window: Window = Window.BLACKMAN_HARRIS
    #: Spectra are averaged over about this time, besides what is averaged within
    #: one frame. Zero is none.
    averaging_s: Annotated[float, Meta(ge=0, le=30)] = 0.0
    #: After each change of the setting this much is left out, because a radio can need a
    #: moment after it has said that it is tuned.
    settle_s: Annotated[float, Meta(ge=0, le=5)] = 0.0
    frames_per_s: Annotated[int, Meta(ge=1, le=50)] = 25
    #: Of this many of the strongest signals the place is told, once a second.
    peaks: Annotated[int, Meta(ge=0, le=20)] = 0


class AudioChannel(Part, frozen=True, kw_only=True):
    """What one listener wants to hear. The frequency is that of the signal and not that of
    the radio, so it stays the same when the radio is tuned to another place."""

    frequency_hz: Hertz
    mode: ReceiveMode
    bandwidth_hz: Width
    #: Nothing is heard while everything in the channel together is weaker than this.
    squelch_dbfs: Dbfs | None = None

    @property
    def band(self) -> tuple[int, int]:
        """What it takes of the spectrum, from ... to, in hertz."""
        return self.mode.band(self.frequency_hz, self.bandwidth_hz)


class Peak(Part, frozen=True, kw_only=True):
    """A signal that stands out of the noise."""

    frequency_hz: Hertz
    level_dbfs: Dbfs
    above_noise_db: Decibels
    #: The band that holds 99 percent of its power.
    width_hz: Width
    #: It is where the radio is tuned to. Many radios make a signal of their own there,
    #: so it is certain only once the radio is tuned to another place.
    at_centre: bool = False


class Peaks(Part, frozen=True, kw_only=True):
    """The strongest signals in one spectrum, the strongest first."""

    #: The mean level of the noise in one point.
    noise_dbfs: Dbfs
    peaks: Annotated[tuple[Peak, ...], Meta(max_length=20)] = ()
