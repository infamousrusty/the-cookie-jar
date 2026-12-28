"""The controller as a process: its two sockets and its housekeeping."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Final

from aiohttp import web

from ..contracts import ContractError, decode, encode
from ..interface.operations import OPERATIONS, STREAM, status_of
from ..link import Answer, Call, Problem, Service, UnixListener, connects_as, expected_uid
from ..link.calls import ADDRESS_HEADER, CALL_PATH, SECRET_HEADER, STREAM_PATH, Caller
from ..link.media import MEDIA_PATH
from ..link.nodes import HEARTBEAT_S, KEY_HEADER, NODE_PATH, SERIAL_PATH
from ..link.scans import SCANNER_PATH
from ..link.ways import REFUSED_HEADER
from ..link.wire import new_socket
from ..runtime import Paths, in_home_assistant, until_stopped
from ..store import (
    Database,
    History,
    StoreError,
    accounts,
    audit,
    devices,
    nodes,
    scans,
    settings,
)
from ..store.times import DAY, HOUR, now_us
from .access import digest
from .accounts import Accounts
from .attempts import Attempts
from .catalogue import HANDLERS as CATALOGUE
from .decoders import Decoders
from .desk import Desk
from .feeds import Feeds
from .gateways import Gateways
from .house import HANDLERS as HOUSE
from .joining import Joining
from .links import NodeLink
from .notices import HANDLERS as NOTICES
from .passwords import Passwords
from .radios import Radios
from .records import HANDLERS
from .registry import Registry
from .scans import Scans
from .signals import Signals
from .streams import PageStream, Streams

log = logging.getLogger(__name__)

#: The largest body of an operation, and room for what surrounds it.
_LARGEST_CALL: Final = max(operation.largest for operation in OPERATIONS.values()) + 64 * 1024
_LARGEST_FROM_A_PAGE: Final = 4096
_HOUSEKEEPING_S: Final = 3600.0
#: A lease that ran out ends within this time.
_TICK_S: Final = 0.5
#: And the scanner hears within this time that somebody has taken its radio.
_OFTEN_S: Final = 0.25
_ROOT: Final = 0
_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
#: All that a machine elsewhere can ask for before it has a key.
_FOR_MACHINES: Final = frozenset(name for name, one in OPERATIONS.items() if one.by_machine)


class Controller:
    """Open between :meth:`start` and :meth:`stop`."""

    def __init__(
        self, paths: Paths, authority: Path | None = None, *, in_house: bool = False
    ) -> None:
        self._paths = paths
        #: Whether people come in through Home Assistant.
        self._in_house = in_house
        self._database = Database(paths.state)
        self._passwords = Passwords()
        self.registry = Registry(self._database, time.monotonic, serve_own=in_house)
        self.feeds = Feeds(self.registry, time.monotonic)
        #: The serial devices of other machines, where there is an app that works with them.
        self._gateways = Gateways(
            paths.serial_socket, lambda node: self.registry.nodes.get(node), self.registry.seen
        )
        self.registry.has_serial = self._gateways.connected
        self.registry.when_cut_off.append(self._gateways.end)
        self._history = History(paths.state)
        self.signals = Signals(self._history, time.monotonic)
        self.scans = Scans(self._database, self.registry, self.feeds, self.signals, time.monotonic)
        self.decoders = Decoders(
            self._database, self._history, self.registry, self.feeds, time.monotonic
        )
        self.desk = Desk(
            self._database,
            {
                **HANDLERS,
                **CATALOGUE,
                **NOTICES,
                **(HOUSE if in_house else Accounts(self._passwords, Attempts()).handlers()),
                **Radios(self.registry).handlers(),
                **Joining(authority, self.registry, gate=in_house).handlers(),
                **self.scans.handlers(),
                **self.signals.handlers(),
                **self.decoders.handlers(),
            },
        )
        self.streams = Streams(self.desk, self.registry, self.feeds, time.monotonic)
        self.streams.scans = self.scans.jobs
        self.streams.decoders = self.decoders.records
        self.signals.tell = self.streams.heard
        self.decoders.tell = self.streams.understood
        self.desk.rights_changed = self._rights_changed
        self._runners: list[web.AppRunner] = []
        self._chores: list[asyncio.Task[None]] = []

    def _rights_changed(self) -> None:
        self.streams.rights_changed()
        self.decoders.rights_changed()

    async def start(self) -> None:
        await self._database.open()
        try:
            await self._history.open()
            await self.registry.load()
            await self.signals.load()
            await self.scans.load()
            await self.decoders.load()
            await self.streams.load()
            api = expected_uid(Service.API, listener=Service.CONTROLLER)
            await self._listen(self._paths.controller_socket, {api}, self._for_api)
            if self._in_house:
                gate = expected_uid(Service.GATE, listener=Service.CONTROLLER)
                await self._listen(self._paths.gate_socket, {gate}, self._for_machines)
            dsp = expected_uid(Service.DSP, listener=Service.CONTROLLER)
            await self._listen(self._paths.node_socket, {dsp}, self._for_dsp)
            scanner = expected_uid(Service.SCANNER, listener=Service.CONTROLLER)
            await self._listen(self._paths.scanner_socket, {scanner}, self._for_scanner)
            # Whoever may become this user or root on the machine has the
            # database anyway, so this socket gives nothing away.
            own = {os.getuid(), _ROOT}
            await self._listen(self._paths.local_socket, own, self._for_sdrctl, mode=0o600)
        except BaseException:
            await self.stop()
            raise
        self._chores = [
            asyncio.create_task(self._housekeeping()),
            asyncio.create_task(self._ticking("radios", _TICK_S, self.registry.tick)),
            asyncio.create_task(self._ticking("scans", _OFTEN_S, self.scans.tick)),
            asyncio.create_task(self._ticking("signals", _OFTEN_S, self.signals.keeper.tick)),
            asyncio.create_task(self._ticking("decoders", _OFTEN_S, self.decoders.tick)),
            asyncio.create_task(self.streams.run()),
        ]
        total, administrators = await self._database.run(accounts.count)
        if administrators == 0 and not self._in_house:
            log.warning("there is no administrator yet; add one with: sdrctl administrator NAME")
        log.info("ready, with %d account(s)", total)

    async def stop(self) -> None:
        """Finish what has begun, then close the database."""
        for chore in self._chores:
            chore.cancel()
        await asyncio.gather(*self._chores, return_exceptions=True)
        self._chores.clear()
        await self.scans.stop()
        await self.decoders.stop()
        self.registry.disconnect_all()
        self.streams.disconnect_all()
        self.feeds.disconnect_all()
        self._gateways.end_all()
        for runner in self._runners:
            await runner.cleanup()
        self._runners.clear()
        self._passwords.close()
        with contextlib.suppress(StoreError):
            await self.signals.keeper.save()
            await self.decoders.keeper.save()
        await self._history.close()
        await self._database.close()

    async def _listen(
        self,
        path: Path,
        users: set[int],
        offer: Callable[[web.UrlDispatcher], None],
        *,
        mode: int = 0o660,
    ) -> None:
        """Answer these users, and nobody else, at a socket of their own."""
        name = f"{path.parent.name}/{path.name}"

        @web.middleware
        async def known(request: web.Request, handler: _Handler) -> web.StreamResponse:
            if connects_as(request) not in users:
                log.warning("refused user %s at %s", connects_as(request), name)
                raise web.HTTPForbidden
            return await handler(request)

        app = web.Application(client_max_size=_LARGEST_CALL, middlewares=[known])
        offer(app.router)
        await self._serve(app, path, mode)

    def _for_sdrctl(self, router: web.UrlDispatcher) -> None:
        router.add_post(CALL_PATH, self._asked(local=True))

    def _for_api(self, router: web.UrlDispatcher) -> None:
        router.add_post(CALL_PATH, self._asked())
        router.add_get(STREAM_PATH, self._page)
        self._for_nodes(router)

    def _for_machines(self, router: web.UrlDispatcher) -> None:
        """What ``gate`` passes on comes from a network. If it is ever taken over, it can say
        only what any machine out there could, and nothing in the name of a person."""
        router.add_post(CALL_PATH, self._asked(_FOR_MACHINES))
        self._for_nodes(router)

    def _for_nodes(self, router: web.UrlDispatcher) -> None:
        for path in (NODE_PATH, MEDIA_PATH, SERIAL_PATH):
            router.add_get(path, self._remote_node)

    def _asked(self, only: frozenset[str] | None = None, *, local: bool = False) -> _Handler:
        async def take(request: web.Request) -> web.Response:
            try:
                call = decode(Call, await request.read())
            except ContractError as exc:
                return _json(Answer(problem=Problem(code=exc.code)))
            if only is not None and call.operation not in only:
                return _json(Answer(problem=Problem(code="not_found")))
            return _json(await self.desk.answer(call, local=local))

        return take

    async def _remote_node(self, request: web.Request) -> web.StreamResponse:
        key = request.headers.get(KEY_HEADER, "")
        row = await self._database.run(lambda c: nodes.by_secret(c, digest(key)))
        if row is None:
            return _refused("not_signed_in")
        if row.admission is not nodes.Admission.ADMITTED:
            return _refused("node_not_admitted")
        if request.path == SERIAL_PATH:
            if not self._in_house:
                # Only the app works with serial devices. Saying so is better than silence.
                return _refused("not_offered")
            try:
                return await self._gateways.serve(request, row.node_id)
            except ContractError as exc:
                return _refused(exc.code)
        return await self._node(request, row.node_id)

    async def _page(self, request: web.Request) -> web.StreamResponse:
        caller = Caller(
            secret=request.headers.get(SECRET_HEADER),
            address=request.headers.get(ADDRESS_HEADER, ""),
        )
        try:
            principal = await self.desk.let_in(STREAM, caller)
        except ContractError as exc:
            return _refused(exc.code)
        socket = new_socket(HEARTBEAT_S, _LARGEST_FROM_A_PAGE)
        await socket.prepare(request)
        await self.streams.serve_page(PageStream(socket, principal, caller, time.monotonic))
        return socket

    def _for_dsp(self, router: web.UrlDispatcher) -> None:
        async def local_node(request: web.Request) -> web.StreamResponse:
            return await self._node(request, self.registry.local_id)

        for path in (NODE_PATH, MEDIA_PATH):
            router.add_get(path, local_node)

    def _for_scanner(self, router: web.UrlDispatcher) -> None:
        async def scanner(request: web.Request) -> web.StreamResponse:
            socket = new_socket(HEARTBEAT_S)
            await socket.prepare(request)
            await self.scans.serve(socket)
            return socket

        router.add_get(SCANNER_PATH, scanner)

    async def _serve(self, app: web.Application, path: Path, mode: int) -> None:
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=10)
        await runner.setup()
        self._runners.append(runner)
        await web.SockSite(runner, UnixListener(path, mode=mode).open()).start()

    async def _node(self, request: web.Request, node_id: str) -> web.StreamResponse:
        socket = new_socket(HEARTBEAT_S)
        await socket.prepare(request)
        if request.path == MEDIA_PATH:
            await self.feeds.serve_node(node_id, socket)
        else:
            await self.registry.serve(NodeLink(node_id, socket, time.monotonic))
        return socket

    @staticmethod
    async def _ticking(what: str, every_s: float, tick: Callable[[], Awaitable[None]]) -> None:
        while True:
            try:
                await tick()
            except Exception:
                # Without these chores no lease would ever end, and no scan.
                log.exception("the %s could not be looked after; tried again", what)
            await asyncio.sleep(every_s)

    async def _housekeeping(self) -> None:
        while True:
            try:
                await self.registry.still_here()
                for device_id in await self._database.run(tidy):
                    self.registry.device_removed(device_id)
                platform = await self._database.run(settings.read)
                for keeper in (self.signals.keeper, self.decoders.keeper):
                    await keeper.forget(now_us(), platform.history_days, self.registry.radios)
                await self._database.empty_log()
            except Exception:
                log.exception("housekeeping failed; it is tried again in an hour")
            await asyncio.sleep(_HOUSEKEEPING_S)


def tidy(connection: sqlite3.Connection) -> list[str]:
    """Delete what has run out: sign-ins, codes, old sessions and scans, old lines of the
    log.

    Also radios that were found once and that nobody ever put into service. Their ids
    are given back.
    """
    at_us = now_us()
    platform = settings.read(connection)
    accounts.forget_sign_ins(connection, now_us=at_us, idle_us=platform.idle_hours * HOUR)
    gone = audit.forget(connection, at_us - platform.audit_days * DAY)
    if gone:
        log.info("%d lines of the audit log were older than %d days", gone, platform.audit_days)
    nodes.forget_enrolments(connection, at_us)
    before_us = at_us - platform.history_days * DAY
    devices.forget_sessions(connection, before_us)
    scans.forget(connection, before_us)
    return devices.forget_found(connection, before_us)


def _json(answer: Answer) -> web.Response:
    return web.Response(body=encode(answer), content_type="application/json")


def _refused(code: str) -> web.Response:
    """No connection, and why."""
    return web.Response(status=status_of(code), headers={REFUSED_HEADER: code})


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    authority = environment.get("SDR_CA_FILE")
    controller = Controller(
        Paths.read(environment),
        Path(authority) if authority else None,
        in_house=in_home_assistant(environment),
    )
    await controller.start()
    try:
        await until_stopped()
    finally:
        await controller.stop()
