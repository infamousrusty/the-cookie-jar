"""What ``mqtt`` hears of the platform, to pass it on to a broker.

It is chosen here and not there: whatever becomes of the service that has the network, it
never had more than what it was to publish.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from aiohttp import web

from .. import __version__
from ..contracts import (
    ContentClass,
    DecoderResult,
    IdMode,
    LeasePurpose,
    RecordingState,
    ScanState,
    SignalEvent,
)
from ..interface.facts import (
    Fact,
    NodeIs,
    PlatformIs,
    RadioIs,
    ReadingIs,
    RecordingIs,
    ScanIs,
    SignalIs,
)
from ..kinds import KINDS
from ..link.wire import Throttle, Wire
from .decoders import Decoders
from .recordings import Recordings
from .registry import LiveRadio, Registry
from .scans import Scans

log = logging.getLogger(__name__)

#: Nothing is asked of the other end but that it reads.
_FROM_THERE: dict[str, type[Fact]] = {}
_MESSAGES_PER_S = 10


class _Broker(Wire[Fact]):
    """The connection of ``mqtt``."""

    def __init__(self, socket: web.WebSocketResponse, clock: Callable[[], float]) -> None:
        super().__init__(socket, _FROM_THERE, "mqtt")
        self._throttle = Throttle(_MESSAGES_PER_S, clock)
        self.state: PlatformIs | None = None
        self.scans: dict[str, ScanState] = {}
        self.recordings: dict[str, RecordingState] = {}
        #: Signals that have begun and not ended.
        self.signals: set[str] = set()

    async def _came(self, length: int) -> None:
        await self._throttle.wait()
        self._throttle.add(1)


class Telling:
    """Follows the platform for as long as ``mqtt`` is connected."""

    def __init__(
        self,
        registry: Registry,
        scans: Scans,
        decoders: Decoders,
        recordings: Recordings,
        clock: Callable[[], float],
    ) -> None:
        self._registry = registry
        self._scans = scans
        self._decoders = decoders
        self._recordings = recordings
        self._clock = clock
        self._link: _Broker | None = None

    async def serve(self, socket: web.WebSocketResponse) -> None:
        """Tell this connection until it ends. What has happened before it is no news."""
        there = _Broker(socket, self._clock)
        there.scans = {job.job_id: job.state for job in self._scans.jobs()}
        there.recordings = {one.recording_id: one.state for one in self._recordings.records()}
        writer = asyncio.create_task(there.write_until_over())
        before, self._link = self._link, there
        if before is not None:
            before.end()
        try:
            while await there.receive() is not None:
                pass
        finally:
            there.end()
            if self._link is there:
                self._link = None
            await writer

    def disconnect(self) -> None:
        if self._link is not None:
            self._link.end()

    async def tick(self) -> None:
        """Tell what has changed since the last time."""
        there = self._link
        if there is None:
            return
        state = self._state()
        if state != there.state:
            there.state = state
            # If it reads slowly, only the newest state is of use.
            there.note("state", state)
        jobs = {job.job_id: job for job in self._scans.jobs()}
        for job in jobs.values():
            if there.scans.get(job.job_id) is not job.state:
                there.send(
                    ScanIs(
                        job_id=job.job_id,
                        name=job.name,
                        device_id=job.device_id,
                        radio=self._name(job.device_id),
                        state=job.state,
                        reason=job.reason,
                        signals=job.signals,
                        changed_at=job.changed_at,
                    )
                )
        there.scans = {job_id: job.state for job_id, job in jobs.items()}
        recordings = {one.recording_id: one for one in self._recordings.records()}
        for one in recordings.values():
            if there.recordings.get(one.recording_id) is not one.state:
                there.send(
                    RecordingIs(
                        recording_id=one.recording_id,
                        device_id=one.device_id,
                        radio=self._name(one.device_id),
                        kind=one.kind,
                        state=one.state,
                        reason=one.reason,
                        frequency_hz=one.frequency_hz,
                        started_at=one.started_at,
                        length_s=one.length_s,
                        size_bytes=one.size_bytes,
                    )
                )
        there.recordings = {i: one.state for i, one in recordings.items()}

    def heard(self, event: SignalEvent) -> None:
        """There is something to say about a signal. That it goes on is no news."""
        there = self._link
        if there is None:
            return
        if event.ended_at is None:
            if event.event_id in there.signals:
                return
            there.signals.add(event.event_id)
        else:
            there.signals.discard(event.event_id)
        there.send(
            SignalIs(
                event_id=event.event_id,
                device_id=event.device_id,
                radio=self._name(event.device_id),
                job_id=event.job_id,
                started_at=event.started_at,
                ended_at=event.ended_at,
                heard_s=event.heard_s,
                frequency_hz=event.frequency_hz,
                bandwidth_hz=event.bandwidth_hz,
                peak_dbfs=event.peak_dbfs,
                noise_dbfs=event.noise_dbfs,
                recording_id=event.recording_id,
                simulated=event.simulated,
            )
        )

    def understood(self, result: DecoderResult) -> None:
        """A decoder has understood something. Only what its kind lets out is told."""
        there = self._link
        if there is None:
            return
        decoder = next(
            (one for one in self._decoders.records() if one.decoder_id == result.decoder_id), None
        )
        if decoder is None or result.subject_kind not in KINDS[decoder.kind].outside:
            return
        # The list there has nothing else. If that is changed one day without a thought of
        # this here, it still stays inside.
        if result.id_mode is IdMode.PLAIN or result.content is ContentClass.MESSAGE:
            return
        there.send(
            ReadingIs(
                decoder_id=decoder.decoder_id,
                decoder=decoder.name,
                kind=decoder.kind,
                subject_kind=result.subject_kind,
                subject=result.subject,
                device_id=result.device_id,
                radio=self._name(result.device_id),
                heard_at=result.heard_at,
                frequency_hz=result.frequency_hz,
                fields=result.fields,
                simulated=result.simulated,
            )
        )

    def _name(self, device_id: str) -> str:
        radio = self._registry.radios.get(device_id)
        return device_id if radio is None else radio.row.name

    def _radio(self, radio: LiveRadio) -> RadioIs:
        session = radio.open_session
        lease = self._registry.leases.of(radio.row.device_id)
        stays = lease is None or lease.purpose is not LeasePurpose.SCAN
        return RadioIs(
            device_id=radio.row.device_id,
            name=radio.row.name,
            node_id=radio.row.node_id,
            state=radio.state,
            centre_hz=session.configuration.centre_hz if session and stays else None,
            error=radio.failed if session is None else session.error,
        )

    def _state(self) -> PlatformIs:
        return PlatformIs(
            version=__version__,
            nodes=tuple(
                NodeIs(
                    node_id=row.node_id,
                    name=row.name,
                    connected=self._registry.is_connected(row.node_id),
                )
                for row in self._registry.nodes.values()
            ),
            radios=tuple(self._radio(radio) for radio in self._registry.radios.values()),
            scans=sum(not job.state.ended for job in self._scans.jobs()),
            recordings=sum(
                one.state is RecordingState.WRITING for one in self._recordings.records()
            ),
        )
