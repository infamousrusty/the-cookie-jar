"""A service that stands between the two ends of a connection and passes everything on."""

from __future__ import annotations

import asyncio
import contextlib

import aiohttp
from aiohttp import web


async def pass_on(
    request: web.Request,
    inner: aiohttp.ClientWebSocketResponse,
    outer: web.WebSocketResponse,
    stopping: asyncio.Event,
    last_words: str | None = None,
) -> web.StreamResponse:
    """Join whoever has called with the end that has let them in. The last words are for the
    caller, if it is this service that ends."""
    try:
        await outer.prepare(request)
        await _join(outer, inner, stopping, last_words)
    finally:
        await inner.close()
    return outer


async def _join(
    outer: web.WebSocketResponse,
    inner: aiohttp.ClientWebSocketResponse,
    stopping: asyncio.Event,
    last_words: str | None,
) -> None:
    """Pass messages on in both directions until either end has had enough. Whoever is
    slow makes the other end wait, so nothing piles up here."""

    async def copy(
        source: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
        target: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
    ) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            while True:
                message = await source.receive()
                if message.type is aiohttp.WSMsgType.TEXT:
                    await target.send_str(message.data)
                elif message.type is aiohttp.WSMsgType.BINARY:
                    await target.send_bytes(message.data)
                else:
                    return

    ways = {
        asyncio.create_task(copy(outer, inner)),
        asyncio.create_task(copy(inner, outer)),
        asyncio.create_task(_until(stopping)),
    }
    await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
    if stopping.is_set() and last_words is not None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            await outer.send_str(last_words)
    await inner.close()
    await outer.close()
    for way in ways:
        way.cancel()
    await asyncio.gather(*ways, return_exceptions=True)


async def _until(event: asyncio.Event) -> None:
    await event.wait()
