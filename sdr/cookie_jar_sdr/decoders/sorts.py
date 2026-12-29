"""What sort of device something is, by the description that rtl_433 has of its decoder.

The program knows several hundred devices, each with a line in English that its authors wrote.
Those lines come from the program and not from the air. So this says what a *model* is, and
never whose it is. What fits nothing here stays without a sort, and is not guessed.
"""

from __future__ import annotations

import re
from typing import Final

#: The first that fits counts, so what is narrower comes first.
_SORTS: Final = tuple(
    (sort, re.compile(words, re.IGNORECASE))
    for sort, words in (
        ("tyre_sensor", r"TPMS|Tire Pressure"),
        ("doorbell", r"doorbell"),
        ("smoke_alarm", r"\bsmoke\b"),
        ("leak_sensor", r"^(?!Acurite 592TXR).*\bleak(age)?\b"),
        ("car_key", r"\bcar (key|remote)\b|\bHonda Keyfob\b"),
        ("gate_remote", r"\b(garage|gates?)\b|Chamberlain / LiftMaster|Security\+"),
        ("blind_remote", r"\b(shutter|blinds?|curtain|awning)\b|Somfy (RTS|io)"),
        (
            "alarm_sensor",
            r"\b(security|alarm)\b|\bPIR\b|motion sensor|contact sensor|window|powercode",
        ),
        ("key_fob", r"key(fob|less)|KeeLoq|\bAkhan\b"),
        ("tank_sensor", r"\boil\b|ultrasonic|\btank\b|Watchman"),
        (
            "meter",
            r"\b(?<!Dr\.)(meters?|energy|power (cost|meter)|heat cost|ERT|Wireless M-Bus)\b"
            r"|Consumption Message|current (sensor|monitor)|emonTx|Efergy",
        ),
        ("heating", r"\b(heating|FHT)\b"),
        ("food_thermometer", r"\b(BBQ|meat|grill)\b"),
        (
            "climate_sensor",
            r"weather|\b(rain|wind|temp|thermo\w*|temperature|hygro\w*|humidity|T/H|lightning)\b"
            r"|rainfall|anemometer|moisture|leaf wetness|air quality",
        ),
        ("switch", r"\b(switch|socket|light(s|ing)?|fan)\b|LightwaveRF|\bNexa\b"),
        ("remote", r"\bremotes?\b"),
    )
)
SORTS: Final = tuple(sort for sort, _ in _SORTS)


def sort_of(description: object) -> str:
    """One of :data:`SORTS`, or nothing."""
    if not isinstance(description, str):
        return ""
    return next((sort for sort, words in _SORTS if words.search(description)), "")
