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
* **Narrow feature surface.** The shell, a read-only overview, management
  of the wardrive receiver's upload nodes (``api/receiver``), which reaches the
  receiver through ``receiver_admin`` only, and the Biscuits this app and Home
  Assistant reach (``api/control/devices``), with the passive commands only
  (ADR-0016). Other views arrive behind ``control/*`` and ``data/*``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .. import __version__
from ..access import WRITE_HEADER, write_refusal
from ..ha_devices import (
    BT_SCAN_TYPES,
    DEVICE_COMMANDS,
    WIFI_SCAN_MODES,
    HaDevices,
    HaDevicesError,
)
from ..receiver_admin import ReceiverAdmin, ReceiverError, ReceiverUnavailable, read_limited

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable

    from ..runner import Runner

log = logging.getLogger("biscuit_bridge.webui_app")

_STATIC_DIR = Path(__file__).parent / "static"

# A single, locked-down policy. Kept as an ordered list of directives so it is
# auditable and diff-friendly. ``img-src`` is intentionally ``'self'`` only in
# Stage 1; the map stage widens it from configured, self-hostable tile origins
# (never a hard-coded third party), so an unconsented tile fetch stays
# impossible by default.
_CSP = "; ".join(
    [
        "default-src 'self'",
        "base-uri 'none'",
        "object-src 'none'",
        "frame-ancestors 'self'",
        "form-action 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "manifest-src 'self'",
        "require-trusted-types-for 'script'",
    ]
)

_SECURITY_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "SAMEORIGIN",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


@web.middleware
async def _security_headers(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Attach the strict security headers to every response from this sub-app.

    Applied even on error responses raised as ``HTTPException`` so a 404 or 500
    cannot be served without the policy.
    """
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        for key, value in _SECURITY_HEADERS.items():
            exc.headers.setdefault(key, value)
        raise
    for key, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(key, value)
    return response


# The support diagnostics download: what the file says it is, and its name.
DIAGNOSTICS_KIND = "cookie-jar-receiver-support-diagnostics"
DIAGNOSTICS_FILENAME = "cookie-jar-receiver-diagnostics.json"

# The largest request body any route here accepts (a node name and a quota).
_MAX_BODY_BYTES = 4096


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


async def _json_object(request: web.Request, allowed: frozenset[str]) -> dict[str, Any]:
    """Read a small JSON object with only the expected keys, or refuse."""
    if request.content_type != "application/json":
        raise ReceiverError(415, "json_required")
    raw = await read_limited(request.content, _MAX_BODY_BYTES)
    if len(raw) > _MAX_BODY_BYTES:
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
            if admin is None:
                return answer({"error": "receiver_not_enabled"}, 404)
            try:
                return await action(admin, request)
            except ReceiverError as err:
                return answer({"error": err.code}, err.status)

        return handler

    async def overview(_request: web.Request) -> web.StreamResponse:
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


# Local connection commands the Devices view may send, besides the device ones.
_LOCAL_CONN_COMMANDS = ("connect", "disconnect")
_LOCAL_ERROR_TEXT = 160


def _local_devices(runner: Runner) -> dict[str, Any]:
    """The Biscuits this app's own Bluetooth reaches, as the Devices view shows them."""
    state = runner.state_snapshot()
    counts = state.get("counts", {}) or {}
    problem = str(state.get("last_error") or "")
    return {
        "transport": str(state.get("transport") or ""),
        "connected": str(state.get("connected") or ""),
        "scan_state": str(state.get("scan_state") or "idle"),
        "counts": {kind: int(counts.get(kind, 0)) for kind in ("bt", "ap", "sta")},
        "devices": [
            {
                "address": str(d.get("address", "")),
                "name": str(d.get("name") or ""),
                "rssi": d.get("rssi") if isinstance(d.get("rssi"), int) else None,
            }
            for d in state.get("devices") or ()
            if isinstance(d, dict)
        ],
        # Why nothing is found, when that is the case: on a host without a
        # Bluetooth adapter this says so. Shown as text.
        "problem": "".join(ch for ch in problem if ch.isprintable())[:_LOCAL_ERROR_TEXT],
    }


def _control_routes(runner: Runner, ha: HaDevices | None) -> list[web.RouteDef]:
    """The Devices view: Biscuits on this app's Bluetooth and behind Home Assistant.

    Passive commands only, on both paths. A Biscuit behind Home Assistant is
    driven through the integration's WebSocket commands (``ha_devices``),
    which cannot express an attack; one on this app's Bluetooth goes through
    the runner's queue and planner like every other command, and this route
    lets only the device and connection commands through. Attacks stay where
    ADR-0005 put them.
    """

    def answer(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    async def devices(_request: web.Request) -> web.StreamResponse:
        remote: dict[str, Any] = {"enabled": ha is not None}
        if ha is not None:
            try:
                remote["devices"] = await ha.devices()
                remote["reachable"] = True
            except HaDevicesError as err:
                remote.update(reachable=False, error=err.code, devices=[])
        return answer(
            {
                "local": _local_devices(runner),
                "homeassistant": remote,
                "options": {
                    "bt_scan_types": list(BT_SCAN_TYPES),
                    "wifi_scan_modes": list(WIFI_SCAN_MODES),
                },
            }
        )

    async def remote_command(request: web.Request) -> web.StreamResponse:
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        try:
            body = await _json_object(request, frozenset({"command", "scan_type", "mode"}))
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        try:
            sent = await ha.command(
                request.match_info["device_id"],
                body.get("command"),
                scan_type=body.get("scan_type"),
                mode=body.get("mode"),
            )
        except HaDevicesError as err:
            status = {
                "bad_request": 400,
                "device_not_found": 404,
                "command_refused": 422,
                "integration_missing": 503,
                "ha_unauthorized": 503,
                "ha_unavailable": 503,
                "biscuit_unreachable": 504,
            }.get(err.code, 502)
            reply = {"error": err.code}
            if err.reason and err.code == "command_refused":
                reply["reason"] = err.reason
            return answer(reply, status)
        return answer({"sent": sent})

    async def local_command(request: web.Request) -> web.StreamResponse:
        try:
            body = await _json_object(request, frozenset({"command", "type", "mode", "address"}))
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        command = body.get("command")
        payload: dict[str, Any] = {"command": command}
        if command == "start_bt_scan" and "type" in body:
            if body["type"] not in BT_SCAN_TYPES:
                return answer({"error": "bad_request"}, 400)
            payload["type"] = body["type"]
        elif command == "start_wifi_scan" and "mode" in body:
            if body["mode"] not in WIFI_SCAN_MODES:
                return answer({"error": "bad_request"}, 400)
            payload["mode"] = body["mode"]
        elif command == "connect":
            # Only a Biscuit this app has found: the view offers no free text.
            known = {d.address for d in runner.devices}
            if body.get("address") not in known:
                return answer({"error": "unknown_device"}, 404)
            payload["address"] = body["address"]
        if command not in (*DEVICE_COMMANDS, *_LOCAL_CONN_COMMANDS) or set(body) - set(payload):
            return answer({"error": "bad_request"}, 400)
        await runner.submit_command(payload)
        # The runner works through its queue; the view reads the outcome from
        # the next state it fetches.
        return answer({"queued": command}, 202)

    return [
        web.get("/api/control/devices", devices),
        web.post("/api/control/devices/ha/{device_id}/command", remote_command),
        web.post("/api/control/devices/local/command", local_command),
    ]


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
    ha_devices: HaDevices | None = None,
) -> web.Application:
    """Build the unified-UI sub-app with its own security middleware.

    Mount under the parent app, e.g.::

        parent.add_subapp("/app/", build_shell_app(runner))

    ``receiver_admin`` is the client for the wardrive receiver's admin socket,
    or ``None`` where no receiver runs beside the bridge. ``ha_devices`` is the
    client for the Biscuits Home Assistant reaches, or ``None`` outside a
    Supervisor (ADR-0016).
    """
    app = web.Application(middlewares=[_security_headers, same_origin_writes])

    async def index(_req: web.Request) -> web.StreamResponse:
        return web.FileResponse(
            _STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-cache"},
        )

    async def overview(_req: web.Request) -> web.StreamResponse:
        return web.json_response(_overview_snapshot(runner))

    app.add_routes(
        [
            web.get("/", index),
            web.get("/api/overview", overview),
            *_receiver_routes(receiver_admin),
            *_control_routes(runner, ha_devices),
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
