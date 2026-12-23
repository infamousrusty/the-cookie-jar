"""Administration API for the receiver, served on a Unix socket only.

There is no authentication in this module because there is no network path to
it: the socket lives in a private directory and is mode 0600, so only the
service's own user on the same host can open it. The command line (``cli``)
talks to it, and so does the add-on's administration UI, on the operator's
behalf after Home Assistant has authenticated them. The indexed data routes
(``/v1/data/*``) are in ``data_api``.

Tokens are generated here and returned exactly once, in the response that
creates or rotates them. They are never stored and cannot be read back.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any

from aiohttp import web

from ..security import (
    DEFAULT_SOURCE_QUOTA_PER_HOUR,
    MAX_SOURCE_NAME_LENGTH,
    MAX_SOURCE_QUOTA_PER_HOUR,
)
from .data_api import RECEIVER, add_data_routes
from .receiver import AdminError, Receiver
from .state import StateError

_LOGGER = logging.getLogger(__name__)

_SOURCE_ID = re.compile(r"[0-9a-f]{16}")
_MAX_BODY_BYTES = 16 * 1024


def _fail(status: int, code: str) -> web.Response:
    return web.json_response({"error": code}, status=status)


async def _body(request: web.Request, allowed: set[str]) -> dict[str, Any]:
    try:
        data = json.loads(await request.read() or b"{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AdminError(400, "invalid_json") from None
    if not isinstance(data, dict):
        raise AdminError(400, "invalid_json")
    if set(data) - allowed:
        raise AdminError(400, "unknown_field")
    return data


def _name(data: dict[str, Any]) -> str:
    value = data.get("name")
    if not isinstance(value, str):
        raise AdminError(400, "invalid_name")
    name = " ".join(value.split())
    if not 1 <= len(name) <= MAX_SOURCE_NAME_LENGTH or not name.isprintable():
        raise AdminError(400, "invalid_name")
    return name


def _quota(data: dict[str, Any], default: int | None) -> int | None:
    if "quota_per_hour" not in data:
        return default
    value = data["quota_per_hour"]
    # Refuse out-of-range values instead of clamping: the operator should get
    # the limit they asked for, or be told they cannot have it.
    if isinstance(value, bool) or not isinstance(value, int):
        raise AdminError(400, "invalid_quota")
    if not 1 <= value <= MAX_SOURCE_QUOTA_PER_HOUR:
        raise AdminError(400, "invalid_quota")
    return value


def _source_id(request: web.Request) -> str:
    source_id = request.match_info["source_id"]
    if not _SOURCE_ID.fullmatch(source_id):
        raise AdminError(404, "source_not_found")
    return source_id


@web.middleware
async def _errors(request: web.Request, handler: Any) -> web.StreamResponse:
    try:
        response: web.StreamResponse = await handler(request)
    except AdminError as err:
        response = _fail(err.status, err.code)
    except StateError:
        # The credential file could not be written; nothing was changed.
        response = _fail(500, "state_not_written")
    except sqlite3.Error as err:
        # The index could not be read or written. The class of the failure is
        # logged; its text (which can name a path) is not passed on.
        _LOGGER.error("admin request failed in the index: %s", type(err).__name__)
        response = _fail(500, "index_error")
    # Every response here may concern credentials or personal data.
    response.headers["Cache-Control"] = "no-store"
    return response


async def get_status(request: web.Request) -> web.Response:
    return web.json_response(await request.app[RECEIVER].status())


async def get_diagnostics(request: web.Request) -> web.Response:
    return web.json_response(await request.app[RECEIVER].diagnostics())


async def take_first_seen(request: web.Request) -> web.Response:
    # POST: taking removes what is handed over.
    return web.json_response(request.app[RECEIVER].take_first_seen())


async def run_retention(request: web.Request) -> web.Response:
    return web.json_response(await request.app[RECEIVER].purge_expired())


async def list_sources(request: web.Request) -> web.Response:
    return web.json_response({"sources": request.app[RECEIVER].list_sources()})


async def add_source(request: web.Request) -> web.Response:
    data = await _body(request, {"name", "quota_per_hour"})
    quota = _quota(data, None)
    source_id, token = await request.app[RECEIVER].add_source(
        _name(data), DEFAULT_SOURCE_QUOTA_PER_HOUR if quota is None else quota
    )
    return web.json_response({"source_id": source_id, "token": token}, status=201)


async def rotate_source(request: web.Request) -> web.Response:
    source_id = _source_id(request)
    token = await request.app[RECEIVER].rotate_source(source_id)
    return web.json_response({"source_id": source_id, "token": token})


async def update_source(request: web.Request) -> web.Response:
    source_id = _source_id(request)
    data = await _body(request, {"quota_per_hour", "enabled"})
    quota = _quota(data, None)
    enabled = data.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise AdminError(400, "invalid_enabled")
    if quota is None and enabled is None:
        raise AdminError(400, "no_changes")
    await request.app[RECEIVER].update_source(source_id, quota_per_hour=quota, enabled=enabled)
    return web.json_response({"source_id": source_id})


async def remove_source(request: web.Request) -> web.Response:
    source_id = _source_id(request)
    await request.app[RECEIVER].remove_source(source_id)
    return web.json_response({"source_id": source_id})


def build_admin_app(receiver: Receiver) -> web.Application:
    app = web.Application(middlewares=[_errors], client_max_size=_MAX_BODY_BYTES)
    app[RECEIVER] = receiver
    app.router.add_get("/v1/status", get_status)
    app.router.add_get("/v1/diagnostics", get_diagnostics)
    app.router.add_post("/v1/retention/run", run_retention)
    app.router.add_post("/v1/events/first-seen/take", take_first_seen)
    app.router.add_get("/v1/sources", list_sources)
    app.router.add_post("/v1/sources", add_source)
    app.router.add_post("/v1/sources/{source_id}/rotate", rotate_source)
    app.router.add_patch("/v1/sources/{source_id}", update_source)
    app.router.add_delete("/v1/sources/{source_id}", remove_source)
    add_data_routes(app)
    return app
