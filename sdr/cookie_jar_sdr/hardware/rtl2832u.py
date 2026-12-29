"""USB sticks with an RTL2832U, such as the NESDR SMArt v4 with its R820T2 tuner.

Sources: librtlsdr 2.0.3 (``librtlsdr.c`` for the USB numbers, the gains and the
sample rates that it accepts), its documentation for the ranges of the other tuners,
and the maker's data for the range of the v4. All of these sticks answer with the same
USB numbers, and the name that some of them give can be written into them by anybody.
So the software cannot be sure of a model, and offers nothing that only some of them
have, such as a bias tee.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from typing import Final, NamedTuple

from ..contracts.capabilities import (
    CorrectionRange,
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

#: Decibels, as librtlsdr lists them for this tuner.
R820T_GAINS: Final = (
    *(0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7),
    *(16.6, 19.7, 20.7, 22.9, 25.4, 28.0, 29.7, 32.8, 33.8, 36.4),
    *(37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6),
)
#: Those of them that can be had by asking for whole decibels, as the SoapySDR module
#: does. The library takes the first step that is not below what was asked for.
WHOLE_GAINS: Final = tuple(
    step for below, step in itertools.pairwise((-1.0, *R820T_GAINS)) if math.floor(step) > below
)
#: The USB numbers of every stick that librtlsdr opens.
USB_IDS: Final = frozenset(
    f"{maker}:{product}"
    for maker, products in (
        ("0bda", "2832 2838"),
        ("0413", "6680 6f0f"),
        ("0458", "707f"),
        ("0ccd", "00a9 00b3 00b4 00b5 00b7 00b8 00b9 00c0 00c6 00d3 00d7 00e0"),
        ("1554", "5020"),
        ("15f4", "0131 0133"),
        ("185b", "0620 0650 0680"),
        ("1b80", "d393 d394 d395 d397 d398 d39d d3a4 d3a8 d3af d3b0"),
        ("1d19", "1101 1102 1103 1104"),
        ("1f4d", "a803 b803 c803 d286 d803"),
    )
    for product in products.split()
)

#: Above this rate samples get lost on many machines.
RELIABLE_SPS: Final = 2_400_000

#: From this share of numbers at either end of the scale on, the radio is overloaded.
OVERLOAD: Final = 0.001

#: Time thrown away after a change of frequency: what waits in the USB transfers
#: and the settling of the tuner. ``sdrctl probe`` measures it on a real stick.
GUARD_S: Final = 0.06


class Tuner(NamedTuple):
    """A tuner chip, in the way librtlsdr tells it."""

    name: str
    #: In megahertz.
    ranges: tuple[tuple[int, int], ...]
    #: Whether anything is said when it does not hold the frequency.
    says_lock: bool = False


#: By the number that ``rtlsdr_get_tuner_type`` gives. 0 is a stick whose tuner was
#: not recognised.
TUNERS: Final[dict[int, Tuner]] = {
    1: Tuner("E4000", ((52, 1100), (1250, 2200))),
    2: Tuner("FC0012", ((22, 948),)),
    3: Tuner("FC0013", ((22, 1100),)),
    4: Tuner("FC2580", ((146, 308), (438, 924))),
    5: Tuner("R820T", ((25, 1750),), says_lock=True),
    6: Tuner("R828D", ((25, 1750),), says_lock=True),
}


def stick(
    tuner: Tuner, gains: tuple[float, ...], device_id: str, reported_at: dt.datetime
) -> DeviceCapabilities:
    """What a stick with this tuner offers. ``gains`` are those that it lists."""
    adjustable = len(gains) > 1
    limitations = ["Hears 2.4 MHz at once. Up to 3.2 MHz is possible, and samples may be lost."]
    if not tuner.says_lock:
        limitations.append("Does not say when its tuner fails to hold a frequency.")
    return DeviceCapabilities(
        device_id=device_id,
        reported_at=reported_at,
        transport=Transport.USB,
        chip=f"RTL2832U with {tuner.name}",
        operations=tuple(o for o in Operation if adjustable or o is not Operation.SET_GAIN),
        modes=(
            DeliveryMode(
                delivery=Delivery.STREAM,
                sample_format=SampleFormat.CU8,
                sample_rate=(
                    RateRange(low_sps=225_001, high_sps=300_000),
                    RateRange(low_sps=900_001, high_sps=RELIABLE_SPS),
                    RateRange(low_sps=RELIABLE_SPS + 1, high_sps=3_200_000, reliable=False),
                ),
                widest_span_hz=3_200_000,
                continuous_capture=True,
                complete=True,
            ),
        ),
        frequency=tuple(
            FrequencyRange(low_hz=low * 1_000_000, high_hz=high * 1_000_000)
            for low, high in tuner.ranges
        ),
        gain=GainRange(unit=GainUnit.DB, values=gains, automatic=True) if adjustable else None,
        # The chip has 14 bits for it, which is more than any crystal needs.
        correction=CorrectionRange(low_ppm=-200, high_ppm=200, step_ppm=1),
        lock_report=LockReport.REPORTED if tuner.says_lock else LockReport.UNKNOWN,
        retune_boundary=RetuneBoundary.GUARD_TIME,
        retune_guard_s=GUARD_S,
        limitations=tuple(limitations),
    )


def r820t(device_id: str, reported_at: dt.datetime) -> DeviceCapabilities:
    """What a stick with an R820T or R820T2 offers, such as the NESDR SMArt v4."""
    return stick(TUNERS[5], R820T_GAINS, device_id, reported_at)
