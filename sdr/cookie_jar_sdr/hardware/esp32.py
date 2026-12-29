"""ESP32 boards with the ESP-SDR firmware.

Source: ESPARGOS/esp-sdr, read at the state of October 2026, protocol version 6.
The reception ranges are what its authors measured on one board of each chip. The
firmware accepts 100 to 6000 MHz on every chip, and accepting a frequency does not
mean that it is received.

Three things that are easily mixed up are kept apart here, because they are three
different radios to a person: single bursts of samples, spectra that the chip
computes itself, and a continuous stream of samples, which only two chips have.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from ..contracts.capabilities import (
    Delivery,
    DeliveryMode,
    DeviceCapabilities,
    FrequencyRange,
    GainRange,
    GainUnit,
    LockReport,
    Operation,
    RateRange,
    RetuneBoundary,
    SampleFormat,
    Transport,
)

_MHZ: Final = 1_000_000
_SIZES: Final = (256, 512, 1024, 2048)
_WIFI: Final = (16.0, 40.0, 80.0)
_WIDE: Final = (4.0, 8.0, 10.0, 20.0, 40.0, 80.0)
#: Rates of the continuous narrow stream of the S3: 16 MS/s divided by 64 to 1024.
S3_STREAM_SPS: Final = (15_625, 31_250, 62_500, 125_000, 250_000)
#: The converter has ten bits. They arrive as they are, or shifted up by five.
BURST_FULL_SCALE: Final = 512.0
S3_STREAM_FULL_SCALE: Final = 16_384.0


class Firmware(StrEnum):
    """Which of the two ESP-SDR programs runs on the board."""

    ORDINARY = "ordinary"
    #: A program of its own for the S31. It speaks another protocol.
    S31_STREAM = "s31_stream"


@dataclass(frozen=True, slots=True)
class Chip:
    """What the ordinary firmware offers on one chip."""

    name: str
    #: Millions of samples a second.
    rates: tuple[float, ...]
    #: Where a test tone was received, in MHz.
    received: tuple[tuple[int, int], ...]
    #: The widest setting of the receive filter, in MHz.
    widest: int
    #: The highest gain index in the firmware. The board reports its own.
    gain_max: int
    gain_min: int = 0
    longest_burst: int = 16_380
    native_usb: bool = True
    #: Sizes at which the chip listens without a break, by native USB only.
    continuous: tuple[int, ...] = ()
    #: Sizes of separate snapshots, by native USB and by serial line.
    snapshots_usb: tuple[int, ...] = _SIZES
    snapshots_serial: tuple[int, ...] = _SIZES
    #: The continuous narrow stream of samples, by native USB only.
    stream: bool = False
    #: The smallest step between two frequencies.
    step_hz: int = _MHZ
    #: Rates at which the chip leaves samples out and has no filter for that.
    folds: tuple[float, ...] = ()
    #: Rates below the narrowest filter, of which nobody knows whether they have another one.
    may_fold: tuple[float, ...] = ()


CHIPS: Final[dict[str, Chip]] = {
    chip.name: chip
    for chip in (
        Chip("ESP32", _WIFI, ((1850, 2850),), 67, 79, native_usb=False),
        Chip(
            "ESP32-C2",
            _WIFI,
            ((1850, 2950),),
            20,
            79,
            longest_burst=8_190,
            native_usb=False,
        ),
        Chip("ESP32-C3", _WIFI, ((1850, 2750),), 62, 79),
        Chip("ESP32-C5", _WIDE, ((2200, 2650), (5180, 5800)), 48, 89, may_fold=(4.0, 8.0, 10.0)),
        Chip(
            "ESP32-C6",
            _WIFI,
            ((1950, 2850),),
            54,
            79,
            continuous=(256,),
            snapshots_usb=(512, 1024, 2048),
        ),
        Chip(
            "ESP32-C61",
            _WIDE,
            ((2200, 2850),),
            54,
            79,
            continuous=(256,),
            snapshots_usb=(512, 1024, 2048),
            may_fold=(4.0, 8.0, 10.0),
        ),
        Chip(
            "ESP32-H2",
            (6.4, 10.666667, 16.0, 32.0),
            ((2300, 2650),),
            11,
            56,
            gain_min=2,
            folds=(6.4, 10.7, 16.0),
        ),
        Chip("ESP32-S2", _WIFI, ((1850, 2750),), 60, 82, longest_burst=12_284, folds=(16.0, 40.0)),
        Chip(
            "ESP32-S3",
            _WIFI,
            ((1850, 2750),),
            69,
            82,
            continuous=_SIZES,
            snapshots_usb=(),
            snapshots_serial=(),
            stream=True,
            step_hz=1_000,
        ),
        Chip(
            "ESP32-S31",
            _WIDE,
            ((2150, 2850),),
            54,
            79,
            continuous=_SIZES,
            snapshots_usb=(),
            folds=(4.0, 8.0, 10.0),
        ),
    )
}


@dataclass(frozen=True, slots=True)
class Board:
    """What one board offers on the connection that it has. It says so itself, and what it
    says counts: the highest gain is another one from board to board, and spectra depend on
    the connection."""

    longest_burst: int
    #: Samples a second.
    rates: tuple[int, ...]
    gains: tuple[int, ...]
    #: Rate, size, and whether it listens without a break while it works that out.
    spectra: tuple[tuple[int, int, bool], ...]


def usual(chip: Chip, transport: Transport) -> Board:
    """What the source of the firmware lets one expect of a board."""
    usb = transport is Transport.USB
    rates = tuple(int(rate * _MHZ) for rate in chip.rates)
    sizes = [(size, True) for size in chip.continuous if usb]
    sizes += [(size, False) for size in (chip.snapshots_usb if usb else chip.snapshots_serial)]
    return Board(
        longest_burst=chip.longest_burst,
        rates=rates,
        gains=tuple(range(chip.gain_min, chip.gain_max + 1)),
        spectra=tuple((rate, size, continuous) for size, continuous in sizes for rate in rates),
    )


def _rates(*samples_per_s: float) -> tuple[RateRange, ...]:
    return tuple(RateRange(low_sps=int(r), high_sps=int(r)) for r in samples_per_s)


def _spectra(chip: Chip, board: Board, *, continuous: bool) -> tuple[DeliveryMode, ...]:
    """Every size that is there at every rate at which there are spectra at all."""
    offered = {(rate, size) for rate, size, runs in board.spectra if runs is continuous}
    rates = sorted({rate for rate, _ in offered})
    sizes = sorted({size for _, size in offered if all((rate, size) in offered for rate in rates)})
    if not sizes:
        return ()
    return (
        DeliveryMode(
            delivery=Delivery.SPECTRUM,
            sample_rate=_rates(*rates),
            widest_span_hz=chip.widest * _MHZ,
            spectrum_sizes=tuple(sizes),
            continuous_capture=continuous,
            complete=False,
        ),
    )


def _modes(chip: Chip, transport: Transport, board: Board) -> tuple[DeliveryMode, ...]:
    modes = [
        DeliveryMode(
            delivery=Delivery.BURST,
            sample_format=SampleFormat.CS16,
            sample_rate=_rates(*sorted(board.rates)),
            widest_span_hz=chip.widest * _MHZ,
            longest_burst=board.longest_burst,
            continuous_capture=False,
            complete=True,
            full_scale=BURST_FULL_SCALE,
        ),
        *_spectra(chip, board, continuous=True),
        *_spectra(chip, board, continuous=False),
    ]
    if transport is Transport.USB and chip.stream:
        # Sixteen bits at the highest rate are more than the USB link of the chip
        # carries: a fifth of the samples is lost. Eight bits arrive whole.
        modes += [
            DeliveryMode(
                delivery=Delivery.STREAM,
                sample_format=sample_format,
                sample_rate=_rates(*rates),
                widest_span_hz=rates[-1],
                continuous_capture=True,
                complete=True,
                full_scale=full_scale,
            )
            for sample_format, rates, full_scale in (
                (SampleFormat.CS16, S3_STREAM_SPS[:-1], S3_STREAM_FULL_SCALE),
                (SampleFormat.CS8, S3_STREAM_SPS[-1:], None),
            )
        ]
    return tuple(modes)


def _listed(rates: tuple[float, ...]) -> str:
    """As in "4, 8 and 10 MS/s"."""
    last = f"{rates[-1]:g} MS/s"
    return ", ".join(f"{rate:g}" for rate in rates[:-1]) + f" and {last}" if rates[1:] else last


def _limits(chip: Chip, modes: tuple[DeliveryMode, ...]) -> tuple[str, ...]:
    said = ["Receives only round the bands of its own chip. It is not a general receiver."]
    if any(m.delivery is Delivery.SPECTRUM and m.continuous_capture for m in modes):
        said.append("Listens without a break and analyses a few percent of what it hears.")
    if chip.folds:
        said.append(f"At {_listed(chip.folds)} signals from outside the band appear inside it.")
    if chip.may_fold:
        said.append(
            f"At {_listed(chip.may_fold)} signals from outside the band may appear inside it."
            " Nobody has measured that."
        )
    return (
        *said,
        "A burst or a snapshot is a single moment, and nothing is heard between two.",
        "Gain is an index and not a number of decibels.",
        "It has no command to transmit. Its makers say that the chip still can, for a moment,"
        " when it calibrates itself.",
    )


def _frequency(received: tuple[tuple[int, int], ...]) -> tuple[FrequencyRange, ...]:
    measured = tuple(
        FrequencyRange(low_hz=low * _MHZ, high_hz=high * _MHZ) for low, high in received
    )
    return (
        *measured,
        FrequencyRange(low_hz=100 * _MHZ, high_hz=6_000 * _MHZ, verified=False),
    )


def ordinary(
    chip: Chip,
    transport: Transport,
    device_id: str,
    reported_at: dt.datetime,
    board: Board | None = None,
    firmware: str = "",
) -> DeviceCapabilities:
    """What a chip offers with the ordinary firmware on one kind of connection: what its
    board says, or what boards usually say."""
    if transport is not Transport.SERIAL and not (chip.native_usb and transport is Transport.USB):
        raise ValueError(f"{chip.name} has no such connection")
    board = board or usual(chip, transport)
    modes = _modes(chip, transport, board)
    return DeviceCapabilities(
        device_id=device_id,
        reported_at=reported_at,
        transport=transport,
        chip=chip.name,
        firmware=firmware,
        operations=(
            Operation.CAPTURE,
            Operation.SET_FREQUENCY,
            Operation.SET_SAMPLE_RATE,
            Operation.SET_GAIN,
        ),
        modes=modes,
        frequency=_frequency(chip.received),
        tuning_step_hz=chip.step_hz,
        gain=GainRange(
            unit=GainUnit.INDEX,
            values=tuple(float(index) for index in board.gains),
            automatic=True,
        ),
        lock_report=LockReport.UNKNOWN,
        # The board takes no setting while it captures. So whatever it delivers was heard
        # with one setting from its beginning to its end.
        retune_boundary=RetuneBoundary.EXACT,
        limitations=_limits(chip, modes),
    )


def s31_stream(
    transport: Transport, device_id: str, reported_at: dt.datetime
) -> DeviceCapabilities:
    """What the experimental streaming firmware of the S31 offers."""
    rates: tuple[float, ...]
    if transport is Transport.USB:
        rates = (4.0, 8.0, 16.0, 20.0)
    elif transport is Transport.NETWORK:
        rates = (4.0, 8.0, 16.0, 20.0, 40.0)
    else:
        raise ValueError("the streaming firmware has no such connection")
    return DeviceCapabilities(
        device_id=device_id,
        reported_at=reported_at,
        transport=transport,
        chip="ESP32-S31",
        operations=(
            Operation.CAPTURE,
            Operation.SET_FREQUENCY,
            Operation.SET_SAMPLE_RATE,
            Operation.SET_GAIN,
        ),
        modes=(
            DeliveryMode(
                delivery=Delivery.STREAM,
                sample_format=SampleFormat.CS8,
                sample_rate=_rates(*(rate * _MHZ for rate in rates)),
                widest_span_hz=int(rates[-1]) * _MHZ,
                continuous_capture=True,
                complete=True,
                experimental=True,
            ),
        ),
        frequency=(FrequencyRange(low_hz=2_150 * _MHZ, high_hz=2_800 * _MHZ),),
        tuning_step_hz=_MHZ,
        gain=GainRange(
            unit=GainUnit.INDEX,
            values=tuple(float(i) for i in range(CHIPS["ESP32-S31"].gain_max + 1)),
            automatic=True,
        ),
        lock_report=LockReport.UNKNOWN,
        # Every change starts a new count of samples, and each packet names its count.
        retune_boundary=RetuneBoundary.EXACT,
        limitations=(
            "Experimental: its authors say that the signal quality still needs work.",
            "At 4 and 8 MS/s signals from outside the band appear inside it.",
            "Gain is an index and not a number of decibels.",
            *(
                ("Anyone on its network can control it. Use a network you trust.",)
                if transport is Transport.NETWORK
                else ()
            ),
        ),
    )
