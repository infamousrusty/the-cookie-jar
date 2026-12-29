"""The routes for what the app's own devices hear (``api/receiver/own``): which of them are
kept, and the switch for each. Administrators only, and each use of a switch is in the audit
log. What is kept, and what never is, is decided in ``recorder.py`` (ADR-0093)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from .. import audit
from ..access import REMOTE_USER_ID_HEADER
from ..audit import Caller
from ..receiver_admin import ReceiverError
from ..recorder import Recorder

KIND = "receiver"
_KEY = re.compile(r"[a-z]{1,16}/[A-Za-z0-9_:.-]{1,128}")

Record = Callable[[str, str, Caller, str], None]


def _answer(data: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def routes(
    recorder: Recorder | None,
    record: Record,
    *,
    not_admin: Callable[[web.Request], web.Response | None],
    json_object: Callable[[web.Request, frozenset[str]], Awaitable[dict[str, Any]]],
) -> list[web.RouteDef]:
    async def listed(request: web.Request) -> web.StreamResponse:
        if (refused := not_admin(request)) is not None:
            return refused
        return _answer({"devices": await recorder.status() if recorder is not None else []})

    async def switch(request: web.Request) -> web.StreamResponse:
        if (refused := not_admin(request)) is not None:
            return refused
        try:
            body = await json_object(request, frozenset({"key", "on"}))
        except ReceiverError as err:
            return _answer({"error": err.code}, err.status)
        key, on = body.get("key"), body.get("on")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(on, bool):
            return _answer({"error": "bad_request"}, 400)
        if recorder is None:
            return _answer({"error": "receiver_not_enabled"}, 404)
        try:
            is_known = await recorder.switch(key, on)
        except OSError:
            return _answer({"error": "keeping_not_saved"}, 500)
        if not is_known:
            return _answer({"error": "origin_not_found"}, 404)
        who = Caller(audit.INTERFACE, audit.user_id(request.headers.get(REMOTE_USER_ID_HEADER)))
        record(f"keep.{'on' if on else 'off'}", KIND, who, key.partition("/")[0])
        return _answer({"devices": await recorder.status()})

    return [
        web.get("/api/receiver/own", listed),
        web.post("/api/receiver/own", switch),
    ]
