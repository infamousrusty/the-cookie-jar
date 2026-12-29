"""The scans that there are, and the one service that works on them.

A scan is a thing of the controller: it is stored, a person starts and stops it, and it
waits for its radio like everybody else. The scanner gets the work, says where to tune to
and what it finds, and can do nothing else. If it goes away, the scans wait for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import Callable, Coroutine, Iterator
from typing import Final

import msgspec
from aiohttp import web

from ..contracts import (
    ContractError,
    FrequencyBookmark,
    IdKind,
    LeasePurpose,
    Lockout,
    ReceiverConfiguration,
    ScanJob,
    ScanProfile,
    ScanState,
    SignalEvent,
    as_plain,
    decode,
    encode,
    first_id,
    new_id,
    now,
)
from ..interface import ConfigurationChange
from ..interface.scans import ScanAction, ScanOrder, ScanPage, ScanRequest
from ..link import scans as link
from ..link.nodes import Refusal
from ..link.wire import Throttle
from ..store import Database, StoreError, catalogue
from ..store import scans as store
from ..store.devices import Service
from ..store.signals import cut
from ..store.times import DAY, as_time, now_us
from .catalogue import PROFILES
from .desk import Desk, Handler, Reply, Request, Work
from .feeds import Feeds, Viewer
from .notices import LISTENING, RECORDING, need_accepted
from .registry import Registry
from .signals import Signals

log = logging.getLogger(__name__)

#: How a scan is gets stored at once if that matters, and so often otherwise. After a
#: restart it goes on at the place where it was then.
_SAVE_S: Final = 60.0
_AGAIN_S: Final = 10.0
#: The scanner has this long to end a scan by itself.
_PATIENCE_S: Final = 5.0
#: So long is one that has ended told of, so that every page hears of it.
_FAREWELL_S: Final = 10.0
_MOST_LOCKOUTS: Final = 500
#: What the scanner may do at most. It has no reason to do half as much, and it reads
#: what others send: messages in a second, orders that wait, signals that are not over.
_FROM_THE_SCANNER: Final = 5_000
_PIECE: Final = 4_096
_MOST_ORDERS: Final = 256
_MOST_HEARD: Final = 2_000
_NO_SCANNER: Final = "no_scanner"
_TAKEN: Final = {LeasePurpose.MANUAL: "taken_by_person", LeasePurpose.DECODER: "taken_by_decoder"}
#: What the scanner says about a scan. The rest is not its business.
_ITS_WORDS: Final = (
    *("state", "reason", "position_hz", "windows", "heard_share", "round_s", "rounds"),
    *("signals", "event_id", "channel"),
)
#: It does not stay with a signal.
_WITH_NONE: Final = {"event_id": None, "channel": None}


class LiveScan:
    """A scan that has not ended."""

    def __init__(self, job: ScanJob, work: link.Work, number: int, user_id: str | None) -> None:
        self.job = job
        #: Who has started it.
        self.user_id = user_id
        self.work = work
        #: Its frames have this number.
        self.number = number
        #: What the scanner heard last about the radio.
        self.told: link.RadioIs | None = None
        #: The session that this scan has opened. Its settings are those of the scan.
        self.session_id: str | None = None
        #: Signals that are not over.
        self.heard: dict[str, SignalEvent] = {}
        #: A person wants it to pause.
        self.paused = _says_paused(job)
        #: A person has stopped it, and it is over at this time at the latest.
        self.over_at: float | None = None


class ScannerLink(Viewer[link.ScanUp]):
    """The connection of the scanner."""

    def __init__(self, socket: web.WebSocketResponse, clock: Callable[[], float]) -> None:
        super().__init__(socket, link.SCAN_UP, "the scanner")
        self.watches = {}
        self._throttle = Throttle(_FROM_THE_SCANNER, clock)

    async def _came(self, length: int) -> None:
        await self._throttle.wait()
        self._throttle.add(1 + length // _PIECE)

    def on_behalf_of(self, number: int) -> str:
        return f"scan {number}"


class Scans:
    """Everything that has to do with scans on the side of the controller."""

    def __init__(
        self,
        database: Database,
        registry: Registry,
        feeds: Feeds,
        signals: Signals,
        clock: Callable[[], float],
    ) -> None:
        self._database = database
        self._registry = registry
        self._feeds = feeds
        self._signals = signals
        self._clock = clock
        self._live: dict[str, LiveScan] = {}
        self._last_number = 0
        self._link: ScannerLink | None = None
        #: Radios for which a scan is being started.
        self._starting: set[str] = set()
        #: Those that have ended lately, and until when they are told of.
        self._ended: dict[str, tuple[ScanJob, float]] = {}
        #: What is not on the disk yet, and when it shall be.
        self._unsaved: dict[str, ScanJob] = {}
        self._save_at = clock()
        self._tasks: set[asyncio.Task[None]] = set()
        #: Called with every scan as it is now and with who has started it, for whoever
        #: records what it finds.
        self.follow: Callable[[ScanJob, str | None], None] = lambda *_: None

    def handlers(self) -> dict[str, Handler]:
        return {
            "scan_jobs.list": self.page,
            "scan_jobs.read": self.read,
            "scan_jobs.start": self.start,
            "scan_jobs.control": self.control,
        }

    def jobs(self) -> Iterator[ScanJob]:
        """Every scan that has not ended, and those that have ended just now."""
        yield from (scan.job for scan in self._live.values())
        yield from (job for job, _ in self._ended.values())

    async def load(self) -> None:
        """Go on with what had not ended when the controller stopped."""
        for job, work, user_id in await self._database.run(store.unfinished):
            try:
                scan = self._add(job, decode(link.Work, work), user_id)
            except ContractError as exc:
                log.warning("the scan %s cannot go on: %s", job.job_id, exc)
                self._save(_ended(job, ScanState.FAILED, "interrupted"), at_once=True)
                continue
            self._wait_for_scanner(scan)

    async def stop(self) -> None:
        """The controller stops. The scans go on when it is there again."""
        if self._link is not None:
            self._link.end()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        with contextlib.suppress(StoreError):
            await self._save_all()

    # --- what people want ---

    async def page(self, desk: Desk, request: Request) -> Reply:
        query = request.query

        def read(on: Work) -> list[ScanJob]:
            return store.page(on.connection, query.before, query.device_id, query.limit)

        found = await desk.look(request, read)
        full = len(found) == query.limit
        return Reply(
            ScanPage(
                jobs=tuple(self._as_it_is(job) for job in found),
                next=found[-1].job_id if full else None,
            )
        )

    async def read(self, desk: Desk, request: Request) -> Reply:
        job_id = request.places["job_id"]
        found = await desk.look(request, lambda on: store.by_id(on.connection, job_id))
        if found is None:
            raise ContractError("not_found")
        return Reply(self._as_it_is(found))

    def _as_it_is(self, stored: ScanJob) -> ScanJob:
        """What is on the disk can be a minute old."""
        scan = self._live.get(stored.job_id)
        return self._unsaved.get(stored.job_id, stored) if scan is None else scan.job

    async def start(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        wanted: ScanRequest = request.body
        device_id = wanted.device_id
        settings = self._settings(wanted)
        for scan in self._live.values():
            if scan.job.device_id == device_id:
                raise ContractError("in_use", scan.job.name)
        if device_id in self._starting:
            raise ContractError("in_use")

        def begin(on: Work) -> tuple[ScanJob, link.Work, str]:
            if wanted.record:
                need_accepted(on.connection, RECORDING, LISTENING)
            work = _work(on.connection, wanted.profile_id, settings)
            moment = as_time(on.now_us)
            job = ScanJob(
                job_id=new_id(IdKind.JOB),
                profile_id=wanted.profile_id,
                name=work.profile.name,
                device_id=device_id,
                state=ScanState.IDLE,
                records=wanted.record,
                started_at=moment,
                changed_at=moment,
            )
            on.object_id = job.job_id
            user_id = on.person.user.user_id
            store.add(on.connection, job, encode(work).decode(), user_id)
            return job, work, user_id

        self._starting.add(device_id)
        try:
            scan = self._add(*await desk.act(request, begin))
        finally:
            self._starting.discard(device_id)
        if self._link is None:
            self._wait_for_scanner(scan)
        else:
            self._begin(self._link, scan)
        return Reply(scan.job)

    def _settings(self, wanted: ScanRequest) -> ReceiverConfiguration:
        """The settings of the radio, but for the frequency."""
        radio = self._registry.radio(wanted.device_id)
        if radio.row.service is not Service.ENABLED:
            raise ContractError("not_enabled")
        settings = ReceiverConfiguration(
            device_id=wanted.device_id,
            run=0,
            revision=0,
            centre_hz=0,
            sample_rate_sps=wanted.sample_rate_sps,
            delivery=wanted.delivery,
            spectrum_size=wanted.spectrum_size,
            automatic_gain=wanted.automatic_gain,
            gain=wanted.gain,
            correction_ppm=wanted.correction_ppm,
        )
        if radio.row.capabilities is not None:
            radio.row.capabilities.check_settings(settings)
        return settings

    async def control(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        job_id, order = request.places["job_id"], request.body
        if job_id not in self._live:
            found = await desk.look(request, lambda on: store.by_id(on.connection, job_id))
            raise ContractError("not_found" if found is None else "not_running")

        def note(on: Work) -> None:
            on.object_id, on.action = job_id, f"scan_jobs.{order.action}"

        async def carry_out() -> ScanJob:
            # It can have ended while this was written down.
            scan = self._live.get(job_id)
            if scan is None:
                raise ContractError("not_running")
            return await self._control(scan, order)

        return Reply(await desk.carry_out(request, note, carry_out))

    async def _control(self, scan: LiveScan, order: ScanOrder) -> ScanJob:
        action, there = order.action, self._link
        if order.lockout is not None:
            await self._lock_out(scan, order.lockout)
        if there is not None:
            wish = link.Wish(
                job_id=scan.job.job_id,
                action=action,
                lockout=order.lockout,
                event_id=scan.job.event_id,
            )
            there.send(wish)
        if action is ScanAction.STOP:
            if there is None:
                self._end(scan, ScanState.COMPLETED, "stopped")
            elif scan.over_at is None:
                # The scanner may still say how it went, but over it is in any case.
                self._save(_ended(scan.job, ScanState.COMPLETED, "stopped"), at_once=True)
                scan.over_at = self._clock() + _PATIENCE_S
        elif action is ScanAction.PAUSE:
            scan.paused = True
            self._change(scan, state=ScanState.HOLDING, reason="paused", **_WITH_NONE)
        elif action is ScanAction.RESUME and scan.paused:
            scan.paused = False
            self._change(scan, state=ScanState.RESUMING, reason=None)
            if there is None:
                self._wait_for_scanner(scan)
        # What a person wants outlasts a power cut from the moment when they hear that it
        # was done.
        await self._save_all()
        return scan.job

    async def _lock_out(self, scan: LiveScan, lockout: Lockout) -> None:
        lockouts = (*scan.work.lockouts, lockout)
        if len(lockouts) > _MOST_LOCKOUTS:
            raise ContractError("too_many", f"{_MOST_LOCKOUTS} is the most")
        scan.work = msgspec.structs.replace(scan.work, lockouts=lockouts)
        work, job_id = encode(scan.work).decode(), scan.job.job_id
        await self._database.run(lambda c: store.save_work(c, job_id, work))

    # --- how a scan is ---

    def _add(self, job: ScanJob, work: link.Work, user_id: str | None) -> LiveScan:
        self._last_number = (self._last_number + 1) % 2**32
        scan = self._live[job.job_id] = LiveScan(job, work, self._last_number, user_id)
        return scan

    def _change(self, scan: LiveScan, **changes: object) -> None:
        scan.job = msgspec.structs.replace(
            scan.job, **changes, changed_at=max(now(), scan.job.started_at)
        )
        self.follow(scan.job, scan.user_id)
        if scan.over_at is None:
            self._save(scan.job)

    def _wait_for_scanner(self, scan: LiveScan) -> None:
        if not scan.paused:
            self._change(scan, state=ScanState.ACQUIRING, reason=_NO_SCANNER, **_WITH_NONE)

    def _end(self, scan: LiveScan, state: ScanState, reason: str | None) -> None:
        """This scan is over, and everybody hears of it."""
        job_id = scan.job.job_id
        del self._live[job_id]
        self._cut_signals(scan)
        scan.job = _ended(scan.job, state, reason)
        self.follow(scan.job, scan.user_id)
        self._ended[job_id] = (scan.job, self._clock() + _FAREWELL_S)
        self._save(scan.job, at_once=True)
        if self._link is not None:
            self._feeds.unfollow(self._link, scan.number)
            self._link.send(link.Forget(job_id=job_id))
        self._do(self._give(scan))

    def _cut_signals(self, scan: LiveScan) -> None:
        """Nobody listens to these any more."""
        for event in scan.heard.values():
            self._signals.add(cut(event))
        scan.heard.clear()

    async def _give(self, scan: LiveScan) -> None:
        """Give the radio back, if the scan has it."""
        scan.session_id = None
        with contextlib.suppress(ContractError):
            await self._registry.give(scan.job.device_id, scan.job.job_id)

    def _do(self, work: Coroutine[None, None, None]) -> None:
        def done(task: asyncio.Task[None]) -> None:
            self._tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                log.error("an order of the scanner failed", exc_info=task.exception())

        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(done)

    # --- the scanner ---

    async def serve(self, socket: web.WebSocketResponse) -> None:
        """Work with the scanner until the connection ends."""
        there = ScannerLink(socket, self._clock)
        writer = asyncio.create_task(there.write_until_over())
        before, self._link = self._link, there
        if before is not None:
            before.end()
            self._lose(before)
        try:
            for scan in list(self._live.values()):
                self._begin(there, scan)
            while (message := await there.receive()) is not None and self._link is there:
                self._came(there, message)
        except ContractError as exc:
            log.warning("the scanner is cut off: %s", exc)
        finally:
            there.end()
            if self._link is there:
                self._link = None
                self._lose(there)
            await writer

    def _lose(self, there: ScannerLink) -> None:
        self._feeds.leave(there)
        for scan in self._live.values():
            scan.told = None
            self._cut_signals(scan)
            self._wait_for_scanner(scan)

    def _begin(self, there: ScannerLink, scan: LiveScan) -> None:
        there.send(link.Begin(job=scan.job, work=scan.work, number=scan.number))
        self._tell_of_radio(there, scan)

    def _came(self, there: ScannerLink, message: link.ScanUp) -> None:
        if isinstance(message, link.Took):
            there.took(message.number, message.sequence)
            return
        job_id = _job_of(message)
        scan = self._live.get(job_id)
        orders = link.Take | link.Tune | link.Give
        if isinstance(message, orders) and len(self._tasks) >= _MOST_ORDERS:
            raise ContractError("too_many", "orders")
        if isinstance(message, link.Take | link.Tune):
            self._do(self._carry_out(there, scan, message))
        elif scan is None:
            return  # it has ended here in the meantime
        elif isinstance(message, link.Give):
            self._feeds.unfollow(there, scan.number)
            self._do(self._give(scan))
        elif isinstance(message, link.View):
            with contextlib.suppress(ContractError):  # the radio is gone, and it hears that
                self._registry.leases.held_by(scan.job.device_id, job_id)
                self._feeds.follow(there, scan.number, scan.job.device_id, message.view)
        elif isinstance(message, link.JobIs):
            self._is_now(scan, message.job)
        else:
            self._heard(scan, message.event)

    async def _carry_out(
        self, there: ScannerLink, scan: LiveScan | None, order: link.Take | link.Tune
    ) -> None:
        settings, problem = None, None
        try:
            if scan is None:
                raise ContractError("not_found")
            if isinstance(order, link.Take):
                self._take(scan)
            else:
                settings = await self._tune(scan, order.centre_hz)
        except ContractError as exc:
            problem = Refusal(code=exc.code, detail=as_plain(exc.detail))
        except StoreError as exc:
            log.warning("the scan %s cannot open its radio: %s", order.job_id, exc)
            problem = Refusal(code="unavailable")
        there.send(link.Answer(order=order.order, problem=problem, configuration=settings))

    def _take(self, scan: LiveScan) -> None:
        job = scan.job
        name = f"Scan: {job.name}"[:80]
        self._registry.take(job.device_id, LeasePurpose.SCAN, job.job_id, name)

    async def _tune(self, scan: LiveScan, centre_hz: int) -> ReceiverConfiguration:
        """Tune the radio, and open it if this scan has not done that yet."""
        device_id, job_id = scan.job.device_id, scan.job.job_id
        session = self._registry.radio(device_id).open_session
        if session is not None and session.session_id == scan.session_id:
            change = ConfigurationChange(
                run=session.configuration.run,
                revision=session.configuration.revision,
                centre_hz=centre_hz,
            )
            return await self._registry.configure(device_id, job_id, change)
        wanted = msgspec.structs.replace(scan.work.configuration, centre_hz=centre_hz)
        opened = await self._registry.open(device_id, job_id, wanted)
        scan.session_id = opened.session_id
        return opened.configuration

    def _is_now(self, scan: LiveScan, told: ScanJob) -> None:
        if told.state.ended:
            self._change(scan, **{name: getattr(told, name) for name in _ITS_WORDS[2:]})
            self._end(scan, told.state, told.reason)
            return
        words = {name: getattr(told, name) for name in _ITS_WORDS}
        if scan.paused:
            # It may not have heard of that yet.
            words |= {"state": ScanState.HOLDING, "reason": "paused", **_WITH_NONE}
        elif _says_paused(told):
            words |= {"state": ScanState.RESUMING, "reason": None}
        self._change(scan, **words)

    def _heard(self, scan: LiveScan, event: SignalEvent) -> None:
        if (event.job_id, event.device_id) != (scan.job.job_id, scan.job.device_id):
            log.warning("the scanner tells of a signal of another scan")
            return
        if event.event_id > first_id(IdKind.EVENT, (now_us() + DAY) // 1000):
            log.warning("a signal has an id from the future; is the clock right?")
            return
        if event.ended_at is None:
            if len(scan.heard) >= _MOST_HEARD and event.event_id not in scan.heard:
                raise ContractError("too_many", "signals")
            scan.heard[event.event_id] = event
        else:
            scan.heard.pop(event.event_id, None)
        self._signals.add(event)

    def _tell_of_radio(self, there: ScannerLink, scan: LiveScan) -> None:
        """Tell the scanner whether the radio can be had, if that is news."""
        radio = self._registry.radio(scan.job.device_id)
        news = link.RadioIs(
            job_id=scan.job.job_id,
            blocked=self._registry.why_not(radio, scan.job.job_id, _TAKEN),
            capabilities=radio.row.capabilities,
        )
        if news.blocked is not None:
            # What it sees from now on is somebody else's business.
            self._feeds.unfollow(there, scan.number)
        if news != scan.told:
            scan.told = news
            there.send(news)

    # --- by the clock ---

    async def tick(self) -> None:
        """Tell the scanner what is new, and store what has changed."""
        moment = self._clock()
        for scan in list(self._live.values()):
            if scan.job.device_id not in self._registry.radios:
                self._end(scan, ScanState.FAILED, "not_found")
            elif scan.over_at is not None and moment >= scan.over_at:
                self._end(scan, ScanState.COMPLETED, "stopped")
            elif self._link is not None:
                self._tell_of_radio(self._link, scan)
        for job_id in [i for i, (_, until) in self._ended.items() if until <= moment]:
            del self._ended[job_id]
        if moment >= self._save_at:
            try:
                await self._save_all()
            except StoreError as exc:
                log.warning("the scans could not be stored, and it is tried again: %s", exc)
                self._save_at = self._clock() + _AGAIN_S

    def _save(self, job: ScanJob, *, at_once: bool = False) -> None:
        if not self._unsaved:
            self._save_at = self._clock() + _SAVE_S
        if at_once:
            self._save_at = min(self._save_at, self._clock())
        self._unsaved[job.job_id] = job

    async def _save_all(self) -> None:
        if not self._unsaved:
            return
        some, self._unsaved = self._unsaved, {}

        def save(connection: sqlite3.Connection) -> None:
            for job in some.values():
                store.save(connection, job)

        try:
            await self._database.run(save)
        except BaseException:
            self._unsaved = {**some, **self._unsaved}
            raise


def _says_paused(job: ScanJob) -> bool:
    return job.state is ScanState.HOLDING and job.reason == "paused"


def _job_of(message: link.ScanUp) -> str:
    if isinstance(message, link.JobIs):
        return message.job.job_id
    if isinstance(message, link.Heard):
        return message.event.job_id or ""
    return "" if isinstance(message, link.Took) else message.job_id


def _ended(job: ScanJob, state: ScanState, reason: str | None) -> ScanJob:
    at = max(now(), job.started_at)
    return msgspec.structs.replace(
        job, state=state, reason=reason, **_WITH_NONE, changed_at=at, ended_at=at
    )


def _work(
    connection: sqlite3.Connection, profile_id: str, settings: ReceiverConfiguration
) -> link.Work:
    """Everything that the scan needs, as it is now."""
    profile = catalogue.by_id(connection, ScanProfile, profile_id)
    if profile is None:
        raise ContractError("not_found", "no such scan profile")
    places = []
    for bookmark_id in PROFILES.uses(profile):
        bookmark = catalogue.by_id(connection, FrequencyBookmark, bookmark_id)
        if bookmark is not None:
            places.append(
                link.Place(
                    bookmark_id=bookmark_id,
                    frequency_hz=bookmark.frequency_hz,
                    mode=bookmark.mode,
                    bandwidth_hz=bookmark.bandwidth_hz,
                )
            )
    return link.Work(profile=profile, places=tuple(places), configuration=settings)
