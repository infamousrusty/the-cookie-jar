"""Times in the database: whole microseconds since 1970, UTC."""

from __future__ import annotations

import datetime as dt
import time
from typing import Final

SECOND: Final = 1_000_000
MINUTE: Final = 60 * SECOND
HOUR: Final = 60 * MINUTE
DAY: Final = 24 * HOUR
_EPOCH: Final = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def now_us() -> int:
    return time.time_ns() // 1_000


def as_us(value: dt.datetime) -> int:
    return (value - _EPOCH) // dt.timedelta(microseconds=1)


def as_us_or_none(value: dt.datetime | None) -> int | None:
    return None if value is None else as_us(value)


def as_time(value: int) -> dt.datetime:
    return _EPOCH + dt.timedelta(microseconds=value)


def as_time_or_none(value: int | None) -> dt.datetime | None:
    return None if value is None else as_time(value)
