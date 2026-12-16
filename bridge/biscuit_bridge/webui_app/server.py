"""Server wiring for the unified admin UI sub-app.

Design constraints (see ``docs/unified-ui.md`` and the approved UI framework):

* **Strict CSP, no inline anything.** Every response from this sub-app carries
  a locked-down Content-Security-Policy with no ``unsafe-inline`` /
  ``unsafe-eval``. All script and style is served from this origin as separate
  files, so the policy holds. ``require-trusted-types-for 'script'`` turns any
  future DOM-injection sink into a hard failure rather than an XSS.
* **Scoped to this sub-app.** The middleware lives on the sub-app only, so the
  legacy ``webui.py`` index (which still uses inline handlers) is unaffected
  until it is retired.
* **Same-origin, ingress-only.** The browser only ever reaches this behind
  Home Assistant ingress; there is no public port and no cross-origin surface,
  so ``connect-src`` / ``form-action`` are ``'self'`` and framing is same-origin.
* **Writes are same-origin by construction.** Every state-changing request
  must carry a custom header, which a cross-site page cannot send without a
  CORS preflight this app never answers, and must not be marked cross-site by
  the browser's Fetch Metadata. Ingress's own session cookie already stops a
  cross-site request; this holds if that ever changes.
* **Administrators only, checked here too.** The ingress panel is
  administrator-only; routes that reach node credentials or captured data
  (``api/receiver``, ``api/data``) also refuse a signed-in user whom the
  Supervisor names as not an administrator (``access.admin_refusal``).
* **Narrow feature surface.** The shell, a read-only overview, management of
  the wardrive receiver's upload nodes (``api/receiver``) and its indexed data
  (``api/data``), each reaching the receiver through ``receiver_admin`` only.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .. import __version__
from ..access import (
    REMOTE_USER_GROUPS_HEADER,
    REMOTE_USER_ID_HEADER,
    WRITE_HEADER,
    admin_refusal,
    write_refusal,
)
from ..map_tiles import MapSettings
from ..receiver_admin import (
    MAX_EXPORT_BYTES,
    MAX_ORIGINAL_BYTES,
    ReceiverAdmin,
    ReceiverError,
    ReceiverUnavailable,
    read_limited,
)
from ..receiver_data import MAX_MAP_POINTS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable

    from ..runner import Runner

log = logging.getLogger("biscuit_bridge.webui_app")

_STATIC_DIR = Path(__file__).parent / "static"


# A single, locked-down policy. Kept as an ordered list of directives so it is
# auditable and diff-friendly. ``img-src`` is ``'self'`` unless the operator
# names a tile server for the map (map_tiles.py); then that one origin is added
# and nothing else, so an unconsented tile fetch stays impossible by default.
def content_security_policy(tile_origin: str | None = None) -> str:
    images = "img-src 'self'" + (f" {tile_origin}" if tile_origin else "")
    return "; ".join(
        [
            "default-src 'self'",
            "base-uri 'none'",
            "object-src 'none'",
            "frame-ancestors 'self'",
            "form-action 'self'",
            "script-src 'self'",
            "style-src 'self'",
            images,
            "font-src 'self'",
            "connect-src 'self'",
            "manifest-src 'self'",
            "require-trusted-types-for 'script'",
        ]
    )


def security_headers(tile_origin: str | None = None) -> dict[str, str]:
    return {
        "Content-Security-Policy": content_security_policy(tile_origin),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "SAMEORIGIN",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
    }


_SECURITY_HEADERS = security_headers()


def _security_middleware(headers: dict[str, str]) -> Callable[..., Awaitable[web.StreamResponse]]:
    @web.middleware
    async def _security_headers(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        """Attach the strict security headers to every response from this sub-app.

        Applied even on error responses raised as ``HTTPException`` so a 404 or
        500 cannot be served without the policy.
        """
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            for key, value in headers.items():
                exc.headers.setdefault(key, value)
            raise
        for key, value in headers.items():
            response.headers.setdefault(key, value)
        return response

    return _security_headers


# The support diagnostics download: what the file says it is, and its name.
DIAGNOSTICS_KIND = "cookie-jar-receiver-support-diagnostics"
DIAGNOSTICS_FILENAME = "cookie-jar-receiver-diagnostics.json"

# The largest request body a route here accepts: a node name and a quota, or
# an upload id to confirm a deletion.
_MAX_BODY_BYTES = 4096
# The one larger body: an analyst note of 2,000 characters, each up to four
# bytes in UTF-8 and escaped in JSON, with room.
_MAX_NOTE_BODY_BYTES = 16 * 1024


def _api_error(status: int, code: str) -> web.Response:
    return web.json_response({"error": code}, status=status)


@web.middleware
async def same_origin_writes(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Refuse a state-changing request that a cross-site page could have sent.

    The decision is ``access.write_refusal``. The top-level app installs this
    too, for the device command route; it is repeated on this sub-app so that
    the sub-app is safe wherever it is mounted.
    """
    refusal = write_refusal(
        request.method, request.headers.get(WRITE_HEADER), request.headers.get("Sec-Fetch-Site")
    )
    if refusal is not None:
        return _api_error(403, refusal)
    return await handler(request)


def _not_admin(request: web.Request) -> web.Response | None:
    """A 403 for a signed-in user who is not an administrator, else ``None``.

    Called first by every route that reaches node credentials or captured data
    (``api/receiver``, ``api/data``); a test walks the routes to hold that.
    """
    refusal = admin_refusal(request.headers.get(REMOTE_USER_GROUPS_HEADER))
    return None if refusal is None else _api_error(403, refusal)


def _actor(request: web.Request) -> str | None:
    """The signed-in user's Home Assistant id, for the receiver's audit trail."""
    return request.headers.get(REMOTE_USER_ID_HEADER)


async def _json_object(
    request: web.Request, allowed: frozenset[str], limit: int = _MAX_BODY_BYTES
) -> dict[str, Any]:
    """Read a small JSON object with only the expected keys, or refuse."""
    if request.content_type != "application/json":
        raise ReceiverError(415, "json_required")
    raw = await read_limited(request.content, limit)
    if len(raw) > limit:
        raise ReceiverError(413, "body_too_large")
    try:
        data = json.loads(raw) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ReceiverError(400, "invalid_json") from None
    if not isinstance(data, dict):
        raise ReceiverError(400, "invalid_json")
    if set(data) - allowed:
        raise ReceiverError(400, "unknown_field")
    return data


def _receiver_routes(admin: ReceiverAdmin | None) -> list[web.RouteDef]:
    """Upload-node management, proxied to the receiver's admin socket.

    Every answer is ``no-store``: two of them carry a token that is shown once.
    """

    def answer(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    def guarded(
        action: Callable[[ReceiverAdmin, web.Request], Awaitable[web.Response]],
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def handler(request: web.Request) -> web.StreamResponse:
            if (refused := _not_admin(request)) is not None:
                return refused
            if admin is None:
                return answer({"error": "receiver_not_enabled"}, 404)
            try:
                return await action(admin, request)
            except ReceiverError as err:
                return answer({"error": err.code}, err.status)

        return handler

    async def overview(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if admin is None:
            return answer({"enabled": False})
        try:
            return answer({"enabled": True, "reachable": True, **await admin.overview()})
        except ReceiverUnavailable:
            # Enabled but not answering: starting, stopped, or refused its
            # configuration. The add-on log says which.
            return answer({"enabled": True, "reachable": False})
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)

    async def add(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"name", "quota_per_hour"}))
        return answer(await admin_.add(body.get("name"), body.get("quota_per_hour")), 201)

    async def rotate(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.rotate(request.match_info["source_id"]))

    async def update(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"enabled", "quota_per_hour"}))
        return answer(
            await admin_.update(
                request.match_info["source_id"],
                enabled=body.get("enabled"),
                quota_per_hour=body.get("quota_per_hour"),
            )
        )

    async def remove(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.remove(request.match_info["source_id"]))

    async def diagnostics(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        # A POST, although it changes nothing the operator can see: each one
        # is written to the receiver's audit trail, and a write is something
        # a page on another site must not be able to cause (the write guard).
        document = {
            "kind": DIAGNOSTICS_KIND,
            "app_version": __version__,
            "receiver": await admin_.diagnostics(),
        }
        response = answer(document)
        # Offered as a file to keep, never rendered in the page.
        response.headers["Content-Disposition"] = f'attachment; filename="{DIAGNOSTICS_FILENAME}"'
        return response

    return [
        web.get("/api/receiver", overview),
        web.post("/api/receiver/nodes", guarded(add)),
        web.post("/api/receiver/nodes/{source_id}/rotate", guarded(rotate)),
        web.patch("/api/receiver/nodes/{source_id}", guarded(update)),
        web.delete("/api/receiver/nodes/{source_id}", guarded(remove)),
        web.post("/api/receiver/diagnostics", guarded(diagnostics)),
    ]


# Headers on a streamed original. Set before the stream starts, since the
# sub-app's header middleware runs only after the handler has returned, by
# when a streamed response's headers have long gone. ``sandbox`` makes doubly
# sure that a browser never treats node-written bytes as a page.
_DOWNLOAD_CSP = "sandbox; default-src 'none'"
_COPY_CHUNK = 64 * 1024


def _data_routes(admin: ReceiverAdmin | None) -> list[web.RouteDef]:
    """The receiver's indexed data, proxied to its admin socket.

    Every answer is ``no-store``: it carries device addresses, network names
    and positions.
    """

    def answer(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    def guarded(
        action: Callable[[ReceiverAdmin, web.Request], Awaitable[web.StreamResponse]],
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def handler(request: web.Request) -> web.StreamResponse:
            if (refused := _not_admin(request)) is not None:
                return refused
            if admin is None:
                return answer({"error": "receiver_not_enabled"}, 404)
            try:
                return await action(admin, request)
            except ReceiverError as err:
                return answer({"error": err.code}, err.status)

        return handler

    async def stats(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.stats())

    async def health(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.health())

    async def reindex(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.reindex(actor=_actor(request)))

    async def uploads(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.uploads(request.rel_url.query))

    async def upload(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.upload(request.match_info["upload_id"]))

    async def delete_upload(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"confirm"}))
        return answer(
            await admin_.delete_upload(
                request.match_info["upload_id"], body.get("confirm"), actor=_actor(request)
            )
        )

    async def original(admin_: ReceiverAdmin, request: web.Request) -> web.StreamResponse:
        async with admin_.original(
            request.match_info["upload_id"], actor=_actor(request)
        ) as upstream:
            response = web.StreamResponse(
                headers={
                    **_SECURITY_HEADERS,
                    "Content-Security-Policy": _DOWNLOAD_CSP,
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": f'attachment; filename="{upstream.filename}"',
                    "Cache-Control": "no-store",
                    "X-Upload-Sha256": upstream.sha256,
                }
            )
            if upstream.size is not None:
                response.content_length = upstream.size
            await response.prepare(request)
            sent = 0
            async for chunk in upstream.content.iter_chunked(_COPY_CHUNK):
                sent += len(chunk)
                if sent > MAX_ORIGINAL_BYTES:
                    # Headers are gone; all that is left is to cut the
                    # connection, which the browser reports as a failure.
                    log.error("original download cut off: larger than the bridge's limit")
                    raise ConnectionAbortedError("original larger than the bridge's limit")
                await response.write(chunk)
            await response.write_eof()
            return response

    async def export(admin_: ReceiverAdmin, request: web.Request) -> web.StreamResponse:
        body = await _json_object(
            request, frozenset({"format", "profile", "coordinate_decimals", "filters", "confirm"})
        )
        async with admin_.export(body, actor=_actor(request)) as upstream:
            response = web.StreamResponse(
                headers={
                    **_SECURITY_HEADERS,
                    "Content-Security-Policy": _DOWNLOAD_CSP,
                    "Content-Type": upstream.content_type,
                    "Content-Disposition": f'attachment; filename="{upstream.filename}"',
                    "Cache-Control": "no-store",
                    "X-Export-Sha256": upstream.sha256,
                    "X-Export-Rows": str(upstream.rows),
                    "X-Export-Matched": str(upstream.matched),
                }
            )
            if upstream.size is not None:
                response.content_length = upstream.size
            await response.prepare(request)
            sent = 0
            async for chunk in upstream.content.iter_chunked(_COPY_CHUNK):
                sent += len(chunk)
                if sent > MAX_EXPORT_BYTES:
                    log.error("export cut off: larger than the bridge's limit")
                    raise ConnectionAbortedError("export larger than the bridge's limit")
                await response.write(chunk)
            await response.write_eof()
            return response

    async def lookups(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.lookups())

    async def add_lookup(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"name", "kind", "url", "expected_sha256"}))
        return answer(await admin_.add_lookup(body, actor=_actor(request)), 201)

    async def update_lookup(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"expected_sha256"}))
        return answer(
            await admin_.update_lookup(
                request.match_info["list_id"], body.get("expected_sha256"), actor=_actor(request)
            )
        )

    async def remove_lookup(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"confirm"}))
        return answer(
            await admin_.remove_lookup(
                request.match_info["list_id"], body.get("confirm"), actor=_actor(request)
            )
        )

    async def signatures(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.signatures())

    async def observations(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.observations(request.rel_url.query))

    async def observation(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.observation(request.match_info["observation_id"]))

    async def annotate(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(
            request, frozenset({"note", "review_status", "map_excluded"}), _MAX_NOTE_BODY_BYTES
        )
        return answer(
            await admin_.annotate(request.match_info["observation_id"], body, actor=_actor(request))
        )

    async def devices(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.devices(request.rel_url.query))

    async def device(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.device(request.rel_url.query))

    async def sessions(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.sessions(request.rel_url.query))

    async def audit(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.audit(request.rel_url.query))

    async def map_points(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.map_points(request.rel_url.query))

    async def searches(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.searches())

    async def create_search(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"name", "filters"}))
        return answer(await admin_.save_search(body), 201)

    async def update_search(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"name", "filters"}))
        return answer(await admin_.save_search(body, request.match_info["search_id"]))

    async def delete_search(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.delete_search(request.match_info["search_id"]))

    return [
        web.get("/api/data/stats", guarded(stats)),
        web.get("/api/data/health", guarded(health)),
        web.post("/api/data/reindex", guarded(reindex)),
        web.get("/api/data/uploads", guarded(uploads)),
        web.get("/api/data/uploads/{upload_id}", guarded(upload)),
        web.post("/api/data/uploads/{upload_id}/original", guarded(original)),
        web.delete("/api/data/uploads/{upload_id}", guarded(delete_upload)),
        web.get("/api/data/observations", guarded(observations)),
        web.get("/api/data/observations/{observation_id}", guarded(observation)),
        web.patch("/api/data/observations/{observation_id}", guarded(annotate)),
        web.get("/api/data/devices", guarded(devices)),
        web.get("/api/data/devices/profile", guarded(device)),
        web.get("/api/data/sessions", guarded(sessions)),
        web.get("/api/data/audit", guarded(audit)),
        web.get("/api/data/map/points", guarded(map_points)),
        web.get("/api/data/searches", guarded(searches)),
        web.post("/api/data/searches", guarded(create_search)),
        web.put("/api/data/searches/{search_id}", guarded(update_search)),
        web.delete("/api/data/searches/{search_id}", guarded(delete_search)),
        web.post("/api/data/export", guarded(export)),
        web.get("/api/data/lookups", guarded(lookups)),
        web.post("/api/data/lookups", guarded(add_lookup)),
        web.put("/api/data/lookups/{list_id}", guarded(update_lookup)),
        web.delete("/api/data/lookups/{list_id}", guarded(remove_lookup)),
        web.get("/api/data/signatures", guarded(signatures)),
    ]


def _map_config(settings: MapSettings) -> dict[str, Any]:
    """What the map view needs to know about tiles; nothing about the host."""
    tiles = settings.tiles
    return {
        "tiles": (
            {"url": tiles.template, "attribution": tiles.attribution, "origin": tiles.origin}
            if tiles is not None
            else None
        ),
        "refused": settings.refused,
        "max_points": MAX_MAP_POINTS,
    }


def _overview_snapshot(runner: Runner) -> dict[str, object]:
    """Read-only, presentation-shaped projection of the runner state.

    Deliberately a narrow allow-list of fields rather than the full snapshot, so
    the UI surface cannot grow to leak internal state by accident.
    """
    state = runner.state_snapshot()
    counts = state.get("counts", {}) or {}
    connection = state.get("connection") or {}
    return {
        "name": state.get("name"),
        "transport": state.get("transport"),
        "connected": state.get("connected"),
        "scan_state": state.get("scan_state"),
        "mqtt_connected": bool(state.get("mqtt_connected")),
        # Set-up findings: code, what is wrong and the one fix. They name
        # settings and paths only, never a secret.
        "setup": [
            {
                **{key: str(finding.get(key, "")) for key in ("code", "problem", "fix")},
                # True when the bridge looks again by itself (no restart needed).
                "rechecked": finding.get("rechecked") is True,
            }
            for finding in state.get("setup") or ()
        ],
        "connection": {
            "profile": str(connection.get("profile", "")),
            "tier": str(connection.get("tier", "")),
            "shared_account": connection.get("shared_account") is True,
        },
        "attacks_enabled": bool(state.get("attacks_enabled")),
        "counts": {
            "bt": counts.get("bt", 0),
            "ap": counts.get("ap", 0),
            "sta": counts.get("sta", 0),
        },
    }


def build_shell_app(
    runner: Runner,
    receiver_admin: ReceiverAdmin | None = None,
    *,
    map_settings: MapSettings | None = None,
) -> web.Application:
    """Build the unified-UI sub-app with its own security middleware.

    Mount under the parent app, e.g.::

        parent.add_subapp("/app/", build_shell_app(runner))

    ``receiver_admin`` is the client for the wardrive receiver's admin socket,
    or ``None`` where no receiver runs beside the bridge. ``map_settings``
    names the map's tile server, if the operator configured one; its origin is
    the only one added to the policy's ``img-src``.
    """
    settings = map_settings or MapSettings()
    tile_origin = settings.tiles.origin if settings.tiles is not None else None
    app = web.Application(
        middlewares=[_security_middleware(security_headers(tile_origin)), same_origin_writes]
    )

    async def index(_req: web.Request) -> web.StreamResponse:
        return web.FileResponse(
            _STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-cache"},
        )

    async def overview(_req: web.Request) -> web.StreamResponse:
        return web.json_response(_overview_snapshot(runner))

    async def map_config(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        return web.json_response(_map_config(settings), headers={"Cache-Control": "no-store"})

    app.add_routes(
        [
            web.get("/", index),
            web.get("/api/overview", overview),
            web.get("/api/data/map/config", map_config),
            *_receiver_routes(receiver_admin),
            *_data_routes(receiver_admin),
            # Static assets under a dedicated, non-root prefix so they never
            # shadow the explicit routes above. index.html references them as
            # ``assets/app.css`` / ``assets/app.js`` (relative to /app/).
            web.static(
                "/assets",
                _STATIC_DIR,
                show_index=False,
                follow_symlinks=False,
                append_version=True,
            ),
        ]
    )
    return app
