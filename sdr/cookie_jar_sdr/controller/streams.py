"""What goes to the pages by itself: how the radios, the scans and the decoders are, which
signals were heard and what was understood, the spectra and the sound."""

from __future__ import annotations

import asyncio
import logging
import math
import weakref
from collections.abc import Callable, Iterable
from typing import Final, NamedTuple

import msgspec
from aiohttp import web

from ..contracts import (
    ContractError,
    DecoderInstance,
    DecoderResult,
    DeviceStatus,
    ReceiverLease,
    Recording,
    ScanJob,
    SessionState,
    SignalEvent,
    now,
)
from ..contracts.streaming import AudioChannel, Peaks
from ..interface import Radio, Role, stream
from ..interface.operations import LISTEN, STREAM
from ..link import Caller
from ..link.wire import Throttle
from ..store import StoreError
from .access import Principal
from .desk import Desk
from .feeds import Feeds, Viewer
from .notices import Rule, read_rule
from .registry import Registry

log = logging.getLogger(__name__)

MOST_PAGES: Final = 64
MOST_OF_ONE_PERSON: Final = 8
MOST_WATCHES: Final = 8

_TICK_S: Final = 0.25
#: A page that hears nothing for longer than this and a bit knows that it is cut off.
_REPEAT_S: Final = 2.0
#: Whether everybody is still allowed to look is asked this often at least.
_LOOK_AGAIN_S: Final = 10.0
#: If it cannot be asked for so long, nobody is.
_BLIND_S: Final = 60.0
#: If a right has changed and that cannot be read for so long, nobody hears anything.
_DEAF_S: Final = 1.5
#: Whoever listens to a radio again after so long begins anew, for the audit log.
_A_PAUSE_S: Final = 600.0
#: Messages that may wait for a page before it gets no more news.
_ENOUGH: Final = 64
#: Messages in a second from a page. A new view counts as many of them.
_FROM_A_PAGE: Final = 1_000
_A_NEW_VIEW: Final = 20
_ANY_TIME: Final = now()


class _Told(NamedTuple):
    """What a page was told last about a radio."""

    radio: Radio
    #: Its session, and how that is.
    session: tuple[str, SessionState, str | None] | None
    status: DeviceStatus
    lease: ReceiverLease | None
    at: float


class _News[R]:
    """What was heard since the pages were told last. What is over does not come again, so a
    page that is too slow is told that it does not know everything."""

    def __init__(self, most: int, message: Callable[[tuple[R, ...], bool], stream.ToPage]) -> None:
        self._most = most
        self._message = message
        self._waiting: dict[str, R] = {}
        #: Pages for which something was left out.
        self._missed: weakref.WeakSet[PageStream] = weakref.WeakSet()

    def add(self, key: str, record: R) -> None:
        self._waiting[key] = record

    def take(self) -> tuple[R, ...]:
        some, self._waiting = tuple(self._waiting.values()), {}
        return some

    def tell(self, page: PageStream, some: tuple[R, ...]) -> None:
        missed = page in self._missed
        if page.waiting >= _ENOUGH:
            if some:
                self._missed.add(page)
        elif some or missed:
            page.send(self._message(some[-self._most :], missed or len(some) > self._most))
            self._missed.discard(page)


class PageStream(Viewer[stream.FromPage]):
    """The connection of one page, on behalf of whoever is signed in there."""

    def __init__(
        self,
        socket: web.WebSocketResponse,
        principal: Principal,
        caller: Caller,
        clock: Callable[[], float],
    ) -> None:
        super().__init__(socket, stream.FROM_PAGE, "a page", strict=True)
        self.principal = principal
        self.caller = caller
        self.watches = {}
        #: When it listened to a radio last. The audit log has a line for each beginning.
        self.heard: dict[str, float] = {}
        #: Whether somebody has looked who this is since the page is there.
        self.is_known = False
        self.told: dict[str, _Told] = {}
        #: The same about the scans.
        self.told_scans: dict[str, ScanJob] = {}
        #: And about the recordings, with the time.
        self.told_recordings: dict[str, tuple[Recording, float]] = {}
        #: And about the decoders, with the time.
        self.told_decoders: dict[str, tuple[DecoderInstance, float]] = {}
        #: When it heard last that this is all.
        self.all_told_at: float | None = None
        #: Whether anything was drawn since this was last looked at. Only that is use of
        #: a sign-in: a forgotten page behind another one draws nothing.
        self.has_drawn = False
        self._throttle = Throttle(_FROM_A_PAGE, clock)

    async def _came(self, length: int) -> None:
        await self._throttle.wait()
        self._throttle.add(1)

    def on_behalf_of(self, number: int) -> str:
        return self.principal.user.user_id

    def found(self, number: int, peaks: Peaks) -> None:
        self.note(number, stream.StrongestSignals(subscription=number, found=peaks))

    def silent(self, number: int, code: str | None, detail: str) -> None:
        self.note(number, stream.Silent(subscription=number, code=code, detail=detail))

    def gone(self, number: int) -> None:
        self.refuse(number, ContractError("not_found"))

    def refuse(self, number: int, exc: ContractError) -> None:
        """This cannot be watched or listened to."""
        self.send(stream.WatchRefused(subscription=number, code=exc.code, detail=exc.detail))

    def charge(self) -> None:
        """This page wants another view or channel, which is work for several others."""
        self._throttle.add(_A_NEW_VIEW)

    def finish(self, code: str, detail: str = "") -> None:
        """Say why this ends, and end it."""
        self.send(stream.Ended(code=code, detail=detail))
        self.end()


class Streams:
    """All pages, and what they watch."""

    def __init__(
        self, desk: Desk, registry: Registry, feeds: Feeds, clock: Callable[[], float]
    ) -> None:
        self._desk = desk
        self._registry = registry
        self._feeds = feeds
        self._clock = clock
        self._pages: set[PageStream] = set()
        #: The scans that there are.
        self.scans: Callable[[], Iterable[ScanJob]] = lambda: ()
        #: The decoders that there are.
        self.decoders: Callable[[], Iterable[DecoderInstance]] = lambda: ()
        #: The recordings that are being made, and those that have changed just now.
        self.recordings: Callable[[], Iterable[Recording]] = lambda: ()
        self._signals = _News[SignalEvent](
            stream.MOST_SIGNALS,
            lambda some, missed: stream.SignalsHeard(events=some, missed=missed),
        )
        self._results = _News[DecoderResult](
            stream.MOST_RESULTS,
            lambda some, missed: stream.ResultsHeard(results=some, missed=missed),
        )
        #: Whether to look soon who may still look, and at what.
        self._look_soon = False
        #: How often a right may have changed, how many of these changes are known here, and
        #: since when there is one that is not.
        self._changes = self._known = 0
        self._behind_since = 0.0
        self._looking = asyncio.Lock()
        self._looked_at = clock()
        #: What may be listened to. Before it is read, nothing.
        self._rule = Rule()

    async def load(self) -> None:
        """Read what may be listened to."""
        self._rule = await self._desk.database.run(read_rule)

    # --- pages ---

    async def serve_page(self, page: PageStream) -> None:
        """Work with a page until the connection ends."""
        writer = asyncio.create_task(page.write_until_over())
        try:
            self._let_in(page)
            self._tell(page, {}, tuple(self.scans()))
            while (message := await page.receive()) is not None:
                if isinstance(message, stream.Drawn):
                    page.has_drawn = True
                    page.took(message.subscription, message.sequence)
                elif isinstance(message, stream.Unwatch):
                    self._feeds.unfollow(page, message.subscription)
                elif page.over:
                    continue
                elif isinstance(message, stream.Listen):
                    page.charge()
                    await self._listen(page, message)
                else:
                    page.charge()
                    self._follow(page, message)
        except ContractError as exc:
            page.finish(exc.code, exc.detail)
        finally:
            self._pages.discard(page)
            self._feeds.leave(page)
            page.end()
            await writer

    def _let_in(self, page: PageStream) -> None:
        person = page.principal.user.user_id
        theirs = sum(other.principal.user.user_id == person for other in self._pages)
        if len(self._pages) >= MOST_PAGES or theirs >= MOST_OF_ONE_PERSON:
            raise ContractError("too_many", "open pages")
        self._pages.add(page)
        # Between the check of the key and here something may have changed.
        self._look_soon = True

    def _follow(self, page: PageStream, wanted: stream.Watch) -> None:
        self._feeds.unfollow(page, wanted.subscription)
        try:
            self._registry.radio(wanted.device_id)
            if len(page.watches) >= MOST_WATCHES:
                raise ContractError("too_many", "watches of one page")
            self._feeds.follow(page, wanted.subscription, wanted.device_id, wanted.view)
        except ContractError as exc:
            page.refuse(wanted.subscription, exc)

    async def _listen(self, page: PageStream, wanted: stream.Listen) -> None:
        number, device_id = wanted.subscription, wanted.device_id
        try:
            if not self._is_up_to_date(page):
                # Somebody accepts the notice, and listens at once.
                await self._look_again(only_if=lambda: not self._is_up_to_date(page))
            self._registry.radio(device_id)
            self._may_hear(page, device_id, wanted.channel)
            if number not in page.watches and len(page.watches) >= MOST_WATCHES:
                raise ContractError("too_many", "watches of one page")
            if self._clock() - page.heard.get(device_id, -math.inf) > _A_PAUSE_S:
                await self._desk.write_down(LISTEN, page.principal, page.caller.address, device_id)
                # That took a moment, and something may have changed.
                self._may_hear(page, device_id, wanted.channel)
            self._feeds.listen(page, number, device_id, wanted.channel)
            page.heard[device_id] = self._clock()
        except ContractError as exc:
            self._feeds.unfollow(page, number)
            page.refuse(number, exc)

    def _is_up_to_date(self, page: PageStream) -> bool:
        """Whether everything is known here that says what this page may hear."""
        return page.is_known and self._known == self._changes

    def _may_hear(self, page: PageStream, device_id: str, channel: AudioChannel) -> None:
        """Refuse what this page may not hear, or what nobody knows about."""
        if page.over:
            raise ContractError("not_signed_in")
        if not self._is_up_to_date(page):
            raise ContractError("unavailable")
        if not page.principal.role.includes(Role.OPERATOR):
            raise ContractError("not_allowed", "needs the role operator")
        radio = self._registry.radios.get(device_id)
        self._rule.check(*channel.band, () if radio is None else radio.corrections_ppm)

    def heard(self, event: SignalEvent) -> None:
        """Tell every page of this signal soon."""
        self._signals.add(event.event_id, event)

    def understood(self, result: DecoderResult) -> None:
        """Tell every page of this result soon."""
        self._results.add(result.result_id, result)

    def disconnect_all(self) -> None:
        """The controller stops. Everybody comes back when it is there again."""
        for page in list(self._pages):
            page.finish("unavailable")

    # --- by the clock ---

    async def run(self) -> None:
        """Tell the pages what has changed, and end those that may not look any more. The
        one does not wait for the other, because the database can be slow."""
        async with asyncio.TaskGroup() as both:
            both.create_task(self._keep_telling())
            both.create_task(self._keep_asking())

    async def _keep_telling(self) -> None:
        while True:
            await asyncio.sleep(_TICK_S)
            try:
                self.tick()
            except Exception:
                log.exception("the pages could not be told; tried again")

    async def _keep_asking(self) -> None:
        while True:
            await asyncio.sleep(_TICK_S)
            late = self._clock() - self._looked_at >= _LOOK_AGAIN_S
            if self._look_soon or self._known != self._changes or late:
                try:
                    await self._look_again()
                except Exception:
                    log.exception("the rights of the open pages could not be read; tried again")

    def tick(self) -> None:
        if self._clock() - self._looked_at >= _BLIND_S:
            for page in self._pages:
                page.finish("unavailable")
        if self._known != self._changes and self._clock() - self._behind_since >= _DEAF_S:
            for page in self._pages:
                self._silence(page)
        self._feeds.tidy()
        records: dict[tuple[str, bool], Radio] = {}
        scans = tuple(self.scans())
        signals, results = self._signals.take(), self._results.take()
        for page in self._pages:
            self._tell(page, records, scans)
            self._signals.tell(page, signals)
            self._results.tell(page, results)
            for feed in page.watches.values():
                if feed.is_sound:
                    page.heard[feed.device_id] = self._clock()

    def _tell(
        self,
        page: PageStream,
        records: dict[tuple[str, bool], Radio],
        scans: tuple[ScanJob, ...],
    ) -> None:
        """Send what is new to this page. It is compared with what the page was told last,
        so a page that is slow now misses nothing later."""
        moment = self._clock()
        for device_id in [i for i in page.told if i not in self._registry.radios]:
            del page.told[device_id]
            page.send(stream.RadioRemoved(device_id=device_id))
        with_place = page.principal.role is Role.ADMINISTRATOR
        for device_id, radio in self._registry.radios.items():
            if page.waiting >= _ENOUGH:
                return
            record = records.get((device_id, with_place))
            if record is None:
                record = self._registry.radio_record(radio, with_place=with_place)
                records[device_id, with_place] = record
            fresh = _told(record, moment)
            before = page.told.get(device_id)
            if before is None or before[:2] != fresh[:2]:
                page.send(stream.RadioNow(radio=record))
            elif before[2:4] != fresh[2:4] or moment - before.at >= _REPEAT_S:
                page.send(stream.RadioStatus(status=record.status, lease=record.lease))
            else:
                continue
            page.told[device_id] = fresh
        for job in scans:
            if page.waiting >= _ENOUGH:
                return
            if page.told_scans.get(job.job_id) != job:
                page.send(stream.ScanNow(job=job))
        page.told_scans = {job.job_id: job for job in scans}
        if not self._tell_decoders(page, moment) or not self._tell_recordings(page, moment):
            return
        if page.all_told_at is None or moment - page.all_told_at >= _REPEAT_S:
            page.all_told_at = moment
            page.send(stream.AllTold())

    def _tell_decoders(self, page: PageStream, moment: float) -> bool:
        """Gives whether this page knows all of them now."""
        there = {one.decoder_id: one for one in self.decoders()}
        for decoder_id in [i for i in page.told_decoders if i not in there]:
            del page.told_decoders[decoder_id]
            page.send(stream.DecoderRemoved(decoder_id=decoder_id))
        for decoder_id, one in there.items():
            if page.waiting >= _ENOUGH:
                return False
            before, at = page.told_decoders.get(decoder_id, (None, 0.0))
            if before is None or _but_counts(before) != _but_counts(one):
                pass
            elif before == one or moment - at < _REPEAT_S:
                continue
            page.send(stream.DecoderNow(decoder=one))
            page.told_decoders[decoder_id] = one, moment
        return True

    def _tell_recordings(self, page: PageStream, moment: float) -> bool:
        """Gives whether this page knows all of them now."""
        there = {one.recording_id: one for one in self.recordings()}
        for recording_id, one in there.items():
            if page.waiting >= _ENOUGH:
                return False
            before, at = page.told_recordings.get(recording_id, (None, 0.0))
            same = before is not None and before.state is one.state
            # If only the file has grown, that is told now and then.
            if same and (before == one or moment - at < _REPEAT_S):
                continue
            page.send(stream.RecordingNow(recording=one))
            page.told_recordings[recording_id] = one, moment
        page.told_recordings = {i: told for i, told in page.told_recordings.items() if i in there}
        return True

    def rights_changed(self) -> None:
        """Somebody's rights may have changed."""
        if self._known == self._changes:
            self._behind_since = self._clock()
        self._changes += 1

    async def _look_again(self, only_if: Callable[[], bool] = lambda: True) -> None:
        """Ask the database who may still look, and what may be listened to. One waits for the
        other, so that what was read first is never taken for the newest."""
        async with self._looking:
            if only_if():
                await self._look()

    async def _look(self) -> None:
        self._look_soon, changes = False, self._changes
        pages = list(self._pages)
        try:
            rule = await self._desk.database.run(read_rule)
            remaining = await self._desk.who_remains(
                STREAM, [(page.caller.secret, page.has_drawn) for page in pages]
            )
        except StoreError as exc:
            log.warning("the rights of the open pages could not be read: %s", exc)
            self._look_soon = True
            return
        self._looked_at, self._rule = self._clock(), rule
        self._known, self._behind_since = changes, self._looked_at
        for page, principal in zip(pages, remaining, strict=True):
            page.has_drawn, page.is_known = False, True
            if isinstance(principal, ContractError):
                page.finish(principal.code, principal.detail)
                continue
            if principal.role is not page.principal.role:
                # An administrator sees more of a radio than others do.
                page.told.clear()
            page.principal = principal
        for page in self._pages:
            self._silence(page)

    def _silence(self, page: PageStream) -> None:
        """End what this page may not hear any more."""
        for number, feed in list(page.watches.items()):
            if isinstance(feed.wanted, AudioChannel):
                try:
                    self._may_hear(page, feed.device_id, feed.wanted)
                except ContractError as exc:
                    self._feeds.unfollow(page, number)
                    page.heard.pop(feed.device_id, None)
                    page.refuse(number, exc)

    def corrected(self, device_id: str) -> None:
        """The frequencies of a radio are other ones from now on."""
        for page in self._pages:
            if any(feed.device_id == device_id for feed in page.watches.values()):
                self._silence(page)


def _but_counts(one: DecoderInstance) -> DecoderInstance:
    return msgspec.structs.replace(
        one, results=0, refused=0, restarts=0, lost_samples=0, last_result_at=None
    )


def _told(record: Radio, moment: float) -> _Told:
    """The record without what is different each time that one looks."""
    device, status, session = record.device, record.status, record.session
    return _Told(
        msgspec.structs.replace(
            record,
            device=msgspec.structs.replace(device, last_seen_at=None),
            status=DeviceStatus(device_id=device.device_id, at=_ANY_TIME, state=status.state),
            lease=None,
            session=None,
        ),
        None if session is None else (session.session_id, session.state, session.error),
        msgspec.structs.replace(status, at=_ANY_TIME),
        record.lease,
        moment,
    )
