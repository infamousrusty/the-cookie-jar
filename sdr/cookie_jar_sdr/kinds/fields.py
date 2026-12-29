"""What each field of a result can hold.

The readers of the decoders look at this too, but they run where the programs do. Whoever
takes a program over may speak for its reader, so the controller believes neither.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Final

from ..contracts.activity import FieldValue

Look = Callable[[FieldValue], bool]

#: What a device can be, for `device_class`. A reader gives one of these, or none.
SORTS: Final = (
    *("tyre_sensor", "doorbell", "smoke_alarm", "leak_sensor", "car_key", "gate_remote"),
    *("blind_remote", "alarm_sensor", "key_fob", "tank_sensor", "meter", "heating"),
    *("food_thermometer", "climate_sensor", "switch", "remote"),
)


def _number(low: float, high: float) -> Look:
    def fits(value: FieldValue) -> bool:
        return (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and math.isfinite(value)
            and low <= value <= high
        )

    return fits


def _word(longest: int, signs: str = r"A-Za-z0-9._+/:\-") -> Look:
    """Letters, digits and a few signs, and no blank: nobody writes a sentence with that."""
    pattern = re.compile(f"[{signs}]{{1,{longest}}}")

    def fits(value: FieldValue) -> bool:
        return isinstance(value, str) and pattern.fullmatch(value) is not None

    return fits


def _one_of(*words: str) -> Look:
    return lambda value: isinstance(value, str) and value in words


def _yes_or_no(value: FieldValue) -> bool:
    return isinstance(value, bool)


_LOOKS: Final[dict[str, Look]] = {
    "model": _word(40),
    "device_class": _one_of(*SORTS),
    "modulation": _one_of("ASK", "FSK", "LoRa"),
    "channel": _word(8),
    "battery_ok": _yes_or_no,
    "temperature_c": _number(-90, 100),
    "humidity_percent": _number(0, 100),
    "pressure_hpa": _number(500, 1_200),
    "wind_m_s": _number(0, 150),
    "gust_m_s": _number(0, 150),
    "wind_from_deg": _number(0, 360),
    "rain_mm": _number(0, 1e6),
    "rain_mm_h": _number(0, 10_000),
    "light_lux": _number(0, 1e6),
    "uv_index": _number(0, 50),
    "moisture_percent": _number(0, 100),
    "co2_ppm": _number(0, 1e6),
    "pm2_5_ug_m3": _number(0, 1e5),
    "pm10_ug_m3": _number(0, 1e5),
    "lightning_km": _number(0, 1_000),
    "lightning_strikes": _number(0, 1e9),
    "latitude": _number(-90, 90),
    "longitude": _number(-180, 180),
    "speed_kn": _number(0, 5_000),
    "course_deg": _number(0, 360),
    "heading_deg": _number(0, 360),
    "altitude_ft": _number(-2_000, 200_000),
    "climb_ft_min": _number(-50_000, 50_000),
    "call_sign": _word(8),
    "category": _word(4),
    "squawk": _word(4, "0-7"),
    "on_ground": _yes_or_no,
    "name": _word(40),
    "ship_type": _word(40),
    "status": _word(40),
    "length_m": _number(1, 1_022),
    "width_m": _number(1, 126),
    "draught_m": _number(0.1, 30),
    "sort": _one_of("position", "object", "weather", "message", "status", "telemetry", "other"),
    "symbol": _word(20, r"a-z\-"),
    "label": _word(4),
    "block": _word(2),
    "spreading_factor": _number(5, 12),
    "bandwidth_hz": _number(7_000, 500_000),
}

#: How that is called which keeps its name: the address of an aircraft, the number of a ship,
#: the call sign of an amateur.
_NAMES: Final = {
    ("adsb", "aircraft"): re.compile("[0-9A-Fa-f]{6}"),
    ("ais", "ship"): re.compile("[0-9]{9}"),
    ("ais", "station"): re.compile("[0-9]{9}"),
    ("aprs", "station"): re.compile("[A-Z0-9]{1,6}(-[0-9]{1,2})?"),
}


def can_be(field: str, value: FieldValue) -> bool:
    """Whether a field with this name can say this."""
    look = _LOOKS.get(field)
    return look is not None and look(value)


def is_a_name(kind: str, subject_kind: str, subject: str) -> bool:
    """Whether something of this sort can be called this."""
    pattern = _NAMES.get((kind, subject_kind))
    return pattern is not None and pattern.fullmatch(subject) is not None
