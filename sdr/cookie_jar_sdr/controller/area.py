"""What is in the area that somebody has set for a decoder, and what is not."""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Callable
from typing import Final

from ..contracts import Area, DecoderResult

_EARTH_KM: Final = 6_371.0
#: A ship says its name every six minutes, and not where it is with that. So long it still
#: counts as where it was.
_STILL_THERE_S: Final = 600.0
_MOST_KNOWN: Final = 20_000


def distance_km(area: Area, latitude: float, longitude: float) -> float:
    """From the middle of the area to this place, along the ground."""
    here, there = math.radians(area.latitude), math.radians(latitude)
    east = math.radians(longitude - area.longitude)
    half = (
        math.sin((there - here) / 2) ** 2
        + math.cos(here) * math.cos(there) * math.sin(east / 2) ** 2
    )
    return 2 * _EARTH_KM * math.asin(math.sqrt(min(1.0, half)))


class Fence:
    """The area of one decoder, and who was seen in it."""

    def __init__(self, area: Area, clock: Callable[[], float]) -> None:
        self._area = area
        self._clock = clock
        self._inside: OrderedDict[tuple[str, str], float] = OrderedDict()

    def lets_through(self, result: DecoderResult) -> bool:
        """Whether it is about something in the area. What has never said where it is, is not."""
        who, moment = (result.subject_kind, result.subject), self._clock()
        north, east = result.fields.get("latitude"), result.fields.get("longitude")
        if not isinstance(north, int | float) or not isinstance(east, int | float):
            seen = self._inside.get(who)
            return seen is not None and moment - seen <= _STILL_THERE_S
        if distance_km(self._area, north, east) > self._area.radius_km:
            self._inside.pop(who, None)
            return False
        self._inside[who] = moment
        self._inside.move_to_end(who)
        while len(self._inside) > _MOST_KNOWN:
            self._inside.popitem(last=False)
        return True
