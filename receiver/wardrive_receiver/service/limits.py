"""In-memory request limits for the ingest listener.

Neither limiter performs I/O; both are driven from the event loop and take the
clock as an argument so their behaviour is testable without sleeping.
"""

from __future__ import annotations

import ipaddress
import math
from collections import OrderedDict, deque


def peer_key(address: str | None) -> str:
    """Reduce a client address to the unit that failures are counted against.

    An IPv6 client usually controls a whole /64, so counting single addresses
    would let it rotate through 2**64 keys. IPv4 is counted per address.
    Anything unparseable shares one bucket rather than escaping the limit.
    """
    if not address:
        return "unknown"
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "unknown"
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


class FailureThrottle:
    """Lock a peer out after repeated authentication failures.

    A peer over the limit is refused before its credential is looked at, so a
    correct token does not get through either: the throttle blocks, it does not
    merely change the error code (review finding S6). The map of peers is
    bounded; when it is full the peer that failed longest ago is forgotten.
    """

    def __init__(self, *, limit: int = 20, window: float = 60.0, max_peers: int = 256) -> None:
        self._limit = limit
        self._window = window
        self._max_peers = max_peers
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune(self, peer: str, now: float) -> deque[float] | None:
        failures = self._failures.get(peer)
        if failures is None:
            return None
        cutoff = now - self._window
        while failures and failures[0] <= cutoff:
            failures.popleft()
        if not failures:
            del self._failures[peer]
            return None
        return failures

    def retry_after(self, peer: str, now: float) -> int | None:
        """Seconds until the peer may try again, or ``None`` if it is not blocked."""
        failures = self._prune(peer, now)
        if failures is None or len(failures) < self._limit:
            return None
        return max(1, math.ceil(self._window - (now - failures[0])))

    def record_failure(self, peer: str, now: float) -> bool:
        """Count one failure. Return True when this one puts the peer over the limit."""
        failures = self._prune(peer, now)
        if failures is None:
            if len(self._failures) >= self._max_peers:
                self._failures.popitem(last=False)
            failures = deque()
            self._failures[peer] = failures
        failures.append(now)
        self._failures.move_to_end(peer)
        return len(failures) == self._limit

    def __len__(self) -> int:
        return len(self._failures)


class WindowLimiter:
    """A sliding-window ceiling on events, for the receiver as a whole."""

    def __init__(self, *, limit: int, window: float = 60.0) -> None:
        self._limit = limit
        self._window = window
        self._events: deque[float] = deque()

    def consume(self, now: float) -> int | None:
        """Take one slot. Return seconds to wait when the window is full."""
        cutoff = now - self._window
        while self._events and self._events[0] <= cutoff:
            self._events.popleft()
        if len(self._events) >= self._limit:
            return max(1, math.ceil(self._window - (now - self._events[0])))
        self._events.append(now)
        return None
