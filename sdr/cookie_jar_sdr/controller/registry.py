"""Every node and radio as it is now: what is connected, who has it, what it does.

This lives in memory, on the event loop. The database has what must be there after a
restart: which nodes and radios are known, what an administrator decided about them,
and which sessions there were.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import Callable, Container, Iterable, Mapping
from typing import Any, Final

import msgspec

from ..contracts import (
    ContractError,
    DeviceCapabilities,
    DeviceState,
    DeviceStatus,
    FoundRadio,
    IdKind,
    LeasePurpose,
    NodeState,
    ReceiverConfiguration,
    ReceiverLease,
    ReceiverSession,
    SDRDevice,
    SDRNode,
    SessionState,
    encode,
    new_id,
    now,
)
from ..interface import ConfigurationChange, DriverOnNode, InstalledDriver, Radio
from ..link.nodes import (
    LEASE_S,
    MOST_RADIOS,
    Action,
    Done,
    Grant,
    Hello,
    Inventory,
    Report,
    Withdraw,
)
from ..store import Database, StoreError, devices, nodes
from ..store.devices import DeviceRow, Service
from ..store.nodes import Admission, NodeRow
from ..store.times import as_time, as_time_or_none, now_us
from .finding import match
from .leases import Leases
from .links import NodeLink

log = logging.getLogger(__name__)

#: A node that knows a term beyond this wants to use the numbers up.
_LAST_TERM: Final = 2**52
#: What a radio offers, as JSON. The longest one that is real has a quarter of this.
_LONGEST_OFFER: Final = 16_384
_FLUSH_S: Final = 60.0
#: Why a radio did not open that will not pass by itself, so the radio shows it.
_ITS_FAULT: Final = frozenset(
    {
        *("radio_lost", "radio_busy", "radio_failed", "held_by_system"),
        *("no_permission", "driver_missing", "wrong_setting"),
    }
)
#: An open radio reports once a second. After this long without a word it does not
#: count as running, although nobody has said that it stopped.
_QUIET_S: Final = 3.0
#: How long to wait after the disk did not take something.
_AGAIN_S: Final = 10.0


class LiveRadio:
    """What is known of one radio."""

    def __init__(self, row: DeviceRow) -> None:
        self.row = row
        self.connected = False
        self.session: ReceiverSession | None = None
        self.report: Report | None = None
        self.reported_at = now()
        #: Spectra of this session that its node could not send in time.
        self.skipped_frames = 0
        #: The last word about the open radio, on the clock that does not jump.
        self.silent_since = 0.0
        #: Why it did not open the last time.
        self.failed: str | None = None
        #: One order at a time, so that each sees what the one before did.
        self.lock = asyncio.Lock()
        self.unsaved = False
        self.save_at = 0.0
        #: The correction of an order whose answer is not here yet, or never came.
        self.may_have: float | None = None

    @property
    def corrections_ppm(self) -> frozenset[float]:
        """The corrections of its frequencies that can be in force at this moment."""
        session = self.open_session
        if session is None:
            return frozenset()
        present = session.configuration.correction_ppm
        return frozenset({present, present if self.may_have is None else self.may_have})

    @property
    def open_session(self) -> ReceiverSession | None:
        """The session, unless it is over."""
        return None if self.session is None or self.session.state.ended else self.session

    @property
    def state(self) -> DeviceState:
        if self.row.service is Service.DISABLED:
            return DeviceState.DISABLED
        if not self.connected:
            return DeviceState.LOST
        if self.row.service is Service.FOUND:
            return DeviceState.FOUND
        if self.open_session is not None:
            return DeviceState.IN_USE
        return DeviceState.READY if self.failed is None else DeviceState.FAILED


class Registry:
    """The nodes, the radios, and the orders that they get."""

    def __init__(
        self, database: Database, clock: Callable[[], float], *, serve_own: bool = False
    ) -> None:
        self._database = database
        self._clock = clock
        #: Whether a radio of this machine is in service from the moment it is found. In the
        #: app of Home Assistant somebody has chosen the one stick that can be found at all,
        #: and that was the decision. They can still take it out of service.
        self._serve_own = serve_own
        self.leases = Leases(clock)
        self._term = 0
        #: Nodes that go by a later term than the others: see :meth:`_agree_on_term`.
        self._terms: dict[str, int] = {}
        self.nodes: dict[str, NodeRow] = {}
        self.radios: dict[str, LiveRadio] = {}
        self.local_id = ""
        self._links: dict[str, NodeLink] = {}
        #: Called with a node that is shut out, for its other connections.
        self.when_cut_off: list[Callable[[str], None]] = []
        #: Whether the serial devices of a node are connected. It may bring nothing else.
        self.has_serial: Callable[[str], bool] = lambda _: False
        #: Called with a radio as soon as its frequencies can be corrected differently.
        self.corrected: Callable[[str], None] = lambda _: None
        #: For each node, whose list of radios is being taken in.
        self._turns: dict[str, asyncio.Lock] = {}
        #: The last term that each node was told in this run.
        self._told: dict[str, int] = {}
        self._flushed = clock()

    async def load(self) -> None:
        """Read what is known, and begin a new term."""

        def read(
            connection: sqlite3.Connection,
        ) -> tuple[int, str, int, list[NodeRow], list[DeviceRow]]:
            ended = devices.end_open_sessions(connection, now_us(), "interrupted")
            local = nodes.local(connection, now_us())
            term = nodes.raise_term(connection)
            return ended, local, term, nodes.rows(connection), devices.rows(connection)

        ended, self.local_id, term, node_rows, device_rows = await self._database.run(read)
        if ended:
            log.warning("%d session(s) were cut off by the last stop", ended)
        self._term = term
        self.nodes = {row.node_id: row for row in node_rows}
        self.radios = {row.device_id: LiveRadio(row) for row in device_rows}

    # --- what is there ---

    def is_connected(self, node_id: str) -> bool:
        """Whether the machine is here at the moment."""
        return node_id in self._links

    def radio(self, device_id: str) -> LiveRadio:
        found = self.radios.get(device_id)
        if found is None:
            raise ContractError("not_found")
        return found

    def node_record(self, row: NodeRow) -> SDRNode:
        link = self._links.get(row.node_id)
        here = link is not None or self.has_serial(row.node_id)
        seen_at = now() if here else as_time_or_none(row.seen_us)
        state = {
            Admission.PENDING: NodeState.PENDING,
            Admission.REVOKED: NodeState.REVOKED,
            Admission.ADMITTED: NodeState.ONLINE if here else NodeState.OFFLINE,
        }[row.admission]
        return SDRNode(
            node_id=row.node_id,
            name=row.name,
            kind=row.kind,
            state=state,
            software=row.software,
            machine=row.machine,
            created_at=as_time(row.created_us),
            last_seen_at=seen_at if link is None else link.heard_at,
        )

    def drivers(self, *, with_detail: bool) -> tuple[InstalledDriver, ...]:
        """The drivers of all nodes that are connected. The details can name addresses,
        and are not for everyone."""
        found: dict[str, InstalledDriver] = {}
        for node_id in sorted(self._links):
            for one in self._links[node_id].drivers:
                known = found.get(
                    one.name, InstalledDriver(name=one.name, title=one.title, nodes=())
                )
                detail = one.detail if with_detail else ""
                here = DriverOnNode(node_id=node_id, problem=one.problem, detail=detail)
                found[one.name] = msgspec.structs.replace(known, nodes=(*known.nodes, here))
        return tuple(found[name] for name in sorted(found))

    def radio_record(self, radio: LiveRadio, *, with_place: bool) -> Radio:
        """Everything about a radio. Its serial number and place are not for everyone."""
        row, found, report = radio.row, radio.row.found, radio.report
        offer = row.capabilities
        session = radio.open_session
        if session is None:
            report = None
        # What a radio said last is no news once it does not say anything any more.
        live = report if session and session.state is SessionState.RUNNING else None
        return Radio(
            device=SDRDevice(
                device_id=row.device_id,
                node_id=row.node_id,
                driver=row.driver,
                drivers=found.drivers,
                name=row.name,
                state=radio.state,
                connected=radio.connected,
                model=row.model or found.model,
                # Some radios say what they are only to whoever opens them.
                chip=found.chip or (offer.chip if offer else ""),
                firmware=found.firmware or (offer.firmware if offer else ""),
                locator=found.locator[:200] if with_place else "",
                antenna=row.antenna,
                simulated=found.simulated,
                created_at=as_time(row.created_us),
                last_seen_at=now() if radio.connected else as_time_or_none(row.seen_us),
            ),
            capabilities=row.capabilities,
            status=DeviceStatus(
                device_id=row.device_id,
                at=now() if report is None else radio.reported_at,
                state=radio.state,
                session_id=None if session is None else session.session_id,
                configuration=None if session is None else session.configuration,
                locked=None if live is None else live.locked,
                level_dbfs=None if live is None else live.level_dbfs,
                overload=live is not None and live.overload,
                dropped_samples=0 if session is None else session.dropped_samples,
                missing_samples=0 if session is None else session.missing_samples,
                skipped_frames=0 if session is None else radio.skipped_frames,
                load=None if live is None else live.load,
                error=radio.failed if session is None else session.error,
            ),
            lease=self.leases.of(row.device_id),
            session=radio.session,
        )

    # --- leases ---

    def may_take(
        self, device_id: str, purpose: LeasePurpose, holder_id: str, *, take_over: bool = False
    ) -> tuple[LiveRadio, bool]:
        """Whether the radio would change hands, or why it cannot be had."""
        radio = self.radio(device_id)
        if radio.row.service is not Service.ENABLED:
            raise ContractError("not_enabled")
        ours = self.leases.of(device_id)
        # A renewal is good while the node is away for a moment: it may come back.
        if ours is None or ours.holder_id != holder_id:
            if radio.row.node_id not in self._links:
                raise ContractError("node_offline")
            if not radio.connected:
                raise ContractError("radio_lost")
        return radio, self.leases.changes_hands(device_id, purpose, holder_id, take_over=take_over)

    def take(
        self,
        device_id: str,
        purpose: LeasePurpose,
        holder_id: str,
        holder_name: str,
        *,
        take_over: bool = False,
    ) -> tuple[ReceiverLease, bool]:
        """Reserve a radio, or renew that. Says whether it changed hands."""
        radio, _ = self.may_take(device_id, purpose, holder_id, take_over=take_over)
        lease, changed = self.leases.take(
            device_id,
            purpose,
            holder_id,
            holder_name,
            term=self._term_of(radio.row.node_id),
            take_over=take_over,
        )
        self._grant(radio, lease)
        return lease, changed

    def why_not(
        self, radio: LiveRadio, holder_id: str, words: Mapping[LeasePurpose, str]
    ) -> str | None:
        """Why this holder cannot have the radio now, if it cannot. ``words`` says it for
        a radio that somebody else has."""
        lease = self.leases.of(radio.row.device_id)
        if lease is not None and lease.holder_id != holder_id:
            return words.get(lease.purpose, "in_use")
        if radio.row.service is not Service.ENABLED:
            return "not_enabled"
        if radio.row.node_id not in self._links:
            return "node_offline"
        return None if radio.connected else "radio_lost"

    def _term_of(self, node_id: str) -> int:
        return self._terms.get(node_id, self._term)

    async def give(self, device_id: str, holder_id: str) -> None:
        """Give a radio back. It is closed first, so that its last numbers are kept."""
        radio = self.radio(device_id)
        self.leases.held_by(device_id, holder_id)
        session = radio.open_session
        if session is not None and session.state is not SessionState.OPENING:
            with contextlib.suppress(ContractError):
                await self.close(device_id, holder_id)
        lease = self.leases.of(device_id)
        if lease is not None and lease.holder_id == holder_id:
            self._end_lease(radio, None)

    def _grant(self, radio: LiveRadio, lease: ReceiverLease) -> None:
        link = self._links.get(radio.row.node_id)
        if link is not None:
            self._told[radio.row.node_id] = lease.term
            link.forget_orders(lease)
            link.send(
                Grant(
                    device_id=lease.device_id,
                    locator=radio.row.found.locator,
                    driver=radio.row.driver,
                    term=lease.term,
                    fence=lease.fence,
                )
            )

    def _end_lease(self, radio: LiveRadio, error: str | None) -> None:
        """Nobody has the radio any more, so it does not run either."""
        lease = self.leases.end(radio.row.device_id)
        link = self._links.get(radio.row.node_id)
        if lease is not None and link is not None:
            link.forget_orders(lease, over=True)
            link.send(Withdraw(device_id=lease.device_id, term=lease.term, fence=lease.fence))
        if radio.open_session is not None:
            self._change_session(radio, state=SessionState.CLOSED, error=error)

    # --- sessions ---

    def _change_session(self, radio: LiveRadio, **changes: object) -> None:
        """Change the session in memory. It is stored soon after."""
        if radio.session is None:
            return
        state = changes.get("state", radio.session.state)
        if isinstance(state, SessionState) and state.ended:
            changes["ended_at"] = max(now(), radio.session.started_at)
            radio.report = None
        before = radio.corrections_ppm
        radio.session = msgspec.structs.replace(radio.session, **changes)
        radio.unsaved = True
        if "configuration" in changes and not radio.lock.locked():
            # What it says without being asked is what it has.
            radio.may_have = None
        if radio.corrections_ppm - before:
            self.corrected(radio.row.device_id)

    async def _save(self, radio: LiveRadio) -> None:
        """Store the session if it has changed."""
        session = radio.session
        if session is None or not radio.unsaved:
            return
        radio.unsaved = False
        try:
            await self._database.run(lambda c: devices.save_session(c, session))
        except BaseException:
            radio.unsaved = True
            raise

    async def _save_or_later(self, radio: LiveRadio) -> None:
        """The same for what has happened already: a full disk does not undo it."""
        try:
            await self._save(radio)
        except StoreError as exc:
            log.warning("a session could not be stored, and is tried again: %s", exc)
            radio.save_at = self._clock() + _AGAIN_S

    def may_open(
        self, device_id: str, holder_id: str, wanted: ReceiverConfiguration
    ) -> ReceiverLease:
        """Refuse what is known to be impossible before anything is done."""
        radio = self.radio(device_id)
        lease = self.leases.held_by(device_id, holder_id)
        if radio.row.capabilities is not None:
            radio.row.capabilities.check(wanted)
        return lease

    def may_close(self, device_id: str, holder_id: str) -> ReceiverLease:
        """The same for closing."""
        radio = self.radio(device_id)
        lease = self.leases.held_by(device_id, holder_id)
        if radio.open_session is None:
            raise ContractError("not_running")
        return lease

    async def open(
        self, device_id: str, holder_id: str, wanted: ReceiverConfiguration
    ) -> ReceiverSession:
        """Open a radio, or give one that is open these settings."""
        radio = self.radio(device_id)
        async with radio.lock:
            lease = self.may_open(device_id, holder_id, wanted)
            if radio.open_session is None:
                await self._save(radio)
                before, radio.report, radio.skipped_frames = radio.session, None, 0
                radio.session = ReceiverSession(
                    session_id=new_id(IdKind.SESSION),
                    device_id=device_id,
                    state=SessionState.OPENING,
                    configuration=wanted,
                    started_at=now(),
                )
                radio.unsaved = True
                radio.silent_since = self._clock()
                try:
                    await self._save(radio)
                except BaseException:
                    radio.session, radio.unsaved = before, False
                    raise
                fresh = True
            else:
                fresh = False
            self._about_to_set(radio, wanted)
            done = await self._order(radio, lease, Action.OPEN, wanted)
            if done.problem is not None:
                code = done.problem.code
                if fresh:
                    radio.failed = code if code in _ITS_FAULT else None
                    if radio.open_session is not None:
                        self._change_session(radio, state=SessionState.FAILED, error=code)
                    await self._save_or_later(radio)
                raise ContractError(code, done.problem.detail or None)
            radio.failed = None
            radio.silent_since = self._clock()
            self._confirmed(radio, done, SessionState.RUNNING)
            await self._save_or_later(radio)
            # It may have been taken away while it opened, or since.
            self.leases.held_by(device_id, holder_id)
            if radio.session is None or radio.session.state.ended:
                raise ContractError("no_lease")
            return radio.session

    async def close(self, device_id: str, holder_id: str) -> None:
        """Close a radio. Whoever holds it goes on holding it."""
        radio = self.radio(device_id)
        async with radio.lock:
            lease = self.may_close(device_id, holder_id)
            done = await self._order(radio, lease, Action.CLOSE)
            if done.problem is not None:
                raise ContractError(done.problem.code)
            if radio.open_session is not None:
                self._change_session(radio, state=SessionState.CLOSED)
            await self._save_or_later(radio)

    async def configure(
        self, device_id: str, holder_id: str, change: ConfigurationChange
    ) -> ReceiverConfiguration:
        """Change the settings, and give those that are in force now."""
        radio = self.radio(device_id)
        async with radio.lock:
            lease = self.leases.held_by(device_id, holder_id)
            session = radio.open_session
            if session is None:
                raise ContractError("not_running")
            if session.state is not SessionState.RUNNING:
                raise ContractError("radio_lost")
            wanted = change.applied_to(session.configuration)
            if radio.row.capabilities is not None:
                radio.row.capabilities.check(wanted)
            self._about_to_set(radio, wanted)
            done = await self._order(radio, lease, Action.CONFIGURE, wanted)
            if done.problem is not None:
                raise ContractError(done.problem.code, done.problem.detail or None)
            self._confirmed(radio, done, None)
            return done.configuration or wanted

    def _about_to_set(self, radio: LiveRadio, wanted: ReceiverConfiguration) -> None:
        """From here on the radio can have these settings, whatever comes back."""
        radio.may_have = wanted.correction_ppm
        self.corrected(radio.row.device_id)

    def _confirmed(self, radio: LiveRadio, done: Done, state: SessionState | None) -> None:
        """The node has done it. A report may have said so already."""
        if radio.open_session is None or done.configuration is None:
            return
        changes: dict[str, object] = {"configuration": done.configuration}
        if state is not None:
            changes["state"] = state
        self._change_session(radio, **changes)

    async def _order(
        self,
        radio: LiveRadio,
        lease: ReceiverLease,
        action: Action,
        wanted: ReceiverConfiguration | None = None,
    ) -> Done:
        link = self._links.get(radio.row.node_id)
        if link is None:
            raise ContractError("node_offline")
        return await link.order(lease, action, wanted)

    # --- connections ---

    async def serve(self, link: NodeLink) -> None:
        """Work with a connected node until the connection ends."""
        writer = asyncio.create_task(link.write_until_over())
        try:
            hello = await link.hello()
            await self._arrived(link, hello)
            while (message := await link.receive()) is not None:
                if isinstance(message, Inventory):
                    # Two connections of one node, one after the other: or both would
                    # find the same radio new.
                    async with self._turn(link.node_id):
                        if self._counts(link):
                            await self._inventory(link, message)
                if not self._counts(link):
                    break
                if isinstance(message, Report):
                    await self._reported(link, message)
                elif isinstance(message, Done):
                    link.answered(message)
        except (ContractError, StoreError) as exc:
            log.warning("the node %s is cut off: %s", link.node_id, exc)
        finally:
            link.end()
            await self._left(link)
            await writer

    async def _arrived(self, link: NodeLink, hello: Hello) -> None:
        node_id, at_us = link.node_id, now_us()
        try:
            await self._database.run(
                lambda c: nodes.seen(c, node_id, hello.software, hello.machine, at_us)
            )
        except StoreError as exc:
            log.warning("the time of this connection could not be stored: %s", exc)
        # What counts is what holds now, and from here on nothing waits. An
        # administrator who decides later finds the connection and cuts it.
        row = self.nodes.get(node_id)
        if row is None or row.admission is not Admission.ADMITTED:
            raise ContractError("node_not_admitted")
        self._agree_on_term(node_id, hello.highest_term)
        self.nodes[node_id] = row._replace(
            software=hello.software, machine=hello.machine, seen_us=at_us
        )
        before = self._links.get(node_id)
        self._links[node_id] = link
        if before is not None:
            # The newest one counts: the other is what a broken line left behind.
            before.end()
        for radio in self._radios_of(node_id):
            lease = self.leases.of(radio.row.device_id)
            if lease is not None:
                self._grant(radio, lease)
        log.info("the node %s is connected", node_id)

    def _agree_on_term(self, node_id: str, highest: int) -> None:
        """Find a term above every one that this node knows.

        It knows a later one after a backup was restored, because the count of the
        starts is in the database. The same number is ours if we have told it, and
        otherwise from before as well. This is between us and this node alone: what
        one node claims changes nothing for another.
        """
        term = self._term_of(node_id)
        if highest < term or (highest == term and self._told.get(node_id) == term):
            return
        if highest > _LAST_TERM:
            raise ContractError("bad_record", "highest_term")
        self._terms[node_id] = highest + 1
        log.warning("the node %s knew a later term; going on with %d", node_id, highest + 1)
        self.leases.raise_term([r.row.device_id for r in self._radios_of(node_id)], highest + 1)

    def _counts(self, link: NodeLink) -> bool:
        """Whether what comes over this connection still counts."""
        return self._links.get(link.node_id) is link and not link.over

    def _turn(self, node_id: str) -> asyncio.Lock:
        return self._turns.setdefault(node_id, asyncio.Lock())

    async def _left(self, link: NodeLink) -> None:
        if self._links.get(link.node_id) is not link:
            return
        del self._links[link.node_id]
        log.info("the node %s is not connected any more", link.node_id)
        here = [radio for radio in self._radios_of(link.node_id) if radio.connected]
        for radio in self._radios_of(link.node_id):
            radio.connected = False
            if radio.open_session is not None:
                self._change_session(radio, state=SessionState.RECOVERING, error="node_offline")
        node, at_us = self.nodes.get(link.node_id), now_us()
        if node is None:
            return
        self.nodes[link.node_id] = node._replace(seen_us=at_us)
        ids = [radio.row.device_id for radio in here]

        def seen(connection: sqlite3.Connection) -> list[DeviceRow | None]:
            nodes.seen(connection, node.node_id, node.software, node.machine, at_us)
            return [devices.change(connection, i, {"seen_us": at_us}) for i in ids]

        try:
            for row in await self._database.run(seen):
                self.refresh(row)
        except StoreError as exc:
            log.warning("the time of the last connection could not be stored: %s", exc)

    def disconnect_all(self) -> None:
        """The controller stops. The nodes come back when it is there again."""
        for link in list(self._links.values()):
            link.end()

    def _radios_of(self, node_id: str) -> list[LiveRadio]:
        return [radio for radio in self.radios.values() if radio.row.node_id == node_id]

    def refresh(self, row: DeviceRow | None) -> None:
        """Take over what was stored."""
        if row is None:
            return
        radio = self.radios.get(row.device_id)
        if radio is None:
            self.radios[row.device_id] = LiveRadio(row)
        else:
            radio.row = row

    async def _inventory(self, link: NodeLink, inventory: Inventory) -> None:
        """Bring what is known into line with what is connected."""
        link.drivers = inventory.drivers
        known = self._radios_of(link.node_id)
        found = {radio.locator: radio for radio in inventory.radios}.values()
        here, new = match(found, [radio.row for radio in known])
        room = MOST_RADIOS - len(known)
        spare = _spare(known, here)[: max(0, len(new) - room)]
        if len(new) > room + len(spare):
            log.warning("the node %s has more than %d radios", link.node_id, MOST_RADIOS)
            new = new[: room + len(spare)]
        forgotten = list[str]()
        gone = {r.row.device_id for r in known if r.connected} - set(here)
        moved = {i: f for i, f in here.items() if self.radios[i].row.found != f}
        if new or gone or moved:

            def store(connection: sqlite3.Connection) -> list[DeviceRow | None]:
                at_us = now_us()
                forgotten[:] = devices.make_room(connection, spare)
                service = (
                    Service.ENABLED
                    if self._serve_own and link.node_id == self.local_id
                    else Service.FOUND
                )
                added = [_new_row(link.node_id, radio, at_us, service) for radio in new]
                for row in added:
                    devices.add(connection, row)
                return [
                    *added,
                    *(devices.change(connection, i, {"seen_us": at_us}) for i in gone),
                    *(
                        devices.change(connection, i, _found_fields(self.radios[i].row, f, at_us))
                        for i, f in moved.items()
                    ),
                ]

            try:
                rows = [row for row in await self._database.run(store) if row is not None]
            except StoreError as exc:
                # What is known goes on working. The node says the same again soon.
                log.warning("the radios of %s could not be stored: %s", link.node_id, exc)
                new = []
                forgotten.clear()
                rows = [
                    self.radios[i].row._replace(**_found_fields(self.radios[i].row, f, now_us()))
                    for i, f in moved.items()
                ]
            for device_id in forgotten:
                self.device_removed(device_id)
            for row in rows:
                self.refresh(row)
            here |= {row.device_id: row.found for row in rows[: len(new)]}
        for radio in self._radios_of(link.node_id):
            if radio.connected is not (radio.row.device_id in here):
                # It was plugged in or pulled out, and what went wrong is history.
                radio.connected, radio.failed = not radio.connected, None
            session = radio.open_session
            running = session is not None and session.state is SessionState.RUNNING
            if radio.row.device_id in gone and running:
                self._change_session(radio, state=SessionState.RECOVERING, error="radio_lost")
            if radio.row.device_id in moved:
                lease = self.leases.of(radio.row.device_id)
                if lease is not None:
                    self._grant(radio, lease)

    async def _reported(self, link: NodeLink, report: Report) -> None:
        radio = self.radios.get(report.device_id)
        if radio is None:
            # Removed, or from before a backup was restored. If it runs, it may keep a
            # radio busy that has another id by now.
            self._refuse(link, report)
            return
        if radio.row.node_id != link.node_id:
            raise ContractError("not_allowed", "a report about a radio of another node")
        lease = self.leases.of(report.device_id)
        radio.silent_since = self._clock()
        if lease is None or (lease.term, lease.fence) != (report.term, report.fence):
            self._refuse(link, report)
            return
        if report.capabilities is not None and report.capabilities != radio.row.capabilities:
            await self._learnt(radio, report.capabilities)
        if radio.open_session is None:
            if not report.state.ended and not radio.lock.locked():
                # It runs, and we believe that it does not: an answer was lost.
                link.send_close(lease)
            return
        before = radio.open_session.state
        if report.state.ended and before is SessionState.OPENING:
            return  # about the time before; the answer to the order says how it went
        radio.report, radio.reported_at = report, now()
        state, error = report.state, report.error
        if state is SessionState.CLOSED and error is None and not radio.lock.locked():
            # Without an order: the agent was started again, and knows of nothing.
            state, error = SessionState.FAILED, "interrupted"
        changes: dict[str, object] = {
            "state": state,
            "error": error,
            "samples": report.samples,
            "dropped_samples": report.dropped_samples,
            "missing_samples": report.missing_samples,
            "reconnects": report.reconnects,
        }
        if report.configuration is not None:
            changes["configuration"] = report.configuration
        self._change_session(radio, **changes)
        if before is not state:
            await self._save_or_later(radio)

    @staticmethod
    def _refuse(link: NodeLink, report: Report) -> None:
        """This radio must not run: nobody has it under these numbers."""
        if not report.state.ended:
            link.send(Withdraw(device_id=report.device_id, term=report.term, fence=report.fence))

    async def _learnt(self, radio: LiveRadio, fresh: DeviceCapabilities) -> None:
        """What a radio offers has changed, or is known for the first time."""
        device_id = radio.row.device_id
        if len(encode(fresh)) > _LONGEST_OFFER:
            # Every list of radios would carry it.
            log.warning("%s offers more than fits into a record", device_id)
            return
        try:
            row = await self._database.run(
                lambda c: devices.change(c, device_id, {"capabilities": fresh})
            )
        except StoreError as exc:
            log.warning("what a radio offers could not be stored: %s", exc)
            row = radio.row._replace(capabilities=fresh)
        self.refresh(row)

    # --- by the clock ---

    async def tick(self) -> None:
        """End what nobody has renewed, and store what has changed."""
        for device_id in self.leases.run_out():
            radio = self.radios.get(device_id)
            if radio is None:
                self.leases.end(device_id)
            else:
                self._end_lease(radio, "not_renewed")
        for radio in list(self.radios.values()):
            if radio.open_session is not None and not radio.lock.locked():
                self._check_silence(radio)
        due = self._clock() - self._flushed >= _FLUSH_S
        if due:
            self._flushed = self._clock()
        for radio in list(self.radios.values()):
            if (due or radio.open_session is None) and self._clock() >= radio.save_at:
                await self._save_or_later(radio)

    def _check_silence(self, radio: LiveRadio) -> None:
        """An open radio that says nothing is not seen as running for long. After as
        long as a lease lasts the agent has closed it, or is gone."""
        silent, session = self._clock() - radio.silent_since, radio.open_session
        if silent < LEASE_S:
            if silent >= _QUIET_S and session and session.state is SessionState.RUNNING:
                self._change_session(radio, state=SessionState.RECOVERING, error="no_answer")
            return
        link = self._links.get(radio.row.node_id)
        lease = self.leases.of(radio.row.device_id)
        if link is not None and lease is not None:
            link.send_close(lease)
        self._change_session(
            radio,
            state=SessionState.FAILED,
            error="node_offline" if link is None else "no_answer",
        )

    async def seen(self, node_id: str) -> None:
        """Store that a node is there, where it is the serial devices that say so."""
        node, at_us = self.nodes.get(node_id), now_us()
        if node is None:
            return
        self.nodes[node_id] = node._replace(seen_us=at_us)
        try:
            await self._database.run(
                lambda c: nodes.seen(c, node_id, node.software, node.machine, at_us)
            )
        except StoreError as exc:
            log.warning("the time of this connection could not be stored: %s", exc)

    async def still_here(self) -> None:
        """Store that the connected radios are there, now and then."""
        ids = [radio.row.device_id for radio in self.radios.values() if radio.connected]

        def seen(connection: sqlite3.Connection) -> list[DeviceRow | None]:
            at_us = now_us()
            return [devices.change(connection, i, {"seen_us": at_us}) for i in ids]

        for row in await self._database.run(seen):
            self.refresh(row)

    # --- what an administrator decides ---

    def device_changed(self, row: DeviceRow) -> None:
        """A radio was changed in the database."""
        self.refresh(row)
        radio = self.radios[row.device_id]
        radio.failed = None
        if row.service is not Service.ENABLED:
            self._end_lease(radio, "not_enabled")
            return
        lease = self.leases.of(row.device_id)
        if lease is not None:
            self._grant(radio, lease)

    def device_removed(self, device_id: str) -> None:
        radio = self.radios.pop(device_id, None)
        if radio is not None:
            self._end_lease(radio, None)
            radio.unsaved = False

    def node_changed(self, row: NodeRow) -> None:
        """A node was changed in the database. One that is shut out is cut off."""
        self.nodes[row.node_id] = row
        if row.admission is not Admission.ADMITTED:
            self._cut_off(row.node_id)

    def node_removed(self, node_id: str) -> None:
        self._cut_off(node_id)
        self.nodes.pop(node_id, None)
        for radio in self._radios_of(node_id):
            self.device_removed(radio.row.device_id)

    def _cut_off(self, node_id: str) -> None:
        for radio in self._radios_of(node_id):
            self._end_lease(radio, "node_offline")
        link = self._links.get(node_id)
        if link is not None:
            link.end()
        for told in self.when_cut_off:
            told(node_id)


def _spare(known: Iterable[LiveRadio], here: Container[str]) -> list[str]:
    """What nobody has put into service and is not there now, the longest gone first."""
    gone = [
        (radio.connected, radio.row.seen_us or 0, radio.row.device_id)
        for radio in known
        if radio.row.service is Service.FOUND and radio.row.device_id not in here
    ]
    return [device_id for _, _, device_id in sorted(gone)]


def _new_row(node_id: str, found: FoundRadio, at_us: int, service: Service) -> DeviceRow:
    return DeviceRow(
        device_id=new_id(IdKind.DEVICE),
        node_id=node_id,
        found=found,
        service=service,
        driver=found.drivers[0],
        name=found.model or found.chip or found.drivers[0],
        model="",
        antenna="",
        capabilities=None,
        created_us=at_us,
        seen_us=at_us,
    )


def _found_fields(row: DeviceRow, found: FoundRadio, at_us: int) -> dict[str, Any]:
    """What to store of a known radio that looks different now.

    The drivers look for it one by one, so for a moment only the second choice may see
    it. As long as nobody has decided anything the first choice wins, whoever came
    first. After that the driver is a setting, and only a person changes it: another one
    offers something else.
    """
    fields: dict[str, Any] = {"found": found, "seen_us": at_us}
    undecided = row.service is Service.FOUND and row.driver == row.found.drivers[0]
    if undecided and row.driver != found.drivers[0]:
        fields |= {"driver": found.drivers[0], "capabilities": None}
    return fields
