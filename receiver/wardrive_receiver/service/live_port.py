"""The live link of a device: a WebSocket at the upload port, beside the upload itself.

``docs/ingest/live-data.md`` describes it for whoever writes a sender. It is let in by the
same checks as an upload (``ingest.py``), with the same token. Then the device sends its
first line, is told which batch comes next, and sends one after the other. Each is confirmed
once it is on the disk; the next is not read before that, so a device can never be further
ahead than one message, and a fast one is slowed down by the network itself.

The token is looked at again with every message, and the link is cut at once when an
administrator withdraws it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import WSCloseCode, WSMsgType, web

from .. import lines
from .ingest import (
    GATE,
    INGEST_PATH,
    RECEIVER,
    authenticate,
    build_ingest_app,
    refused,
    too_many,
)
from .live import MAX_BATCH_BYTES, MAX_BATCH_LINES, LiveRefused, Session
from .receiver import Receiver, Source
from .settings import IngestConfig

_LOGGER = logging.getLogger(__name__)

LIVE_PATH = INGEST_PATH.removesuffix("/ingest") + "/live"

#: A link on which nothing comes in this time is asked whether anybody is there.
HEARTBEAT_SECONDS = 30.0
HELLO_SECONDS = 20.0
MAX_LINKS = 32
#: Batches a second that one device may send for long, and at once.
_RATE, _BURST = 10.0, 50.0
# Codes of our own have to be from 4000 on.
_CLOSE_UNAUTHORIZED = 4401
_CLOSE_REPLACED = 4409


class _Pace:
    """Lets a device send so many batches a second, by waiting before the next is read."""

    def __init__(self) -> None:
        self._left = _BURST
        self._at = asyncio.get_running_loop().time()

    async def keep(self) -> None:
        now = asyncio.get_running_loop().time()
        self._left = min(_BURST, self._left + (now - self._at) * _RATE) - 1
        self._at = now
        if self._left < 0:
            await asyncio.sleep(-self._left / _RATE)


def _object(message: Any) -> dict[str, Any]:
    if message.type is not WSMsgType.TEXT:
        raise LiveRefused("text_expected")
    try:
        value = json.loads(message.data)
    except (ValueError, RecursionError):
        raise LiveRefused("invalid_json") from None
    if not isinstance(value, dict):
        raise LiveRefused("invalid_json")
    return value


async def _batch(receiver: Receiver, session: Session, said: dict[str, Any]) -> dict[str, Any]:
    number, batch = said.get("n"), said.get("lines")
    if type(number) is not int or not 0 <= number < 2**53 or not isinstance(batch, list):
        raise LiveRefused("invalid_batch")
    if len(batch) > MAX_BATCH_LINES:
        raise LiveRefused("too_many_lines")
    taken = await receiver.take_live(session, number, batch)
    return {
        "t": "stored",
        "n": number,
        "kept": taken.kept,
        "thinned": taken.thinned,
        "skipped": taken.skipped,
    }


async def handle_live(request: web.Request) -> web.StreamResponse:
    admitted = await authenticate(request)
    if isinstance(admitted, web.Response):
        return admitted
    source, token = admitted
    receiver = request.app[RECEIVER]
    gate = request.app[GATE]
    if (response := too_many(request)) is not None:
        return response
    if gate.links >= MAX_LINKS:
        return refused(503, "busy", retry_after=60)
    link = web.WebSocketResponse(
        heartbeat=HEARTBEAT_SECONDS,
        max_msg_size=MAX_BATCH_BYTES,
        compress=False,
        # A sender may send its last batch and go.
        timeout=5.0,
    )
    if not link.can_prepare(request).ok:
        return refused(426, "websocket_expected", headers={"Upgrade": "websocket"})
    gate.links += 1
    try:
        await link.prepare(request)
        await _serve(link, receiver, source, token)
    finally:
        gate.links -= 1
    return link


async def _serve(
    link: web.WebSocketResponse, receiver: Receiver, source: Source, token: str
) -> None:
    try:
        first = _object(await asyncio.wait_for(link.receive(), HELLO_SECONDS))
        session = await receiver.live.join(source.source_id, source.name, first)
    except TimeoutError:
        await link.close(code=WSCloseCode.POLICY_VIOLATION)
        return
    except LiveRefused as err:
        await _say_no(link, err)
        await link.close(code=WSCloseCode.POLICY_VIOLATION)
        return

    closing: set[asyncio.Task[Any]] = set()

    def cut() -> None:
        known = receiver.authenticate(token) is not None
        code = _CLOSE_REPLACED if known else _CLOSE_UNAUTHORIZED
        closing.add(asyncio.get_running_loop().create_task(link.close(code=code)))

    receiver.live.connect(session, cut)
    try:
        await link.send_json(
            {
                "t": "welcome",
                # Which batch comes next; nothing if any number will do.
                "next": session.next,
                "max_lines": MAX_BATCH_LINES,
                "max_bytes": MAX_BATCH_BYTES,
                "kinds": list(lines.KINDS),
            }
        )
        await _take_all(link, receiver, session, source, token)
    except ConnectionError:
        pass  # The device is gone. What it was told is stored is stored.
    finally:
        receiver.live.disconnect(session, cut)
        if closing:
            await asyncio.gather(*closing, return_exceptions=True)


async def _take_all(
    link: web.WebSocketResponse, receiver: Receiver, session: Session, source: Source, token: str
) -> None:
    pace = _Pace()
    async for message in link:
        current = receiver.authenticate(token)
        if current is None or current.source_id != source.source_id:
            await link.close(code=_CLOSE_UNAUTHORIZED)
            return
        try:
            said = _object(message)
            if said.get("t") == "end":
                await receiver.live.leave(session)
                await link.send_json({"t": "ended"})
                await link.close()
                return
            if said.get("t") != "lines":
                raise LiveRefused("unknown_message")
            await link.send_json(await _batch(receiver, session, said))
        except LiveRefused as err:
            await _say_no(link, err, session.next)
            if err.after is None and err.code != "not_the_next_batch":
                # It would only send the same again.
                await link.close(code=WSCloseCode.POLICY_VIOLATION)
                return
        await pace.keep()


async def _say_no(
    link: web.WebSocketResponse, err: LiveRefused, following: int | None = None
) -> None:
    said: dict[str, Any] = {"t": "refused", "code": err.code}
    if err.after is not None:
        said["after"] = err.after
    if following is not None:
        said["next"] = following
    await link.send_json(said)


def build_port_app(receiver: Receiver, config: IngestConfig) -> web.Application:
    """Everything that the port offers: uploads, and live links."""
    app = build_ingest_app(receiver, config)
    app.router.add_get(LIVE_PATH, handle_live, allow_head=False)
    return app
