"""The decoders of this machine, each at a socket of its own.

Which one works on what the controller says. A decoder can come and go: whoever connects gets
the work that there is for its kind. It is told nothing but the channel, and can say nothing
but what it has understood and how it is.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Final

from aiohttp import web

from ..contracts import ContractError, DecoderState
from ..link import Service, UnixListener, connects_as, expected_uid
from ..link.decoders import (
    DECODER_PATH,
    EVERY_S,
    FROM_DECODER,
    Begin,
    DecoderWork,
    End,
    FromDecoder,
    Understood,
    WorkerIs,
    renumbered,
)
from ..link.media import FrameWire
from ..link.nodes import HEARTBEAT_S
from ..link.sockets import decoder_user
from ..link.wire import Throttle, Took, new_socket
from ..runtime import Paths

log = logging.getLogger(__name__)

#: Frames of samples in a second, at most, and how many may wait: a whole second.
FRAMES_PER_S: Final = 67
#: This process may not get round to reading for so long.
_BUSY_S: Final = 10.0
#: What a decoder may say in a second. For each piece of work it says what it has understood
#: four times, and confirms every frame.
_PACE: Final = 2_000
_PIECE: Final = 4_096

Told = WorkerIs | Understood


class _Worker(FrameWire[FromDecoder]):
    """The connection of a decoder."""

    def __init__(
        self, socket: web.WebSocketResponse, kind: str, clock: Callable[[], float]
    ) -> None:
        super().__init__(socket, FROM_DECODER, f"the decoder {kind}")
        self._throttle = Throttle(_PACE, clock)

    async def _came(self, length: int) -> None:
        await self._throttle.wait()
        self._throttle.add(1 + length // _PIECE)


class _Work:
    """What the controller wants of a decoder."""

    def __init__(self, number: int, work: DecoderWork) -> None:
        self.number = number
        self.work = work
        self.sequence = 0
        #: Of a time before this it has nothing more to say.
        self.next_words = 0.0


class Workers:
    """Everything here happens on the event loop."""

    def __init__(
        self,
        paths: Paths,
        kinds: tuple[str, ...],
        clock: Callable[[], float],
        tell: Callable[[Told], None],
    ) -> None:
        self._paths = paths
        self._clock = clock
        self._tell = tell
        self._wires: dict[str, _Worker | None] = dict.fromkeys(kinds)
        self._work: dict[int, _Work] = {}
        self._runners: list[web.AppRunner] = []

    async def start(self) -> None:
        for kind in self._wires:
            await self._listen(kind)

    async def stop(self) -> None:
        for wire in self._wires.values():
            if wire is not None:
                wire.end()
        for runner in self._runners:
            await runner.cleanup()
        self._runners.clear()

    async def _listen(self, kind: str) -> None:
        user = expected_uid(decoder_user(kind), listener=Service.DSP)

        async def connect(request: web.Request) -> web.WebSocketResponse:
            if connects_as(request) != user:
                log.warning("refused user %s at the socket of %s", connects_as(request), kind)
                raise web.HTTPForbidden
            socket = new_socket(HEARTBEAT_S)
            await socket.prepare(request)
            await self._serve(kind, _Worker(socket, kind, self._clock))
            return socket

        app = web.Application()
        app.router.add_get(DECODER_PATH, connect)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        self._runners.append(runner)
        await web.SockSite(runner, UnixListener(self._paths.decoder_socket(kind)).open()).start()

    # --- the controller ---

    def begin(self, number: int, work: DecoderWork) -> None:
        self._work[number] = _Work(number, work)
        wire = self._wires.get(work.kind)
        if wire is None:
            self._nobody(number)
        else:
            self._hand_out(wire, self._work[number])

    def end(self, number: int) -> None:
        one = self._work.pop(number, None)
        wire = None if one is None else self._wires.get(one.work.kind)
        if wire is not None:
            wire.outbox.close(number)
            wire.send(End(number=number))

    def _hand_out(self, wire: _Worker, one: _Work) -> None:
        one.sequence = 0
        wire.send(Begin(number=one.number, work=one.work))
        wire.outbox.open(one.number, FRAMES_PER_S, FRAMES_PER_S)

    def _nobody(self, number: int) -> None:
        self._tell(WorkerIs(number=number, state=DecoderState.PAUSED, reason="no_decoder"))

    def show(self, number: int, frame: bytes) -> None:
        """The samples of this work go to whoever does it."""
        one = self._work.get(number)
        wire = None if one is None else self._wires.get(one.work.kind)
        if one is not None and wire is not None:
            wire.show(number, one.sequence, renumbered(frame, number, one.sequence))
            one.sequence = (one.sequence + 1) % 2**32

    # --- the decoders ---

    async def _serve(self, kind: str, wire: _Worker) -> None:
        """Work with a decoder until the connection ends."""
        before, self._wires[kind] = self._wires.get(kind), wire
        if before is not None:
            before.end()
        log.info("the decoder %s is there", kind)
        writer = asyncio.create_task(wire.write_until_over())
        try:
            for one in self._work.values():
                if one.work.kind == kind:
                    self._hand_out(wire, one)
            while (message := await wire.receive()) is not None:
                self._heard(kind, wire, message)
        except ContractError as exc:
            log.warning("the decoder %s cannot be understood: %s", kind, exc)
        finally:
            wire.end()
            if self._wires[kind] is wire:
                self._wires[kind] = None
                for number, one in self._work.items():
                    if one.work.kind == kind:
                        self._nobody(number)
            await writer

    def _heard(self, kind: str, wire: _Worker, message: FromDecoder) -> None:
        if isinstance(message, Took):
            wire.took(message.number, message.sequence)
            return
        one = self._work.get(message.number)
        if one is None or one.work.kind != kind:
            return  # it is over, or it is the work of another one
        if isinstance(message, Understood):
            moment = self._clock()
            if moment < one.next_words:
                raise ContractError("too_many", "messages")
            # They may come all at once when this process was busy, but not on average.
            one.next_words = max(one.next_words, moment - _BUSY_S) + EVERY_S / 2
            most = max(1, one.work.limits.results_per_s)
            if len(message.readings) > most:
                raise ContractError("too_many", "readings")
        self._tell(message)
