"""What the programs print, turned into something that a record can hold.

All of it can be made up by a stranger with a transmitter. So a number is taken only if it is
one and lies where it can lie, and a word only if nothing is in it but letters, digits and a
few signs.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any, Final

from ..contracts.activity import FieldValue

_STRANGE: Final = re.compile(r"[^A-Za-z0-9._+/:-]+")
_LONGEST_WORD: Final = 40

Said = Mapping[str, Any]


def entry(line: str | bytes) -> Said | None:
    """A line that is a JSON object, or ``None``."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def word(value: object, longest: int = _LONGEST_WORD) -> str:
    """One word. Whatever cannot stand in it becomes a low line."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return ""
    return _STRANGE.sub("_", str(value)[:200]).strip("_")[:longest]


def number(value: object, low: float, high: float, digits: int = 1) -> float | None:
    """A number from here to there, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        exact = float(value)
    except OverflowError:
        return None
    if not math.isfinite(exact) or not low <= exact <= high:
        return None
    return round(exact, digits)


def level(value: object) -> float | None:
    return number(value, -200, 20)


def given(**fields: FieldValue | None) -> dict[str, FieldValue]:
    """The fields that there is something to say about."""
    return {name: value for name, value in fields.items() if value not in (None, "")}


def place(latitude: object, longitude: object) -> dict[str, FieldValue]:
    """Where something is, if both are there and are a place on the earth."""
    north, east = number(latitude, -90, 90, 5), number(longitude, -180, 180, 5)
    if north is None or east is None or (north, east) == (0, 0):
        return {}
    return {"latitude": north, "longitude": east}
