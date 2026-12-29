"""One radio at the agent: who may use it, and the process that has it open.

Everything that changes the radio goes through one queue and is done by one task, in
the order in which it came. So when an order is applied, the lease that is compared
with it is the lease at that moment: an order that was on its way while the radio
changed hands comes after the new lease and does nothing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Final, NamedTuple

import msgspec

from ..contracts import DeviceCapabilities, FoundRadio, ReceiverConfiguration, SessionState
from ..link.nodes import Action, Done, Grant, Order, Refusal, Report, Withdraw
from .pipe import Configure, Configured, Failed, FromChild, Open, Opened, Status
from .processes import Child

log = logging.getLogger(__name__)

_OPEN_S: Final = 12.0
_CONFIGURE_S: Final = 4.0
#: A child says something every second. One that is silent for this long hangs.
_SILENT_S: Final = 5.0
_REPORT_S: Final = 1.0
#: How long to wait before each new try to open a radio that was lost.
_BACKOFF_S: Final = (0.5, 1.0, 2.0, 4.0, 5.0)
#: A radio that ran for this long begins again with the shortest wait.
_STEADY_S: Final = 10.0

Pair = tuple[int, int]


class Outside(NamedTuple):
    """What a radio needs of the agent."""

    #: The radio at this place, if one is connected there.
    find: Callable[[str], FoundRadio | None]
    #: Another number for each opening.
    next_run: Callable[[], int]
    #: Starts the process for the opening with this number.
    start: Callable[[int, Callable[[Child, FromChild], None]], Awaitable[Child]]
    #: Held while this radio is opened, if others must not be opened meanwhile.
    turn: Callable[[FoundRadio], AbstractAsyncContextManager[Any]]
    send: Callable[[Report | Done], None]
    #: Called when the radio was opened or closed.
    changed: Callable[[], None]
    clock: Callable[[], float]


class _Counts(NamedTuple):
    samples: int = 0
    dropped: int = 0
    missing: int = 0

    def plus(self, status: Status) -> _Counts:
        return _Counts(
            self.samples + status.samples,
            self.dropped + status.dropped,
            self.missing + status.missing,
        )


class _Session:
    """From the order to open until the radio is closed, also over several openings."""

    def __init__(self, wanted: ReceiverConfiguration) -> None:
        self.configuration = wanted
        self.state = SessionState.OPENING
        self.error: str | None = None
        self.radio: FoundRadio | None = None
        self.child: Child | None = None
        self.status = Status()
        self.before = _Counts()
        self.opened = 0
        self.since = 0.0
        self.tries = 0
        self.next_try = 0.0
        #: What the radio has said that it can do, until it is reported.
        self.offer: DeviceCapabilities | None = None


class Radio:
    """Use :meth:`take_in` for messages, and :meth:`stop` at the end."""

    def __init__(self, device_id: str, outside: Outside) -> None:
        self.device_id = device_id
        self._outside = outside
        self._pair: Pair = (0, 0)
        self._deadline = 0.0
        self._locator = ""
        self._driver = ""
        self._session: _Session | None = None
        self._next_report = 0.0
        #: The process that is being asked to open it.
        self._opening: Child | None = None
        #: The end of the last process.
        self._ending: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[Grant | Order | Withdraw | tuple[Child, FromChild] | None]
        self._queue = asyncio.Queue()
        self._task = asyncio.create_task(self._live())

    # --- from outside ---

    @property
    def locator(self) -> str:
        """The place that the newest lease was for."""
        return self._locator

    @property
    def term(self) -> int:
        """Of the newest lease that there was."""
        return self._pair[0]

    @property
    def working(self) -> FoundRadio | None:
        """The radio that delivers. It is connected, whatever a search says."""
        session = self._session
        return session.radio if session is not None and session.child is not None else None

    @property
    def idle(self) -> bool:
        """Whether nobody has it any more."""
        return self._session is None and not self._leased()

    def take_in(self, message: Grant | Order | Withdraw) -> None:
        """Something from the controller."""
        if isinstance(message, Grant) and (message.term, message.fence) == self._pair:
            # A renewal does not wait for the radio, or a slow one would lose its lease.
            self._renew(message)
            return
        self._queue.put_nowait(message)
        pair = (message.term, message.fence)
        over = pair > self._pair or (isinstance(message, Withdraw) and pair == self._pair)
        if self._opening is not None and over:
            # Whoever has it now does not wait until the one before has got it open.
            self._opening.give_up()

    def look_again(self) -> None:
        """Other radios are connected than a moment ago. Perhaps this one is back."""
        session = self._session
        if session is not None and session.child is None:
            session.next_try = 0.0
            self._queue.put_nowait(None)

    async def stop(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self._session is not None:
            await self._end_child(self._session)
        if self._ending is not None:
            await self._ending

    # --- the task ---

    async def _live(self) -> None:
        while True:
            try:
                async with asyncio.timeout(self._patience()):
                    message = await self._queue.get()
            except TimeoutError:
                message = None
            try:
                await self._do(message)
                await self._by_the_clock()
            except Exception:
                log.exception("the radio %s", self.device_id)
                await self._fail("internal_error")

    async def _do(self, message: Grant | Order | Withdraw | tuple[Child, FromChild] | None) -> None:
        if isinstance(message, Grant):
            self._granted(message)
        elif isinstance(message, Order):
            problem = await self._order(message)
            session = self._session
            self._outside.send(
                Done(
                    order=message.order,
                    problem=problem,
                    configuration=None if session is None else session.configuration,
                )
            )
        elif isinstance(message, Withdraw):
            if (message.term, message.fence) >= self._pair:
                self._pair, self._deadline = (message.term, message.fence), 0.0
                await self._close(SessionState.CLOSED, None)
        elif message is not None:
            await self._heard(*message)

    def _patience(self) -> float | None:
        """How long there is nothing to do."""
        session = self._session
        if session is None:
            return None
        due = min(self._next_report, self._deadline)
        if session.child is None:
            due = min(due, session.next_try)
        else:
            due = min(due, session.child.heard + _SILENT_S)
        return max(0.0, due - self._outside.clock())

    async def _by_the_clock(self) -> None:
        session, moment = self._session, self._outside.clock()
        if session is None:
            return
        if not self._leased():
            log.warning("nobody has renewed the lease of %s; it is closed", self.device_id)
            await self._close(SessionState.CLOSED, "not_renewed")
            return
        if session.child is None:
            if moment >= session.next_try:
                await self._recover(session)
        elif moment - session.child.heard >= _SILENT_S:
            log.warning("the process of %s hangs", self.device_id)
            await self._lost(session, "no_answer")
        if self._session is session and self._outside.clock() >= self._next_report:
            self._report(session)

    # --- leases ---

    def _leased(self) -> bool:
        return self._outside.clock() < self._deadline

    def _renew(self, grant: Grant) -> None:
        self._deadline = self._outside.clock() + grant.valid_s
        self._driver = grant.driver
        if grant.locator != self._locator:
            self._locator = grant.locator
            self.look_again()

    def _granted(self, grant: Grant) -> None:
        pair = (grant.term, grant.fence)
        if pair < self._pair:
            log.warning("an older lease of %s is ignored", self.device_id)
            return
        # An open radio goes on running. Whoever has it now can change or close it.
        self._pair = pair
        self._renew(grant)
        if self._session is None:
            # The controller may believe that it is open, from before we started.
            self._outside.send(self._message(SessionState.CLOSED))
        else:
            self._report(self._session)

    # --- orders ---

    async def _order(self, order: Order) -> Refusal | None:
        if (order.term, order.fence) != self._pair or not self._leased():
            return Refusal(code="no_lease")
        session, wanted = self._session, order.wanted
        if wanted is None:  # nothing but an order to close is without settings
            await self._close(SessionState.CLOSED, None)
            return None
        if order.action is Action.CONFIGURE:
            if session is None:
                return Refusal(code="not_running")
            if session.child is None:
                return Refusal(code=session.error or "radio_lost")
            seen = (wanted.run, wanted.revision)
            if seen != (session.configuration.run, session.configuration.revision):
                return Refusal(code="changed_meanwhile")
            return await self._configure(session, session.child, wanted)
        if session is not None and session.child is not None:
            return await self._configure(session, session.child, wanted)
        recovering = session is not None
        if session is None:
            session = self._session = _Session(wanted)
        failed = await self._open(session, wanted)
        if failed is None:
            return None
        if recovering:
            # What is refused changes nothing: it goes on trying as before.
            self._try_later(session, failed.code)
        else:
            await self._fail(failed.code)
        return Refusal(code=failed.code, detail=failed.detail)

    async def _configure(
        self, session: _Session, child: Child, wanted: ReceiverConfiguration
    ) -> Refusal | None:
        reply = await child.request(Configure(wanted=wanted), _CONFIGURE_S)
        if isinstance(reply, Configured):
            session.configuration = reply.configuration
            self._report(session)
            if reply.problem is None:
                return None
            return Refusal(code=reply.problem, detail=reply.detail)
        code = reply.code if isinstance(reply, Failed) else "radio_failed"
        await self._lost(session, code)
        return Refusal(code=code)

    # --- opening, losing and finding again ---

    async def _open(self, session: _Session, wanted: ReceiverConfiguration) -> Failed | None:
        """Start a process that opens the radio. ``None`` if it delivers."""
        radio = self._outside.find(self._locator)
        if radio is None:
            return Failed(code="radio_lost")
        if self._driver not in radio.drivers:
            return Failed(code="not_offered", detail="driver")
        async with self._outside.turn(radio):
            try:
                run = self._outside.next_run()
                child = await self._outside.start(run, self._from_child)
            except OSError:
                log.exception("no process can be started")
                return Failed(code="radio_failed")
            session.child, session.radio = child, radio
            self._opening = child
            try:
                reply = await child.request(
                    Open(
                        device_id=self.device_id,
                        driver=self._driver,
                        radio=radio,
                        run=run,
                        wanted=wanted,
                    ),
                    _OPEN_S,
                )
            finally:
                self._opening = None
        if isinstance(reply, Opened | Failed):
            session.offer = reply.capabilities
        if not isinstance(reply, Opened):
            await self._end_child(session)
            return reply if isinstance(reply, Failed) else Failed(code="radio_failed")
        session.configuration = reply.configuration
        session.state, session.error = SessionState.RUNNING, None
        session.opened += 1
        session.since = self._outside.clock()
        self._report(session)
        self._outside.changed()
        return None

    def _from_child(self, child: Child, message: FromChild) -> None:
        self._queue.put_nowait((child, message))

    async def _heard(self, child: Child, message: FromChild) -> None:
        session = self._session
        if session is None or session.child is not child:
            return  # one that is stopped already
        if isinstance(message, Status):
            session.status = message
        elif isinstance(message, Failed):
            log.warning("the radio %s is lost: %s", self.device_id, message.code)
            await self._lost(session, message.code)

    async def _lost(self, session: _Session, code: str) -> None:
        """Let go of what is left of it, and try to get it back."""
        moment = self._outside.clock()
        await self._end_child(session)
        if moment - session.since >= _STEADY_S:
            session.tries = 0
        self._try_later(session, code)

    def _try_later(self, session: _Session, code: str) -> None:
        wait = _BACKOFF_S[min(session.tries, len(_BACKOFF_S) - 1)]
        session.tries += 1
        session.next_try = self._outside.clock() + wait
        session.state, session.error = SessionState.RECOVERING, code
        self._report(session)
        self._outside.changed()

    async def _recover(self, session: _Session) -> None:
        failed = await self._open(session, session.configuration)
        if failed is not None:
            self._try_later(session, failed.code)

    async def _end_child(self, session: _Session) -> None:
        child, session.child = session.child, None
        session.before = session.before.plus(session.status)
        session.status = Status()
        if child is not None:
            # Whoever stops the agent meanwhile waits for it, or the radio would stay taken.
            self._ending = asyncio.create_task(child.stop())
            await asyncio.shield(self._ending)

    async def _close(self, state: SessionState, error: str | None) -> None:
        session = self._session
        if session is None:
            return
        await self._end_child(session)
        session.state, session.error = state, error
        self._report(session)
        self._session = None
        self._outside.changed()

    async def _fail(self, code: str) -> None:
        await self._close(SessionState.FAILED, code)

    # --- reports ---

    def _message(self, state: SessionState) -> Report:
        return Report(
            device_id=self.device_id, term=self._pair[0], fence=self._pair[1], state=state
        )

    def _report(self, session: _Session) -> None:
        self._next_report = self._outside.clock() + _REPORT_S
        counts, status = session.before.plus(session.status), session.status
        # Once after each opening. It does not change in between.
        offer, session.offer = session.offer, None
        self._outside.send(
            msgspec.structs.replace(
                self._message(session.state),
                configuration=session.configuration if session.opened else None,
                capabilities=offer,
                error=session.error,
                samples=counts.samples,
                dropped_samples=counts.dropped,
                missing_samples=counts.missing,
                reconnects=max(0, session.opened - 1),
                locked=status.locked,
                overload=status.overload,
            )
        )
