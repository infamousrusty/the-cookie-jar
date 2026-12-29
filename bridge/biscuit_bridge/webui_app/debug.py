"""The routes of the debug log (``api/debug-log``): its state, its switch, and the file.

Administrators only, and each use is in the audit log (docs/audit-log.md). What the file can
hold is decided in ``debug_log.py``, before it is gathered.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final

from aiohttp import web

from .. import audit
from ..access import REMOTE_USER_ID_HEADER
from ..audit import Caller
from ..debug_log import LONGEST_S, DebugLog
from ..receiver_admin import ReceiverError

FILENAME: Final = "cookie-jar-debug.txt"
KIND: Final = "debug"
_MINUTES: Final = range(1, LONGEST_S // 60 + 1)

Record = Callable[[str, str, Caller, str], None]


def _answer(data: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def routes(
    debug: DebugLog | None,
    record: Record,
    *,
    not_admin: Callable[[web.Request], web.Response | None],
    json_object: Callable[[web.Request, frozenset[str]], Awaitable[dict[str, Any]]],
    download_policy: str,
) -> list[web.RouteDef]:
    """``record`` puts one use on record. No routes where there is no such log."""
    if debug is None:
        return []

    def noted(request: web.Request, what: str, detail: str = "") -> None:
        who = Caller(audit.INTERFACE, audit.user_id(request.headers.get(REMOTE_USER_ID_HEADER)))
        record(f"debug_log.{what}", KIND, who, detail)

    async def state(request: web.Request) -> web.StreamResponse:
        return not_admin(request) or _answer(debug.status())

    async def switch_on(request: web.Request) -> web.StreamResponse:
        if (refused := not_admin(request)) is not None:
            return refused
        try:
            body = await json_object(request, frozenset({"minutes"}))
        except ReceiverError as err:
            return _answer({"error": err.code}, err.status)
        minutes = body.get("minutes")
        if type(minutes) is not int or minutes not in _MINUTES:
            return _answer({"error": "bad_request"}, 400)
        noted(request, "on", f"{minutes} min")
        debug.switch_on(minutes * 60)
        return _answer(debug.status())

    async def switch_off(request: web.Request) -> web.StreamResponse:
        if (refused := not_admin(request)) is not None:
            return refused
        debug.switch_off()
        noted(request, "off")
        return _answer(debug.status())

    async def download(request: web.Request) -> web.StreamResponse:
        if (refused := not_admin(request)) is not None:
            return refused
        data = debug.file()
        if not data:
            return _answer({"error": "debug_log_empty"}, 409)
        noted(request, "download", f"{len(data)} bytes")
        return web.Response(
            body=data,
            content_type="application/octet-stream",
            headers={
                "Content-Security-Policy": download_policy,
                "Content-Disposition": f'attachment; filename="{FILENAME}"',
                "Cache-Control": "no-store",
            },
        )

    return [
        web.get("/api/debug-log", state),
        web.post("/api/debug-log/on", switch_on),
        web.post("/api/debug-log/off", switch_off),
        web.post("/api/debug-log/download", download),
    ]
