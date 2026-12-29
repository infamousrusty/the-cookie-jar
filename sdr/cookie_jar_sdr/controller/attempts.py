"""Slow down whoever tries passwords.

An address that failed ten times waits a quarter of an hour. An account that many
addresses fail at only answers more slowly: it is never closed, or anybody could
shut out the administrator by trying their name.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Final

from ..contracts import ContractError
from ..link.addresses import network_of

WINDOW_S: Final = 900.0
PER_ADDRESS: Final = 10
_FREE_FAILURES: Final = 5
_LONGEST_DELAY_S: Final = 4.0
#: Keys that are remembered. The one that was quiet longest goes first.
_REMEMBERED: Final = 10_000


class _Recent:
    """When something happened, by key, within the window."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._times: OrderedDict[str, deque[float]] = OrderedDict()

    def of(self, key: str) -> deque[float]:
        times = self._times.get(key)
        if times is None:
            return deque()
        while times and times[0] <= self._clock() - WINDOW_S:
            times.popleft()
        if not times:
            del self._times[key]
        return times

    def add(self, key: str) -> None:
        times = self.of(key)
        times.append(self._clock())
        self._times[key] = times
        self._times.move_to_end(key)
        while len(self._times) > _REMEMBERED:
            self._times.popitem(last=False)

    def take_back(self, key: str) -> None:
        times = self.of(key)
        if times:
            times.pop()

    def forget(self, key: str) -> None:
        self._times.pop(key, None)


class Attempts:
    """The failures of the last quarter of an hour, in memory only."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._addresses = _Recent(clock)
        self._accounts = _Recent(clock)

    def begin(self, address: str, account: str) -> float:
        """Count an attempt before it is made, and say how long it must wait.

        Counted before, because many attempts at once would otherwise all be let
        through before the first of them has failed.
        """
        network = network_of(address)
        times = self._addresses.of(network)
        if len(times) >= PER_ADDRESS:
            wait = max(1, round(times[0] + WINDOW_S - self._clock()))
            raise ContractError("too_many_attempts", wait_s=wait)
        self._addresses.add(network)
        self._accounts.add(account)
        over = len(self._accounts.of(account)) - 1 - _FREE_FAILURES
        return min(_LONGEST_DELAY_S, 0.25 * 2**over) if over >= 0 else 0.0

    def not_made(self, address: str, account: str) -> None:
        """Nobody compared a password, so nothing has failed."""
        self._addresses.take_back(network_of(address))
        self._accounts.take_back(account)

    def succeeded(self, address: str, account: str) -> None:
        """The attempt was good, so it does not count."""
        self._addresses.take_back(network_of(address))
        self._accounts.forget(account)
