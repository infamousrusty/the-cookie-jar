"""The agent as a process: the search, the radios, and the one that calls."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from socket import AF_INET, AF_INET6, AF_NETLINK
from typing import Any, Final

from aiohttp import web

from .. import __version__
from ..contracts import ContractError, FoundRadio, Transport
from ..drivers import chosen
from ..drivers.usb import only_place
from ..link import Service, UnixListener, connects_as, expected_uid
from ..link.nodes import (
    DOWN,
    HEARTBEAT_S,
    MOST_RADIOS,
    NODE_PATH,
    Done,
    Down,
    Grant,
    Hello,
    Inventory,
    Order,
    Refusal,
    Report,
)
from ..link.wire import Wire, new_socket
from ..runtime import ConfigError, Paths, machine_name, until_stopped
from .pipe import FromChild
from .processes import Child
from .radio import Outside, Radio
from .search import Search

log = logging.getLogger(__name__)

#: The list of radios is sent again now and then. Whoever could not keep it the last
#: time gets another chance.
_TELL_AGAIN_S: Final = 30.0


class Agent:
    """Open between :meth:`start` and :meth:`stop`."""

    def __init__(self, paths: Paths, name: str, environment: Mapping[str, str]) -> None:
        self._paths, self._name = paths, name
        self._service = {"agent": Service.AGENT, "agent-net": Service.AGENT_NET}[name]
        self._environment = environment
        names = chosen(environment.get("SDR_DRIVERS", ""))
        self._search = Search(names, environment, self._looked)
        #: Whether opening one stick disturbs the opening of another: SoapySDR opens each
        #: of them for a moment to find the one that is meant.
        self._in_turn = "soapy" in names
        self._opening_a_stick = asyncio.Lock()
        #: What the search saw the last time.
        self._found: dict[str, FoundRadio] | None = None
        self._told: Inventory | None = None
        self._tell_again = 0.0
        self._radios: dict[str, Radio] = {}
        self._wire: Wire[Down] | None = None
        self._runner: web.AppRunner | None = None
        # So that the runs before and after a new start of the agent differ.
        self._run = secrets.randbits(31)
        #: The highest one of radios that are forgotten.
        self._term = 0

    async def start(self) -> None:
        dsp = expected_uid(Service.DSP, listener=self._service)

        async def take(request: web.Request) -> web.StreamResponse:
            if connects_as(request) != dsp:
                log.warning("refused user %s", connects_as(request))
                raise web.HTTPForbidden
            socket = new_socket(HEARTBEAT_S)
            await socket.prepare(request)
            await self._serve(Wire(socket, DOWN, "dsp"))
            return socket

        app = web.Application()
        app.router.add_get(NODE_PATH, take)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=5)
        await self._runner.setup()
        path = self._paths.agent_socket(self._name)
        for left in path.parent.glob("samples-*.sock"):
            # Of radios that were open when an agent before this one was killed.
            left.unlink(missing_ok=True)
        await web.SockSite(self._runner, UnixListener(path).open()).start()
        self._search.start()

    async def stop(self) -> None:
        """Close every radio."""
        await self._search.stop()
        await asyncio.gather(*(radio.stop() for radio in self._radios.values()))
        self._radios.clear()
        if self._wire is not None:
            self._wire.end()
        if self._runner is not None:
            await self._runner.cleanup()

    # --- radios ---

    def _looked(self) -> None:
        """The search has something to say. That is once a second for each driver."""
        if self._search.radios != self._found:
            self._found = self._search.radios
            for radio in self._radios.values():
                radio.look_again()
        self._tell()

    def _tell(self) -> None:
        """Say which radios there are, if that has changed or was said long ago."""
        if self._found is None or self._wire is None:
            return
        connected = dict(self._found)
        for radio in self._radios.values():
            if radio.working is not None:
                connected.setdefault(radio.working.locator, radio.working)
        radios = tuple(connected[place] for place in sorted(connected))[:MOST_RADIOS]
        moment = asyncio.get_running_loop().time()
        now = Inventory(radios=radios, drivers=self._search.reports)
        if now != self._told or moment >= self._tell_again:
            self._told, self._tell_again = now, moment + _TELL_AGAIN_S
            self._wire.send(now)

    # --- dsp ---

    def _send(self, message: Report | Done) -> None:
        if self._wire is not None:
            self._wire.send(message)

    async def _serve(self, wire: Wire[Down]) -> None:
        """Do what comes over this connection. A newer one replaces it."""
        if self._wire is not None:
            self._wire.end()
        self._wire, self._told = wire, None
        writer = asyncio.create_task(wire.write_until_over())
        try:
            term = max((radio.term for radio in self._radios.values()), default=0)
            wire.send(
                Hello(
                    software=__version__,
                    machine=machine_name(),
                    highest_term=max(term, self._term),
                )
            )
            self._tell()
            while (message := await wire.receive()) is not None:
                if self._wire is wire:
                    await self._take_in(message)
        except ContractError as exc:
            log.warning("dsp is cut off: %s", exc)
        finally:
            wire.end()
            if self._wire is wire:
                self._wire = None
            await writer

    async def _take_in(self, message: Down) -> None:
        if isinstance(message, Grant):
            for other in list(self._radios.values()):
                if other.device_id != message.device_id and other.locator == message.locator:
                    # The controller has forgotten it and found it again. What runs
                    # under the old id would keep the radio from the new one.
                    await self._forget(other)
        radio = self._radios.get(message.device_id)
        if radio is None:
            if len(self._radios) >= MOST_RADIOS:
                await self._forget_idle()
            if len(self._radios) >= MOST_RADIOS:
                log.warning("more than %d radios at once", MOST_RADIOS)
                if isinstance(message, Order):
                    self._send(Done(order=message.order, problem=Refusal(code="too_many")))
                return
            radio = self._radios[message.device_id] = Radio(message.device_id, self._outside())
        radio.take_in(message)

    async def _forget_idle(self) -> None:
        """Make room, without forgetting the highest term."""
        for radio in [radio for radio in self._radios.values() if radio.idle]:
            await self._forget(radio)

    async def _forget(self, radio: Radio) -> None:
        self._term = max(self._term, radio.term)
        del self._radios[radio.device_id]
        await radio.stop()

    def _outside(self) -> Outside:
        async def start(run: int, tell: Callable[[Child, FromChild], None]) -> Child:
            listener = UnixListener(self._paths.samples_socket(self._name, run))
            user = expected_uid(Service.DSP, listener=self._service)
            return await Child.start(self._environment, tell, "open", listener=listener, user=user)

        return Outside(
            # By name, because the table is replaced at every search.
            find=lambda place: (self._found or {}).get(place),
            next_run=self._next_run,
            start=start,
            turn=self._turn,
            send=self._send,
            changed=self._tell,
            clock=asyncio.get_running_loop().time,
        )

    def _turn(self, radio: FoundRadio) -> AbstractAsyncContextManager[Any]:
        if self._in_turn and radio.transport is Transport.USB:
            return self._opening_a_stick
        return contextlib.nullcontext()

    def _next_run(self) -> int:
        self._run = (self._run + 1) % 2**32
        return self._run


def other_sockets(environment: Mapping[str, str]) -> tuple[int, ...]:
    """By netlink the USB library hears what is plugged in. Radios behind a network need more,
    and are there only with these settings. It holds for the child processes as well."""
    remote = environment.get("SDR_RTLTCP") or environment.get("SDR_SOAPY")
    network = (AF_INET, AF_INET6) if remote else ()
    return (AF_NETLINK, *network)


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    name = environment.get("SDR_AGENT", "agent")
    if name not in ("agent", "agent-net"):
        raise ConfigError("SDR_AGENT is agent or agent-net")
    try:
        # Here, or each search would fail for it and the agent would find nothing.
        only_place(environment)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    try:
        # Only the names. The drivers are loaded in the child processes.
        agent = Agent(Paths.read(environment), name, environment)
    except ValueError as exc:
        raise ConfigError(f"SDR_DRIVERS: {exc}") from None
    await agent.start()
    try:
        log.info("ready")
        await until_stopped()
    finally:
        await agent.stop()
