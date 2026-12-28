"""Recordings: a channel of an open radio on its way into a file.

A recording is told of what a node hears, and never the other way round: it reserves no radio
and tunes none. If somebody tunes the radio away, there is silence for a few seconds, and then
the recording is over. Each one writes its file in a thread, so a slow disk keeps nobody waiting.

Who may record what is the rule of listening (:class:`~.notices.Rule`), and a notice of its own
besides. It is asked again whenever a right may have changed, for as long as the recording lasts.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import logging
import math
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final, NamedTuple

import msgspec
from aiohttp import web

from ..contracts import (
    AudioFrame,
    ContentClass,
    ContractError,
    IdKind,
    ReceiveMode,
    Recording,
    RecordingKind,
    RecordingState,
    ScanJob,
    SessionState,
    new_id,
    now,
)
from ..contracts.streaming import AudioChannel
from ..interface import Role
from ..interface.operations import OPERATIONS
from ..interface.recordings import RecordingPage, RecordingRequest
from ..link import media
from ..link.decoders import DecoderChannel, Piece
from ..store import Database, StoreError, accounts, settings, tapes
from ..store import recordings as store
from ..store.times import DAY, SECOND, now_us
from .access import Principal
from .desk import Desk, Handler, Reply, Request, Work
from .feeds import Feeds, HeardForTape, Taping
from .notices import RECORDING, Rule, is_accepted, need_accepted, read_rule
from .registry import Registry

log = logging.getLogger(__name__)

#: At the same time, and files altogether.
MOST_AT_ONCE: Final = 8
MOST_FILES: Final = 5_000
#: So much of the disk is left to everything else, such as the database.
KEEP_FREE: Final = 512 * 1024**2
#: What waits for the disk goes there so often.
_WRITE_S: Final = 0.25
#: And what is known of a recording is stored so often.
_SAVE_S: Final = 10.0
#: It is over once nothing has come for so long.
PATIENCE_S: Final = 10.0
#: So much of one recording can wait for the disk, and of all of them. What comes then is
#: missing.
_MOST_WAITING: Final = 16 * 1024**2
_MOST_OF_ALL: Final = 64 * 1024**2
#: Two frames follow each other if there is no more than this between them.
_SEAM_US: Final = 25_000
#: How long one that has ended is told of, so that every page hears of it.
_FAREWELL_S: Final = 10.0
#: What is too old goes that often.
CLEAN_EVERY_S: Final = 60.0
#: If a right has changed and that cannot be read for so long, all recordings end.
_BLIND_S: Final = 1.5
#: The rates of recorded samples, and how much more than the channel each of them must have:
#: a filter needs some room.
_RATES: Final = (12_000, 24_000, 48_000, 96_000, 192_000, 240_000)
_EDGES_HZ: Final = 2_100
_MB: Final = 1024**2
#: Whoever fetches a file again after so long begins anew, for the audit log.
_A_PAUSE_S: Final = 600.0
_FETCH: Final = OPERATIONS["recordings.file"]


class _End(NamedTuple):
    state: RecordingState
    reason: str | None = None


class _Live:
    """A recording that has not ended."""

    def __init__(
        self,
        record: Recording,
        wanted: AudioChannel | DecoderChannel,
        user_id: str | None,
        longest_s: float,
        moment: float,
    ) -> None:
        self.record = record
        self.wanted = wanted
        self.user_id = user_id
        self.longest_s = longest_s
        self.errand: Taping | None = None
        #: What the disk has not got yet.
        self.waiting: list[bytes] = []
        self.waiting_bytes = 0
        #: What it is getting just now.
        self.writing_bytes = 0
        #: Samples that came, those of ``waiting`` included, and where there were none.
        self.samples = 0
        self.lost = 0
        self.holes: list[tapes.Hole] = []
        self.overload = False
        #: The time at which the next frame begins, by the clock of its node, and when the
        #: last one was here, by ours.
        self.next_us: int | None = None
        self.heard_at = moment
        #: What the node says about why nothing comes.
        self.silent: str | None = None
        self.end: _End | None = None
        self.news = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        #: Whether the file shall not be kept.
        self.unwanted = False

    @property
    def sample_bytes(self) -> int:
        return 2 if self.record.kind is RecordingKind.AUDIO else 4

    def finish(self, state: RecordingState, reason: str | None = None) -> None:
        """Take in nothing more. The first reason counts."""
        if self.end is None:
            self.end = _End(state, reason)
        self.news.set()


class Recordings:
    """Everything that has to do with recordings on the side of the controller."""

    def __init__(
        self,
        database: Database,
        registry: Registry,
        feeds: Feeds,
        folder: Path,
        clock: Callable[[], float],
    ) -> None:
        self._database = database
        self._registry = registry
        self._feeds = feeds
        self._tapes = tapes.Tapes(folder)
        self._clock = clock
        self._live: dict[str, _Live] = {}
        #: Those that have ended lately, and until when they are told of.
        self._ended: dict[str, tuple[Recording, float]] = {}
        #: The size of each file that is not being written.
        self._sizes: dict[str, int] = {}
        #: The files that could not be finished. That is tried again.
        self._broken: dict[str, tuple[Recording, list[tapes.Hole], _End]] = {}
        #: Recordings that are about to begin.
        self._starting = 0
        #: What each scan has recorded last: the signal and the recording.
        self._of_scan: dict[str, tuple[str, str]] = {}
        self._rule = Rule()
        self._accepted = False
        self._limit = 0
        self._days = 0
        #: Who may use the radios.
        self._may = frozenset[str]()
        self._look_soon = False
        self._behind_since: float | None = None
        #: When somebody has fetched a file last.
        self._fetched: dict[tuple[str, str], float] = {}

    def handlers(self) -> dict[str, Handler]:
        return {
            "recordings.list": self.page,
            "recordings.start": self.start,
            "recordings.stop": self.stop_one,
            "recordings.remove": self.remove,
        }

    def records(self) -> Iterator[Recording]:
        """Every recording that has not ended, and those that have ended just now."""
        yield from (one.record for one in self._live.values())
        yield from (record for record, _ in self._ended.values())

    async def load(self) -> None:
        """Make whole what the last stop has broken off, and bring the files and what is known
        of them together again: a restored backup knows nothing of newer files, and has no file
        for what was deleted since."""
        await asyncio.to_thread(self._tapes.prepare)
        await self._read_rights()
        known = {one.recording_id: one for one in await self._database.run(store.there)}
        changed = list[Recording]()
        for recording_id, path, size in await asyncio.to_thread(lambda: [*self._tapes.files()]):
            record = known.pop(recording_id, None)
            if record is None:
                log.warning("nobody knows the recording %s any more; it is deleted", recording_id)
                await asyncio.to_thread(path.unlink)
            elif record.state is RecordingState.WRITING or record.sha256 is None:
                ended = await self._sealed(record, [], _End(RecordingState.PARTIAL, "interrupted"))
                changed.append(ended)
                self._sizes[recording_id] = ended.size_bytes
            else:
                self._sizes[recording_id] = size
        changed += [_deleted(record) for record in known.values()]
        if changed:
            await self._database.run(lambda c: store.save(c, changed))

    async def stop(self) -> None:
        """The controller stops, and with it every recording."""
        for one in self._live.values():
            one.finish(RecordingState.PARTIAL, "interrupted")
        tasks = [one.task for one in self._live.values() if one.task is not None]
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- what people want ---

    async def page(self, desk: Desk, request: Request) -> Reply:
        query = request.query

        def read(on: Work) -> tuple[list[Recording], int]:
            # The limit as it is now: whoever has just changed it asks again at once.
            limit = settings.read(on.connection).recordings_mb * _MB
            return store.page(on.connection, query), limit

        found, limit = await desk.look(request, read)
        full = len(found) == query.limit
        return Reply(
            RecordingPage(
                recordings=tuple(self._as_it_is(one) for one in found),
                next=found[-1].recording_id if full else None,
                used_bytes=self._used(),
                limit_bytes=limit,
            )
        )

    def _as_it_is(self, stored: Recording) -> Recording:
        """What is on the disk can be some seconds old."""
        one = self._live.get(stored.recording_id)
        return stored if one is None else one.record

    async def start(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        wanted: RecordingRequest = request.body
        radio = self._registry.radio(wanted.device_id)
        session = radio.open_session
        if session is None or session.state is not SessionState.RUNNING:
            raise ContractError("not_running")
        channel = _channel(wanted)
        self._check_room()

        def begin(on: Work) -> _Live:
            need_accepted(on.connection, RECORDING)
            read_rule(on.connection).check(*_band(channel), radio.corrections_ppm)
            user = on.person.user
            record = Recording(
                recording_id=new_id(IdKind.RECORDING),
                kind=wanted.kind,
                content=ContentClass.SPEECH,
                state=RecordingState.WRITING,
                device_id=wanted.device_id,
                frequency_hz=wanted.frequency_hz,
                bandwidth_hz=wanted.bandwidth_hz,
                mode=wanted.mode,
                started_at=now(),
                started_by=user.name,
                delete_after=now() + dt.timedelta(days=on.settings.recording_days),
                simulated=radio.row.found.simulated,
            )
            on.object_id = record.recording_id
            store.add(on.connection, record, user.user_id)
            return _Live(record, channel, user.user_id, wanted.longest_s, self._clock())

        # The others that come meanwhile have to know of this one.
        self._starting += 1
        try:
            one = await desk.act(request, begin)
        finally:
            self._starting -= 1
        self._begin(one)
        # Between the check and here a right may have changed.
        self._look_soon = True
        return Reply(one.record)

    def _check_room(self) -> None:
        """Refuse what there is no room for."""
        going = len(self._live) + self._starting
        if going >= MOST_AT_ONCE:
            raise ContractError("too_many", f"{MOST_AT_ONCE} recordings at the same time")
        if len(self._sizes) + going >= MOST_FILES:
            raise ContractError("too_many", "recordings")
        # Each one needs room for its end, and one of a few seconds helps nobody.
        if self._left() <= tapes.ENDING + _MB:
            raise ContractError("storage_full")

    async def stop_one(self, desk: Desk, request: Request) -> Reply:
        recording_id = request.places["recording_id"]

        def note(on: Work) -> None:
            on.object_id = recording_id
            if store.by_id(on.connection, recording_id) is None:
                raise ContractError("not_found")
            if recording_id not in self._live:
                raise ContractError("not_running")

        await desk.act(request, note)
        return Reply(await self._ended_now(recording_id))

    async def _ended_now(self, recording_id: str) -> Recording:
        """End it, and wait until its file is whole."""
        one = self._live.get(recording_id)
        if one is not None:
            one.finish(RecordingState.COMPLETE)
            if one.task is not None:
                await asyncio.shield(one.task)
            return one.record
        return self._ended[recording_id][0]

    async def remove(self, desk: Desk, request: Request) -> Reply:
        recording_id = request.places["recording_id"]

        def note(on: Work) -> Recording:
            on.object_id = recording_id
            row = store.by_id(on.connection, recording_id)
            if row is None or row.recording.state is RecordingState.DELETED:
                raise ContractError("not_found")
            theirs = row.user_id is not None and row.user_id == on.person.user.user_id
            if not theirs and not on.person.role.includes(Role.ADMINISTRATOR):
                raise ContractError("not_allowed", "somebody else has recorded it")
            return row.recording

        record = await desk.act(request, note)
        if recording_id in self._live:
            self._live[recording_id].unwanted = True
            record = await self._ended_now(recording_id)
        await self._delete([record])
        return Reply()

    # --- the file ---

    async def fetch(
        self, desk: Desk, principal: Principal, address: str, recording_id: str
    ) -> web.StreamResponse:
        """The file, for somebody who may use the radios. The library answers a request for a
        part of it, so that a page can play it from the middle."""
        row = await self._database.run(lambda c: store.by_id(c, recording_id))
        if row is None or recording_id not in self._sizes or recording_id in self._broken:
            raise ContractError("not_found")
        whom = principal.actor, recording_id
        if self._clock() - self._fetched.get(whom, -math.inf) > _A_PAUSE_S:
            await desk.write_down(_FETCH, principal, address, recording_id)
        self._fetched[whom] = self._clock()
        sound = row.recording.kind is RecordingKind.AUDIO
        return web.FileResponse(
            self._tapes.path(row.recording),
            chunk_size=_MB // 4,
            headers={
                "Content-Type": "audio/wav" if sound else "application/x-tar",
                "Content-Disposition": f'attachment; filename="{_name(row.recording)}"',
            },
        )

    # --- scans ---

    def follow(self, job: ScanJob, user_id: str | None) -> None:
        """A scan is like this now, and this person has started it. While it stays with a
        signal, that is recorded."""
        event_id, recording_id = self._of_scan.get(job.job_id, (None, ""))
        one = self._live.get(recording_id)
        stays = job.records and not job.state.ended and job.channel is not None
        if one is not None and (not stays or one.record.event_id != job.event_id):
            one.finish(RecordingState.COMPLETE)
            one = None
        if job.state.ended:
            self._of_scan.pop(job.job_id, None)
        elif one is None and stays and job.event_id not in (None, event_id):
            # Of one signal there is one recording. If somebody has ended it, that counts.
            self._record_signal(job, user_id)

    def _record_signal(self, job: ScanJob, user_id: str | None) -> None:
        event_id, channel = job.event_id, job.channel
        radio = self._registry.radios.get(job.device_id)
        if radio is None or event_id is None or channel is None:
            return
        try:
            if user_id not in self._may:
                raise ContractError("not_allowed")
            self._check_room()
            self._may_record(channel, radio.corrections_ppm)
        except ContractError as exc:
            log.debug("a signal of the scan %s is not recorded: %s", job.job_id, exc)
            return
        record = Recording(
            recording_id=new_id(IdKind.RECORDING),
            kind=RecordingKind.AUDIO,
            content=ContentClass.SPEECH,
            state=RecordingState.WRITING,
            device_id=job.device_id,
            frequency_hz=channel.frequency_hz,
            bandwidth_hz=channel.bandwidth_hz,
            mode=channel.mode,
            started_at=now(),
            started_by=f"Scan: {job.name}"[:80].rstrip(),
            job_id=job.job_id,
            event_id=event_id,
            delete_after=now() + dt.timedelta(days=self._days),
            simulated=radio.row.found.simulated,
        )
        self._of_scan[job.job_id] = event_id, record.recording_id
        one = _Live(record, channel, user_id, _LONGEST_OF_A_SCAN_S, self._clock())
        self._begin(one, is_new=True)

    def of_signal(self, job_id: str | None, event_id: str) -> str | None:
        """The recording of this signal, if its scan has made one."""
        of_event, recording_id = self._of_scan.get(job_id or "", (None, ""))
        return recording_id if of_event == event_id else None

    # --- what comes from the node ---

    def _begin(self, one: _Live, *, is_new: bool = False) -> None:
        record = one.record
        self._live[record.recording_id] = one

        def tell(message: HeardForTape) -> None:
            self._came(one, message)

        one.errand = self._feeds.record(record.device_id, one.wanted, tell)
        one.task = asyncio.create_task(self._work(one, is_new=is_new))

    def _came(self, one: _Live, message: HeardForTape) -> None:
        if one.end is not None or message is None:
            return
        if isinstance(message, media.Silent):
            one.silent = message.code
        elif isinstance(message, AudioFrame):
            if message.channels != 1:
                raise ContractError("bad_frame", "channels")
            overload = bool(message.stamp.flags & message.stamp.flags.OVERLOAD)
            lost = self._lost_in(one, message)
            self._take(
                one, message.rate_sps, message.stamp.time_us, message.samples, lost, overload
            )
        elif isinstance(one.wanted, DecoderChannel):
            self._take(
                one,
                one.wanted.sample_rate_sps,
                message.time_us,
                _whole(message),
                message.lost,
                message.overload,
            )

    def _lost_in(self, one: _Live, frame: AudioFrame) -> int:
        """Samples of a piece of sound for which the radio has lost its own."""
        radio = self._registry.radios.get(one.record.device_id)
        session = None if radio is None else radio.open_session
        if not frame.stamp.lost_samples or session is None:
            return 0
        share = frame.rate_sps / session.configuration.sample_rate_sps
        count = len(frame.samples) // 2
        return min(count, math.ceil(frame.stamp.lost_samples * share))

    def _take(
        self, one: _Live, rate: int, time_us: int, data: bytes, lost: int, overload: bool
    ) -> None:
        """The next piece. What is missing before it becomes silence, so that the time in the
        file is the time of the world."""
        record, moment = one.record, self._clock()
        if record.sample_rate_sps is None:
            started_at = record.started_at
            one.record = record = msgspec.structs.replace(
                record, sample_rate_sps=rate, started_at=_believable(time_us, started_at)
            )
        elif record.sample_rate_sps != rate:
            one.finish(RecordingState.PARTIAL, "other_rate")
            return
        if one.waiting_bytes > _MOST_WAITING or self._in_memory() > _MOST_OF_ALL:
            return  # the next one that there is room for says how much is missing
        gap = 0 if one.next_us is None else self._gap(one, time_us, rate, moment)
        count = len(data) // one.sample_bytes
        one.heard_at, one.next_us = moment, time_us + count * SECOND // rate
        one.silent = None
        left = math.ceil(one.longest_s * rate) - one.samples
        if gap:
            gap = min(gap, left)
            if len(one.holes) < tapes.MOST_HOLES:
                one.holes.append(tapes.Hole(one.samples, gap))
            self._put(one, bytes(gap * one.sample_bytes))
            left -= gap
        self._put(one, data[: left * one.sample_bytes])
        one.lost += gap + lost
        one.overload |= overload
        if one.samples >= math.ceil(one.longest_s * rate):
            one.finish(RecordingState.COMPLETE)

    def _in_memory(self) -> int:
        return sum(one.waiting_bytes + one.writing_bytes for one in self._live.values())

    def _gap(self, one: _Live, time_us: int, rate: int, moment: float) -> int:
        """How many samples are missing before this one. A clock that is set says something
        else than ours, and then ours counts."""
        between_us = time_us - (one.next_us or 0)
        if between_us <= _SEAM_US:
            return 0
        most_us = (moment - one.heard_at + 1.0) * SECOND
        return round(min(between_us, most_us) * rate / SECOND)

    @staticmethod
    def _put(one: _Live, data: bytes) -> None:
        if data:
            one.waiting.append(data)
            one.waiting_bytes += len(data)
            one.samples += len(data) // one.sample_bytes

    # --- the work of one recording ---

    async def _work(self, one: _Live, *, is_new: bool) -> None:
        """Bring what comes to the disk until the recording has ended, and finish the file."""
        recording_id = one.record.recording_id
        end = _End(RecordingState.PARTIAL, "internal_error")
        tape: tapes.Tape | None = None
        try:
            if is_new:
                record = one.record
                await self._database.run(lambda c: store.add(c, record, None))
            tape = await asyncio.to_thread(self._tapes.begin, one.record)
            await self._write_until_over(one, tape)
            end = one.end or end
        except StoreError as exc:
            log.warning("the recording %s cannot begin: %s", recording_id, exc)
            end = _End(RecordingState.PARTIAL, "unavailable")
        except OSError as exc:
            log.warning("the recording %s is cut off: %s", recording_id, exc.strerror)
            end = _End(RecordingState.PARTIAL, _code_of(exc))
        except Exception:
            log.exception("the recording %s is cut off", recording_id)
        one.finish(end.state, end.reason)
        try:
            if one.errand is not None:
                self._feeds.call_back(one.errand)
            if tape is not None:
                await asyncio.to_thread(tape.close)
            self._count(one)
            one.record = await self._sealed(one.record, one.holes, end)
        finally:
            del self._live[recording_id]
            if one.record.size_bytes:
                self._sizes[recording_id] = one.record.size_bytes
            self._ended[recording_id] = one.record, self._clock() + _FAREWELL_S
        await self._store(one.record)

    async def _write_until_over(self, one: _Live, tape: tapes.Tape) -> None:
        # The first time before there are any samples: without their rate nobody could make
        # the file whole after a crash.
        save_at = -math.inf
        while True:
            over = one.end is not None
            if one.record.sample_rate_sps is not None and self._clock() >= save_at:
                save_at = self._clock() + _SAVE_S
                await self._store(one.record)
            size = one.writing_bytes = one.waiting_bytes
            some, one.waiting, one.waiting_bytes = one.waiting, [], 0
            if some and not one.unwanted:
                room = await asyncio.to_thread(self._tapes.room)
                if size > self._left() or room - size < KEEP_FREE:
                    # What has just come is in none of the counts any more.
                    one.samples -= size // one.sample_bytes
                    raise OSError(errno.ENOSPC, "there is no room for more recordings")
                await asyncio.to_thread(tape.write, some)
                self._count(one)
            some, one.writing_bytes = [], 0
            if one.record.size_bytes > tapes.LARGEST - _MOST_WAITING - tapes.ENDING:
                one.finish(RecordingState.PARTIAL, "largest_file")
            if over:
                return
            if self._clock() - one.heard_at > PATIENCE_S:
                one.finish(RecordingState.PARTIAL, one.silent or self._why_silent(one))
                continue
            one.news.clear()
            try:
                async with asyncio.timeout(_WRITE_S):
                    await one.news.wait()
            except TimeoutError:
                pass

    def _why_silent(self, one: _Live) -> str:
        """Why nothing comes of a radio, if the node has not said it."""
        radio = self._registry.radios.get(one.record.device_id)
        if radio is None or radio.open_session is None:
            return "not_running"
        return "nothing_came"

    @staticmethod
    def _count(one: _Live) -> None:
        """Bring the record into line with the file."""
        written = one.samples - one.waiting_bytes // one.sample_bytes
        rate = one.record.sample_rate_sps
        one.record = msgspec.structs.replace(
            one.record,
            length_s=0.0 if rate is None else round(written / rate, 3),
            size_bytes=written * one.sample_bytes,
            lost_samples=min(one.lost, written),
            overload=one.overload,
        )

    async def _sealed(self, record: Recording, holes: list[tapes.Hole], end: _End) -> Recording:
        """The recording with a file that is whole, or without one if there is nothing in it."""
        state, reason = end
        path = self._tapes.path(record)
        try:
            made = await asyncio.to_thread(tapes.seal, path, record, holes)
        except FileNotFoundError:
            made = None
        except OSError as exc:
            log.warning("the recording %s cannot be finished yet: %s", record.recording_id, exc)
            broken = _End(RecordingState.PARTIAL, _code_of(exc))
            self._broken[record.recording_id] = record, holes, broken
            return msgspec.structs.replace(
                record,
                state=broken.state,
                reason=broken.reason,
                size_bytes=await asyncio.to_thread(tapes.size_of, path),
            )
        if made is None:
            return msgspec.structs.replace(
                record,
                state=RecordingState.PARTIAL,
                reason=reason or "nothing_came",
                length_s=0.0,
                size_bytes=0,
                lost_samples=0,
            )
        return msgspec.structs.replace(
            record,
            state=state,
            reason=reason,
            length_s=round(made.samples / (record.sample_rate_sps or 1), 3),
            size_bytes=made.size,
            sha256=made.sha256,
        )

    async def _store(self, record: Recording) -> None:
        """Store what is known. The file is there also without that, and is found again."""
        try:
            await self._database.run(lambda c: store.save(c, [record]))
        except StoreError as exc:
            log.warning("the recording %s could not be stored: %s", record.recording_id, exc)

    # --- room ---

    def room(self) -> tuple[int, int]:
        """Bytes that all recordings take, and that they may take."""
        return self._used(), self._limit

    async def disk_free(self) -> int:
        """Bytes that the disk still has."""
        return await asyncio.to_thread(self._tapes.room)

    def _used(self) -> int:
        """Bytes of all files."""
        return sum(self._sizes.values()) + sum(
            one.record.size_bytes + tapes.ENDING for one in self._live.values()
        )

    def _left(self) -> int:
        return self._limit - self._used()

    async def _delete(self, records: list[Recording]) -> None:
        """Delete files, and say so. What cannot be deleted is tried again."""
        gone = list[Recording]()
        for record in records:
            try:
                await asyncio.to_thread(self._tapes.remove, record)
            except OSError as exc:
                log.warning("the recording %s cannot be deleted: %s", record.recording_id, exc)
                if len(records) == 1:
                    raise ContractError("storage_failed") from None
                continue
            self._sizes.pop(record.recording_id, None)
            self._broken.pop(record.recording_id, None)
            gone.append(_deleted(record))
        if gone:
            await self._database.run(lambda c: store.save(c, gone))
            until = self._clock() + _FAREWELL_S
            self._ended |= {one.recording_id: (one, until) for one in gone}

    # --- rights ---

    def rights_changed(self) -> None:
        """Somebody's rights, a notice, a band plan or a setting may have changed."""
        self._look_soon = True
        if self._behind_since is None:
            self._behind_since = self._clock()

    def _may_record(
        self, channel: AudioChannel | DecoderChannel, corrections_ppm: frozenset[float]
    ) -> None:
        if not self._accepted:
            raise ContractError("notice_needed", RECORDING.name)
        self._rule.check(*_band(channel), corrections_ppm)

    async def _read_rights(self) -> None:
        """Ask the database who may still do what."""
        self._look_soon = False

        def read(on: sqlite3.Connection) -> tuple[Rule, bool, int, int, set[str]]:
            platform = settings.read(on)
            may = {
                user.user_id
                for user in accounts.users(on)
                if not user.disabled and user.role.includes(Role.OPERATOR)
            }
            limit = platform.recordings_mb * _MB
            return read_rule(on), is_accepted(on, RECORDING), limit, platform.recording_days, may

        behind = self._behind_since
        self._rule, self._accepted, self._limit, self._days, may = await self._database.run(read)
        self._may = frozenset(may)
        if self._behind_since == behind:
            self._behind_since = None
        for one in self._live.values():
            if one.user_id is not None and one.user_id not in may:
                one.finish(RecordingState.PARTIAL, "not_allowed")
        self._check_all()

    def _check_all(self) -> None:
        """End what may not be recorded any more."""
        for one in self._live.values():
            radio = self._registry.radios.get(one.record.device_id)
            if radio is None:
                one.finish(RecordingState.PARTIAL, "radio_lost")
                continue
            try:
                self._may_record(one.wanted, radio.corrections_ppm)
            except ContractError as exc:
                one.finish(RecordingState.PARTIAL, exc.code)

    def corrected(self, _device_id: str) -> None:
        """The frequencies of a radio are other ones from now on."""
        self._check_all()

    # --- by the clock ---

    async def tick(self) -> None:
        """Look who may still record."""
        moment = self._clock()
        if self._look_soon:
            try:
                await self._read_rights()
            except StoreError as exc:
                self._look_soon = True
                log.warning("who may record could not be read: %s", exc)
                if self._behind_since is not None and moment - self._behind_since > _BLIND_S:
                    for one in self._live.values():
                        one.finish(RecordingState.PARTIAL, "unavailable")
        self._check_all()
        for recording_id in [i for i, (_, until) in self._ended.items() if until <= moment]:
            del self._ended[recording_id]

    async def clean(self) -> None:
        """Delete the files whose time is over. That can take a while, so nothing else waits
        for it."""
        moment, days = self._clock(), self._days
        self._fetched = {
            whom: at for whom, at in self._fetched.items() if moment - at <= _A_PAUSE_S
        }
        await self._mend()
        old = await self._database.run(lambda c: store.too_old(c, now_us(), days * DAY))
        # One that is being written is not a day old.
        old = [one for one in old if one.recording_id not in self._live]
        if old:
            await self._delete(old)
            log.info("%d recording(s) were too old and are deleted", len(old))

    async def _mend(self) -> None:
        """Finish the files for which the disk had no room, or no time."""
        for recording_id, broken in list(self._broken.items()):
            made = await self._sealed(*broken)
            # If that has failed once more, there is another one now, and if somebody has
            # deleted it meanwhile, there is none.
            if self._broken.get(recording_id) is broken:
                del self._broken[recording_id]
                self._sizes[recording_id] = made.size_bytes
                await self._store(made)
                self._ended[recording_id] = made, self._clock() + _FAREWELL_S


#: One that a scan makes. It ends when the scan goes on.
_LONGEST_OF_A_SCAN_S: Final = 3600.0


def _channel(wanted: RecordingRequest) -> AudioChannel | DecoderChannel:
    """What the node is asked for."""
    if wanted.mode is not None:
        return AudioChannel(
            frequency_hz=wanted.frequency_hz,
            mode=ReceiveMode(wanted.mode),
            bandwidth_hz=wanted.bandwidth_hz,
            squelch_dbfs=wanted.squelch_dbfs,
        )
    needed = wanted.bandwidth_hz + _EDGES_HZ
    return DecoderChannel(
        frequency_hz=wanted.frequency_hz,
        bandwidth_hz=wanted.bandwidth_hz,
        sample_rate_sps=next(rate for rate in _RATES if rate >= needed),
    )


def _band(channel: AudioChannel | DecoderChannel) -> tuple[int, int]:
    """What it takes of the spectrum, from ... to, in hertz."""
    if isinstance(channel, AudioChannel):
        return channel.band
    half = (channel.bandwidth_hz + 1) // 2
    return channel.frequency_hz - half, channel.frequency_hz + half


def _whole(piece: Piece) -> bytes:
    """Its samples, without a rest that is none."""
    return bytes(piece.data[: len(piece.data) // 4 * 4])


def _believable(time_us: int, here: dt.datetime) -> dt.datetime:
    """When the first sample was heard, if the clock there is about right."""
    try:
        heard = dt.datetime.fromtimestamp(time_us / 1e6, dt.UTC)
    except (OverflowError, ValueError, OSError):
        return here
    return heard if abs(heard - here) <= dt.timedelta(minutes=5) else here


def _deleted(record: Recording) -> Recording:
    return msgspec.structs.replace(record, state=RecordingState.DELETED)


def _code_of(exc: OSError) -> str:
    full = exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG)
    return "storage_full" if full else "storage_failed"


def _name(record: Recording) -> str:
    """What a file is called for whoever fetches it. On our own disk it has no such name."""
    how = record.mode.value if record.mode is not None else "iq"
    at = f"{record.started_at:%Y%m%dT%H%M%SZ}"
    return f"{at}-{record.frequency_hz}Hz-{how}{tapes.SUFFIXES[record.kind]}"
