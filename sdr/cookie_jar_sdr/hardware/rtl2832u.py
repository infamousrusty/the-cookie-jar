"""USB sticks with an RTL2832U and an R820T or R820T2, such as the NESDR SMArt v4.

Sources: librtlsdr 2.0.2 (``librtlsdr.c`` for the gains and the sample rates that
it accepts) and the maker's data for the range of the v4. All of these sticks
answer with the same USB numbers, so the software cannot tell one model from
another and offers nothing that only some of them have, such as a bias tee.
"""

from __future__ import annotations

import datetime as dt
from typing import Final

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
#: Above this rate samples get lost on many machines.
RELIABLE_SPS: Final = 2_400_000

#: Time thrown away after a change of frequency: what waits in the USB transfers
#: and the settling of the tuner. ``sdrctl probe`` measures it on a real stick.
GUARD_S: Final = 0.06


def r820t(device_id: str, reported_at: dt.datetime) -> DeviceCapabilities:
    """What a stick with an R820T or R820T2 tuner offers."""
    return DeviceCapabilities(
        device_id=device_id,
        reported_at=reported_at,
        transport=Transport.USB,
        operations=tuple(Operation),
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
        frequency=(FrequencyRange(low_hz=25_000_000, high_hz=1_750_000_000),),
        gain=GainRange(unit=GainUnit.DB, values=R820T_GAINS, automatic=True),
        # The chip has 14 bits for it, which is more than any crystal needs.
        correction=CorrectionRange(low_ppm=-200, high_ppm=200, step_ppm=1),
        lock_report=LockReport.UNKNOWN,
        retune_boundary=RetuneBoundary.GUARD_TIME,
        retune_guard_s=GUARD_S,
        limitations=(
            "Hears 2.4 MHz at once. Up to 3.2 MHz is possible, and samples may be lost.",
            "Does not say when its tuner fails to hold a frequency.",
        ),
    )
