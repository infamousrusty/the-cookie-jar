"""What every driver can do.

The fourteen operations of an adapter, and where they are:

====================  ==============================================
Discover, identify    :meth:`Driver.find`
Connect               :meth:`Driver.open`
Capabilities          :attr:`OpenRadio.capabilities`
Start, stop           :meth:`OpenRadio.start`, :meth:`OpenRadio.stop`
Frequency, rate,      ``set_frequency``, ``set_sample_rate``, ``set_gain``,
gain, correction      ``set_correction``; all through :meth:`OpenRadio.apply`
Samples               :meth:`OpenRadio.read`
Status                :meth:`OpenRadio.locked`, ``overload`` of a block
Errors                :class:`RadioError`, with a code
Disconnect            :meth:`OpenRadio.close`
Recovery              the agent's, and the same for every driver
====================  ==============================================

The search of each driver runs in a process of its own, and so does each open radio, on
one thread, because a library in C can crash or hang.
"""

from __future__ import annotations

import abc
from typing import Final, NamedTuple

from ..contracts import (
    ERROR_CODES,
    Delivery,
    DeviceCapabilities,
    FoundRadio,
    Operation,
    ReceiverConfiguration,
)


class RadioError(Exception):
    """A radio did not do what was asked. ``code`` goes to the person, and so does the
    text. So the text is ours: what a library or a server says can name an address or a
    serial number that not everybody may see, and goes to the log only."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code: {code!r}")
        self.code = code
        super().__init__(detail or code)


class Finished(NamedTuple):
    """What there is to know of a spectrum that the radio has worked out itself. Its data
    is one byte for each point, the lowest frequency first."""

    #: The level of byte 0, and the step from one to the next.
    floor_dbfs: float
    step_db: float
    #: The samples from the first to the last one that went into it. Most of them did not.
    spanned: int
    #: So many transforms were averaged. The window of each was that of Hann.
    transforms: int


class Block(NamedTuple):
    """What a radio delivered: samples as its mode says, or one finished spectrum."""

    data: bytes | memoryview
    #: Of a finished spectrum those that went into it.
    samples: int
    #: Time of the first sample, in microseconds since 1970.
    start_us: int
    #: Samples lost before this block, where the driver knows it. If a library says only
    #: that there were some, this is an estimate.
    dropped: int = 0
    overload: bool = False
    finished: Finished | None = None


class Driver(abc.ABC):
    """Finds radios of one kind and opens them."""

    #: As in the records, such as ``rtlsdr``.
    name: str
    #: What the settings name and the last search did not find, for the person who
    #: wrote it there.
    absent: tuple[str, ...] = ()

    @abc.abstractmethod
    def find(self) -> list[FoundRadio]:
        """Every radio that is connected. Must not open, reset or disturb any."""

    @abc.abstractmethod
    def open(self, radio: FoundRadio, device_id: str) -> OpenRadio:
        """Open this radio, or raise :class:`RadioError`."""


class OpenRadio(abc.ABC):
    """An open radio. Used from one thread."""

    #: What it offers on the connection that it has now, asked from the radio itself.
    capabilities: DeviceCapabilities
    #: Without any samples for this long, the radio counts as gone. Some libraries
    #: show an unplugged stick in no other way.
    silence_s: float = 3.0

    #: How the values are set, in the order in which most tuners want them.
    _SETTERS: Final = (
        ("sample_rate_sps", Operation.SET_SAMPLE_RATE),
        ("correction_ppm", Operation.SET_CORRECTION),
        ("centre_hz", Operation.SET_FREQUENCY),
    )

    def apply(self, wanted: ReceiverConfiguration, present: ReceiverConfiguration | None) -> None:
        """Set what differs from ``present``, or all of it."""
        self.capabilities.check(wanted)
        shape = ("delivery", "sample_rate_sps", "spectrum_size")
        reshaped = present is None or any(
            getattr(wanted, name) != getattr(present, name) for name in shape
        )
        if reshaped:
            self.set_delivery(wanted)
        for name, operation in self._SETTERS:
            value = self._own(name, wanted)
            if self.capabilities.offers(operation) and (
                present is None or value != self._own(name, present)
            ):
                getattr(self, operation.value)(value)
        gain = (wanted.automatic_gain, wanted.gain)
        if self.capabilities.offers(Operation.SET_GAIN) and (
            present is None or gain != (present.automatic_gain, present.gain)
        ):
            self.set_gain(None if wanted.automatic_gain else wanted.gain)

    def _own(self, name: str, of: ReceiverConfiguration) -> float:
        """The value for the radio. Of a correction that is what the radio can do."""
        value: float = getattr(of, name)
        return self.capabilities.own_correction(value) if name == "correction_ppm" else value

    def set_delivery(self, wanted: ReceiverConfiguration) -> None:
        """Choose stream, bursts or spectra. Most radios have one way only."""
        if wanted.delivery is not Delivery.STREAM:
            raise RadioError("not_offered", "delivery")

    def set_sample_rate(self, samples_per_s: int) -> None:
        raise RadioError("not_offered", "sample_rate_sps")

    def set_frequency(self, hertz: int) -> None:
        raise RadioError("not_offered", "centre_hz")

    def set_gain(self, value: float | None) -> None:
        """Set the gain, or give it to the radio with ``None``."""
        raise RadioError("not_offered", "gain")

    def set_correction(self, ppm: float) -> None:
        raise RadioError("not_offered", "correction_ppm")

    @abc.abstractmethod
    def start(self) -> None:
        """Begin to deliver."""

    @abc.abstractmethod
    def read(self, patience_s: float) -> Block | None:
        """The next block, or ``None`` if there was none within this time."""

    @abc.abstractmethod
    def discard(self) -> None:
        """Throw away everything that was heard before now.

        Called after a change. When it returns, no block that ``read`` gives was
        heard with the settings before, as far as this radio can know that.
        """

    def locked(self) -> bool | None:
        """Whether the tuner holds the frequency, or ``None`` if it does not say."""
        return None

    @abc.abstractmethod
    def stop(self) -> None:
        """End the delivery. ``start`` can follow."""

    @abc.abstractmethod
    def close(self) -> None:
        """Let go of the radio. Must not raise."""
