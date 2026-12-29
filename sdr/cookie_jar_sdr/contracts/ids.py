"""Identifiers of the SDR platform (contract v1).

Every id is a prefix that names the kind, then 26 Crockford base32 characters. A
device id has the format of the device platform (``d_``), so a radio can appear
in the app's lists later without a new id.

Two bodies are used:

* **random**, 128 bits from :mod:`secrets`, for things that stay (nodes, devices,
  profiles, bookmarks, users, tokens);
* **time-ordered** (ULID), for things that happen (sign-ins, sessions, leases, jobs,
  events, results, recordings, audit rows). They sort by time, which also makes
  them good database keys.

An id is a name and never a proof of a right.
"""

from __future__ import annotations

import secrets
import threading
import time
from enum import StrEnum
from typing import Final

from .base import whole

_ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RANDOM_BITS: Final = 80
#: The first character of 128 bits in 26 characters holds three bits only.
BODY: Final = f"[0-7][{_ALPHABET}]{{25}}"


class IdKind(StrEnum):
    """What an id names. The value is its prefix."""

    NODE = "n_"
    DEVICE = "d_"
    SESSION = "s_"
    LEASE = "l_"
    PROFILE = "p_"
    JOB = "j_"
    BOOKMARK = "b_"
    PLAN = "bp_"
    EVENT = "e_"
    DECODER = "dc_"
    RESULT = "dr_"
    RECORDING = "r_"
    AUDIT = "a_"
    USER = "u_"
    TOKEN = "t_"  # nosec B105 - the start of an id
    SIGN_IN = "sn_"


_RANDOM_KINDS: Final = frozenset(
    {
        IdKind.NODE,
        IdKind.DEVICE,
        IdKind.PROFILE,
        IdKind.BOOKMARK,
        IdKind.PLAN,
        IdKind.DECODER,
        IdKind.USER,
        IdKind.TOKEN,
    }
)


def pattern(kind: IdKind) -> str:
    """The regular expression of an id of this kind, for the schemas."""
    return whole(kind.value + BODY)


def _encode(value: int) -> str:
    chars = []
    for _ in range(26):
        value, rest = divmod(value, 32)
        chars.append(_ALPHABET[rest])
    return "".join(reversed(chars))


class _Clock:
    """Time-ordered 128-bit values, strictly rising within the process."""

    __slots__ = ("_last", "_lock")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = 0

    def next(self) -> int:
        now = time.time_ns() // 1_000_000
        with self._lock:
            fresh = (now << _RANDOM_BITS) | secrets.randbits(_RANDOM_BITS)
            # A clock that stands still or runs backwards must not break the order.
            self._last = fresh if fresh > self._last else self._last + 1
            return self._last


_clock = _Clock()


def first_id(kind: IdKind, at_ms: int) -> str:
    """The first of all time-ordered ids that can be made at this time, in milliseconds
    since 1970."""
    return kind.value + _encode(max(0, at_ms) << _RANDOM_BITS)


def new_id(kind: IdKind) -> str:
    """Mint an id: random for things that stay, time-ordered for things that happen."""
    value = secrets.randbits(128) if kind in _RANDOM_KINDS else _clock.next()
    return kind.value + _encode(value)
