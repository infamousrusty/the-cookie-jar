"""Keep the link to one Biscuit: what the operator wants, and getting back to it.

The operator says which Biscuit to be connected to, with a connect, a disconnect
or a release. A link that ends without being asked to is restored to that
Biscuit, with longer and longer pauses while it cannot be. Nothing else is
restored: a scan or an attack that was running is not started again, because
only a command starts one.

This module decides when to connect. How to connect is the runner's business,
which hands in ``connect`` and is told about every change of state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from pathlib import Path

from .ble_transport import BluetoothError
from .commands import looks_like_ble_address
from .files import write_json_atomic
from .loops import being_cancelled

log = logging.getLogger("biscuit_bridge.link")

# Seconds before an attempt to restore the link: doubled each time, up to the maximum.
FIRST_PAUSE = 1.0
LONGEST_PAUSE = 60.0
_DOUBLINGS = 6  # 1, 2, 4 … 60
# Each pause is shortened by up to this part of it, so that two apps that lost
# the same Biscuit do not go on asking for it at the same moments.
JITTER = 0.25
# A link that held this long was sound: the next loss starts with a short pause
# again. One that ends sooner goes on with the longer ones.
SOUND_AFTER = 60.0
# How long a release leaves the Biscuit to somebody else.
RELEASE_SECONDS = 600.0


class LinkState(StrEnum):
    """What the link to the Biscuit is doing; also the payload on MQTT."""

    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    RELEASED = "released"


class RememberedLink:
    """The address the operator last asked to be connected to, kept over a restart."""

    def __init__(self, path: str) -> None:
        self._path = Path(path) if path else None

    def load(self) -> str:
        """The address, or "" when there is none or the file cannot be used."""
        if self._path is None:
            return ""
        try:
            address = json.loads(self._path.read_text(encoding="utf-8"))["address"]
        except FileNotFoundError:
            return ""
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("%s cannot be read (%s); not connecting by itself", self._path, exc)
            return ""
        if not isinstance(address, str) or (address and not looks_like_ble_address(address)):
            log.warning("%s holds no device address; not connecting by itself", self._path)
            return ""
        return address

    def save(self, address: str) -> None:
        if self._path is None:
            return
        try:
            write_json_atomic(self._path, {"address": address})
        except OSError as exc:
            # The link works all the same; it is only not remembered.
            log.warning("%s cannot be written (%s)", self._path, exc)


class LinkKeeper:
    """The link the operator wants, and the attempts to have it."""

    def __init__(
        self,
        connect: Callable[[str], Awaitable[None]],
        changed: Callable[[], None],
        *,
        remembered: RememberedLink,
        restore: bool = True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        chance: Callable[[], float] = random.random,
    ) -> None:
        self._connect = connect
        self._changed = changed
        self._remembered = remembered
        self._restore = restore  # the operator's setting: restore a lost link at all
        self._clock = clock
        self._sleep = sleep
        self._chance = chance
        self.state = LinkState.DISCONNECTED
        # The Biscuit the link is, or should be, to; "" when none is wanted.
        self.address = ""
        self._connected_at = -SOUND_AFTER
        self._fresh = False  # the next attempt is the first since the start
        self._released_until = 0.0
        self._attempts = 0  # since the link was last sound
        # Set while there is a link to restore; what `run` waits for.
        self._wanted = asyncio.Event()
        self._restoring: asyncio.Task[None] | None = None

    @property
    def released_for(self) -> float:
        """How many seconds the Biscuit is still left to somebody else."""
        if self.state is not LinkState.RELEASED:
            return 0.0
        return max(0.0, self._released_until - self._clock())

    # -- what happens to the link ---------------------------------------------

    def start(self, address: str | None = None) -> None:
        """Go for ``address``, or for the Biscuit of the last run when restoring is on."""
        self.address = address or (self._remembered.load() if self._restore else "")
        if self.address:
            self._fresh = True
            self._enter(LinkState.RECONNECTING)
            self._wanted.set()

    def up(self, address: str) -> None:
        """The link to ``address`` stands."""
        self.address = address
        self._connected_at = self._clock()
        self._wanted.clear()
        self._remembered.save(address if self._restore else "")
        self._enter(LinkState.CONNECTED)

    def lost(self) -> None:
        """The link has ended, and nobody here ended it."""
        if self._clock() - self._connected_at >= SOUND_AFTER:
            self._attempts = 0
        if not self._restore:
            log.warning("the link to the Biscuit was lost")
            self.address = ""
            self._enter(LinkState.DISCONNECTED)
            return
        log.warning("the link to the Biscuit was lost; restoring it")
        self._enter(LinkState.RECONNECTING)
        self._wanted.set()

    async def leave(self) -> None:
        """The operator wants no link, or one to another Biscuit: stop trying."""
        await self.close()
        self._attempts = 0
        self.address = ""
        self._remembered.save("")
        self._enter(LinkState.DISCONNECTED)

    async def release(self, address: str) -> None:
        """Leave the Biscuit to somebody else for a while, then take it back."""
        await self.close()
        self._attempts = 0
        self.address = address
        self._released_until = self._clock() + RELEASE_SECONDS
        self._enter(LinkState.RELEASED)
        self._wanted.set()

    async def close(self) -> None:
        """End an attempt that is going on, and wait until it has let go."""
        self._wanted.clear()
        attempt = self._restoring
        if attempt is not None:
            attempt.cancel()
            await asyncio.wait({attempt})

    def _enter(self, state: LinkState) -> None:
        self.state = state
        self._changed()

    # -- restoring it ----------------------------------------------------------

    async def run(self) -> None:
        """Restore the link whenever that is wanted. Runs for as long as the bridge."""
        while True:
            await self._wanted.wait()
            self._restoring = asyncio.create_task(self._restore_link())
            try:
                await self._restoring
            except asyncio.CancelledError:
                if being_cancelled():
                    raise
                # Only the attempt was: the operator wants something else now.
            finally:
                self._restoring = None

    async def _restore_link(self) -> None:
        failing = ""  # the cause last logged
        if self.state is LinkState.RELEASED:
            pause = self.released_for
        elif self._fresh:
            pause = 0.0
        else:
            pause = self._next_pause()
        self._fresh = False
        while True:
            await self._sleep(pause)
            if self.state is LinkState.RELEASED:
                self._enter(LinkState.RECONNECTING)
            try:
                await self._connect(self.address)
            except BluetoothError as exc:
                cause = exc.code
                if cause != failing:
                    log.warning(
                        "the Biscuit cannot be reached (%s); trying again at least every %d s, "
                        "and logging again only if the cause changes",
                        exc,
                        LONGEST_PAUSE,
                    )
                failing = cause
            else:
                log.info("the link to the Biscuit is restored")
                return
            pause = self._next_pause()

    def _next_pause(self) -> float:
        pause = min(FIRST_PAUSE * 2.0 ** min(self._attempts, _DOUBLINGS), LONGEST_PAUSE)
        self._attempts += 1
        return float(pause * (1.0 - JITTER * self._chance()))
