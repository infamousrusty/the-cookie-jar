"""What a radio can do, as the radio itself reports it (contract v1).

A driver fills a :class:`DeviceCapabilities` after it has opened the device. The
console draws only the controls it lists, and :meth:`DeviceCapabilities.check`
refuses a setting outside it before the hardware sees it.

There is no operation that transmits, and none may be added: the platform is
receive-only (ADR-0053).
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Annotated

from msgspec import Meta

from . import ids
from .base import Contract, Count, Hertz, Label, Part, SampleRate, Text, UtcTime, Width
from .errors import ContractError

if TYPE_CHECKING:
    from .sessions import ReceiverConfiguration


#: In the unit of the radio's own gain range.
Gain = Annotated[float, Meta(ge=-200, le=200)]


class Operation(StrEnum):
    """What can be asked of a radio beyond opening and closing it."""

    CAPTURE = "capture"
    SET_FREQUENCY = "set_frequency"
    SET_SAMPLE_RATE = "set_sample_rate"
    SET_GAIN = "set_gain"
    SET_CORRECTION = "set_correction"


class Delivery(StrEnum):
    """What leaves the radio.

    The three are different things to a person who looks at a screen, so nothing
    may present one as another.
    """

    #: Samples without gaps, for as long as wanted.
    STREAM = "stream"
    #: Separate blocks of samples with silence between them.
    BURST = "burst"
    #: Finished spectra. There are no samples to demodulate or decode.
    SPECTRUM = "spectrum"


class Transport(StrEnum):
    """How the radio is connected. What it can do may depend on it."""

    USB = "usb"
    #: A serial line, for ESP32 boards through a UART adapter.
    SERIAL = "serial"
    NETWORK = "network"
    #: No connection: the simulated radio.
    NONE = "none"


class SampleFormat(StrEnum):
    """How one I/Q sample is laid out in what the driver hands on."""

    CU8 = "cu8"  # two unsigned bytes round 127.5, as librtlsdr gives them
    CS8 = "cs8"  # two signed bytes
    CS16 = "cs16"  # two signed 16-bit numbers, little-endian
    CF32 = "cf32"  # two 32-bit floats, little-endian


class GainUnit(StrEnum):
    """What a gain number means. An index is not a number of decibels."""

    DB = "db"
    INDEX = "index"


class LockReport(StrEnum):
    """Whether the radio says that its oscillator holds the wanted frequency."""

    REPORTED = "reported"
    #: The radio does not say, and the console shows "unknown", as for the ESP32.
    UNKNOWN = "unknown"


class RetuneBoundary(StrEnum):
    """How sure it is which sample is the first one after a change of frequency."""

    #: The samples say so themselves.
    EXACT = "exact"
    #: Everything heard within ``retune_guard_s`` of the change is thrown away.
    GUARD_TIME = "guard_time"
    #: Samples of the old frequency may wait in a place that nobody can see, as in
    #: an rtl_tcp server. A cautious time is used, and range scans are slow.
    UNKNOWN = "unknown"


class FrequencyRange(Part, frozen=True, kw_only=True):
    """A range that the radio accepts."""

    low_hz: Hertz
    high_hz: Hertz
    #: False where a frequency is accepted without a promise that it is received.
    verified: bool = True

    def __post_init__(self) -> None:
        if self.high_hz < self.low_hz:
            raise ValueError("a range ends before it begins")


class RateRange(Part, frozen=True, kw_only=True):
    """Sample rates that can be set. A single rate has two equal ends."""

    low_sps: SampleRate
    high_sps: SampleRate
    #: False where the maker accepts the rate and samples may be lost.
    reliable: bool = True

    def __post_init__(self) -> None:
        if self.high_sps < self.low_sps:
            raise ValueError("a range ends before it begins")


class GainRange(Part, frozen=True, kw_only=True):
    """The gain values that exist, in rising order."""

    unit: GainUnit
    values: Annotated[tuple[Gain, ...], Meta(min_length=1, max_length=256)]
    automatic: bool

    def __post_init__(self) -> None:
        if not all(a < b for a, b in zip(self.values, self.values[1:], strict=False)):
            raise ValueError("gain values must rise")


class CorrectionRange(Part, frozen=True, kw_only=True):
    """Frequency correction in parts per million."""

    low_ppm: Annotated[float, Meta(ge=-1000, le=0)]
    high_ppm: Annotated[float, Meta(ge=0, le=1000)]
    #: The smallest step of the radio. Signal processing corrects what is left.
    step_ppm: Annotated[float, Meta(gt=0, le=10)] = 1.0


class DeliveryMode(Part, frozen=True, kw_only=True):
    """One way in which the radio can deliver, with the rates it has in that way.

    Two shares keep apart what is easily mixed up. A radio can listen without a
    break and still look at only a few percent of what it hears, as the ESP32 does
    when it computes the spectrum itself.
    """

    delivery: Delivery
    sample_rate: Annotated[tuple[RateRange, ...], Meta(min_length=1, max_length=64)]
    #: The widest band that is heard at once.
    widest_span_hz: Width
    #: How samples are laid out. Not given for finished spectra.
    sample_format: SampleFormat | None = None
    #: Whether the radio listens without a break in this mode.
    continuous_capture: bool
    #: Whether everything it hears goes into what it delivers.
    complete: bool
    #: Samples in the longest burst.
    longest_burst: Count | None = None
    #: Spectrum sizes that the radio computes itself.
    spectrum_sizes: Annotated[tuple[Count, ...], Meta(max_length=16)] = ()
    experimental: bool = False

    #: The number that means full scale, where it is not the largest of the format:
    #: a converter with 12 bits may deliver its numbers in 16.
    full_scale: Annotated[float, Meta(gt=0, le=2**31)] | None = None

    def __post_init__(self) -> None:
        finished = self.delivery is Delivery.SPECTRUM
        if finished != (self.sample_format is None):
            raise ValueError("a sample format is given exactly when samples are delivered")
        if finished != bool(self.spectrum_sizes):
            raise ValueError("spectrum sizes are given exactly for finished spectra")
        if (self.delivery is Delivery.BURST) != (self.longest_burst is not None):
            raise ValueError("a longest burst is given exactly for bursts")
        if self.delivery is Delivery.STREAM and not self.continuous_capture:
            raise ValueError("a stream is a continuous capture")
        if self.delivery is Delivery.BURST and self.continuous_capture:
            raise ValueError("bursts are not a continuous capture")

    @property
    def sizes(self) -> tuple[int | None, ...]:
        """The spectrum sizes, or one ``None`` where samples are delivered."""
        return self.spectrum_sizes or (None,)

    def has_rate(self, samples_per_s: int, *, reliably: bool = False) -> bool:
        """Whether this mode has the sample rate, and perhaps without loss."""
        return any(
            rate.low_sps <= samples_per_s <= rate.high_sps and (rate.reliable or not reliably)
            for rate in self.sample_rate
        )


class DeviceCapabilities(Contract, frozen=True, kw_only=True):
    """What one opened radio offers on the connection it has now."""

    device_id: Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.DEVICE))]
    reported_at: UtcTime
    transport: Transport
    #: What receives in it, as the radio says after it was opened, such as its tuner.
    chip: Label = ""
    #: The program on it, for a radio that has one of its own.
    firmware: Label = ""
    operations: Annotated[tuple[Operation, ...], Meta(min_length=1, max_length=len(Operation))]
    #: A delivery can be there more than once. The ESP32-C6 listens without a break
    #: at 256 points and in snapshots at the larger sizes. The ESP32-S3 has its
    #: fastest stream without loss in 8 bits only.
    modes: Annotated[tuple[DeliveryMode, ...], Meta(min_length=1, max_length=8)]
    frequency: Annotated[tuple[FrequencyRange, ...], Meta(min_length=1, max_length=32)]
    #: The smallest step between two frequencies.
    tuning_step_hz: Width = 1
    gain: GainRange | None = None
    correction: CorrectionRange | None = None
    lock_report: LockReport
    retune_boundary: RetuneBoundary
    #: Zero exactly when the boundary is exact.
    retune_guard_s: Annotated[float, Meta(ge=0, le=60)] = 0.0
    #: The radio makes its own signals up. The console says so on every page.
    simulated: bool = False
    #: Plain sentences for the person in front of the console.
    limitations: Annotated[tuple[Text, ...], Meta(max_length=16)] = ()

    def __post_init__(self) -> None:
        if len(set(self.operations)) != len(self.operations):
            raise ValueError("an operation is named twice")
        ways = [(m.delivery, m.sample_format, size) for m in self.modes for size in m.sizes]
        if len(set(ways)) != len(ways):
            raise ValueError("a delivery is described twice")
        if (self.retune_boundary is RetuneBoundary.EXACT) != (self.retune_guard_s == 0):
            raise ValueError("a guard time is given exactly when the boundary is not exact")
        for operation, given in (
            (Operation.SET_GAIN, self.gain),
            (Operation.SET_CORRECTION, self.correction),
        ):
            if (operation in self.operations) != (given is not None):
                raise ValueError(f"{operation} and its range must be given together")
        if Operation.CAPTURE not in self.operations:
            raise ValueError("a receiver captures")
        if Operation.SET_FREQUENCY not in self.operations and (
            len(self.frequency) > 1 or self.frequency[0].low_hz != self.frequency[0].high_hz
        ):
            raise ValueError("a radio that cannot be tuned has one frequency")
        if Operation.SET_SAMPLE_RATE not in self.operations and any(
            len(m.sample_rate) > 1 or m.sample_rate[0].low_sps != m.sample_rate[0].high_sps
            for m in self.modes
        ):
            raise ValueError("a radio whose rate cannot be set has one rate in each mode")

    def mode(self, wanted: ReceiverConfiguration) -> DeliveryMode:
        """The mode that serves a configuration, or a refusal.

        If more than one has the wanted rate, it is one that has it without loss.
        """
        same = [mode for mode in self.modes if mode.delivery is wanted.delivery]
        if not same:
            raise ContractError("not_offered", "delivery")
        fitting = [mode for mode in same if wanted.spectrum_size in mode.sizes]
        if not fitting:
            raise ContractError("out_of_range", "spectrum_size")
        for reliably in (True, False):
            for mode in fitting:
                if mode.has_rate(wanted.sample_rate_sps, reliably=reliably):
                    return mode
        raise ContractError("out_of_range", "sample_rate_sps")

    def offers(self, operation: Operation) -> bool:
        """Whether the radio has the operation at all."""
        return operation in self.operations

    def tunes(self, hertz: int) -> bool:
        """Whether the radio accepts the frequency."""
        return hertz % self.tuning_step_hz == 0 and any(
            r.low_hz <= hertz <= r.high_hz for r in self.frequency
        )

    def receives(self, hertz: int) -> bool:
        """Whether it also hears something there, as far as anybody has tried."""
        return self.tunes(hertz) and any(
            r.verified and r.low_hz <= hertz <= r.high_hz for r in self.frequency
        )

    def check(self, wanted: ReceiverConfiguration) -> None:
        """Refuse a configuration that this radio does not offer."""
        if not self.tunes(wanted.centre_hz):
            raise ContractError("out_of_range", "centre_hz")
        self.check_settings(wanted)

    def check_settings(self, wanted: ReceiverConfiguration) -> None:
        """The same without the frequency, where that is not known yet."""
        self.mode(wanted)
        self.check_gain(wanted.gain, automatic=wanted.automatic_gain)

    def check_gain(self, gain: float | None, *, automatic: bool) -> None:
        """Refuse a gain that this radio does not have."""
        if gain is None and not automatic:
            return
        if self.gain is None:
            raise ContractError("not_offered", "gain")
        if automatic and not self.gain.automatic:
            raise ContractError("not_offered", "automatic_gain")
        if gain is not None and gain not in self.gain.values:
            raise ContractError("out_of_range", "gain")

    def own_correction(self, wanted_ppm: float) -> float:
        """The part of a frequency correction that the radio does itself.

        No radio refuses a correction: the signal processing knows what is left, and
        shows every signal where it really is.
        """
        if self.correction is None:
            return 0.0
        steps = round(wanted_ppm / self.correction.step_ppm)
        nearest = round(steps * self.correction.step_ppm, 6)
        return min(max(nearest, self.correction.low_ppm), self.correction.high_ppm)
