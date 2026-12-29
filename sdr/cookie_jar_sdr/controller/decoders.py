"""The decoders that were set up, which radio each of them gets, and what may be kept of what
they say.

A radio works for all of its decoders together, as far as they fit into its band. They have it
whenever no person does, and take it from a scan. While a person has it, they go on with
whatever that person has tuned to. The controller only says what is wanted. The work is done at
the machine with the radio, by programs that know nothing of all this.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import hmac
import logging
import sqlite3
from collections import OrderedDict
from collections.abc import Callable, Iterator
from typing import Final

import msgspec

from ..contracts import (
    ContractError,
    DecoderInstance,
    DecoderResult,
    DecoderState,
    IdKind,
    IdMode,
    LeasePurpose,
    ReceiverConfiguration,
    SessionState,
    new_id,
    now,
)
from ..interface.decoders import DecoderList, KindList, ResultPage
from ..kinds import KINDS, Kind
from ..kinds.fields import can_be, is_a_name
from ..link.decoders import MOST_JOBS, DecoderChannel, DecoderWork, Reading, Understood, WorkerIs
from ..link.media import Silent
from ..store import Database, History, StoreError
from ..store import decoders as store
from .area import Fence
from .desk import Desk, Handler, Reply, Request, Work
from .feeds import Decoding, Feeds, HeardOfWork
from .keeping import Keeper
from .leases import RENEW_S
from .notices import DECODING, is_accepted
from .registry import LiveRadio, Registry
from .tuning import Tuning, tune

log = logging.getLogger(__name__)

MOST: Final = 64
MOST_OF_ONE_RADIO: Final = 8
#: How long to wait after the radio could not be had, or not be set.
_AGAIN_S: Final = 2.0
_AGAIN_AT_MOST_S: Final = 60.0
#: Things of which it is remembered when they were stored last.
_MOST_KNOWN: Final = 20_000
#: The clock of a node may be off by so much. What it says beyond that is not believed.
_OFF_BY: Final = dt.timedelta(minutes=5)
_MOST_COUNTED: Final = 2**53 - 1
_KEY: Final = "decoders"
_TAKEN: Final = {LeasePurpose.MANUAL: "taken_by_person"}


class LiveDecoder:
    """One decoder, and what is known of its work."""

    def __init__(self, record: DecoderInstance, kind: Kind) -> None:
        self.record = record
        self.kind = kind
        self.decoding: Decoding | None = None
        self.worker: WorkerIs | None = None
        #: Why it hears nothing, if it hears nothing.
        self.silent: str | None = None
        #: Whether anything was said about that since the work began.
        self.is_heard = False
        #: Left out by us, and not by the worker.
        self.refused = 0
        self.outside = 0
        self.fence: Fence | None = None
        #: Whether the radio is set for this one too, when the decoders have it.
        self.fits = True

    @property
    def channel(self) -> DecoderChannel:
        place = self.kind.place(self.record.frequency_hz)
        if place is None:
            raise ContractError("out_of_range", "frequency_hz")
        return DecoderChannel(
            frequency_hz=place.frequency_hz,
            bandwidth_hz=place.bandwidth_hz,
            sample_rate_sps=place.sample_rate_sps,
            sound=self.kind.wants_sound,
        )

    @property
    def wants_radio(self) -> bool:
        return self.decoding is not None and self.record.state is not DecoderState.FAILED

    def forget_work(self) -> None:
        self.worker, self.silent, self.is_heard = None, None, False


class _Shared:
    """A radio, on behalf of all of its decoders."""

    def __init__(self) -> None:
        #: The decoder in whose name it is reserved.
        self.holder_id: str | None = None
        #: The settings that it was opened with. Nobody else changes them meanwhile.
        self.asked: ReceiverConfiguration | None = None
        self.renew_at = 0.0
        self.again_at = 0.0
        self.attempts = 0
        #: Why it did not work the last time.
        self.problem: str | None = None
        self.task: asyncio.Task[None] | None = None


class Decoders:
    """Everything that has to do with decoders on the side of the controller."""

    def __init__(
        self,
        database: Database,
        history: History,
        registry: Registry,
        feeds: Feeds,
        clock: Callable[[], float],
    ) -> None:
        self._database = database
        self._history = history
        self._registry = registry
        self._feeds = feeds
        self._clock = clock
        self.keeper = Keeper(history, store.TABLE, store.save, clock)
        self._live: dict[str, LiveDecoder] = {}
        self._shared: dict[str, _Shared] = {}
        self._key = b""
        self._accepted = False
        #: Whether the notice may have been accepted or withdrawn since it was read.
        self._look_soon = False
        #: When something was stored last.
        self._stored: OrderedDict[tuple[object, ...], float] = OrderedDict()
        #: Called with every result as it comes, for the pages.
        self.tell: Callable[[DecoderResult], None] = lambda _: None

    def handlers(self) -> dict[str, Handler]:
        return {
            "decoder_kinds.list": self.kinds,
            "decoders.list": self.all,
            "decoders.create": self.create,
            "decoders.change": self.change,
            "decoders.remove": self.remove,
            "decoder_results.list": self.results,
        }

    def records(self) -> Iterator[DecoderInstance]:
        """Every decoder as it is now, the oldest first."""
        yield from (one.record for one in self._live.values())

    async def load(self) -> None:
        def read(on: sqlite3.Connection) -> tuple[bool, bytes, list[DecoderInstance]]:
            return is_accepted(on, DECODING), store.own_key(on, _KEY), store.rows(on)

        self._accepted, self._key, records = await self._database.run(read)
        for record in records:
            self._put(record)

    async def stop(self) -> None:
        """The controller stops, and with it all reservations."""
        tasks = [shared.task for shared in self._shared.values() if shared.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- what people want ---

    async def kinds(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        return Reply(KindList(kinds=tuple(kind.published for kind in KINDS.values())))

    async def all(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        return Reply(DecoderList(decoders=tuple(self.records())))

    async def create(self, desk: Desk, request: Request) -> Reply:
        given = msgspec.structs.asdict(request.body)

        def create(on: Work) -> DecoderInstance:
            record = DecoderInstance(
                **given,
                decoder_id=new_id(IdKind.DECODER),
                state=DecoderState.STOPPED,
                changed_at=now(),
            )
            on.object_id = record.decoder_id
            others = store.rows(on.connection)
            of_radio = sum(other.device_id == record.device_id for other in others)
            if len(others) >= MOST or of_radio >= MOST_OF_ONE_RADIO:
                raise ContractError("too_many", "decoders")
            self._store(on, record, others, is_new=True)
            return record

        record = await desk.act(request, create)
        return Reply(self._put(record))

    async def change(self, desk: Desk, request: Request) -> Reply:
        decoder_id, wanted = request.places["decoder_id"], request.body
        if all(value is None for value in msgspec.structs.astuple(wanted)):
            raise ContractError("bad_record", "nothing to change")

        def change(on: Work) -> DecoderInstance:
            others = store.rows(on.connection)
            before = next((one for one in others if one.decoder_id == decoder_id), None)
            if before is None:
                raise ContractError("not_found")
            on.object_id = decoder_id
            record: DecoderInstance = wanted.applied_to(before)
            others.remove(before)
            self._store(on, record, others)
            return record

        record = await desk.act(request, change)
        return Reply(self._put(record))

    def _store(
        self,
        on: Work,
        record: DecoderInstance,
        others: list[DecoderInstance],
        *,
        is_new: bool = False,
    ) -> None:
        """Store it, if there can be a decoder like this."""
        kind = KINDS.get(record.kind)
        if kind is None:
            raise ContractError("not_found", "no such kind of decoder")
        if kind.published.locked is not None:
            raise ContractError("not_offered", kind.published.locked)
        if kind.place(record.frequency_hz) is None:
            raise ContractError("out_of_range", "frequency_hz")
        if record.area is not None and not kind.tells_places:
            raise ContractError("not_offered", "this kind does not tell where anything is")
        if record.enabled or is_new:
            # Whoever wants less than there is can have that at any time.
            self._may_work(on, record, others)
        for other in others:
            if (other.kind, other.device_id, other.frequency_hz) == (
                *(record.kind, record.device_id, record.frequency_hz),
            ):
                raise ContractError("name_taken", other.name)
        store.put(on.connection, record)

    def _may_work(self, on: Work, record: DecoderInstance, others: list[DecoderInstance]) -> None:
        if not is_accepted(on.connection, DECODING):
            raise ContractError("notice_needed", DECODING.name)
        radio = self._registry.radio(record.device_id).row
        if radio.capabilities is not None:
            radio.capabilities.check_gain(record.gain, automatic=record.automatic_gain)
        radios = self._registry.radios
        there = sum(
            other.kind == record.kind
            and other.enabled
            and other.device_id in radios
            and radios[other.device_id].row.node_id == radio.node_id
            for other in others
        )
        if there >= MOST_JOBS:
            raise ContractError("too_many", "decoders of this kind at one machine")

    async def remove(self, desk: Desk, request: Request) -> Reply:
        decoder_id = request.places["decoder_id"]

        def remove(on: Work) -> None:
            on.object_id = decoder_id
            if not store.remove(on.connection, decoder_id):
                raise ContractError("not_found")

        await desk.act(request, remove)
        self._forget(decoder_id)
        return Reply()

    async def results(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        await self.keeper.save()
        query = request.query
        found = await self._history.run(lambda c: store.page(c, query))
        full = len(found) == query.limit
        return Reply(ResultPage(results=tuple(found), next=found[-1].result_id if full else None))

    # --- the work ---

    def _put(self, record: DecoderInstance) -> DecoderInstance:
        """This decoder is set up like this from now on, and begins anew."""
        before = self._live.get(record.decoder_id)
        if before is not None:
            self._stop_work(before)
        # What is stored says nothing about how it is.
        record = msgspec.structs.replace(record, state=DecoderState.STOPPED)
        kind = KINDS.get(record.kind)
        if kind is None or kind.published.locked or kind.place(record.frequency_hz) is None:
            log.warning("the decoder %s is not offered any more", record.decoder_id)
            self._live.pop(record.decoder_id, None)
            return record
        one = self._live[record.decoder_id] = LiveDecoder(record, kind)
        if record.area is not None:
            one.fence = Fence(record.area, self._clock)
        self._begin_work(one)
        shared = self._shared.setdefault(record.device_id, _Shared())
        shared.again_at, shared.attempts = 0.0, 0
        self._look_at(one)
        return one.record

    def _begin_work(self, one: LiveDecoder) -> None:
        if not one.record.enabled or not self._accepted:
            return
        record = one.record
        work = DecoderWork(
            kind=record.kind,
            channel=one.channel,
            limits=record.limits,
            every_s=one.kind.every_s,
            tells_all=one.kind.tells_all,
        )

        def tell(message: HeardOfWork) -> None:
            self._heard(one, message)

        one.forget_work()
        one.decoding = self._feeds.decode(record.device_id, work, tell)

    def _stop_work(self, one: LiveDecoder) -> None:
        if one.decoding is not None:
            self._feeds.call_back(one.decoding)
            one.decoding = None
        one.forget_work()

    def _forget(self, decoder_id: str) -> None:
        one = self._live.pop(decoder_id, None)
        if one is not None:
            self._stop_work(one)

    def _heard(self, one: LiveDecoder, message: HeardOfWork) -> None:
        if message is None:
            one.forget_work()
        elif isinstance(message, WorkerIs):
            one.worker = message
        elif isinstance(message, Silent):
            one.silent, one.is_heard = message.code, True
        else:
            self._understood(one, message)
            return
        self._look_at(one)

    # --- what was understood ---

    def _understood(self, one: LiveDecoder, message: Understood) -> None:
        record = one.record
        radio = self._registry.radios.get(record.device_id)
        if radio is None:
            return
        for reading in message.readings:
            try:
                result = self._result(one, reading, simulated=radio.row.found.simulated)
            except (ContractError, ValueError):
                one.refused = min(_MOST_COUNTED, one.refused + 1)
                continue
            if one.fence is not None and not one.fence.lets_through(result):
                one.outside = min(_MOST_COUNTED, one.outside + 1)
                continue
            one.record = msgspec.structs.replace(
                one.record,
                results=min(_MOST_COUNTED, one.record.results + 1),
                last_result_at=result.heard_at,
            )
            self.tell(result)
            if self._is_worth_keeping(one, result):
                self.keeper.keep(result.result_id, result)

    def _result(self, one: LiveDecoder, reading: Reading, *, simulated: bool) -> DecoderResult:
        """The reading as it may be kept, or a refusal."""
        published, record = one.kind.published, one.record
        about = next((s for s in published.subjects if s.kind == reading.subject_kind), None)
        if about is None:
            raise ContractError("bad_record", "subject_kind")
        subject = reading.subject
        if about.id_mode is IdMode.NONE:
            subject = ""
        elif not subject:
            raise ContractError("bad_record", "subject")
        elif about.id_mode is IdMode.HASHED:
            subject = self._code_for(record.kind, about.kind, subject)
        elif not is_a_name(record.kind, about.kind, subject):
            raise ContractError("out_of_range", "subject")
        fields = {name: reading.fields[name] for name in about.fields if name in reading.fields}
        for name, value in fields.items():
            if not can_be(name, value):
                raise ContractError("out_of_range", name)
        channel = one.channel
        frequency_hz = reading.frequency_hz or channel.frequency_hz
        if abs(frequency_hz - channel.frequency_hz) > channel.sample_rate_sps // 2:
            raise ContractError("out_of_range", "frequency_hz")
        return DecoderResult(
            result_id=new_id(IdKind.RESULT),
            decoder_id=record.decoder_id,
            device_id=record.device_id,
            heard_at=_believable(reading.heard_us),
            subject_kind=about.kind,
            subject=subject,
            id_mode=about.id_mode,
            content=published.content,
            frequency_hz=frequency_hz,
            level_dbfs=reading.level_dbfs,
            snr_db=reading.snr_db,
            fields=fields,
            text_length=reading.text_length,
            simulated=simulated,
        )

    def _code_for(self, kind: str, subject_kind: str, subject: str) -> str:
        """The same thing always has the same code here, and another one elsewhere."""
        words = "\0".join((kind, subject_kind, subject)).encode()
        return hmac.new(self._key, words, hashlib.sha256).hexdigest()[:16]

    def _is_worth_keeping(self, one: LiveDecoder, result: DecoderResult) -> bool:
        """An aircraft says where it is twice a second for an hour."""
        moment = self._clock()
        same: tuple[object, ...] = (
            *(result.decoder_id, result.subject_kind),
            result.subject or str(result.fields.get("model")),
        )
        if not one.kind.tells_all:
            same += tuple(result.fields)
        stored = self._stored.get(same)
        # Something comes a moment early now and then.
        if stored is not None and moment - stored < one.kind.kept_every_s - one.kind.every_s / 2:
            return False
        self._stored[same] = moment
        self._stored.move_to_end(same)
        while len(self._stored) > _MOST_KNOWN:
            self._stored.popitem(last=False)
        return True

    # --- by the clock ---

    def rights_changed(self) -> None:
        """The notice may have been accepted or withdrawn."""
        self._look_soon = True

    async def tick(self) -> None:
        """See to it that every radio does what its decoders need."""
        if self._look_soon:
            await self._look_at_notice()
        for one in list(self._live.values()):
            if one.record.device_id not in self._registry.radios:
                self._forget(one.record.decoder_id)
        for device_id, shared in list(self._shared.items()):
            if device_id not in self._registry.radios:
                del self._shared[device_id]
            elif shared.task is None and self._has_to_act(device_id, shared):
                shared.task = asyncio.create_task(self._arrange(device_id, shared))
        for one in self._live.values():
            self._look_at(one)
        await self.keeper.tick()

    async def _look_at_notice(self) -> None:
        self._look_soon = False
        try:
            accepted = await self._database.run(lambda c: is_accepted(c, DECODING))
        except StoreError as exc:
            log.warning("whether decoding is allowed could not be read: %s", exc)
            # It may have been withdrawn, and nobody can say that it was not.
            accepted, self._look_soon = False, True
        if accepted is not self._accepted:
            self._accepted = accepted
            for one in self._live.values():
                self._stop_work(one)
                self._begin_work(one)

    def _of(self, device_id: str) -> list[LiveDecoder]:
        """The decoders that want to have this radio."""
        return [
            one
            for one in self._live.values()
            if one.record.device_id == device_id and one.wants_radio
        ]

    def _wanted(self, radio: LiveRadio) -> ReceiverConfiguration | None:
        """How this radio should be set for its decoders."""
        some = self._of(radio.row.device_id)
        tuning, heard = tune([one.channel for one in some], radio.row.capabilities)
        for place, one in enumerate(some):
            one.fits = place in heard
        if tuning is None:
            return None
        first = some[min(heard)].record
        return _settings(first, tuning)

    def _has_to_act(self, device_id: str, shared: _Shared) -> bool:
        """Whether there is something to do for this radio now."""
        moment = self._clock()
        radio = self._registry.radio(device_id)
        lease = self._registry.leases.of(device_id)
        ours = lease is not None and lease.holder_id == shared.holder_id
        if not ours:
            shared.holder_id = shared.asked = None
        wanted = self._wanted(radio)
        if wanted is None:
            return ours
        if moment < shared.again_at:
            return False
        if ours:
            return moment >= shared.renew_at or not _is_set(radio, shared, wanted)
        if lease is not None and lease.purpose is not LeasePurpose.SCAN:
            return False
        return self._registry.why_not(radio, "", {LeasePurpose.SCAN: ""}) in (None, "")

    async def _arrange(self, device_id: str, shared: _Shared) -> None:
        """Get the radio, keep it, set it, or give it back."""
        try:
            await self._do(device_id, shared)
            shared.problem, shared.attempts = None, 0
            # Also if it goes wrong right after that.
            shared.again_at = self._clock() + _AGAIN_S
        except (ContractError, StoreError) as exc:
            shared.problem = exc.code if isinstance(exc, ContractError) else "unavailable"
            wait_s = min(_AGAIN_AT_MOST_S, _AGAIN_S * 2**shared.attempts)
            shared.again_at = self._clock() + wait_s
            shared.attempts = min(shared.attempts + 1, 10)
            log.info("the decoders of %s cannot work: %s", device_id, exc)
            # Somebody else may have a use for it in the meantime.
            await self._give(device_id, shared)
        except Exception:
            log.exception("the decoders of %s could not be looked after", device_id)
            shared.again_at = self._clock() + _AGAIN_AT_MOST_S
        finally:
            shared.task = None

    async def _do(self, device_id: str, shared: _Shared) -> None:
        radio = self._registry.radio(device_id)
        wanted = self._wanted(radio)
        if wanted is None:
            await self._give(device_id, shared)
            return
        if shared.holder_id is None:
            holder = self._of(device_id)[0].record.decoder_id
        else:
            holder = shared.holder_id
        name = f"Decoders: {', '.join(one.record.name for one in self._of(device_id))}"[:80]
        self._registry.take(device_id, LeasePurpose.DECODER, holder, name.rstrip())
        shared.holder_id, shared.renew_at = holder, self._clock() + RENEW_S
        if not _is_set(radio, shared, wanted):
            shared.asked = None
            await self._registry.open(device_id, holder, wanted)
            shared.asked = wanted

    async def _give(self, device_id: str, shared: _Shared) -> None:
        holder, shared.holder_id, shared.asked = shared.holder_id, None, None
        if holder is not None:
            with contextlib.suppress(ContractError):
                await self._registry.give(device_id, holder)

    # --- how a decoder is ---

    def _look_at(self, one: LiveDecoder) -> None:
        """Bring the record into line with what is known."""
        state, reason = self._state_of(one)
        worker, record = one.worker, one.record
        changes: dict[str, object] = {
            "state": state,
            "reason": reason,
            "outside": one.outside,
            # What it has heard before the radio went elsewhere says nothing about now.
            "reception": worker.reception if worker and state is DecoderState.RUNNING else None,
        }
        if worker is not None:
            changes |= {
                "program_version": worker.version or record.program_version,
                "restarts": worker.restarts,
                "refused": min(_MOST_COUNTED, worker.refused + one.refused),
                "lost_samples": worker.lost_samples,
                "error": worker.error,
            }
        if (state, reason) != (record.state, record.reason):
            changes["changed_at"] = now()
        one.record = msgspec.structs.replace(record, **changes)

    def _state_of(self, one: LiveDecoder) -> tuple[DecoderState, str | None]:
        record, worker = one.record, one.worker
        if not record.enabled:
            return DecoderState.STOPPED, None
        if one.decoding is None:
            return DecoderState.PAUSED, "notice_needed"
        if worker is not None and worker.state is DecoderState.FAILED:
            return DecoderState.FAILED, worker.reason
        radio = self._registry.radios.get(record.device_id)
        shared = self._shared.get(record.device_id)
        if radio is None or shared is None:
            return DecoderState.PAUSED, "not_found"
        blocked = self._registry.why_not(radio, shared.holder_id or "", _TAKEN)
        session = radio.open_session
        runs = session is not None and session.state is SessionState.RUNNING
        if runs and one.is_heard and one.silent is None and worker is not None:
            if worker.reason is not None or worker.state is not DecoderState.PAUSED:
                return worker.state, worker.reason
            return DecoderState.STARTING, None  # the first samples are on their way
        if blocked is not None:
            return DecoderState.PAUSED, blocked
        if shared.holder_id is not None and not one.fits:
            return DecoderState.PAUSED, "taken_by_decoder"
        if not one.fits:
            # Not even alone.
            return DecoderState.PAUSED, "out_of_range"
        if one.silent is not None and runs:
            return DecoderState.PAUSED, one.silent
        if shared.problem is not None:
            return DecoderState.PAUSED, shared.problem
        if session is not None and session.state is SessionState.RECOVERING:
            return DecoderState.PAUSED, session.error or "radio_lost"
        return DecoderState.STARTING, None


def _settings(first: DecoderInstance, tuning: Tuning) -> ReceiverConfiguration:
    return ReceiverConfiguration(
        device_id=first.device_id,
        run=0,
        revision=0,
        centre_hz=tuning.centre_hz,
        sample_rate_sps=tuning.sample_rate_sps,
        automatic_gain=first.automatic_gain,
        gain=first.gain,
        correction_ppm=first.correction_ppm,
    )


def _is_set(radio: LiveRadio, shared: _Shared, wanted: ReceiverConfiguration) -> bool:
    """Whether the radio is open with these settings, or on its way back to them."""
    return radio.open_session is not None and shared.asked == wanted


def _believable(heard_us: int) -> dt.datetime:
    """When it was heard, if the clock there is about right."""
    here = now()
    try:
        heard = dt.datetime.fromtimestamp(heard_us / 1e6, dt.UTC)
    except (OverflowError, ValueError, OSError):
        return here
    return min(heard, here) if abs(heard - here) <= _OFF_BY else here
