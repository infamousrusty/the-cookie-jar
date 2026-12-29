"""The uplink as a process: what the services of this machine say goes to the platform.

On the platform's own machine ``dsp`` calls the controller at a Unix socket. On a machine that
has joined, the uplink listens at that place, and passes each connection on over HTTPS. So
``dsp``, which computes with what the air says, is the same on both and has no network, and the
key of this machine is known to the uplink alone.

On a gateway with serial devices a second service calls, at a socket of its own: the guard, which
decides there what a device is sent.

It understands nothing of what it passes on.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Final

from aiohttp import web

from ..contracts import ContractError
from ..interface.operations import status_of
from ..link import Service, UnixListener, connects_as, expected_uid
from ..link.between import pass_on
from ..link.joining import NodeKey
from ..link.media import MEDIA_PATH
from ..link.nodes import HEARTBEAT_S, NODE_PATH, SERIAL_PATH
from ..link.ways import REFUSED_HEADER, Remote, Unreachable
from ..link.wire import new_socket
from ..runtime import ConfigError, Paths, work_until_stopped

log = logging.getLogger(__name__)

_SHUTDOWN_S: Final = 5.0


class Uplink:
    """Passes the connections of one service on."""

    def __init__(self, platform: Remote, key: str, caller: Service, paths: Iterable[str]) -> None:
        self._platform = platform
        self._key = key
        self._caller = expected_uid(caller, listener=Service.UPLINK)
        self._name = caller.name.lower()
        self._stopping = asyncio.Event()
        #: Why there was no connection the last time.
        self._said: str | None = ""
        self.app = web.Application()
        self.app.on_shutdown.append(self._stop)
        for path in paths:
            self.app.router.add_get(path, self._takes(path))

    async def _stop(self, _: web.Application) -> None:
        self._stopping.set()

    def _takes(self, path: str) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def take(request: web.Request) -> web.StreamResponse:
            return await self._take(request, path)

        return take

    async def _take(self, request: web.Request, path: str) -> web.StreamResponse:
        if connects_as(request) != self._caller:
            log.warning("refused user %s", connects_as(request))
            raise web.HTTPForbidden
        # The service gets its connection when there is one to the platform. So it knows how
        # things are, and tries again at its own pace.
        try:
            inner = await self._platform.connect(self._key, path=path)
        except Unreachable as exc:
            return self._refuse("unavailable", str(exc))
        except ContractError as exc:
            return self._refuse(exc.code, str(exc))
        self._say(None)
        return await pass_on(request, inner, new_socket(HEARTBEAT_S), self._stopping)

    def _refuse(self, code: str, why: str) -> web.Response:
        self._say(why)
        return web.Response(status=status_of(code), headers={REFUSED_HEADER: code})

    def _say(self, why: str | None) -> None:
        """Once for each reason, or the log would hold nothing else."""
        if why == self._said:
            return
        self._said = why
        if why is None:
            log.info("%s is connected to the platform", self._name)
        else:
            log.warning("%s has no connection to the platform: %s", self._name, why)


def _key(environment: Mapping[str, str]) -> NodeKey:
    """What this machine got when it joined."""
    text = environment.get("SDR_NODE_FILE")
    if not text:
        raise ConfigError("SDR_NODE_FILE is missing: the file that sdrctl join has written")
    try:
        return NodeKey.load(Path(text))
    except FileNotFoundError:
        raise ConfigError(
            f"{text} is missing: this machine has not joined, see sdrctl join"
        ) from None
    except (OSError, ContractError) as exc:
        raise ConfigError(f"{text} cannot be read: {exc}") from None


async def relay(paths: Paths, key: NodeKey, serial: Path | None = None) -> None:
    """Pass on until cancelled. ``serial`` is where the guard of a gateway calls."""
    async with (
        Remote(key.url, key.authority, pinned=key.pinned) as platform,
        AsyncExitStack() as services,
    ):

        async def listen(place: Path, caller: Service, *offered: str) -> None:
            uplink = Uplink(platform, key.key, caller, offered)
            runner = web.AppRunner(uplink.app, access_log=None, shutdown_timeout=_SHUTDOWN_S)
            await runner.setup()
            services.push_async_callback(runner.cleanup)
            await web.SockSite(runner, UnixListener(place).open()).start()

        await listen(paths.node_socket, Service.DSP, NODE_PATH, MEDIA_PATH)
        if serial is not None:
            await listen(serial, Service.GUARD, SERIAL_PATH)
        log.info("ready")
        await asyncio.Event().wait()


def _serial(environment: Mapping[str, str]) -> Path | None:
    text = environment.get("SDR_SERIAL_SOCKET")
    if not text:
        return None
    place = Path(text)
    if not place.is_absolute():
        raise ConfigError("SDR_SERIAL_SOCKET is not a whole path")
    return place


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    await work_until_stopped(
        relay(Paths.read(environment), _key(environment), _serial(environment))
    )
