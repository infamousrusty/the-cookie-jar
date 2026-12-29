"""A decoder as a process: its connection to ``dsp``, and the programs that it runs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from pathlib import Path

import aiohttp

from .. import __version__
from ..contracts import ContractError, DecoderState
from ..link.decoders import (
    DECODER_PATH,
    MOST_JOBS,
    TO_DECODER,
    Begin,
    End,
    ToDecoder,
    Understood,
    WorkerIs,
    read_piece,
)
from ..link.sockets import decoder_user
from ..link.ways import Local, keep_connected
from ..link.wire import Took, Wire
from ..runtime import ConfigError, Paths, work_until_stopped
from .program import Job
from .readers import READERS, Reader
from .strays import Strays, end_all_others

log = logging.getLogger(__name__)


class _ToDsp(Wire[ToDecoder]):
    """The connection, on which samples come as well."""

    def __init__(
        self, socket: aiohttp.ClientWebSocketResponse, taken: Callable[[bytes], None]
    ) -> None:
        super().__init__(socket, TO_DECODER, "the signal processing")
        self._taken = taken

    def _frame_came(self, raw: bytes) -> None:
        self._taken(raw)


class Decoder:
    """Everything that this process works on, for one connection."""

    def __init__(
        self,
        kind: str,
        version: str,
        socket: aiohttp.ClientWebSocketResponse,
        strays: Strays | None = None,
    ) -> None:
        self._kind = kind
        self._reader: type[Reader] = READERS[kind]
        self._version = version
        self._wire = _ToDsp(socket, self._frame)
        self._strays = strays
        self._jobs: dict[int, tuple[Job, asyncio.Task[None]]] = {}
        #: What there is no room for. The first of it begins when something else is over.
        self._too_many: dict[int, Begin] = {}

    async def serve(self) -> None:
        writer = asyncio.create_task(self._wire.write_until_over())
        try:
            while (message := await self._wire.receive()) is not None:
                if isinstance(message, End):
                    self._end(message.number)
                    self._go_on()
                else:
                    self._begin(message)
        except ContractError as exc:
            log.warning("the signal processing cannot be understood: %s", exc)
        finally:
            self._wire.end()
            tasks = [task for _, task in self._jobs.values()]
            for number in list(self._jobs):
                self._end(number)
            await asyncio.gather(*tasks, return_exceptions=True)
            await writer

    def _begin(self, begin: Begin) -> None:
        if begin.work.kind != self._kind:
            raise ContractError("bad_record", "work for another decoder")
        self._end(begin.number)
        if len(self._jobs) >= MOST_JOBS:
            self._too_many[begin.number] = begin
            self._send(
                WorkerIs(
                    number=begin.number,
                    state=DecoderState.PAUSED,
                    reason="no_room",
                    version=self._version,
                )
            )
            return
        clock = asyncio.get_running_loop().time
        job = Job(begin, self._reader, self._version, self._send, self._took, clock, self._strays)
        task = asyncio.create_task(job.run())
        task.add_done_callback(_complain)
        self._jobs[begin.number] = (job, task)

    def _end(self, number: int) -> None:
        self._too_many.pop(number, None)
        job = self._jobs.pop(number, None)
        if job is not None:
            job[1].cancel()

    def _go_on(self) -> None:
        """Begin what has waited for room."""
        while self._too_many and len(self._jobs) < MOST_JOBS:
            self._begin(self._too_many.pop(next(iter(self._too_many))))

    def _frame(self, raw: bytes) -> None:
        piece = read_piece(raw)
        job = self._jobs.get(piece.number)
        if job is not None:
            job[0].feed(piece)

    def _send(self, message: WorkerIs | Understood) -> None:
        if isinstance(message, WorkerIs):
            self._wire.note(("worker", message.number), message)
        else:
            self._wire.send(message)

    def _took(self, number: int, sequence: int) -> None:
        self._wire.note(("took", number), Took(number=number, sequence=sequence))


def _complain(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.error("a piece of work has failed", exc_info=exc)


def _version(environment: Mapping[str, str], source: str) -> str:
    """The version of the program, from the list by which the image was made."""
    if not source:
        return __version__
    file = environment.get("SDR_VERSIONS")
    if not file:
        return ""
    try:
        for line in Path(file).read_text("utf-8").splitlines():
            words = line.split()
            if words[:1] == [source] and len(words) > 1:
                return words[1][:80]
    except (OSError, UnicodeError):
        log.warning("the versions of the programs cannot be read")
    return ""


async def decode_as(
    paths: Paths, kind: str, version: str = "", strays: Strays | None = None
) -> None:
    """Be the decoder of this kind until cancelled."""

    async def work(socket: aiohttp.ClientWebSocketResponse) -> None:
        await Decoder(kind, version, socket, strays).serve()

    async with Local(paths.decoder_socket(kind)) as dsp:
        await keep_connected("the signal processing", lambda: dsp.connect(path=DECODER_PATH), work)


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    kind = environment.get("SDR_DECODER", "")
    if kind not in READERS:
        raise ConfigError(f"SDR_DECODER: choose one of {', '.join(READERS)}")
    version = _version(environment, READERS[kind].source)
    log.info("ready")
    user = int(decoder_user(kind))
    end_all_others(user)
    try:
        await work_until_stopped(decode_as(Paths.read(environment), kind, version, Strays()))
    finally:
        end_all_others(user)
