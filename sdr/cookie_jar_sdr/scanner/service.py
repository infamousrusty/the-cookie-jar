"""The scanner as a process: it works on what the controller gives it.

It keeps nothing. When the connection ends, all work on it ends as well, and the
controller gives it again once there is a new one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable, Mapping
from typing import Final

import aiohttp

from ..contracts import (
    ERROR_CODES,
    ContractError,
    ReceiverConfiguration,
    ScanJob,
    SignalEvent,
    SpectrumFrame,
    SpectrumView,
    checked,
    decode_frame,
)
from ..link import scans as link
from ..link.media import FrameWire
from ..link.ways import Local, keep_connected
from ..runtime import Paths, work_until_stopped
from .engine import Scan

log = logging.getLogger(__name__)

#: The controller waits less long than this for a radio.
_ORDER_S: Final = 25.0
#: The radio is kept for half a minute, and this is how often that is renewed.
_RENEW_S: Final = 10.0
#: How often a scan tells how it is. It changes faster, and nobody can read that.
_TELL_S: Final = 0.2

Happening = SpectrumFrame | link.Wish | link.RadioIs


class _Link(FrameWire[link.ScanDown]):
    """The connection to the controller."""

    def __init__(
        self, socket: aiohttp.ClientWebSocketResponse, frame: Callable[[bytes], None]
    ) -> None:
        super().__init__(socket, link.SCAN_DOWN, "the controller")
        self._frame = frame
        self._last_order = 0
        self._orders: dict[int, asyncio.Future[link.Answer]] = {}

    def _frame_came(self, raw: bytes) -> None:
        self._frame(raw)

    async def order(self, make: Callable[[int], link.Take | link.Tune]) -> link.Answer:
        """Ask for something and wait for the answer, or raise the refusal."""
        self._last_order += 1
        number = self._last_order
        answer: asyncio.Future[link.Answer] = asyncio.get_running_loop().create_future()
        self._orders[number] = answer
        self.send(make(number))
        try:
            async with asyncio.timeout(_ORDER_S):
                done = await answer
        except TimeoutError:
            raise ContractError("no_answer") from None
        finally:
            del self._orders[number]
        if done.problem is not None:
            code = done.problem.code if done.problem.code in ERROR_CODES else "radio_failed"
            raise ContractError(code, done.problem.detail or None)
        return done

    def answered(self, answer: link.Answer) -> None:
        waiting = self._orders.get(answer.order)
        if waiting is not None and not waiting.done():
            waiting.set_result(answer)


class _Hands:
    """What one scan can do, by way of the controller."""

    def __init__(self, there: _Link, begin: link.Begin, clock: Callable[[], float]) -> None:
        self.clock = clock
        self._link = there
        self._job_id = begin.job.job_id
        self._number = begin.number
        self._happened: deque[Happening] = deque()
        self._news = asyncio.Event()
        self._renewing: asyncio.Task[None] | None = None
        self._job = begin.job
        self._said = clock() - _TELL_S
        self._timer: asyncio.TimerHandle | None = None

    def happens(self, what: Happening) -> None:
        """The scan shall hear of this."""
        self._happened.append(what)
        self._news.set()

    async def next(self, patience_s: float | None) -> Happening | None:
        while not self._happened:
            self._news.clear()
            try:
                async with asyncio.timeout(patience_s):
                    await self._news.wait()
            except TimeoutError:
                return None
        what = self._happened.popleft()
        if isinstance(what, SpectrumFrame):
            took = link.Took(number=self._number, sequence=what.stamp.sequence)
            self._link.note(("took", self._number), took)
        return what

    async def take(self) -> None:
        await self._take()
        if self._renewing is None:
            self._renewing = asyncio.create_task(self._renew())

    async def _take(self) -> None:
        await self._link.order(lambda number: link.Take(order=number, job_id=self._job_id))

    async def _renew(self) -> None:
        while True:
            await asyncio.sleep(_RENEW_S)
            # If somebody else has the radio, the scan hears that by itself.
            with contextlib.suppress(ContractError):
                await self._take()

    async def tune(self, centre_hz: int) -> ReceiverConfiguration:
        done = await self._link.order(
            lambda number: link.Tune(order=number, job_id=self._job_id, centre_hz=centre_hz)
        )
        if done.configuration is None:
            raise ContractError("radio_failed", "no settings")
        return done.configuration

    def give(self) -> None:
        self._stop_renewing()
        self._link.send(link.Give(job_id=self._job_id))

    def _stop_renewing(self) -> None:
        if self._renewing is not None:
            self._renewing.cancel()
            self._renewing = None

    def watch(self, view: SpectrumView) -> None:
        self._link.send(link.View(job_id=self._job_id, view=view))

    def heard(self, event: SignalEvent) -> None:
        # What a machine says about its radio goes into it. If that makes no sense, it must
        # not end the connection, on which every other scan depends.
        try:
            self._link.note(("heard", event.event_id), link.Heard(event=checked(event)))
        except ContractError as exc:
            log.warning("a signal of %s makes no sense: %s", self._job_id, exc)

    def tell(self, job: ScanJob) -> None:
        self._job = job
        wait = 0.0 if job.state.ended else self._said + _TELL_S - self.clock()
        if wait <= 0:
            self._say()
        elif self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(wait, self._say)

    def _say(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._said = self.clock()
        # Behind everything that there is to say of signals: after its end nobody listens
        # to a scan any more.
        self._link.take_back(("job", self._job_id))
        self._link.note(("job", self._job_id), link.JobIs(job=self._job))

    def close(self) -> None:
        """The work on this has ended, however that came."""
        self._stop_renewing()
        if self._timer is not None:
            self._timer.cancel()


class Scanner:
    """Works on all scans at the same time, over one connection."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._hands: dict[str, _Hands] = {}
        self._by_number: dict[int, _Hands] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def serve(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        """Do what the controller wants until the connection ends."""
        there = _Link(socket, self._frame)
        writer = asyncio.create_task(there.write_until_over())
        try:
            while (message := await there.receive()) is not None:
                await self._came(there, message)
        except ContractError as exc:
            log.warning("the controller is not understood: %s", exc)
        finally:
            there.end()
            for job_id in list(self._tasks):
                await self._forget(job_id)
            await writer

    async def _came(self, there: _Link, message: link.ScanDown) -> None:
        if isinstance(message, link.Answer):
            there.answered(message)
        elif isinstance(message, link.Begin):
            await self._forget(message.job.job_id)
            self._begin(there, message)
        elif isinstance(message, link.Forget):
            await self._forget(message.job_id)
        elif (hands := self._hands.get(message.job_id)) is not None:
            hands.happens(message)

    def _begin(self, there: _Link, begin: link.Begin) -> None:
        job_id, hands = begin.job.job_id, _Hands(there, begin, self._clock)
        self._hands[job_id] = self._by_number[begin.number] = hands

        def over(_: asyncio.Task[None]) -> None:
            hands.close()
            del self._hands[job_id], self._by_number[begin.number], self._tasks[job_id]

        task = self._tasks[job_id] = asyncio.create_task(Scan(begin, hands).run())
        # Not at the end of the work, because one that is cancelled at once never begins.
        task.add_done_callback(over)

    async def _forget(self, job_id: str) -> None:
        task = self._tasks.get(job_id)
        if task is not None:
            task.cancel()
            await asyncio.wait({task})

    def _frame(self, raw: bytes) -> None:
        frame = decode_frame(raw)
        hands = self._by_number.get(frame.stamp.subscription)
        if hands is not None and isinstance(frame, SpectrumFrame):
            hands.happens(frame)


async def scan(paths: Paths) -> None:
    """Keep the connection, and work on what comes, until cancelled."""
    scanner = Scanner(asyncio.get_running_loop().time)
    async with Local(paths.scanner_socket) as controller:
        await keep_connected(
            "the controller", lambda: controller.connect(path=link.SCANNER_PATH), scanner.serve
        )


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    work = scan(Paths.read(environment))
    log.info("ready")
    await work_until_stopped(work)
