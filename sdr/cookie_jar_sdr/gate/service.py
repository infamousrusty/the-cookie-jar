"""The gate as a process: a port with HTTPS for machines, and for nobody else.

Inside the app of Home Assistant people come in through Home Assistant, so ``api`` has no port.
A machine with radios at another place needs one. It finds three things here: a way to join with
a code that works once, and two connections for whoever has a key and was let in. No page is
here, no sign-in, and nothing that a person can do. The controller has a socket for the gate
alone, and would not answer more than that there either.

The gate has a certificate of its own, which nobody has vouched for. The text by which a machine
joins has this certificate in it, and the machine takes no other one.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from aiohttp import web

from ..api.service import Api
from ..confine import only_sockets
from ..link import CallClient, network_of
from ..link.ways import Local
from ..runtime import ConfigError, Paths, work_until_stopped

log = logging.getLogger(__name__)

#: Connections at once. A machine has two, and :data:`..controller.joining.MOST_NODES` can join.
MOST: Final = 160
#: And from one address, so that one that misbehaves leaves room for the others. Several
#: machines can be behind one address.
MOST_FROM_ONE: Final = 24
#: To agree on a key takes one or two trips. Whoever says nothing is not waited for.
_HANDSHAKE_S: Final = 10.0
_GOODBYE_S: Final = 5.0
_BACKLOG: Final = 64
#: Where no more files can be opened, for one.
_REST_S: Final = 1.0


class Porch:
    """Takes the calls of a port, and no more of them than there is room for."""

    def __init__(self, listener: socket.socket, server: web.Server, trust: ssl.SSLContext) -> None:
        self._listener = listener
        self._server = server
        self._trust = trust
        #: Who has called and is not known to the server yet.
        self._shaking: dict[asyncio.Task[None], str] = {}

    def _all(self) -> list[str]:
        """The networks of everybody who is here."""
        inside = (handler.transport for handler in self._server.connections)
        names = [_network(end.get_extra_info("peername")) for end in inside if end is not None]
        return [*names, *self._shaking.values()]

    async def take(self) -> None:
        """Until it is cancelled."""
        loop = asyncio.get_running_loop()
        full = False
        try:
            while True:
                try:
                    caller, address = await loop.sock_accept(self._listener)
                except OSError as exc:
                    log.warning("a call was not taken: %s", exc)
                    await asyncio.sleep(_REST_S)
                    continue
                network, here = _network(address), self._all()
                if len(here) >= MOST or here.count(network) >= MOST_FROM_ONE:
                    if not full:
                        # Once, until there is room again.
                        log.warning("there are too many connections; more are refused")
                    full = True
                    caller.close()
                    continue
                full = False
                greeting = asyncio.create_task(self._greet(caller))
                self._shaking[greeting] = network
                greeting.add_done_callback(self._shaking.pop)
        finally:
            for greeting in list(self._shaking):
                greeting.cancel()

    async def _greet(self, caller: socket.socket) -> None:
        """Agree on a key. From then on the server looks after the connection."""
        loop = asyncio.get_running_loop()
        # Whoever scans a network for ports calls as well, and that is no news.
        with contextlib.suppress(OSError, TimeoutError):
            await loop.connect_accepted_socket(
                self._server,
                caller,
                ssl=self._trust,
                ssl_handshake_timeout=_HANDSHAKE_S,
                ssl_shutdown_timeout=_GOODBYE_S,
            )


def _network(address: object) -> str:
    host = address[0] if isinstance(address, tuple) and address else ""
    return network_of(str(host))


def _port(environment: Mapping[str, str]) -> tuple[str, int]:
    text = environment.get("SDR_GATE_LISTEN", "")
    host, _, port = text.rpartition(":")
    try:
        address, number = ipaddress.IPv4Address(host), int(port)
    except ValueError:
        raise ConfigError("SDR_GATE_LISTEN is not an address and a port, 0.0.0.0:8444") from None
    if not 0 <= number <= 65535:
        raise ConfigError("SDR_GATE_LISTEN: there is no such port")
    return str(address), number


def _trust(environment: Mapping[str, str]) -> ssl.SSLContext:
    trust = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    # Whoever calls is a program of this platform, and none of them is older.
    trust.minimum_version = ssl.TLSVersion.TLSv1_3
    names = ("SDR_GATE_CERTIFICATE", "SDR_GATE_KEY")
    try:
        certificate, key = (Path(environment[name]) for name in names)
        trust.load_cert_chain(certificate, key)
    except KeyError as exc:
        raise ConfigError(f"{exc.args[0]} is missing") from None
    except (OSError, ssl.SSLError) as exc:
        raise ConfigError(f"the certificate of the gate cannot be used: {exc}") from None
    return trust


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    paths, port, trust = Paths.read(environment), _port(environment), _trust(environment)
    path = paths.gate_socket
    try:
        listener = socket.create_server(port, backlog=_BACKLOG)
    except OSError as exc:
        raise ConfigError(f"the gate cannot listen at {port[0]}:{port[1]}: {exc}") from None
    with listener:
        listener.setblocking(False)
        # Whoever takes this process over can answer calls, and call nobody.
        if not only_sockets(socket.AF_UNIX):
            log.warning("this machine does not limit the sockets of a program")
        async with CallClient(path) as client, Local(path) as controller:
            runner = Api(client, controller, front_uid=None, for_machines=True).runner()
            await runner.setup()
            server = runner.server
            if server is None:  # pragma: no cover - set by setup()
                raise RuntimeError("no server")
            log.info("ready at port %d", listener.getsockname()[1])
            try:
                await work_until_stopped(Porch(listener, server, trust).take())
            finally:
                await runner.cleanup()
