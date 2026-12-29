"""One program at work: started with the first samples, watched, limited, and started again.

It gets the samples on its input and says what it has understood on its output. Nothing else
connects it with us: no socket, no file but in a folder of its own, no word of our settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import resource
import shutil
import signal
import tempfile
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Final

import msgspec

from ..contracts import ContractError, DecoderState, as_plain, encode
from ..link.decoders import (
    EVERY_S,
    MOST_READINGS,
    Begin,
    DecoderWork,
    Piece,
    Reading,
    Understood,
    WorkerIs,
)
from .readers import Fact, Reader
from .strays import Strays

log = logging.getLogger(__name__)

#: A program that ends by itself so long after its last samples has given up waiting. That is
#: not its fault.
_WAITED_S: Final = 2.0
#: It has this long to say its last words once its input has ended.
_GOODBYE_S: Final = 5.0
_LOOK_S: Final = 1.0
_GONE_S: Final = 0.05
_AGAIN_S: Final = 1.0
_AGAIN_AT_MOST_S: Final = 60.0
_AN_HOUR_S: Final = 3_600.0
_LONGEST_LINE: Final = 64 * 1024
#: Lines of its complaints that go to our log, for each start.
_COMPLAINTS: Final = 20
#: A hole of up to this many seconds is filled with silence, so that nothing moves in time.
_LONGEST_HOLE_S: Final = 1
_FILES: Final = 64
#: Processes and threads of all programs of one kind together, which have one user. The
#: thirstiest needs 8 for one radio.
_PROCESSES: Final = 128
_LARGEST_FILE: Final = 16 << 20
#: Things of which it is remembered when they were told last.
_MOST_KNOWN: Final = 10_000
_NICE: Final = 5
#: When the machine runs out of memory, the kernel ends these before anything else.
_FIRST_TO_GO: Final = b"1000"


class Failed(Exception):
    """The program has come to an end that it should not have. Says why, as a code."""


class _Sieve:
    """Lets the same thing through once in a while, and not too much altogether."""

    def __init__(self, work: DecoderWork, clock: Callable[[], float]) -> None:
        self._every_s = work.every_s
        self._tells_all = work.tells_all
        self._per_s = work.limits.results_per_s
        self._clock = clock
        self._told: OrderedDict[tuple[object, ...], float] = OrderedDict()
        self._left, self._since = float(self._per_s), clock()

    def lets_through(self, fact: Fact) -> bool | None:
        """``None`` for what is no news, and ``False`` for what is too much."""
        moment = self._clock()
        same: tuple[object, ...] = (
            fact.subject_kind,
            fact.subject or fact.fields.get("model"),
        )
        if not self._tells_all:
            # What says something else of the same thing is news.
            same += tuple(sorted(fact.fields))
        told = self._told.get(same)
        if told is not None and moment - told < self._every_s:
            return None
        self._left = min(self._per_s, self._left + (moment - self._since) * self._per_s)
        self._since = moment
        if self._left < 1:
            return False
        self._left -= 1
        self._told[same] = moment
        self._told.move_to_end(same)
        while len(self._told) > _MOST_KNOWN:
            self._told.popitem(last=False)
        return True


class Job:
    """One piece of work, from :meth:`run` until that is cancelled."""

    def __init__(
        self,
        begin: Begin,
        reader: type[Reader],
        version: str,
        send: Callable[[WorkerIs | Understood], None],
        took: Callable[[int, int], None],
        clock: Callable[[], float],
        strays: Strays | None = None,
    ) -> None:
        self._number = begin.number
        self._work = begin.work
        self._reader = reader
        self._send = send
        self._took = took
        self._clock = clock
        self._is = WorkerIs(number=begin.number, state=DecoderState.PAUSED, version=version)
        self._told = self._is
        self._strays = strays
        self._sieve = _Sieve(begin.work, clock)
        #: Frames that have come, and are not confirmed. There are never more than ``dsp``
        #: sends without that.
        self._pieces: asyncio.Queue[Piece] = asyncio.Queue()
        self._waiting: list[Reading] = []
        self._restarts: deque[float] = deque()
        #: The place that comes next, and the time of the newest samples.
        self._place: int | None = None
        self._time_us = 0
        #: When the program got something last.
        self._fed_at = 0.0

    # --- what comes from the connection ---

    def feed(self, piece: Piece) -> None:
        self._pieces.put_nowait(piece)

    # --- its life ---

    async def run(self) -> None:
        telling = asyncio.create_task(self._keep_telling())
        self._send(self._is)
        try:
            while True:
                first = await self._pieces.get()
                try:
                    await self._work_once(first)
                    self._now(DecoderState.PAUSED)
                except (Failed, OSError) as exc:
                    if not await self._after(exc):
                        break
            # From here on it takes everything and does nothing.
            while True:
                self._confirm(await self._pieces.get())
        finally:
            telling.cancel()
            await asyncio.gather(telling, return_exceptions=True)

    async def _after(self, exc: Failed | OSError) -> bool:
        """Something went wrong. Gives whether to try again."""
        code = str(exc) if isinstance(exc, Failed) else "cannot_start"
        log.warning("%s: %s", self._reader.program, exc)
        moment, most = self._clock(), self._work.limits.restarts_per_hour
        while self._restarts and moment - self._restarts[0] > _AN_HOUR_S:
            self._restarts.popleft()
        if len(self._restarts) >= most:
            self._now(DecoderState.FAILED, reason="too_many_restarts", error=code)
            return False
        self._restarts.append(moment)
        self._now(DecoderState.RESTARTING, error=code, restarts=self._is.restarts + 1)
        wait_s = min(_AGAIN_AT_MOST_S, _AGAIN_S * 2 ** (len(self._restarts) - 1))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(wait_s):
                while True:
                    self._leave_out(await self._pieces.get())
        return True

    async def _work_once(self, first: Piece) -> None:
        """Run the program until there are no samples any more."""
        with tempfile.TemporaryDirectory(prefix="decoder-") as folder:
            self._now(DecoderState.STARTING)
            reader = self._reader(self._work.channel, Path(folder))
            process = await self._start(reader, folder)
            self._place = None
            tasks = [
                asyncio.create_task(work)
                for work in (
                    self._pour(process, first),
                    self._listen(process, reader),
                    self._look(reader),
                    self._complaints(process),
                )
            ]
            pouring, listening, looking = tasks[:3]
            try:
                await asyncio.wait({pouring, listening, looking}, return_when="FIRST_COMPLETED")
                if not pouring.done():
                    if self._clock() - self._fed_at > _WAITED_S:
                        log.info("%s has not waited for more samples", reader.program)
                        return
                    # It has closed its output, so it has ended or is about to.
                    raise Failed("decoder_ended")
                pouring.result()
                await self._say_goodbye(process, listening)
                self._take_in(reader.look())
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await self._end(process)
                self._is = msgspec.structs.replace(self._is, reception=None)

    async def _start(self, reader: Reader, folder: str) -> asyncio.subprocess.Process:
        program = shutil.which(reader.program)
        if program is None:
            raise Failed("decoder_missing")
        with self._strays.starting() if self._strays else contextlib.nullcontext():
            process = await asyncio.create_subprocess_exec(
                program,
                *reader.options(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_LONGEST_LINE,
                cwd=folder,
                env={"HOME": folder, "LANG": "C.UTF-8", "TZ": "UTC", **reader.environment()},
                start_new_session=True,
            )
            if self._strays:
                self._strays.know(process.pid)
        try:
            with contextlib.suppress(ProcessLookupError):
                _limit(process.pid, self._work.limits.memory_mib + reader.untouched_mib)
        except BaseException:
            # Without limits it does not run.
            await self._end(process)
            raise
        return process

    async def _end(self, process: asyncio.subprocess.Process) -> None:
        """End it with everything that it has started."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        if self._strays is None:
            await process.wait()
            return
        gone = asyncio.ensure_future(process.wait())
        try:
            # It counts as gone when nobody holds its output any more, and what it has left
            # behind may do that.
            while not (await asyncio.wait({gone}, timeout=_GONE_S))[0]:
                self._strays.end()
        finally:
            gone.cancel()
            self._strays.forget(process.pid)
            self._strays.end()

    async def _say_goodbye(
        self, process: asyncio.subprocess.Process, listening: asyncio.Task[None]
    ) -> None:
        """Let it finish what it has."""
        if process.stdin is not None:
            process.stdin.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(listening), _GOODBYE_S)

    # --- samples ---

    async def _pour(self, process: asyncio.subprocess.Process, first: Piece) -> None:
        """Give it what comes, until nothing has come for a while."""
        there = process.stdin
        if there is None:
            raise Failed("decoder_ended")
        piece = first
        while True:
            if (silence := self._silence_before(piece)) is not None:
                there.write(silence)
            there.write(piece.data)
            self._fed_at = self._clock()
            try:
                async with asyncio.timeout(self._work.limits.silence_s):
                    await there.drain()
            except TimeoutError:
                raise Failed("too_slow") from None
            except ConnectionError:
                raise Failed("decoder_ended") from None
            self._time_us = piece.time_us
            self._confirm(piece)
            self._now(DecoderState.RUNNING)
            try:
                async with asyncio.timeout(self._reader.idle_s):
                    piece = await self._pieces.get()
            except TimeoutError:
                return

    def _silence_before(self, piece: Piece) -> bytes | None:
        """What stands for the samples that are missing before this piece, if there are."""
        size = 2 if self._work.channel.sound else 4
        before, self._place = self._place, piece.place + len(piece.data) // size
        lost = 0 if before is None else piece.place - before
        if lost <= 0:
            return None  # the radio is set differently, and counts from the beginning
        self._is = msgspec.structs.replace(self._is, lost_samples=self._is.lost_samples + lost)
        most = _LONGEST_HOLE_S * self._work.channel.sample_rate_sps
        return bytes(min(lost, most) * size)

    def _leave_out(self, piece: Piece) -> None:
        size = 2 if self._work.channel.sound else 4
        lost = self._is.lost_samples + len(piece.data) // size
        self._is = msgspec.structs.replace(self._is, lost_samples=lost)
        self._confirm(piece)

    def _confirm(self, piece: Piece) -> None:
        self._took(piece.number, piece.sequence)

    # --- words ---

    async def _listen(self, process: asyncio.subprocess.Process, reader: Reader) -> None:
        if process.stdout is not None:
            async for line in _lines(process.stdout):
                if line is None:
                    self._refuse()
                else:
                    self._take_in(reader.line(line))

    async def _look(self, reader: Reader) -> None:
        while True:
            await asyncio.sleep(_LOOK_S)
            self._take_in(reader.look())
            if (counted := reader.reception()) is not None:
                self._is = msgspec.structs.replace(self._is, reception=counted)

    async def _complaints(self, process: asyncio.subprocess.Process) -> None:
        """Its error output has to be read, or the program would stop at a full pipe."""
        said = 0
        if process.stderr is not None:
            async for line in _lines(process.stderr):
                said += 1
                if line and line.strip() and said <= _COMPLAINTS:
                    words = as_plain(line.decode("utf-8", "replace").strip(), 200)
                    log.info("%s says: %s", self._reader.program, words)

    def _take_in(self, facts: Iterable[Fact]) -> None:
        for fact in facts:
            passes = self._sieve.lets_through(fact)
            if passes is None:
                continue
            reading = self._reading(fact) if passes else None
            if reading is None or len(self._waiting) >= self._work.limits.results_per_s:
                self._refuse()
            else:
                self._waiting.append(reading)

    def _reading(self, fact: Fact) -> Reading | None:
        """The fact as a message, if it fits into one."""
        reading = Reading(
            subject_kind=fact.subject_kind,
            subject=fact.subject,
            heard_us=self._time_us,
            frequency_hz=fact.frequency_hz,
            level_dbfs=fact.level_dbfs,
            snr_db=fact.snr_db,
            fields=fact.fields,
            text_length=fact.text_length,
        )
        try:
            encode(reading)
        except ContractError:
            return None
        return reading

    def _refuse(self) -> None:
        self._is = msgspec.structs.replace(self._is, refused=self._is.refused + 1)

    # --- what is told ---

    def _now(
        self,
        state: DecoderState,
        *,
        reason: str | None = None,
        error: str | None = None,
        restarts: int | None = None,
    ) -> None:
        if (state, reason, error) == (self._is.state, self._is.reason, self._is.error):
            return
        self._is = msgspec.structs.replace(
            self._is,
            state=state,
            reason=reason,
            error=error,
            restarts=self._is.restarts if restarts is None else restarts,
        )
        self._tell()

    def _tell(self) -> None:
        self._told = self._is
        self._send(self._is)

    async def _keep_telling(self) -> None:
        """The counts go along once a second, and what was understood sooner."""
        round_s = 0.0
        while True:
            await asyncio.sleep(EVERY_S)
            round_s += EVERY_S
            if self._waiting:
                some, self._waiting = self._waiting[:MOST_READINGS], self._waiting[MOST_READINGS:]
                self._send(Understood(number=self._number, readings=tuple(some)))
            if round_s >= _LOOK_S:
                round_s = 0.0
                if self._told != self._is:
                    self._tell()


async def _lines(stream: asyncio.StreamReader) -> AsyncIterator[bytes | None]:
    """The lines of a program, and ``None`` for one that is too long."""
    whole = True
    while True:
        try:
            line = await stream.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            if exc.partial and whole:
                yield exc.partial
            return
        except asyncio.LimitOverrunError as exc:
            await stream.readexactly(exc.consumed)
            if whole:
                yield None
            whole = False
            continue
        if whole:
            yield line
        whole = True


def _limit(pid: int, memory_mib: int) -> None:
    """What the program may have at most. Whatever is beyond it is refused by the kernel."""
    memory = memory_mib << 20
    # Not its address space: threads reserve much of that, and never use it.
    for name, most in (
        (resource.RLIMIT_DATA, memory),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_NOFILE, _FILES),
        (resource.RLIMIT_FSIZE, _LARGEST_FILE),
        (resource.RLIMIT_NPROC, _PROCESSES),
    ):
        hard = resource.prlimit(pid, name)[1]
        # We may have less ourselves, and cannot give more.
        most = most if hard == resource.RLIM_INFINITY else min(most, hard)
        resource.prlimit(pid, name, (most, most))
    os.setpriority(os.PRIO_PROCESS, pid, max(_NICE, os.getpriority(os.PRIO_PROCESS, pid)))
    try:
        Path(f"/proc/{pid}/oom_score_adj").write_bytes(_FIRST_TO_GO)
    except OSError as exc:
        log.warning("a program is not the first to go when memory runs out: %s", exc)
