"""Which radios are worked on, and who gets the spectra, the sound and the samples.

The agents say which radio is open, and each such radio has a :class:`Pipeline`. The
controller says who wants to see or hear what of it. The two come and go without each other:
a watch begins to show something as soon as its radio is opened, and goes on after a break.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Final

import msgspec

from ..contracts import ContractError, SessionState
from ..contracts.frames import numbered
from ..contracts.streaming import AudioChannel
from ..link.decoders import DecoderChannel, DecoderWork, WorkerIs, renumbered
from ..link.media import (
    KEPT_AT_A_NODE,
    KEPT_FOR_A_RECORDING,
    SOUNDS_PER_S,
    Decode,
    FrameWire,
    Listen,
    MediaDown,
    Record,
    Silent,
    Strongest,
    Unwatch,
    Watch,
)
from ..link.nodes import Report
from ..link.wire import Took
from ..runtime import Paths
from .pipeline import Pipeline, Shown, Silence, Wanted
from .workers import Told, Workers

log = logging.getLogger(__name__)

#: How long to wait before the samples of a radio are fetched again. It gets longer with
#: each attempt that comes to nothing.
_AGAIN_S: Final = 1.0
_AGAIN_AT_MOST_S: Final = 60.0
#: Watches of one connection. The controller has no more, however many pages are open.
MOST_WATCHES: Final = 512
#: How long the threads have to end when the service does.
_ENDING_S: Final = 1.0


class _Watched:
    """Something that the controller wants to see or hear, or that a decoder works on."""

    def __init__(self, device_id: str, wanted: Wanted, *, decoded: bool = False) -> None:
        self.device_id = device_id
        self.wanted = wanted
        self.is_decoded = decoded
        self.sequence = 0


class _Open:
    """A radio that delivers samples."""

    def __init__(self, agent: str, run: int) -> None:
        self.agent = agent
        self.run = run
        self.pipeline: Pipeline | None = None
        self.attempts = 0
        self.again_at = 0.0


class Listening:
    """Everything here happens on the event loop. The work itself does not."""

    def __init__(
        self, paths: Paths, clock: Callable[[], float], decoders: tuple[str, ...] = ()
    ) -> None:
        self._paths = paths
        self._clock = clock
        self._radios: dict[str, _Open] = {}
        self._watched: dict[int, _Watched] = {}
        self._wire: FrameWire[MediaDown] | None = None
        self._workers = Workers(paths, decoders, clock, self._tell)

    async def start(self) -> None:
        """Let the decoders come."""
        await self._workers.start()

    # --- the agents ---

    def heard(self, agent: str, report: Report) -> Report:
        """An agent says how a radio is. Gives the same with what we know of it."""
        settings, radio = report.configuration, self._radios.get(report.device_id)
        if settings is None or report.state.ended:
            self._close(report.device_id)
            return report
        if radio is None or (radio.agent, radio.run) != (agent, settings.run):
            self._close(report.device_id)
            radio = self._radios[report.device_id] = _Open(agent, settings.run)
        if report.state is not SessionState.RUNNING:
            return report
        self._keep_working(report.device_id, radio)
        if radio.pipeline is None or not radio.pipeline.works:
            return report  # what it has measured last is no news
        vitals = radio.pipeline.vitals
        return msgspec.structs.replace(report, level_dbfs=vitals.level_dbfs, load=vitals.load)

    def agent_gone(self, agent: str) -> None:
        for device_id in [i for i, radio in self._radios.items() if radio.agent == agent]:
            self._close(device_id)

    def _keep_working(self, device_id: str, radio: _Open) -> None:
        """Begin, or begin again if something has gone wrong."""
        if radio.pipeline is not None and radio.pipeline.works:
            return
        if self._clock() < radio.again_at:
            return
        radio.again_at = self._clock() + min(_AGAIN_AT_MOST_S, _AGAIN_S * 2**radio.attempts)
        radio.attempts += 1
        loop = asyncio.get_running_loop()

        def show(pipeline: Pipeline, shown: list[Shown]) -> None:
            loop.call_soon_threadsafe(self._show, pipeline, shown)

        path = self._paths.samples_socket(radio.agent, radio.run)
        radio.pipeline = Pipeline(path, device_id, radio.run, show)
        for number, watched in self._watched.items():
            if watched.device_id == device_id:
                radio.pipeline.watch(number, watched.wanted)
        radio.pipeline.start()

    def _close(self, device_id: str) -> None:
        radio = self._radios.pop(device_id, None)
        if radio is not None and radio.pipeline is not None:
            radio.pipeline.stop()

    async def stop(self) -> None:
        """End all threads, so that none is in the middle of something."""
        threads = [radio.pipeline for radio in self._radios.values() if radio.pipeline]
        for device_id in list(self._radios):
            self._close(device_id)
        await asyncio.gather(*(asyncio.to_thread(one.join, _ENDING_S) for one in threads))
        await self._workers.stop()

    # --- the controller ---

    async def serve(self, wire: FrameWire[MediaDown]) -> None:
        """Do what the controller wants until the connection ends. It repeats all of that
        on the next one."""
        self._wire = wire
        writer = asyncio.create_task(wire.write_until_over())
        try:
            while (message := await wire.receive()) is not None:
                self._take_in(wire, message)
        except ContractError as exc:
            log.warning("the controller cannot be understood: %s", exc)
        finally:
            wire.end()
            self._wire = None
            for number in list(self._watched):
                self._unwatch(number)
            await writer

    def _take_in(self, wire: FrameWire[MediaDown], message: MediaDown) -> None:
        if isinstance(message, Took):
            wire.took(message.number, message.sequence)
        elif isinstance(message, Unwatch):
            self._unwatch(message.number)
        elif isinstance(message, Watch):
            self._unwatch(message.number)
            self._begin(message.number, message.device_id, message.view)
            wire.outbox.open(message.number, message.view.frames_per_s)
        elif isinstance(message, Decode):
            self._unwatch(message.number)
            self._begin(message.number, message.device_id, message.work.channel, message.work)
        elif isinstance(message, Record):
            self._unwatch(message.number)
            self._begin(message.number, message.device_id, message.wanted)
            wire.outbox.open(message.number, SOUNDS_PER_S, KEPT_FOR_A_RECORDING)
        else:
            self._listen(wire, message)

    def _listen(self, wire: FrameWire[MediaDown], message: Listen) -> None:
        """Another channel in the place of one goes on where that was."""
        before = self._watched.get(message.number)
        if (
            before is not None
            and before.device_id == message.device_id
            and isinstance(before.wanted, AudioChannel)
        ):
            before.wanted = message.channel
            pipeline = self._pipeline_of(message.device_id)
            if pipeline is not None:
                pipeline.watch(message.number, message.channel)
            return
        self._unwatch(message.number)
        self._begin(message.number, message.device_id, message.channel)
        wire.outbox.open(message.number, SOUNDS_PER_S, KEPT_AT_A_NODE)

    def _begin(
        self, number: int, device_id: str, wanted: Wanted, work: DecoderWork | None = None
    ) -> None:
        if len(self._watched) >= MOST_WATCHES:
            raise ContractError("too_many", "watches")
        self._watched[number] = _Watched(device_id, wanted, decoded=work is not None)
        if work is not None:
            self._workers.begin(number, work)
        pipeline = self._pipeline_of(device_id)
        if pipeline is not None:
            pipeline.watch(number, wanted)

    def _unwatch(self, number: int) -> None:
        watched = self._watched.pop(number, None)
        if watched is not None and watched.is_decoded:
            self._workers.end(number)
        if self._wire is not None:
            self._wire.outbox.close(number)
        pipeline = None if watched is None else self._pipeline_of(watched.device_id)
        if pipeline is not None:
            pipeline.watch(number, None)

    def _tell(self, message: Told) -> None:
        """What a decoder says goes to the controller."""
        if self._wire is None:
            return
        if isinstance(message, WorkerIs):
            self._wire.note(("worker", message.number), message)
        else:
            self._wire.send(message)

    def _pipeline_of(self, device_id: str) -> Pipeline | None:
        radio = self._radios.get(device_id)
        return None if radio is None else radio.pipeline

    def _show(self, pipeline: Pipeline, shown: list[Shown]) -> None:
        """Pass on what a thread has made, unless its radio has been closed since."""
        radio = self._radios.get(pipeline.device_id)
        if radio is None or radio.pipeline is not pipeline:
            return
        radio.attempts = 0
        for one in shown:
            watched = self._watched.get(one.watch)
            if watched is None or self._wire is None or watched.device_id != pipeline.device_id:
                continue
            if one.frame is not None and watched.is_decoded:
                self._workers.show(one.watch, one.frame)
            elif one.frame is not None:
                sequence, watched.sequence = watched.sequence, (watched.sequence + 1) % 2**32
                samples = isinstance(watched.wanted, DecoderChannel)
                number = renumbered if samples else numbered
                self._wire.show(one.watch, sequence, number(one.frame, one.watch, sequence))
            if isinstance(one.note, Silence):
                silent = Silent(number=one.watch, code=one.note.code, detail=one.note.detail)
                self._wire.note(one.watch, silent)
            elif one.note is not None:
                self._wire.note(one.watch, Strongest(number=one.watch, found=one.note))
