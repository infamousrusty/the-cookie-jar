"""A gateway for the tests: the real guard from ``gateway/package``, and boards behind it.

What stands in for others is ser2net (a local socket for each board) and the radio platform,
which lets a gateway in and passes everything on (:class:`Way`). That one has tests of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp
from aiohttp import web

from biscuit_bridge.gateways import ID_HEADER, NAME_HEADER, PATH

from .board import Board

NODE = "n_01HZXW7Q2N4T6V8Y0A1B2C3D4E"
GUARD = Path(__file__).resolve().parents[3] / "gateway/package/serial/usr/lib/cookie-jar-serial"

_RUN_THE_GUARD = """
import asyncio, hashlib, signal, sys
from pathlib import Path
here, sockets, owed, uplink, away = sys.argv[1:]
sys.path.insert(0, here)
import boards, guard
boards.SOCKETS = Path(sockets)
guard.LOOK_EVERY_S = guard.TRY_AGAIN_S = 0.05
guard.AWAY_S = float(away)

def look():
    found = {}
    for path in sorted(boards.SOCKETS.glob("*/socket")):
        tty = path.parent.name
        name = hashlib.sha256(tty.encode()).hexdigest()[:16]
        found[name] = boards.Board(name, tty, "303a", "1001", f"Board at {tty}", True)
    return found

async def main():
    running = asyncio.create_task(
        guard.Guard(look, lambda board: 0.0, guard.Owed(Path(owed))).run(Path(uplink)))
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, running.cancel)
    try:
        await running
    except asyncio.CancelledError:
        pass

asyncio.run(main())
"""


class Way:
    """What the radio platform does: let the gateway in, say who it is, pass everything on."""

    def __init__(
        self, uplink: Path, bridge: Path, node: str = NODE, name: str = "Dachboden ä"
    ) -> None:
        self._uplink = uplink
        self._bridge = bridge
        self._headers = {ID_HEADER: node, NAME_HEADER: quote(name)}
        self._joined: set[asyncio.Task[Any]] = set()
        self.there = True

    @contextlib.asynccontextmanager
    async def open(self) -> AsyncIterator[Way]:
        app = web.Application()
        app.router.add_get(PATH, self._pass_on)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        await web.UnixSite(runner, str(self._uplink)).start()
        try:
            yield self
        finally:
            self.cut()
            await runner.cleanup()

    def cut(self) -> None:
        """The line breaks, on both sides at once."""
        for task in self._joined:
            task.cancel()

    async def _pass_on(self, request: web.Request) -> web.StreamResponse:
        if not self.there:
            raise web.HTTPServiceUnavailable
        async with aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(str(self._bridge))
        ) as http:
            try:
                inner = await http.ws_connect("http://bridge" + PATH, headers=self._headers)
            except aiohttp.ClientError:
                raise web.HTTPServiceUnavailable from None
            outer = web.WebSocketResponse()
            await outer.prepare(request)
            both = asyncio.gather(_copy(inner, outer), _copy(outer, inner))
            self._joined.add(both)  # type: ignore[arg-type]
            with contextlib.suppress(asyncio.CancelledError, ConnectionError):
                await both
            self._joined.discard(both)  # type: ignore[arg-type]
            await inner.close()
            await outer.close()
            return outer


async def _copy(source: Any, target: Any) -> None:
    async for message in source:
        if message.type is aiohttp.WSMsgType.BINARY:
            await target.send_bytes(message.data)
        else:
            await target.send_str(message.data)
    raise ConnectionError


class Gateway:
    """The guard, and what is plugged in."""

    def __init__(self, folder: Path, uplink: Path, away: float = 30.0) -> None:
        self._sockets = folder / "ser2net"
        self._sockets.mkdir()
        self._owed = folder / "owed"
        self._owed.mkdir()
        self._uplink = uplink
        self._away = away
        self._servers: list[asyncio.Server] = []

    async def plug(self, tty: str, board: Board) -> Board:
        path = self._sockets / tty / "socket"
        path.parent.mkdir()

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            async def says() -> None:
                while True:
                    if data := await asyncio.to_thread(board.read, 4096):
                        writer.write(data)
                        await writer.drain()

            talking = asyncio.create_task(says())
            try:
                while data := await reader.read(4096):
                    board.write(data)
            finally:
                talking.cancel()
                await asyncio.wait([talking])
                writer.close()

        self._servers.append(await asyncio.start_unix_server(serve, path))
        return board

    @contextlib.asynccontextmanager
    async def on(self) -> AsyncIterator[Gateway]:
        guard = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", _RUN_THE_GUARD, str(GUARD), str(self._sockets),
            str(self._owed), str(self._uplink), str(self._away),
            env={"PATH": os.defpath},
        )  # fmt: skip
        try:
            yield self
        finally:
            guard.terminate()
            await asyncio.wait_for(guard.wait(), 10)
            for server in self._servers:
                server.close()


async def until(seen: Callable[[], object], what: str = "") -> None:
    for _ in range(1000):
        if seen():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"did not happen: {what or seen}")
