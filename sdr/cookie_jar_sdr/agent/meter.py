"""Counts samples, and notices those that never came."""

from __future__ import annotations

from typing import Final

#: What is late by less than this is late, and not lost.
_LATE_S: Final = 0.1
#: After this time the difference between the clock of the radio and ours is forgotten.
#: At 200 parts per million it is 12 milliseconds by then.
_WINDOW_S: Final = 60.0


class Meter:
    """The counts of one opened radio.

    Drivers and we ourselves count what we throw away. A radio that loses samples
    before anybody sees them, as an RTL-SDR does, does not say so. Then fewer samples
    come than the clock says. That is an estimate: a loss of less than a tenth of a
    second is not seen, and one that is seen is as long as our clock says.
    """

    def __init__(self) -> None:
        self.samples = 0
        self.dropped = 0
        self.missing = 0
        self._rate = 0
        #: When the first samples since the last change began.
        self._start: float | None = None
        self._came = 0
        self._least_late: float | None = None

    def begin(self, samples_per_s: int) -> None:
        """Count against the clock from the next samples on. After a change the radio
        pauses, and what it heard until then is thrown away on purpose. A rate of 0 is for a
        radio that has no stream: between its bursts nothing is missing."""
        self._rate, self._start, self._came = samples_per_s, None, 0
        self._least_late = None

    def add(self, samples: int, dropped: int, at: float) -> None:
        """These came until now."""
        self.samples += samples
        self.dropped += dropped
        if self._rate:
            if self._start is None:
                self._start = at - samples / self._rate
                dropped = 0
            self._came += samples + dropped
            late = (at - self._start) * self._rate - self._came
            if self._least_late is None or late < self._least_late:
                self._least_late = late

    def throw_away(self, samples: int) -> None:
        """These had come, and nobody fetched them in time."""
        self.dropped += samples

    def look(self, at: float) -> None:
        """Compare with the clock. Called once a second.

        The least that was late since the last look counts, because samples that are
        only on their way arrive in the meantime.
        """
        late, self._least_late = self._least_late, None
        if late is None or self._start is None:
            return
        passed = at - self._start
        if late > self._rate * _LATE_S:
            self.missing += round(late)
        elif passed < _WINDOW_S:
            return
        self._start += (self._came + late) / self._rate
        self._came = 0
