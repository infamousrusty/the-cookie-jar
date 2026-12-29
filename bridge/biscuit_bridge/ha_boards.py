"""Boards behind Home Assistant: who is nearby, and a link to one of them (ADR-0070).

The Bluetooth proxies and the serial ports of ESPHome devices are Home Assistant's. The
integration opens a link to them and passes bytes (``custom_components/the_cookie_jar/
boards.py``). Here that link becomes one like any other (``transports/link.py``).

Each link has a connection to Home Assistant of its own. When the app dies, or the
connection does, Home Assistant closes the link, and the board's one place is free again.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
from typing import Any

import aiohttp

from .board_links import CONSOLES
from .ha_devices import (
    INTEGRATION,
    WS_PATH,
    HaDevicesError,
    receive,
    sign_in,
)
from .supervisor import Access
from .transports.link import IDLE_S, ByteLink, LinkLost, LinkOpener

log = logging.getLogger("biscuit_bridge.ha_boards")

# The integration gives up after 45 seconds, and says why.
OPEN_TIMEOUT_S = 60.0
ANSWER_TIMEOUT_S = 20.0
NEARBY_S = 5.0
# Everything that Home Assistant hears comes in one message at first.
_MAX_MESSAGE_BYTES = 4 * 1024 * 1024
_MAX_HEARD = 2000
_LINK = 1  # the number of the first message, which is the link's


class HaBoards:
    """Opens links through Home Assistant."""

    def __init__(self, access: Access, path: str = WS_PATH) -> None:
        if not access.ways:
            raise ValueError("a way to the Supervisor is required")
        self._access = access
        self._path = path

    def bluetooth(self, address: str, console: str) -> LinkOpener:
        """An opener for a console over Bluetooth, by proxy or by the host's adapter."""
        if console not in CONSOLES:
            raise ValueError("unknown console")
        return self._opener({"address": address, "console": console})

    def serial(self, port: str) -> LinkOpener:
        """An opener for a serial port that an ESPHome device offers."""
        return self._opener({"port": port})

    def _opener(self, to: dict[str, str]) -> LinkOpener:
        async def _open() -> ByteLink:
            async with asyncio.timeout(OPEN_TIMEOUT_S):
                try:
                    session, ws = await sign_in(self._access, self._path)
                except (HaDevicesError, aiohttp.ClientError) as exc:
                    raise LinkLost(getattr(exc, "code", "ha_unavailable")) from None
                link = _HaLink(session, ws)
                try:
                    await link.open(to)
                except BaseException:
                    await link.close()
                    raise
            return link

        return _open

    async def heard(self, seconds: float = NEARBY_S) -> list[dict[str, Any]]:
        """What Home Assistant hears over Bluetooth, for ``nearby.boards``.

        It answers at once with what it knows, and the rest of the time adds what comes.
        Raises ``HaDevicesError``.
        """
        try:
            session, ws = await sign_in(self._access, self._path, max_message=_MAX_MESSAGE_BYTES)
        except (aiohttp.ClientError, OSError):
            raise HaDevicesError("ha_unavailable") from None
        heard: dict[str, dict[str, Any]] = {}
        try:
            subscribe = {"id": 1, "type": "bluetooth/subscribe_advertisements"}
            await ws.send_str(json.dumps(subscribe))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(seconds):
                    while True:
                        message = await receive(ws)
                        if message.get("success") is False:
                            raise HaDevicesError("ha_unauthorized")
                        event = message.get("event")
                        added = event.get("add") if isinstance(event, dict) else None
                        for one in added if isinstance(added, list) else ():
                            address = one.get("address") if isinstance(one, dict) else None
                            if isinstance(address, str) and (
                                address in heard or len(heard) < _MAX_HEARD
                            ):
                                heard[address] = one
        finally:
            await ws.close()
            await session.close()
        return list(heard.values())


class _HaLink:
    """A link that the integration keeps, for as long as this connection lasts."""

    def __init__(self, session: aiohttp.ClientSession, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._session = session
        self._ws = ws
        self._number = _LINK
        self._waiting: dict[int, asyncio.Future[None]] = {}
        self._arrived = bytearray()
        self._some = asyncio.Event()
        self._lost = ""
        self._typed = b""
        self._reader = asyncio.create_task(self._listen())

    async def open(self, to: dict[str, str]) -> None:
        await self._ask(_LINK, {"type": f"{INTEGRATION}/board/open", "to": to}, OPEN_TIMEOUT_S)

    async def read(self) -> bytes:
        if not self._arrived and not self._lost:
            self._some.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(IDLE_S):
                    await self._some.wait()
        if self._arrived:
            data = bytes(self._arrived)
            self._arrived.clear()
            return data
        if self._lost:
            raise LinkLost(self._lost)
        return b""

    async def write(self, data: bytes) -> None:
        # The integration takes whole lines, because it looks at what they say.
        *lines, self._typed = (self._typed + data).split(b"\n")
        for line in lines:
            self._number += 1
            text = line.decode("utf-8", "replace").strip()
            message = {"type": f"{INTEGRATION}/board/send", "link": _LINK, "line": text}
            await self._ask(self._number, message, ANSWER_TIMEOUT_S)

    async def close(self) -> None:
        self._reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._reader
        await self._ws.close()
        await self._session.close()

    async def _ask(self, number: int, message: dict[str, Any], timeout: float) -> None:
        if self._lost:
            raise LinkLost(self._lost)
        answered = self._waiting[number] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self._ws.send_str(json.dumps({"id": number, **message}))
                await answered
        except aiohttp.ClientError:
            raise LinkLost("ha_unavailable") from None
        finally:
            self._waiting.pop(number, None)

    async def _listen(self) -> None:
        why = "ha_unavailable"
        try:
            while True:
                message = await receive(self._ws)
                event = message.get("event")
                if isinstance(event, dict):
                    if "gone" in event:
                        why = "gone"
                        return
                    self._arrived += base64.b64decode(str(event.get("data", "")), validate=True)
                    self._some.set()
                elif (waiting := self._waiting.get(message.get("id", 0))) and not waiting.done():
                    if message.get("success") is True:
                        waiting.set_result(None)
                    else:
                        waiting.set_exception(LinkLost(_reason(message.get("error"))))
        except (HaDevicesError, ValueError):
            pass
        finally:
            self._lost = why
            self._some.set()
            for waiting in self._waiting.values():
                if not waiting.done():
                    waiting.set_exception(LinkLost(why))


def _reason(error: object) -> str:
    """Why the integration refused: its own fixed words, never more than that."""
    said = error.get("message") if isinstance(error, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if code == "unknown_command":
        return "integration_missing"
    known = {
        "in_use",
        "not_seen",
        "passive_only",
        "connect_failed",
        "send_failed",
        "not_allowed",
        "home_assistant_too_old",
    }
    return str(said) if said in known else "refused"
