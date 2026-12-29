"""One open board."""

from __future__ import annotations

import contextlib
import math
import time
from typing import Final

from ...contracts import Delivery, ReceiverConfiguration, now
from ...hardware import esp32
from ..base import Block, OpenRadio, RadioError
from .capture import S3_ASIDE_HZ, S3_RAW_SPS, Bursts, Capture, Spectra, Stream
from .words import Known, Talk

_MHZ: Final = 1_000_000
#: Between these the oscillator runs at another frequency than the one that is received, and
#: an offset of it counts for less by this. That is in the firmware and nowhere in its words.
_DIVIDED: Final = (1842, 2210)
_DIVIDER: Final = 1.2
_LOWEST_MHZ, _HIGHEST_MHZ = 100, 6000
_AUTOMATIC: Final = "HARDWARE"


class EspRadio(OpenRadio):
    """A board with the ordinary ESP-SDR firmware. While it captures it takes no order. So
    every change ends the capture, and another one begins when somebody reads."""

    silence_s = 6.0

    def __init__(self, talk: Talk, known: Known, device_id: str) -> None:
        self._talk = talk
        self._known = known
        self.capabilities = esp32.ordinary(
            known.chip, known.transport, device_id, now(), known.offers, known.firmware
        )
        self._capture: Capture | None = None
        self._runs = False
        self._delivery = Delivery.BURST
        self._size = 0
        self._rate = 0

    def _calm(self) -> None:
        """End what goes on, with all that still comes of it."""
        if self._capture is not None:
            self._capture = None
            self._talk.find()

    # --- settings ---

    def apply(self, wanted: ReceiverConfiguration, present: ReceiverConfiguration | None) -> None:
        if present is not None and present.delivery is not wanted.delivery:
            # For a stream the board is tuned to another place than for the rest.
            present = None
        super().apply(wanted, present)

    def set_delivery(self, wanted: ReceiverConfiguration) -> None:
        self._calm()
        self._delivery = wanted.delivery
        self._size = wanted.spectrum_size or 0

    def set_sample_rate(self, samples_per_s: int) -> None:
        self._calm()
        self._rate = samples_per_s
        if self._known.bandwidth is not None:
            narrowest, widest = self._known.bandwidth
            # What is outside the band would appear inside it, if the filter let it through.
            raw = S3_RAW_SPS if self._delivery is Delivery.STREAM else samples_per_s
            wanted = min(widest, max(narrowest, math.ceil(raw / _MHZ)))
            self._talk.set("BANDWIDTH", str(wanted))

    def set_frequency(self, hertz: int) -> None:
        self._calm()
        if self._delivery is Delivery.STREAM:
            hertz -= S3_ASIDE_HZ
        megahertz = round(hertz / _MHZ)
        if not _LOWEST_MHZ <= megahertz <= _HIGHEST_MHZ:
            raise RadioError("out_of_range", "centre_hz")
        if self._known.chip.step_hz < _MHZ:
            offset = (hertz - megahertz * _MHZ) / 1000
            if _DIVIDED[0] <= megahertz < _DIVIDED[1]:
                offset *= _DIVIDER
            self._talk.set("FOFS", str(round(offset)))
        self._talk.set("FREQ", str(megahertz))
        gain = self._talk.is_set("GAIN")
        if gain is not None and gain != _AUTOMATIC:
            # The board can have other steps there, and takes a lower one without a word.
            # Told again, it says so.
            self._talk.set("GAIN", gain)

    def set_gain(self, value: float | None) -> None:
        self._calm()
        self._talk.set("GAIN", _AUTOMATIC if value is None else f"MANUAL {round(value)}")

    # --- what it hears ---

    def _begin(self) -> Capture:
        if self._delivery is Delivery.STREAM:
            return Stream(self._talk, self._rate)
        if self._delivery is Delivery.SPECTRUM:
            profile = self._known.profiles[self._rate, self._size]
            return Spectra(self._talk, self._size, self._rate, profile)
        return Bursts(self._talk, self._known.offers.longest_burst, self._rate)

    def start(self) -> None:
        self._runs = True

    def read(self, patience_s: float) -> Block | None:
        if not self._runs:
            time.sleep(patience_s)
            return None
        if self._capture is None:
            self._capture = self._begin()
        return self._capture.read(time.monotonic() + patience_s)

    def discard(self) -> None:
        self._calm()

    def stop(self) -> None:
        self._runs = False
        self._calm()

    def close(self) -> None:
        with contextlib.suppress(RadioError):
            self._calm()
            self._talk.do("RELEASE")
        self._talk.line.close()
