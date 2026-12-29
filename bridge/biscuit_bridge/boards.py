"""The boards of this app: found, added, kept connected, told to scan, and understood.

A board is anything but a Biscuit that hears a radio: GhostESP, Marauder, Evil-M5, a
Zigbee sniffer. Each has an adapter that knows its words, and a route on which it is
reached (``routes.py``). This puts them together, so that the interface treats every board
the same: *look* for one, *ask* who it is, *add* it, then have it *listen*.

What it holds to:

* **A place is chosen from a list, never typed.** The app looks, and gives each place that
  it found a word of its own. Only with such a word can a place be asked or added, so a
  request cannot name a port or an address.
* **Nothing is added that has not said who it is**, and nothing but that question is sent
  to it before (``platform/finder.py``).
* **Only scans.** What a board can be told is on its menu (``groups.MENUS``): capabilities
  that receive. They pass the dispatcher like any command, and there is no way from here to
  a raw line or an attack.
* **What was heard goes through** ``sighting``, with the operator's choices about names and
  signal, into tables in memory (``heard.py``). It is not published and not written down.

Every board has a list of its own, and there is one more with what all of them heard.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import unicodedata
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Protocol

from .adapters import MANAGED, RECOGNISED
from .board_player import AGAIN_S, BoardPlayer
from .board_sightings import observation
from .debug_log import Said, shape, version
from .gateways import STOPS, Machine, SerialDevice, locator
from .groups import ALL_TOPICS, MENUS, Group, Plan, share
from .ha_devices import HaDevicesError
from .heard import EXPIRE_EVERY_SECONDS, HeardTable
from .nearby import Reach
from .nearby import boards as boards_nearby
from .platform.bus import EventBus
from .platform.dispatcher import Dispatcher, PutOnRecord
from .platform.envelope import Envelope
from .platform.errors import CommandError
from .platform.finder import Finding, Outcome, find, text_adapters
from .platform.registry import LABEL_MAX_CHARS, Device, Endpoint, Registry
from .platform.session import Phase, Session, SessionHealth
from .ports import Port, Route, Use, read_ports, usb_hint
from .routes import BEHIND_HA, RouteKind
from .scans import Scan, turns
from .sighting import Policy, sighting
from .transports.lines import LineTransport

log = logging.getLogger("biscuit_bridge.boards")

MAX_BOARDS = 16
MAX_PLACES = 128
# After a board could not be reached at all, before it is tried again.
RETRY_S = 5.0
RETRY_MAX_S = 60.0
# How long telling the boards to stop may take when the app ends.
_LAST_STOP_S = 1.0

# What a Biscuit's topic says that is not so for a board: none of them hears Classic.
_HINTS = {"bluetooth": "Low Energy only"}
# Every topic that some board can be asked for.
TOPICS = tuple(
    replace(topic, hint=_HINTS.get(topic.id, topic.hint))
    for topic in ALL_TOPICS
    if any(topic.id in scan.hears for name in MANAGED for scan in MENUS.get(name, ()))
)
TOPIC_IDS = frozenset(topic.id for topic in TOPICS)

FIRMWARE: Mapping[str, str] = MappingProxyType(
    {
        "listener": "Cookie Jar listener",
        "ghostesp": "GhostESP",
        "marauder": "ESP32 Marauder",
        "evil_m5": "Evil-M5",
        "bruce": "Bruce",
        "sniffer802154": "802.15.4 sniffer",
        "meshcore": "MeshCore",
        "meshtastic": "Meshtastic",
    }
)


class BoardError(Exception):
    """It could not be done. ``code`` is a fixed word, with nothing of the board in it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Radios(Protocol):
    """What Home Assistant's Bluetooth hears (``ha_boards.HaBoards``)."""

    async def heard(self, seconds: float = ...) -> list[dict[str, Any]]: ...


class HomeAssistant(Protocol):
    """What else is asked of Home Assistant (``ha_devices.HaDevices``)."""

    async def serial_ports(self) -> object: ...

    async def load_for_boards(self) -> None: ...


class Remote(Protocol):
    """The serial devices of other machines (``gateways.Gateways``)."""

    def machines(self) -> list[Machine]: ...


class TransportFor(Protocol):
    """``stops`` are the lines that end what the board is told to do."""

    def __call__(self, endpoint: Endpoint, *, stops: Sequence[str] = ...) -> LineTransport: ...


@dataclass(slots=True)
class _Place:
    """Somewhere a board can be, as found by the last look."""

    endpoint: Endpoint
    shown: dict[str, Any]
    finding: Finding | None = None


@dataclass(slots=True)
class _Board:
    """One added board, for as long as the app runs."""

    device: Device
    player: BoardPlayer
    heard: HeardTable = field(default_factory=HeardTable)
    chosen: frozenset[str] = frozenset()
    session: Session | None = None
    task: asyncio.Task[None] | None = None
    problem: str = ""  # what the board itself reported last
    why: str = ""  # why it could not be reached
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def id(self) -> str:
        return self.device.device_id


@dataclass(slots=True)
class _Together:
    """Boards that were started together, and what each of them was given."""

    group: Group
    players: dict[str, BoardPlayer]
    plan: Plan
    chosen: frozenset[str]
    seconds: int
    refused: dict[str, str]


class BoardService:
    """All boards of this app."""

    def __init__(
        self,
        registry: Registry,
        policy: Callable[[HeardTable], Policy],
        transport: TransportFor,
        *,
        allowed_ports: Collection[str] = (),
        ha: HomeAssistant | None = None,
        radios: Radios | None = None,
        gateways: Remote | None = None,
        app: str = "",
        put_on_record: PutOnRecord | None = None,
        pace: Mapping[str, Any] = MappingProxyType({}),
        retry: float = RETRY_S,
        asking: Mapping[str, Any] = MappingProxyType({}),
    ) -> None:
        self._registry = registry
        self._policy = policy
        self._transport = transport
        self._allowed = tuple(allowed_ports)
        self._ha = ha
        self._radios = radios
        self._gateways = gateways
        self._app = app  # this app's name with the Supervisor
        # Shorter times for a test: of a session, and of asking a place who it is.
        self._pace = dict(pace)
        self._retry = retry
        self._asking_for = dict(asking)
        self._bus = EventBus()
        self._dispatcher = Dispatcher(registry, put_on_record)
        self._boards: dict[str, _Board] = {}
        self._places: dict[str, _Place] = {}
        self._together: _Together | None = None
        self._changing = asyncio.Lock()
        self._asking = asyncio.Lock()
        self._running = False
        #: What all boards heard, in one list.
        self.heard = HeardTable()
        for device in registry.devices():
            self._remember(device)

    # -- running -----------------------------------------------------------------

    async def run(self) -> None:
        """Keep every board connected and read what it reports, until cancelled."""
        arriving = self._bus.subscribe("boards")
        self._running = True
        for board in self._boards.values():
            self._connect(board)
        clock = asyncio.get_running_loop().time
        expire_at = clock() + EXPIRE_EVERY_SECONDS
        try:
            while True:
                with suppress(TimeoutError):
                    async with asyncio.timeout_at(expire_at):
                        self._take(await arriving.get())
                if clock() >= expire_at:
                    expire_at = clock() + EXPIRE_EVERY_SECONDS
                    for table in (self.heard, *(b.heard for b in self._boards.values())):
                        table.expire()
        finally:
            self._running = False
            await self._let_go()
            self._bus.unsubscribe("boards")

    async def _let_go(self) -> None:
        busy = [board.id for board in self._boards.values() if self._active(board) is not None]
        with suppress(TimeoutError):
            async with asyncio.timeout(_LAST_STOP_S):
                await asyncio.gather(*map(self._dispatcher.stop, busy), return_exceptions=True)
        for board in self._boards.values():
            await board.player.end()
        await self._end_together(tell=False)
        await asyncio.gather(*(self._disconnect(board) for board in self._boards.values()))

    def _remember(self, device: Device) -> _Board:
        player = BoardPlayer(self._dispatcher, device.device_id, again=AGAIN_S.get(device.adapter))
        board = self._boards[device.device_id] = _Board(device, player)
        return board

    def _connect(self, board: _Board) -> None:
        if self._running and board.device.enabled and board.task is None:
            board.task = asyncio.create_task(self._keep(board))

    async def _disconnect(self, board: _Board) -> None:
        task, board.task = board.task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _keep(self, board: _Board) -> None:
        """One session after the other: each ends only when its link was never there."""
        retry = self._retry
        while True:
            transport = None
            try:
                stops = STOPS.get(board.device.adapter, ())
                transport = self._transport(board.device.endpoint, stops=stops)
                name, route = Said(board.device.adapter), Said(board.device.endpoint.transport)
                log.debug("%s (%s, %s) uses link %d", board.id, name, route, transport.number)
                session = Session(
                    device_id=board.id,
                    adapter=MANAGED[board.device.adapter](),
                    transport=transport,
                    bus=self._bus,
                    **self._pace,
                )
                menu = MENUS.get(board.device.adapter, ())
                self._dispatcher.bind(board.id, session, frozenset(scan.key for scan in menu))
                board.session = session
                await session.run()
            except Exception as exc:
                # The kind only: the text can hold the port or the address.
                log.debug("%s is not reached (%s)", board.id, type(exc).__name__)
                board.why = "" if transport is None else transport.health().why
            finally:
                self._dispatcher.unbind(board.id)
                board.session = None
                if transport is not None:
                    await transport.close()
            await asyncio.sleep(retry)
            retry = min(retry * 2, max(self._retry, RETRY_MAX_S))

    # -- what they report ----------------------------------------------------------

    def _take(self, event: Envelope) -> None:
        board = self._boards.get(event.device_id)
        if board is None or event.payload is None:
            return
        if event.type == "observation":
            obs = observation(event.payload)
            if obs is None:
                return
            for table in (board.heard, self.heard):
                if (seen := sighting(obs, self._policy(table))) is not None:
                    table.note(seen)
        elif event.type == "error":
            board.problem = str(event.payload.get("error", ""))
            log.debug("%s reports a problem: %s", board.id, shape(board.problem))
        elif event.type == "status" and (state := event.payload.get("session")):
            log.debug("%s: the session is %s", board.id, Said(state))

    # -- finding and adding ----------------------------------------------------------

    async def look(self) -> dict[str, Any]:
        """Where a board could be. Opens nothing.

        Each place has a word for ``ask`` and ``add``, good until the next look. What
        cannot be asked is listed too, with the reason.
        """
        listed, nearby = await asyncio.gather(self._list_ports(), self._listen_nearby())
        places: dict[str, _Place] = {}
        machines = self._gateways.machines() if self._gateways is not None else []
        ours = self._ours()
        remote = (_remote_place(one, device, ours) for one in machines for device in one.devices)
        for place in (*listed[0], *remote, *nearby[0]):
            if len(places) < MAX_PLACES:
                places[secrets.token_hex(8)] = place
        self._places = places
        for place in places.values():
            can, why = Said(place.shown["can_ask"]), Said(place.shown["why_not"] or "-")
            hint = Said(place.shown["hint"] or "-")
            route = Said(place.endpoint.transport)
            log.debug("a place on the route %s: %s, can be asked: %s, %s", route, hint, can, why)
        return {
            "places": [{"place": word, **place.shown} for word, place in places.items()],
            "ports_error": listed[1],
            "bluetooth_error": nearby[1],
            # Also those without a device: they are connected, and need an "allow" there.
            "gateways": [{"name": one.name, "devices": len(one.devices)} for one in machines],
        }

    async def _list_ports(self) -> tuple[list[_Place], str]:
        answer, error = None, ""
        if self._ha is not None:
            try:
                answer = await self._ha.serial_ports()
            except HaDevicesError as err:
                error = err.code
        ours = self._ours()
        ports = list(read_ports(answer, allowed=self._allowed, ours=ours, app=self._app))
        known = {port.locator for port in ports if port.allowed}
        if answer is None:
            # Home Assistant has no such list, or does not answer. What the operator
            # allowed can still be used.
            ports += [
                Port(at, Route.CABLE, Use.NOT_KNOWN, allowed=True, ours=at in ours)
                for at in self._allowed
                if at not in known
            ]
        return [_port_place(port) for port in ports if port.use is not Use.ABSENT], error

    async def _listen_nearby(self) -> tuple[list[_Place], str]:
        if self._radios is None:
            return [], ""
        try:
            heard = await self._radios.heard()
        except HaDevicesError as err:
            return [], err.code
        ours = self._ours()
        places = []
        for board in boards_nearby(heard):
            endpoint = Endpoint(RouteKind.HA_BLUETOOTH, f"{board.console}@{board.address}")
            taken = endpoint.locator in ours
            ready = board.reach is Reach.READY and not taken
            places.append(
                _Place(
                    endpoint,
                    {
                        "route": str(RouteKind.HA_BLUETOOTH),
                        "title": board.name or board.address,
                        "address": board.address,
                        "hint": FIRMWARE.get(board.looks_like, ""),
                        "rssi": board.rssi,
                        "can_ask": ready,
                        "why_not": "" if ready else "ours" if taken else str(board.reach),
                        "used_by": [],
                    },
                )
            )
        return places, ""

    def _ours(self) -> set[str]:
        return {board.device.endpoint.locator for board in self._boards.values()}

    async def ask(self, word: str) -> dict[str, Any]:
        """Find out who is at one of the places of the last look."""
        place = self._place(word)
        if self._asking.locked():
            raise BoardError("in_flight")
        async with self._asking:
            if self._ha is not None and place.endpoint.transport in BEHIND_HA:
                # Somebody wants that board now, which is when the integration has to be
                # there. If it cannot be, trying to reach the board says why.
                with suppress(HaDevicesError):
                    await self._ha.load_for_boards()
            adapters = text_adapters(RECOGNISED)
            finding = await find(
                lambda: self._transport(place.endpoint), adapters, **self._asking_for
            )
        place.finding = finding
        who = Said(finding.info.adapter) if finding.info else Said("nobody")
        number = version(finding.info.version if finding.info else "")
        why = Said(finding.why or "-")
        log.debug("asked who is there: %s, %s %s (%s)", Said(finding.outcome), who, number, why)
        info = finding.info
        return {
            "outcome": str(finding.outcome),
            "why": finding.why,
            "firmware": FIRMWARE.get(info.adapter, info.adapter) if info else "",
            "version": (info.version or "") if info else "",
            "board": (info.board or "") if info else "",
            "can_add": _can_add(finding),
            "hears": _hears(finding),
        }

    async def add(self, word: str, label: str) -> dict[str, Any]:
        """Add the board that was found at a place."""
        place = self._place(word)
        finding = place.finding
        if finding is None or finding.info is None or not _can_add(finding):
            raise BoardError("not_identified")
        adapter = finding.info.adapter
        label = _label(label)
        async with self._changing:
            if place.endpoint.locator in self._ours():
                raise BoardError("board_added_already")
            if len(self._boards) >= MAX_BOARDS:
                raise BoardError("too_many_boards")
            device = await self._write(
                lambda: self._registry.add(label=label, adapter=adapter, endpoint=place.endpoint)
            )
            board = self._remember(device)
            self._connect(board)
            place.shown |= {"can_ask": False, "why_not": "ours"}
        log.info("added the board %s (%s)", board.id, device.adapter)
        return self.describe(board.id)

    def _place(self, word: str) -> _Place:
        place = self._places.get(word)
        if place is None:
            raise BoardError("place_not_found")
        if not place.shown["can_ask"]:
            raise BoardError("place_not_usable")
        return place

    async def _write(self, change: Callable[[], Device]) -> Device:
        if self._registry.mode != "normal":
            raise BoardError("boards_read_only")
        try:
            # On the disk before anybody is told, and a slow disk holds up nobody else.
            return await asyncio.to_thread(change)
        except OSError:
            log.exception("the list of boards could not be written")
            raise BoardError("boards_not_saved") from None

    # -- changing --------------------------------------------------------------------

    async def rename(self, device_id: str, label: str) -> dict[str, Any]:
        label = _label(label)
        async with self._changing:
            board = self._board(device_id)
            board.device = await self._write(lambda: self._registry.rename(device_id, label))
        return self.describe(device_id)

    async def switch(self, device_id: str, enabled: bool) -> dict[str, Any]:
        """Use a board, or leave it and its port to something else."""
        async with self._changing:
            board = self._board(device_id)
            if board.device.enabled != enabled:
                if not enabled:
                    await self._leave(board)
                board.device = await self._write(
                    lambda: self._registry.set_enabled(device_id, enabled)
                )
                self._connect(board)
        return self.describe(device_id)

    async def remove(self, device_id: str) -> None:
        async with self._changing:
            board = self._board(device_id)
            await self._leave(board)
            try:
                await self._write(lambda: self._removed(board.device))
            except BoardError:
                self._connect(board)
                raise
            del self._boards[device_id]
        log.info("removed the board %s", device_id)

    def _removed(self, device: Device) -> Device:
        self._registry.remove(device.device_id)
        return device

    async def _leave(self, board: _Board) -> None:
        """End its scan and let go of it."""
        if self._active(board) is not None:
            with suppress(Exception):
                await self._dispatcher.stop(board.id)
        await board.player.end()
        await self._disconnect(board)
        board.problem = board.why = ""

    # -- scanning ----------------------------------------------------------------------

    def menu(self, device_id: str) -> tuple[Scan, ...]:
        """The scans of a board: those of its firmware, less what this version cannot do."""
        board = self._board(device_id)
        scans = MENUS.get(board.device.adapter, ())
        session = board.session
        if session is None or session.phase is not Phase.READY or session.info is None:
            return scans
        return tuple(scan for scan in scans if scan.key in session.offered)

    def turns(self, device_id: str, topics: Iterable[str]) -> tuple[Scan, ...]:
        """The scans it takes to hear ``topics`` with this board."""
        try:
            return turns(topics, self.menu(device_id))
        except ValueError:
            raise BoardError("bad_request") from None

    async def listen(self, device_id: str, topics: Iterable[str], seconds: int) -> None:
        """Have one board listen for ``topics``, in turns of ``seconds`` if it takes several."""
        board, chosen = self._board(device_id), frozenset(topics)
        scans = self.turns(device_id, chosen)
        async with board.lock:
            board.problem = ""
            await _done(board.player.play(scans, seconds))
            board.chosen = chosen

    async def stop(self, device_id: str) -> None:
        """End what a board is doing, whoever began it. Its turns are over either way."""
        board = self._board(device_id)
        async with board.lock:
            for player in (board.player, self._shared(device_id)):
                if player is not None:
                    await player.end()
            await _done(self._dispatcher.stop(device_id))

    def share_out(
        self, device_ids: Collection[str], topics: Collection[str], *, everyone: bool = False
    ) -> Plan:
        """Who would listen for what. Starts nothing."""
        menus = {one: self.menu(one) for one in dict.fromkeys(device_ids)}
        try:
            return share(topics, menus, everyone=everyone)
        except ValueError:
            raise BoardError("bad_request") from None

    async def listen_together(
        self,
        device_ids: Collection[str],
        topics: Collection[str],
        seconds: int,
        *,
        everyone: bool = False,
    ) -> None:
        """Share ``topics`` out among boards. One that is away gets nothing to do.

        Raises when none of them has started.
        """
        members = [self._board(one).id for one in dict.fromkeys(device_ids)]
        async with self._changing:
            there = [one for one in members if self.state(one) == "ready"]
            if not there:
                raise BoardError("device_not_ready" if members else "bad_request")
            plan = self.share_out(there, topics, everyone=everyone)
            await self._end_together(tell=True)
            for one in there:
                board = self._boards[one]
                board.problem = ""
                await board.player.end()
            players = {
                one: BoardPlayer(
                    self._dispatcher, one, again=AGAIN_S.get(self._boards[one].device.adapter)
                )
                for one in there
            }
            group = Group(players)
            refused = {one: "device_not_ready" for one in members if one not in there}
            for failure in await group.start(plan, seconds):
                refused[failure.device] = _code(failure.error)
            self._together = _Together(group, players, plan, frozenset(topics), seconds, refused)
            if not group.playing:
                self._together = None
                raise BoardError(next(iter(refused.values()), "device_not_ready"))

    async def stop_together(self) -> None:
        """Stop every board that was started together with others."""
        async with self._changing:
            if refused := await self._end_together(tell=True):
                raise BoardError(refused)

    async def _end_together(self, *, tell: bool) -> str:
        """The first error code of a board that could not be told, or empty."""
        together, self._together = self._together, None
        if together is None:
            return ""
        refused = await together.group.stop() if tell else ()
        for player in together.players.values():
            await player.end()
        return _code(refused[0].error) if refused else ""

    # -- what the interface shows ------------------------------------------------------

    def ids(self) -> list[str]:
        return [board.id for board in self._boards.values()]

    def name(self, device_id: str) -> str:
        return self._board(device_id).device.label

    def clear(self, device_id: str) -> None:
        """Forget what a board heard. The list of all of them together keeps its own."""
        self._board(device_id).heard.clear()

    def state(self, device_id: str) -> str:
        """One word: ``off``, ``away``, ``asking``, ``ready``, ``other_firmware``, ``no_scans``."""
        board = self._board(device_id)
        session = board.session
        if not board.device.enabled:
            return "off"
        if session is None or not session.transport.health().open:
            return "away"
        return {
            Phase.READY: "ready",
            Phase.UNKNOWN_DEVICE: "other_firmware",
            Phase.NOTHING_OFFERED: "no_scans",
        }.get(session.phase, "asking")

    def describe(self, device_id: str) -> dict[str, Any]:
        board = self._board(device_id)
        session, state = board.session, self.state(device_id)
        info = session.info if session is not None else None
        why = ""
        if state == "away":
            why = session.transport.health().why if session is not None else board.why
            why = why or board.why
        return {
            "device_id": board.id,
            "name": board.device.label,
            "adapter": board.device.adapter,
            "firmware": FIRMWARE.get(board.device.adapter, board.device.adapter),
            "version": (info.version or "") if info else "",
            "board": (info.board or "") if info else "",
            "route": board.device.endpoint.transport,
            "enabled": board.device.enabled,
            "state": state,
            "why": why,
            "problem": self._problem(board),
            "scanning": (active := self._active(board)) is not None and not active.waiting,
            "topics": _topics(self.menu(device_id)),
            "heard": len(board.heard),
        }

    def facts(self) -> Iterable[str]:
        """How things stand, for the debug log: ids and fixed words only."""
        for one in self._gateways.machines() if self._gateways is not None else ():
            has = ", ".join(f"{d.id} ({d.vendor}:{d.product})" for d in one.devices)
            yield f"gateway {one.id} is connected, devices: {has or 'none'}"
        for one_id in self.ids():
            board = self.describe(one_id)
            words = [f"version {version(board['version'])}", f"problem {shape(board['problem'])}"]
            words += [f"{key} {board[key] or '-'}" for key in ("adapter", "route", "state", "why")]
            words += [f"scanning {board['scanning']}", f"heard {board['heard']}"]
            yield f"board {one_id}: " + ", ".join(words)

    def overview(self) -> dict[str, Any]:
        """Every board, and what can be listened for with them."""
        return {
            "devices": [self.describe(one) for one in self.ids()],
            "topics": [
                {"id": t.id, "radio": t.radio, "title": t.title, "hint": t.hint} for t in TOPICS
            ],
            "read_only": self._registry.mode != "normal",
        }

    def snapshot(self, device_id: str, limit: int) -> dict[str, Any]:
        """The list of one board, and what it is doing."""
        board = self._board(device_id)
        return {**board.heard.snapshot(limit), **self.doing(device_id)}

    def doing(self, device_id: str) -> dict[str, Any]:
        """What one board is doing, as ``ScanRota.status`` says it of a Biscuit."""
        board = self._board(device_id)
        connected = self.state(device_id) == "ready"
        together = self._together
        rota = _rota(board.player, board.chosen)
        if rota is None and together is not None and device_id in together.players:
            rota = _rota(together.players[device_id], together.chosen)
        listening = rota is not None and not rota["ended"]
        return {
            "connected": connected,
            "scan_state": "listening" if listening else "idle",
            "scan_known": connected,
            "rota": rota,
            "problem": self._problem(board),
        }

    def snapshot_together(self, limit: int) -> dict[str, Any]:
        """What all boards heard, and what those that were started together are doing."""
        together = self._together
        rota: dict[str, Any] | None = None
        parts: list[dict[str, Any]] = []
        unheard: list[str] = []
        connected = any(self.state(one) == "ready" for one in self.ids())
        if together is not None:
            unheard = list(together.plan.unheard)
            for one in (*together.plan.turns, *together.refused):
                if one not in self._boards or any(part["device_id"] == one for part in parts):
                    continue
                player = together.players.get(one)
                rota_of_it = _rota(player, together.chosen) if player is not None else None
                waiting = together.refused.get(one, "") or (
                    rota_of_it["waiting"] if rota_of_it else ""
                )
                parts.append(
                    {
                        "device_id": one,
                        "name": self._boards[one].device.label,
                        "turns": _shown(together.plan.turns.get(one, ()), together.chosen),
                        "waiting": waiting,
                        # By another command, or it was stopped by itself.
                        "left_out": rota_of_it is None or bool(rota_of_it["ended"]),
                        "problem": self._problem(self._boards[one]),
                    }
                )
            left = [
                status
                for player in together.players.values()
                if (status := player.status()) is not None
            ]
            over = all(status.taken_over_age is not None for status in left)
            heard_by_some = sorted(together.chosen - set(unheard))
            rota = (
                None
                if not left
                else {
                    "chosen": sorted(together.chosen),
                    "turns": [heard_by_some],
                    "now": 0,
                    "next": 0,
                    "seconds": together.seconds,
                    "left": None,
                    "waiting": "",
                    "refused": [],
                    "ended": "taken_over" if over else "",
                    "ended_age": (
                        round(min(status.taken_over_age or 0.0 for status in left))
                        if over
                        else None
                    ),
                }
            )
        return {
            **self.heard.snapshot(limit),
            "connected": connected,
            "scan_state": "listening" if rota and not rota["ended"] else "idle",
            "scan_known": connected,
            "rota": rota,
            "problem": "",
            "parts": parts,
            "unheard": unheard,
        }

    # -- internals -----------------------------------------------------------------------

    def _board(self, device_id: str) -> _Board:
        board = self._boards.get(device_id)
        if board is None:
            raise BoardError("board_not_found")
        return board

    def _active(self, board: _Board) -> BoardPlayer | None:
        """What keeps the board at its scans now: its own choice, or that of a group."""
        for player in (board.player, self._shared(board.id)):
            if player is not None and player.playing:
                return player
        return None

    def _shared(self, device_id: str) -> BoardPlayer | None:
        return self._together.players.get(device_id) if self._together is not None else None

    def _problem(self, board: _Board) -> str:
        if board.session is not None and board.session.health is SessionHealth.LOST:
            return "unreadable"
        active = self._active(board)
        if active is not None and active.waiting not in ("", "device_not_ready"):
            return active.waiting
        return board.problem


def _port_place(port: Port) -> _Place:
    kind = RouteKind.SERIAL if port.route is Route.CABLE else RouteKind.HA_SERIAL
    why_not = ""
    if port.ours:
        why_not = "ours"
    elif port.use is Use.USED:
        why_not = "in_use"
    elif not port.allowed:
        why_not = "not_allowed"
    return _Place(
        Endpoint(kind, port.locator),
        {
            "route": str(kind),
            "title": port.title or port.locator.rsplit("/", 1)[-1],
            "address": port.locator if port.route is Route.CABLE else "",
            "hint": port.hint,
            "rssi": None,
            "can_ask": port.can_ask,
            "why_not": why_not,
            # Who has it, or, when nobody has, whose stick it looks like.
            "used_by": [one for one in (port.used_by or port.looks_like) if one],
        },
    )


def _remote_place(machine: Machine, device: SerialDevice, ours: Collection[str]) -> _Place:
    endpoint = Endpoint(RouteKind.GATEWAY, locator(machine, device))
    taken = endpoint.locator in ours
    hint = usb_hint(device.vendor, device.product)
    return _Place(
        endpoint,
        {
            "route": str(RouteKind.GATEWAY),
            "title": device.name or hint or "Serial device",
            "address": machine.name,
            "hint": hint,
            "rssi": None,
            "can_ask": not taken,
            "why_not": "ours" if taken else "",
            "used_by": [],
        },
    )


def _can_add(finding: Finding) -> bool:
    return (
        finding.outcome is Outcome.FOUND
        and finding.info is not None
        and finding.info.adapter in MANAGED
        and bool(_hears(finding))
    )


def _hears(finding: Finding) -> list[str]:
    if finding.info is None:
        return []
    menu = MENUS.get(finding.info.adapter, ())
    return _topics(tuple(scan for scan in menu if scan.key in finding.capabilities))


def _topics(menu: Iterable[Scan]) -> list[str]:
    heard = {topic for scan in menu for topic in scan.hears}
    return [topic.id for topic in TOPICS if topic.id in heard]


def _shown(scans: Iterable[Scan], chosen: Collection[str]) -> list[list[str]]:
    return [[topic for topic in scan.hears if topic in chosen] for scan in scans]


def _rota(player: BoardPlayer, chosen: frozenset[str]) -> dict[str, Any] | None:
    status = player.status()
    if status is None:
        return None
    over, count = status.taken_over_age is not None, len(status.scans)
    parts = _shown(status.scans, chosen)
    return {
        "chosen": sorted({topic for part in parts for topic in part}),
        "turns": parts,
        "now": status.turn if status.running else None,
        "next": (status.turn + 1) % count if status.running else status.turn,
        "seconds": round(status.seconds),
        "left": None if status.left is None else round(status.left),
        "waiting": status.waiting,
        "refused": [],
        "ended": "taken_over" if over else "",
        "ended_age": round(status.taken_over_age or 0.0) if over else None,
    }


def _label(text: str) -> str:
    """A name that the operator gives: one line that can be shown."""
    shown = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C").strip()
    if not 0 < len(shown) <= LABEL_MAX_CHARS:
        raise BoardError("bad_board_name")
    return shown


async def _done(work: Awaitable[None]) -> None:
    """A command to a board; whatever goes wrong becomes a code."""
    try:
        await work
    except Exception as exc:
        raise BoardError(_code(exc)) from None


def _code(exc: Exception) -> str:
    if not isinstance(exc, CommandError):
        return "board_link_lost"  # it failed on the way
    # The registry has a board that is switched off, and gives the dispatcher none.
    return "board_off" if exc.code == "device_not_found" else exc.code
