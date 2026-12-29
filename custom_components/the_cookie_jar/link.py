"""Keep the link to one Biscuit, and when to try for it (ADR-0038).

The integration connects by itself: once the Biscuit is heard after a start, and
again after a link that ended without being asked to. Only the link is restored. A
scan or an attack that was running is not started again: only a command starts one.

A Biscuit accepts one connection at a time, so whoever connects first locks the
others out: the phone app, and the app's own Bluetooth on the same machine. The
rules leave them room:

* A Biscuit that is connected to something is silent. So there is an attempt when it
  has been heard since the last one, and is still heard ``SETTLE_SECONDS`` later.
  Whoever else wants it back has it by then.
* An attempt that fails is followed by a pause, doubled each time.
* ``hold_off`` leaves it alone for a while, unless a command is sent to it. It is taken
  back sooner if it was silent, so that somebody has had it, and is then heard again.
  Until there is a link it is ``pending``.

Home Assistant can call an integration when a device is heard. In the oldest release
that is supported it does not when the device says the same as before, and a Biscuit
always says the same. (Newer ones have ``async_register_advertisement_callback``,
which does.) When it was last heard is up to date all the same, so that is looked at
every ``CHECK_SECONDS`` while there is no link.

This module decides when to connect. How to do that is the connection's business.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .core.pauses import LONGEST_PAUSE, SOUND_AFTER, pause_before

_LOGGER = logging.getLogger(__name__)

CHECK_SECONDS = 2.0
SETTLE_SECONDS = 3.0
# One that was silent for longer than this has perhaps been connected to something.
_SILENCE = 10.0
# How long a Biscuit has to be out of reach before the log says so: after a start,
# the adapters and proxies need a while to hear it.
SAY_AFTER = 30.0
# A released Biscuit that is silent for this long has been taken, and one that is then
# heard for this long is back. An adapter that misses it for a moment tells neither.
TAKEN_AFTER = 30.0
BACK_AFTER = 10.0

type StartTask = Callable[[Coroutine[Any, Any, None]], asyncio.Task[None]]


class Unreachable(RuntimeError):
    """No scanner that can open a connection hears the Biscuit."""

    code = "not_seen"
    # Whether that is something to put right, and not only a Biscuit that is away.
    misconfigured = False


class LinkKeeper:
    """The attempts to have the link, for as long as it is started."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        connect: Callable[[], Awaitable[None]],
        why_unreachable: Callable[[], Unreachable | None],
        changed: Callable[[], None],
    ) -> None:
        self._hass = hass
        self._address = address
        self._connect = connect
        self._why_unreachable = why_unreachable
        self._changed = changed  # told when the reason why it cannot be tried is another
        self._task: asyncio.Task[None] | None = None
        self._attempt: asyncio.Task[None] | None = None
        self._down = asyncio.Event()  # there is no link
        self._down.set()
        self._up_at = 0.0
        self._since = time.monotonic()  # only what is heard after this counts
        self._again: float | None = None  # since when it has been heard after that
        self._last = 0.0  # and when it was last
        self._listed: float | None = None  # since when Home Assistant has it in its list
        self._not_before = 0.0
        self._attempts = 0  # since the link was last sound
        self._held_off_until = 0.0
        self._held_off_at = 0.0
        self._taken = False  # since then somebody has had it
        self._back_since: float | None = None
        self._pending = False
        self._failing = ""  # the cause last logged
        self._away: tuple[str, float] | None = None  # why it cannot be tried, and since when

    @property
    def held_off_for(self) -> float:
        """How many seconds the Biscuit is still left to somebody else."""
        return max(0.0, self._held_off_until - time.monotonic()) if self._task else 0.0

    @property
    def pending(self) -> bool:
        """Whether it was left to somebody else and is not back yet."""
        return self._pending and self._task is not None

    # -- on and off --------------------------------------------------------------

    @callback
    def start(self, start_task: StartTask) -> None:
        self._task = start_task(self._run(start_task))

    async def stop(self) -> None:
        """End it, and an attempt that is going on: it has let go when this returns."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait({task})

    @callback
    def hold_off(self, seconds: float) -> None:
        """Leave the Biscuit to somebody else for a while.

        An attempt that is going on is called off. It lets go a moment later.
        """
        self._attempts = 0
        self._held_off_at = time.monotonic()
        self._held_off_until = self._held_off_at + seconds
        self._taken, self._back_since = False, None
        self._pending = True
        if self._attempt is not None:
            self._attempt.cancel()

    # -- what happens to the link --------------------------------------------------

    @callback
    def up(self) -> None:
        """There is a link, whoever asked for it."""
        self._up_at = time.monotonic()
        self._held_off_until = 0.0
        self._pending = False
        self._failing, self._away = "", None
        self._down.clear()

    @callback
    def ended(self, *, asked: bool) -> None:
        """The link has ended."""
        if self._down.is_set():
            return
        self._forget_heard()
        if asked or self._since - self._up_at >= SOUND_AFTER:
            self._attempts = 0
        self._pause()
        self._down.set()

    def _forget_heard(self) -> None:
        self._since, self._again, self._listed = time.monotonic(), None, None

    def _pause(self) -> None:
        # Spreads the attempts of several Biscuits; nothing secret comes from it.
        chance = random.random()  # nosec B311
        self._not_before = time.monotonic() + pause_before(self._attempts, chance)
        self._attempts += 1

    # -- restoring it --------------------------------------------------------------

    async def _run(self, start_task: StartTask) -> None:
        while True:
            await self._down.wait()
            if self._is_due():
                await self._try(start_task)
            if self._down.is_set():
                await asyncio.sleep(CHECK_SECONDS)

    def _is_due(self) -> bool:
        now = time.monotonic()
        heard = bluetooth.async_last_service_info(self._hass, self._address, connectable=True)
        if now < self._held_off_until:
            if not self._is_back(now, heard.time if heard else 0.0):
                return False
            self._held_off_until = now
            _LOGGER.info("the released Biscuit %s is back", self._address)
        if now < self._not_before:
            return False
        if heard is None:
            self._again = self._listed = None
            self._say_unreachable(now)
            return False
        if self._away is not None:
            self._away = None
            self._changed()
        if self._listed is None:
            self._listed = now
        if heard.time > self._since:
            if self._again is None or heard.time - self._last > _SILENCE:
                self._again = heard.time
            self._last = heard.time
            if heard.time - self._again >= SETTLE_SECONDS:
                return True
        # It is in the list, though not heard again. Not every adapter tells of an
        # advertisement that says nothing new, so it is tried, but seldom. One that
        # is really silent leaves the list within a few minutes.
        return now - self._listed >= LONGEST_PAUSE

    def _is_back(self, now: float, heard_at: float) -> bool:
        """Whether whoever took the released Biscuit has let go of it."""
        if not self._taken:
            self._taken = now - max(heard_at, self._held_off_at) >= TAKEN_AFTER
            return False
        if now - heard_at > _SILENCE:
            self._back_since = None
            return False
        if self._back_since is None:
            self._back_since = heard_at
        return heard_at - self._back_since >= BACK_AFTER

    async def _try(self, start_task: StartTask) -> None:
        # A task of its own, so that calling the attempt off does not end this one.
        # Nor does a Bluetooth stack that cancels what waits for it.
        attempt = self._attempt = start_task(self._connect())
        try:
            await asyncio.wait({attempt})
        except asyncio.CancelledError:
            attempt.cancel()
            await asyncio.wait({attempt})
            raise
        finally:
            self._attempt = None
        if attempt.cancelled():
            exc = None
        elif (exc := attempt.exception()) is None:
            return
        self._forget_heard()
        self._pause()
        cause = type(exc).__name__
        if exc is not None and cause != self._failing:
            self._failing = cause
            _LOGGER.warning(
                "cannot connect to Biscuit %s (%s: %s); trying again while it is heard, "
                "and logging again only if the cause changes",
                self._address,
                cause,
                exc,
            )

    def _say_unreachable(self, now: float) -> None:
        """Log once why there is nothing to try, when that has lasted for a while."""
        why = self._why_unreachable()
        if why is None:
            return
        if self._away is None or self._away[0] != why.code:
            self._away = (why.code, now)
            self._changed()
        elif now - self._away[1] >= SAY_AFTER and why.code != self._failing:
            self._failing = why.code
            _LOGGER.log(
                logging.WARNING if why.misconfigured else logging.INFO,
                "%s. It is connected to when that changes",
                why,
            )
