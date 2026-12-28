"""Scans that take turns on a Biscuit, for as long as the operator leaves them.

A Biscuit runs one scan at a time (``scans``). When what an operator chose needs
more than one, the app starts them in turn, each for the same number of seconds,
over and over. It does so here and not in the page, so that it goes on when the
page is closed. What is heard goes into the Biscuit's one list, as with any scan.

The rules, for each Biscuit:

* Every command the app sends to it waits for, and holds off, a change of turn
  (``handover``). Then the turns are over, whether it arrived or not: whatever
  the operator did last is what happens, a Stop above all. They go on only after
  a command that the checks refused, which was never to be sent.
* A Stop for a Biscuit behind Home Assistant waits for nothing (``halt``), because
  what is on its way to that Biscuit can take half a minute. The integration carries
  out what it is given in order, so the Stop still comes last. (Under its earlier
  name it does not, and the Stop waits: ``HaDevices.in_order``.) What the operator
  asked for before it and is not on its way yet is not sent any more
  (``objection``).
* A Biscuit takes commands from elsewhere too (Home Assistant's buttons and
  automations, MQTT). When the last thing it was told is not one of these scans,
  somebody wanted something else, and the turns end instead of taking it back.
* A scan that is refused, by the app's checks or by the Biscuit itself, is
  passed over, and said to be missing until it runs; after ``MISSES`` refusals
  in a row the turns end.
* While Home Assistant, or the Biscuit behind it, cannot be reached, the same
  scan is tried again, less and less often, for ``PATIENCE_SECONDS``. A walk out
  of range does not end the turns. On this app's own Bluetooth a lost connection
  does: the turns belong to the link they began on, and the app that restores it
  starts nothing (ADR-0037).
* A restart of Home Assistant ends them: it has forgotten what the Biscuit was
  told, and that may have been a Stop. For the same reason no scan is sent to a
  Home Assistant that cannot be asked first.
* Why turns ended by themselves is kept with what was chosen, until the operator
  has done something else with that Biscuit: they can begin again with one press,
  and with another one when that came to nothing.

Nothing is stored: a restart of the app ends the turns and leaves the Biscuit
with the scan it was running. The scans come from ``scans.turns`` alone, which
holds no attack, and each goes through the same checks as any other command.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol
from weakref import WeakValueDictionary

from .audit import REFUSED, Caller
from .ble_transport import BLUETOOTH_CODES, CONNECT_TIMEOUT
from .ha_devices import (
    APP_OUTDATED,
    BAD_REQUEST,
    CAPTURE_BUSY,
    COMMAND_REFUSED,
    DEVICE_NOT_FOUND,
    INTEGRATION_MISSING,
    INTEGRATION_OUTDATED,
    STOPPED_MEANWHILE,
    UNAUTHORIZED,
    HaDevices,
    HaDevicesError,
    Objection,
)
from .loops import being_cancelled
from .runner import FROM_INTERFACE, INTERNAL_ERROR, LINK_LOST
from .scan_state import ELSEWHERE, NOTHING_TOLD, REJECTED
from .scans import TOPICS, Scan, turns

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .runner import Runner

log = logging.getLogger("biscuit_bridge.scan_rota")

MISSES = 3
RETRY_SECONDS = 10.0
_LONGEST_RETRY_SECONDS = 60.0
# As long as the list remembers a device: after that there is nothing to go on with.
PATIENCE_SECONDS = 1800.0
# A Biscuit answers a command within a tenth of a second. Over a Bluetooth proxy
# and Home Assistant it takes longer until that can be seen here.
_ANSWER_SECONDS = 3.0
# How long it is still said that, and why, the turns ended by themselves: long
# enough to be read by somebody who left them running overnight.
ENDED_FOR_SECONDS = 43200.0
# The runner carries out one command after another. One that takes longer than
# this waits behind something that is stuck.
_LOCAL_TIMEOUT_SECONDS = 20.0

# Why turns ended by themselves, beside the codes of ``ha_devices``.
TAKEN_OVER = "taken_over"
RESTARTED = "restarted"  # what it was told is forgotten, or cannot be known
NOT_TAKEN = "not_taken"  # the Biscuit answered that it does not run the scan
INTERNAL = INTERNAL_ERROR

# The app's own checks, or the integration's, said no to a command.
_CHECKS = frozenset(
    {
        COMMAND_REFUSED,
        BAD_REQUEST,
        CAPTURE_BUSY,
        INTEGRATION_OUTDATED,
        APP_OUTDATED,
        "already_running",
    }
)
_REFUSED = _CHECKS | {NOT_TAKEN, INTERNAL}
# With these a command was not sent, so what the Biscuit is doing has not changed.
_NOT_SENT = _CHECKS | {INTEGRATION_MISSING, DEVICE_NOT_FOUND, UNAUTHORIZED, STOPPED_MEANWHILE}
# With these a scan is refused on this app's own Bluetooth, and so would the next
# one be: the link is gone, or somebody else has used it.
_FOR_GOOD = frozenset({LINK_LOST, "not_connected", TAKEN_OVER})
# How this app's own runner says that it did try to send a command.
_LOCAL_FAILURES = frozenset({INTERNAL, *BLUETOOTH_CODES})


class ScanError(Exception):
    """A scan was not started: a code of ``ha_devices``, and why it was refused."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(f"{code}: {reason}" if reason else code)
        self.code = code
        self.reason = reason


class Line(Protocol):
    """The way to one Biscuit."""

    async def send(self, scan: Scan) -> None:
        """Start a scan. Raises ``ScanError`` when that is not known to have worked."""

    async def told(self) -> str | None:
        """What it was told last (``ScanState.told``); ``None``: not known.

        ``LINK_LOST`` when that was over a link that has ended by itself.

        Raises ``ScanError`` when there is nobody to ask, or who does not know it.
        """


def _is(scan: Scan, told: str) -> bool:
    # An integration from before this app names the key alone.
    return told in (scan.key, f"{scan.key} {scan.args}")


class HomeAssistantLine:
    """A Biscuit that Home Assistant is connected to (ADR-0016)."""

    def __init__(
        self,
        ha: HaDevices,
        device_id: str,
        *,
        user: str | None = None,
        lost: Callable[[HaDevicesError, str], None] = lambda _error, _key: None,
        objection: Objection | None = None,
    ) -> None:
        self._ha = ha
        self._device_id = device_id
        self._user = user  # who chose the scans
        # Told of a scan that failed on the way, and its key: the audit log's part.
        self._lost = lost
        self._objection = objection  # a Stop since the scans were chosen

    async def send(self, scan: Scan) -> None:
        try:
            await self._ha.command(
                self._device_id,
                scan.key,
                args=scan.args,
                user=self._user,
                objection=self._objection,
            )
        except HaDevicesError as err:
            self._lost(err, scan.key)
            raise ScanError(err.code, err.reason) from None

    async def told(self) -> str | None:
        try:
            devices = await self._ha.devices()
        except HaDevicesError as err:
            raise ScanError(err.code, err.reason) from None
        for device in devices:
            if device["device_id"] == self._device_id:
                told: str | None = device["scan_told"]
                return told
        raise ScanError(DEVICE_NOT_FOUND)


class LocalLine:
    """The Biscuit that this app's own Bluetooth is connected to now, over this link only."""

    def __init__(self, runner: Runner, caller: Caller = FROM_INTERFACE) -> None:
        self._runner = runner
        self._caller = caller
        self._connected = bool(runner.connected)
        # The runner makes a new one for each link.
        self._link = runner.scan
        self._began = False

    def _objection(self) -> str:
        """What stands against the next scan at the moment that it is to be written."""
        if self._runner.scan is not self._link:
            if self._runner.doing()["scan_told"] == LINK_LOST:
                return LINK_LOST
            return TAKEN_OVER if self._runner.connected else "not_connected"
        # A Stop over MQTT may have waited before it. The first scan is what the
        # operator has asked for since.
        return TAKEN_OVER if self._began and self._link.told == ELSEWHERE else ""

    async def send(self, scan: Scan) -> None:
        if not self._connected:  # nor to the one that is just being connected to
            code = "not_connected"
            self._runner.note_from_interface(REFUSED, scan.key, self._caller, code)
            raise ScanError(COMMAND_REFUSED, code)
        payload = {"command": "run", "key": scan.key, "args": scan.args}
        try:
            async with asyncio.timeout(_LOCAL_TIMEOUT_SECONDS):
                error = await self._runner.carry_out(
                    payload, self._caller, objection=self._objection
                )
        except TimeoutError:
            raise ScanError(CONNECT_TIMEOUT) from None
        if error in _LOCAL_FAILURES:
            raise ScanError(error)
        if error:
            lost = error == "not_connected" and self._runner.last_error == LINK_LOST
            raise ScanError(COMMAND_REFUSED, LINK_LOST if lost else error)
        self._began = True

    async def told(self) -> str | None:
        # Over a link that is not this one, it was told nothing by these turns.
        told: str | None = self._runner.doing()["scan_told"]
        return told


@dataclass(slots=True, eq=False)
class _Rota:
    chosen: tuple[str, ...]
    scans: tuple[Scan, ...]
    seconds: float
    whose: str = ""  # which Biscuit it is about, where one name can mean several
    now: int | None = None  # the turn it is; None after one that was refused
    until: float = 0.0  # when that one is over
    due: int = 0  # the turn that is next
    # Drawn anew when a command goes out and when it has been taken, so that an
    # answer about the Biscuit can be told to be from before or after it. None
    # while one is on its way.
    mark: int | None = None
    # The turns whose scan it may be running: more than one after a command that
    # may or may not have reached it.
    may_run: frozenset[int] = frozenset()
    # Why the scan that is due could not be started; it is tried again shortly.
    waiting: str = ""
    # The turns that were refused when they were last tried, and why: nobody
    # listens for those, however long the others go on.
    refused: dict[int, str] = field(default_factory=dict)
    ended: str = ""
    ended_at: float = 0.0
    task: asyncio.Task[None] | None = None

    def is_from_here(self, told: str) -> bool:
        """Whether the Biscuit was told this by these turns."""
        return any(_is(self.scans[turn], told) for turn in self.may_run)

    def why_over(self, told: str | None) -> str:
        """Why the turns end when it was told this last; "" when they go on."""
        if told in (None, REJECTED) or self.is_from_here(told):
            return ""
        if told == LINK_LOST:
            return LINK_LOST
        # Its first scan has gone out, so somebody has forgotten that.
        return RESTARTED if told == NOTHING_TOLD else TAKEN_OVER


class _Over(Exception):
    """The turns are over."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class _Trouble:
    """The scans that could not be started since one last ran."""

    def __init__(self, retry_seconds: float, clock: Callable[[], float]) -> None:
        self._retry = retry_seconds
        self._clock = clock
        self.over()

    def over(self) -> None:
        self._refused = 0
        self._pause = self._retry
        self._since: float | None = None

    def pause_after(self, error: ScanError) -> float:
        """How long to wait before the next attempt. Raises ``_Over`` when there is none."""
        if error.reason in _FOR_GOOD:
            raise _Over(error.reason)
        if error.code in _REFUSED:
            self._refused += 1
            self._pause, self._since = self._retry, None
            if self._refused == MISSES:
                raise _Over(error.reason or error.code)
        elif self._since is None:
            self._pause, self._since = self._retry, self._clock()
        elif self._clock() - self._since >= PATIENCE_SECONDS:
            raise _Over(error.reason or error.code)
        else:
            self._pause = min(2 * self._pause, _LONGEST_RETRY_SECONDS)
        return self._pause


class ScanRota:
    """The turns on every Biscuit, by a name for it that the caller chooses."""

    def __init__(
        self,
        *,
        retry_seconds: float = RETRY_SECONDS,
        answer_seconds: float = _ANSWER_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._retry = retry_seconds
        self._answer = answer_seconds
        self._clock = clock
        self._rotas: dict[str, _Rota] = {}
        # A lock lives for as long as somebody holds it or waits for it.
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # Set, and forgotten, when a command has gone out (``stopper``).
        self._replaced: dict[str, asyncio.Event] = {}
        # Set, and forgotten, by a Stop (``halt``). One lives for as long as there is
        # something that a Stop would call off.
        self._stopped: WeakValueDictionary[str, asyncio.Event] = WeakValueDictionary()
        self._marks = itertools.count()

    async def start(
        self, target: str, line: Line, topics: Iterable[str], seconds: float, *, whose: str = ""
    ) -> dict[str, Any] | None:
        """Listen for ``topics``, in turns of ``seconds`` when it takes more than one scan.

        The first scan has been started when this returns. ``whose`` can be given
        to ``status`` again when the target is not always the same Biscuit. Raises ``ValueError``
        for topics that ``scans.turns`` does not take, and ``ScanError`` when
        the Biscuit did not start it, or was told to stop meanwhile.
        """
        objection = self.objection(target)
        wanted = frozenset(topics)
        rota = _Rota(
            scans=turns(wanted),
            chosen=tuple(topic.id for topic in TOPICS if topic.id in wanted),
            seconds=seconds,
            whose=whose,
        )
        async with self._command(target):
            await self._send(rota, line, 0)
            if why := objection():  # the Stop went out after that scan
                raise ScanError(why)
            self._gone_out(target)
            self._drop(target)
            self._rotas[target] = rota
            if len(rota.scans) > 1:
                rota.task = asyncio.create_task(self._take_turns(target, rota, line))
        return self.status(target, whose)

    @asynccontextmanager
    async def handover(self, target: str, *, connects: bool = False) -> AsyncIterator[None]:
        """Send the Biscuit a command that is not a turn: the turns end with it.

        Also when it does not arrive: they must not go on by themselves after a
        Stop, only because Home Assistant was just starting. They do go on when
        the checks refused it. One that ``connects`` is how somebody gets to go
        on with turns that a lost connection has ended: why they ended is kept.
        """
        async with self._command(target):
            yield
            self._gone_out(target)
            self._drop(target, unless_ended=connects)

    @asynccontextmanager
    async def halt(self, target: str) -> AsyncIterator[None]:
        """Send the Biscuit a Stop, at once: the turns end, and so does what waits.

        Only for a way that keeps what it is given in order.
        """
        if (stopped := self._stopped.pop(target, None)) is not None:
            stopped.set()
        self._drop(target, unless_ended=True)
        yield
        self._gone_out(target)
        self._drop(target)

    def objection(self, target: str) -> Objection:
        """What to ask before a command is sent: whether a Stop has come since now."""
        stopped = self._stopped.get(target)
        if stopped is None:
            stopped = self._stopped[target] = asyncio.Event()
        return lambda: STOPPED_MEANWHILE if stopped.is_set() else ""

    def stopper(
        self, target: str, stop: Callable[[], Awaitable[object]]
    ) -> Callable[[], Awaitable[None]]:
        """How to stop later what a ``handover`` has just started, with ``stop``.

        Nothing is stopped once the app has sent that Biscuit another command:
        that scan is somebody else's. One that did not arrive changes nothing.
        """
        replaced = self._replaced.setdefault(target, asyncio.Event())

        async def stop_unless_replaced() -> None:
            async with self._command(target):
                if not replaced.is_set():
                    await stop()
                    self._gone_out(target)
                    self._drop(target)

        return stop_unless_replaced

    def status(self, target: str, whose: str = "") -> dict[str, Any] | None:
        """What was chosen for this Biscuit and whose turn it is; ``None`` without a choice."""
        rota = self._rotas.get(target)
        if rota is None or rota.whose.upper() != whose.upper():
            return None
        if self._is_old(rota):
            del self._rotas[target]
            return None
        now = self._clock()
        chosen = frozenset(rota.chosen)
        return {
            "chosen": list(rota.chosen),
            "turns": [[topic for topic in scan.hears if topic in chosen] for scan in rota.scans],
            "now": rota.now,
            "next": rota.due,
            "seconds": rota.seconds,
            "left": round(max(0.0, rota.until - now)) if len(rota.scans) > 1 else None,
            "waiting": rota.waiting,
            "refused": [{"turn": turn, "why": why} for turn, why in sorted(rota.refused.items())],
            "ended": rota.ended,
            "ended_age": round(now - rota.ended_at) if rota.ended else None,
        }

    def mark(self, target: str) -> int | None:
        """Take this before asking what the Biscuit is doing, for ``saw``."""
        rota = self._rotas.get(target)
        return rota.mark if rota is not None and not rota.ended else None

    def saw(self, target: str, mark: int | None, told: str | None) -> None:
        """What the Biscuit had been told last, when asked (``Line.told``).

        Turns end when that is not from them, and go on when it is not known.
        """
        rota = self._rotas.get(target)
        if rota is None or mark is None or mark != self.mark(target):
            return
        if rota.task is None:
            if told is not None and not rota.is_from_here(told):
                # Only a note of what was chosen, and it no longer holds.
                del self._rotas[target]
        elif why := rota.why_over(told):
            self._finish(rota, why)

    def running(self) -> list[str]:
        """The names of the Biscuits on which scans take turns."""
        return [
            target
            for target, rota in self._rotas.items()
            if rota.task is not None and not rota.ended
        ]

    def remembered(self) -> list[str]:
        """Those, and the ones whose turns have ended by themselves lately."""
        for target in [target for target, rota in self._rotas.items() if self._is_old(rota)]:
            del self._rotas[target]
        return [target for target, rota in self._rotas.items() if rota.task is not None]

    def renamed(self, old: str, new: str) -> None:
        """The Biscuit has another name from now on.

        Its turns end: they go on over the connection of before. What was chosen
        is kept under the new name, to be listened for again, unless something
        was asked of the Biscuit by that name already.
        """
        rota = self._rotas.pop(old, None)
        if rota is None:
            return
        if not rota.ended:
            self._finish(rota, RESTARTED)
        self._rotas.setdefault(new, rota)

    async def aclose(self) -> None:
        """End all turns; the app is shutting down."""
        tasks = [rota.task for rota in self._rotas.values() if rota.task is not None]
        for target in list(self._rotas):
            self._drop(target)
        self._replaced.clear()
        await asyncio.gather(*tasks, return_exceptions=True)

    # -- internals -------------------------------------------------------------

    def _is_old(self, rota: _Rota) -> bool:
        """Whether its turns ended so long ago that nobody has to know why."""
        return bool(rota.ended) and self._clock() - rota.ended_at >= ENDED_FOR_SECONDS

    def _lock(self, target: str) -> asyncio.Lock:
        lock = self._locks.get(target)
        if lock is None:
            lock = self._locks[target] = asyncio.Lock()
        return lock

    @asynccontextmanager
    async def _command(self, target: str) -> AsyncIterator[None]:
        """Alone with the Biscuit. The turns end unless the checks refuse the command."""
        async with self._lock(target):
            try:
                yield
            except BaseException as exc:
                if getattr(exc, "code", "") not in _CHECKS:
                    self._drop(target, unless_ended=True)
                raise

    def _gone_out(self, target: str) -> None:
        """The Biscuit has another command: what a ``handover`` started before is over."""
        if (replaced := self._replaced.pop(target, None)) is not None:
            replaced.set()

    def _drop(self, target: str, *, unless_ended: bool = False) -> None:
        """The operator wants something else than the turns.

        With ``unless_ended``, why turns are over already is still to be said.
        """
        rota = self._rotas.get(target)
        if rota is None or (unless_ended and rota.ended):
            return
        del self._rotas[target]
        if rota.task is not None:
            # It is asleep or waiting for the lock: it sends only with the lock
            # held, and that is ours. Or else a Stop follows what it has just sent.
            rota.task.cancel()

    def _finish(self, rota: _Rota, why: str) -> None:
        rota.ended, rota.ended_at = why, self._clock()
        log.info("scans no longer take turns: %s", why)
        if rota.task is not None and rota.task is not asyncio.current_task():
            rota.task.cancel()

    async def _send(self, rota: _Rota, line: Line, turn: int) -> None:
        rota.mark = None
        try:
            await line.send(rota.scans[turn])
        except ScanError as err:
            if err.code not in _NOT_SENT:
                rota.may_run |= {turn}
            raise
        else:
            rota.now, rota.until = turn, self._clock() + rota.seconds
            rota.due = (turn + 1) % len(rota.scans)
            rota.may_run, rota.waiting = frozenset({turn}), ""
        finally:
            rota.mark = next(self._marks)

    @staticmethod
    def _missed(rota: _Rota, turn: int, error: ScanError) -> None:
        """This turn did not start: the next one is due if it was refused, and else the same."""
        why = error.reason or error.code
        if error.code in _REFUSED:
            rota.now, rota.due, rota.waiting = None, (turn + 1) % len(rota.scans), ""
            rota.refused[turn] = why
        else:
            rota.due, rota.waiting = turn, why

    async def _take_turns(self, target: str, rota: _Rota, line: Line) -> None:
        """What happens from the moment that the first scan has gone out."""
        trouble = _Trouble(self._retry, self._clock)
        try:
            while True:
                error = await self._see_out(target, rota, line)
                if error is None:
                    trouble.over()
                while True:
                    if error is not None:
                        log.warning("a scan could not take its turn: %s", error)
                        await asyncio.sleep(trouble.pause_after(error))
                    async with self._lock(target):
                        try:
                            await self._look(rota, line)
                            await self._send(rota, line, rota.due)
                            break
                        except ScanError as err:
                            self._missed(rota, rota.due, error := err)
        except _Over as over:
            self._finish(rota, over.why)
        except (Exception, asyncio.CancelledError):
            if being_cancelled():
                raise  # by ``_finish`` or ``_drop``
            # A Bluetooth stack can also cancel what is waiting for it. Nobody
            # else would notice: the page would show turns that no longer happen.
            log.exception("taking turns failed")
            self._finish(rota, INTERNAL)

    async def _see_out(self, target: str, rota: _Rota, line: Line) -> ScanError | None:
        """Wait for a turn to be over: at once, and with an error, when its scan was refused."""
        turn = rota.now
        # Not longer than the turn itself, however short that is.
        await asyncio.sleep(min(self._answer, rota.seconds / 2))
        async with self._lock(target):
            try:
                told = await self._look(rota, line)
            except ScanError:
                told = None  # nobody to ask, which the next turn will find too
            if turn is not None and told == REJECTED:
                self._missed(rota, turn, error := ScanError(NOT_TAKEN))
                return error
            if turn is not None and told is not None:
                rota.refused.pop(turn, None)
        await asyncio.sleep(max(0.0, rota.until - self._clock()))
        return None

    async def _look(self, rota: _Rota, line: Line) -> str | None:
        """What the Biscuit was told last. The turns are over when that is not from them."""
        told = await line.told()
        if why := rota.why_over(told):
            raise _Over(why)
        return told
