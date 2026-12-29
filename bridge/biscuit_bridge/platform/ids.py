"""Stable identifier contracts for the recon platform (contract v1).

Two identifier kinds are frozen here for the life of the v1 contracts:

* **Device id** — ``d_`` followed by 26 Crockford base32 characters encoding
  128 bits of entropy from :mod:`secrets`. Used by the registry, sessions,
  dispatcher, MQTT subtree, the browser API and the receiver.
* **ULID** — a 26-character Crockford base32 value, lexicographically
  sortable and monotonic within a process. Used for ``event_id`` and
  ``batch_id``.

The module is pure: no I/O and no logging. Time is read only to mint a ULID,
never to decode one.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
import time

# Crockford base32, excluding I, L, O and U to avoid transcription ambiguity.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_DECODE = {c: i for i, c in enumerate(_ALPHABET)}

DEVICE_ID_PREFIX = "d_"
_DEVICE_ID_BODY = f"[{_ALPHABET}]{{26}}"
DEVICE_ID_RE = re.compile(rf"{re.escape(DEVICE_ID_PREFIX)}{_DEVICE_ID_BODY}")
ULID_RE = re.compile(rf"[{_ALPHABET}]{{26}}")

_TIME_BITS = 48
_RANDOM_BITS = 80
_ULID_BITS = _TIME_BITS + _RANDOM_BITS  # 128


def _encode(value: int, length: int) -> str:
    """Encode ``value`` as ``length`` Crockford base32 characters, big-endian."""
    chars = []
    for _ in range(length):
        value, rem = divmod(value, 32)
        chars.append(_ALPHABET[rem])
    if value:  # pragma: no cover - guarded by caller bit-widths
        raise ValueError("value too large for the requested length")
    return "".join(reversed(chars))


def new_device_id() -> str:
    """Mint a new device id with 128 bits of cryptographic randomness."""
    return DEVICE_ID_PREFIX + _encode(secrets.randbits(128), 26)


def is_device_id(value: str) -> bool:
    """True if ``value`` is a well-formed device id."""
    return isinstance(value, str) and DEVICE_ID_RE.fullmatch(value) is not None


class _UlidFactory:
    """Monotonic ULID source: strictly increasing within a millisecond."""

    __slots__ = ("_last_ms", "_last_rand", "_lock")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_ms = -1
        self._last_rand = 0

    def new(self) -> str:
        now_ms = int(time.time() * 1000)
        with self._lock:
            if now_ms > self._last_ms:
                self._last_ms = now_ms
                self._last_rand = secrets.randbits(_RANDOM_BITS)
            else:
                # Same or backward clock: keep time monotonic and step randomness.
                self._last_rand += 1
                if self._last_rand >= (1 << _RANDOM_BITS):  # pragma: no cover
                    # Randomness overflow within a tick: advance the timestamp.
                    self._last_ms += 1
                    self._last_rand = secrets.randbits(_RANDOM_BITS)
                now_ms = self._last_ms
            value = (now_ms << _RANDOM_BITS) | self._last_rand
        return _encode(value, 26)


# One factory per process; forked children reseed lazily on first use.
_factory = _UlidFactory()
_factory_pid = os.getpid()
_factory_lock = threading.Lock()


def new_ulid() -> str:
    """Mint a monotonic ULID unique within this process."""
    global _factory, _factory_pid
    pid = os.getpid()
    if pid != _factory_pid:  # pragma: no cover - fork reseed, not unit-testable
        with _factory_lock:
            if pid != _factory_pid:
                _factory = _UlidFactory()
                _factory_pid = pid
    return _factory.new()


def is_ulid(value: str) -> bool:
    """True if ``value`` is a well-formed ULID."""
    return isinstance(value, str) and ULID_RE.fullmatch(value) is not None


def ulid_timestamp_ms(value: str) -> int:
    """Return the millisecond timestamp encoded in a ULID.

    Raises :class:`ValueError` if ``value`` is not a ULID.
    """
    if not is_ulid(value):
        raise ValueError("not a ULID")
    acc = 0
    for ch in value:
        acc = acc * 32 + _DECODE[ch]
    return acc >> _RANDOM_BITS
