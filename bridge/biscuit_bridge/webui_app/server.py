"""Server wiring for the unified admin UI sub-app.

Design constraints (see ``docs/unified-ui.md`` and the approved UI framework):

* **Strict CSP, no inline anything.** Every response from this sub-app carries
  a locked-down Content-Security-Policy with no ``unsafe-inline`` /
  ``unsafe-eval``. All script and style is served from this origin as separate
  files, so the policy holds. ``require-trusted-types-for 'script'`` turns any
  future DOM-injection sink into a hard failure rather than an XSS.
* **The only interface.** ``webui.py`` mounts this sub-app under ``/app/`` and
  sends ``/`` to it; there is no other page on the listener. The headers are
  set here, per sub-app, because the policy depends on this app's map
  settings; the listener repeats the default set on what it answers itself.
* **Same-origin, ingress-only.** The browser only ever reaches this behind
  Home Assistant ingress; there is no public port and no cross-origin surface,
  so ``connect-src`` / ``form-action`` are ``'self'`` and framing is same-origin.
* **Writes are same-origin by construction.** Every state-changing request
  must carry a custom header, which a cross-site page cannot send without a
  CORS preflight this app never answers, and must not be marked cross-site by
  the browser's Fetch Metadata. Ingress's own session cookie already stops a
  cross-site request; this holds if that ever changes.
* **Administrators only, checked here too.** The ingress panel is
  administrator-only; routes that reach node credentials, captured data or
  Biscuit control (``api/receiver``, ``api/data``, ``api/control``) also refuse
  a signed-in user whom the Supervisor names as not an administrator
  (``access.admin_refusal``).
* **The radio** (``api/radio``, in :mod:`.radio`) is a platform with an interface of its
  own. What administrators ask of it is passed on, and it checks that itself.
* **Narrow feature surface.** The shell, a read-only overview, the release
  notes of the running version (``api/changes``, from the changelog shipped in
  the image; public information, so not administrator-only), management of
  the wardrive receiver's upload nodes (``api/receiver``) and its indexed data
  (``api/data``), each reaching the receiver through ``receiver_admin`` only,
  and the Biscuits this app and Home Assistant reach
  (``api/control/devices``). The control surface runs the full catalogue
  through the integration's gated path (ADR-0016): the real interlocks (terms
  accepted, master switch, per-command confirm) still hold, so the app is a
  second administrator surface, not a weaker path. Where the operator has
  turned it on, ``api/capture`` records a short window of a Biscuit's lines and
  hands them out redacted (ADR-0027).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .. import __version__, audit
from ..access import (
    REMOTE_USER_GROUPS_HEADER,
    REMOTE_USER_ID_HEADER,
    ROLE_UNKNOWN,
    SUPERVISOR_WITH_GROUPS,
    WRITE_HEADER,
    admin_refusal,
    peer_address,
    through_ingress,
    write_refusal,
)
from ..audit import Caller
from ..capture import CaptureError, CaptureService
from ..capture.biscuit import SCANS, BiscuitCapture
from ..capture.service import MAX_LINES, MAX_SECONDS
from ..catalogue import CATALOGUE, INDEX
from ..commands import CONN_COMMANDS, OTHER_BISCUIT, CommandError, plan
from ..ha_devices import (
    APP_OUTDATED,
    HEARD_LIMIT,
    INTEGRATION_MISSING,
    INTEGRATION_OUTDATED,
    MAX_ARGS,
    HaDevices,
    HaDevicesError,
)
from ..map_tiles import MapSettings
from ..preflight import CUT_OFF
from ..receiver_admin import (
    MAX_EXPORT_BYTES,
    MAX_ORIGINAL_BYTES,
    ReceiverAdmin,
    ReceiverError,
    ReceiverUnavailable,
    read_limited,
)
from ..receiver_switch import (
    LOWEST_PORT,
    USUAL_PORT,
    PortTaken,
    ReceiverSwitch,
    why_stopped,
)
from ..scan_rota import HomeAssistantLine, Line, LocalLine, ScanError, ScanRota
from ..scans import TOPIC_IDS, TOPICS, turns
from ..supervisor import ServiceUnavailable
from . import debug as debug_routes
from . import keeping
from .boards import BoardRoutes
from .changes import Changelog

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable

    from ..boards import BoardService
    from ..debug_log import DebugLog
    from ..ha_setup import HaSetup
    from ..recorder import Recorder
    from ..runner import Runner
    from ..supervisor import Access
    from .radio import Radio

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
            "media-src 'self'",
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


def security_middleware(
    tile_origin: str | None = None,
) -> Callable[..., Awaitable[web.StreamResponse]]:
    """Middleware that puts the security headers on every response it passes.

    A header a handler (or an inner application) has already set is kept, so
    the listener can install this around the sub-app without replacing the
    sub-app's own policy.

    A fault in a handler is answered here, as a 500 with a code and nothing
    about the fault, because the answer the web server would otherwise make by
    itself carries none of these headers. What remains outside is what never
    reaches a handler: a request the server cannot parse, and the listener's
    refusal of a peer that may not connect.
    """
    headers = security_headers(tile_origin)

    @web.middleware
    async def _security_headers(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            for key, value in headers.items():
                exc.headers.setdefault(key, value)
            raise
        except Exception:
            if request.writer.output_size > 0:
                # Part of an answer has gone out: only the web server can end
                # this one, by closing the connection.
                raise
            log.exception("%s %s failed", request.method, _route_name(request))
            response = _api_error(500, "internal_error")
        for key, value in headers.items():
            response.headers.setdefault(key, value)
        return response

    return _security_headers


@web.middleware
async def _revalidate_assets(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Have the browser ask before it reuses a script or stylesheet it has kept.

    Their names do not change between versions. Without this a browser may go on
    running the scripts of the version before an update, a safety fix in them
    included, for as long as it sees fit. Asking is cheap: each file has an
    ``ETag``, and an unchanged one is answered with an empty 304.
    """
    response = await handler(request)
    if isinstance(request.match_info.route.resource, web.StaticResource):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


def _route_name(request: web.Request) -> str:
    """The route a request matched, for the log: never the address asked for,
    which is the caller's text and can hold a device address."""
    resource = request.match_info.route.resource
    return resource.canonical if resource is not None else "(no route)"


# The support diagnostics download: what the file says it is, and its name.
DIAGNOSTICS_KIND = "cookie-jar-receiver-support-diagnostics"
DIAGNOSTICS_FILENAME = "cookie-jar-receiver-diagnostics.json"

# The largest request body a route here accepts: a node name and a quota, or
# an upload id to confirm a deletion.
_MAX_BODY_BYTES = 4096
# The one larger body: an analyst note of 2,000 characters, each up to four
# bytes in UTF-8 and escaped in JSON, with room.
_MAX_NOTE_BODY_BYTES = 16 * 1024
# And the lines picked for a capture download, as up to MAX_LINES numbers.
_MAX_SELECTION_BODY_BYTES = 32 * 1024


# Why this request must not reach what is for administrators, or None. aiohttp asks for a
# key of its own class since 3.14; the oldest Home Assistant that is supported has 3.13.
_ROLE_REFUSAL: Any = (
    web.RequestKey("cookie_jar_role_refusal", object)
    if hasattr(web, "RequestKey")
    else "cookie_jar_role_refusal"
)


def _api_error(status: int, code: str) -> web.Response:
    return web.json_response({"error": code}, status=status)


@web.middleware
async def same_origin_writes(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Refuse a state-changing request that a cross-site page could have sent.

    The decision is ``access.write_refusal``. Installed on this sub-app, which
    holds every route that changes state, so that it is safe wherever it is
    mounted.
    """
    refusal = write_refusal(
        request.method, request.headers.get(WRITE_HEADER), request.headers.get("Sec-Fetch-Site")
    )
    if refusal is not None:
        return _api_error(403, refusal)
    return await handler(request)


def _tell_the_role(names_groups: Callable[[], Awaitable[bool]] | None) -> Any:
    """Decide for every request why it must not reach what is for administrators.

    ``names_groups`` says whether the Supervisor names the user's groups itself.
    Until it does, or without anybody to ask, a request through ingress has no
    known role, whatever its headers say.
    """

    @web.middleware
    async def middleware(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        groups = request.headers.get(REMOTE_USER_GROUPS_HEADER)
        ingress = through_ingress(peer_address(request.transport))
        if ingress and groups is not None and (names_groups is None or not await names_groups()):
            groups = None
        request[_ROLE_REFUSAL] = admin_refusal(groups, ingress=ingress)
        return await handler(request)

    return middleware


def _not_admin(request: web.Request) -> web.Response | None:
    """A 403 unless the signed-in user is an administrator, else ``None``.

    Called first by every route that reaches node credentials or captured data
    (``api/receiver``, ``api/data``); a test walks the routes to hold that.
    """
    refusal = request[_ROLE_REFUSAL]
    return None if refusal is None else _api_error(403, refusal)


def _actor(request: web.Request) -> str | None:
    """The signed-in user's Home Assistant id, for the receiver's audit trail."""
    return request.headers.get(REMOTE_USER_ID_HEADER)


def _caller(request: web.Request, source: str = audit.INTERFACE) -> Caller:
    """Who asks, for the audit log of commands."""
    return Caller(source, audit.user_id(_actor(request)))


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
    except (ValueError, RecursionError):
        # Not JSON, or JSON made to be refused: a number of thousands of
        # digits, or brackets nested past what the parser follows.
        raise ReceiverError(400, "invalid_json") from None
    if not isinstance(data, dict):
        raise ReceiverError(400, "invalid_json")
    if set(data) - allowed:
        raise ReceiverError(400, "unknown_field")
    return data


def _in_a_thread(action: Callable[[], None]) -> None:
    threading.Thread(target=action, daemon=True).start()


def _receiver_routes(
    admin: ReceiverAdmin | None,
    connection: Callable[[], dict[str, object]] = lambda: {},
    access: Access | None = None,
    switch: ReceiverSwitch | None = None,
) -> list[web.RouteDef]:
    """Upload-node management, proxied to the receiver's admin socket.

    Every answer is ``no-store``: two of them carry a token that is shown once.
    ``connection`` gives the broker connection's allow-listed description
    (profile, tier, shared account), and ``access`` the way to the Supervisor, for
    the support diagnostics.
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
        around = {"port": await port(), "can_switch": switch is not None and switch.is_there}
        if admin is None:
            return answer({"enabled": False, **around})
        try:
            return answer({"enabled": True, "reachable": True, **around, **await admin.overview()})
        except ReceiverUnavailable:
            # Enabled but not answering. Whoever stopped it says why; else it is starting.
            why = await asyncio.to_thread(why_stopped, admin.socket_path)
            return answer({"enabled": True, "reachable": False, "stopped": why, **around})
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)

    async def port() -> int | None:
        """The port of the host. Not known is not worth an error: the page says so."""
        if switch is None or not switch.is_there:
            return None
        try:
            return await asyncio.to_thread(switch.port)
        except ServiceUnavailable as err:
            log.warning("the receiver's port is not known: %s", err)
            return None

    async def turn(request: web.Request) -> web.StreamResponse:
        """Switch the receiver on or off. The app starts again, and this page with it."""
        if (refused := _not_admin(request)) is not None:
            return refused
        if switch is None or not switch.is_there:
            return answer({"error": "no_supervisor"}, 409)
        try:
            body = await _json_object(request, frozenset({"on", "port"}))
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        on, wanted = body.get("on"), body.get("port", USUAL_PORT)
        if not isinstance(on, bool):
            return answer({"error": "invalid_enabled"}, 400)
        if type(wanted) is not int or not LOWEST_PORT <= wanted <= 65535:
            return answer({"error": "invalid_port"}, 400)
        try:
            await asyncio.to_thread(*((switch.turn_on, wanted) if on else (switch.turn_off,)))
        except PortTaken:
            return answer({"error": "port_taken"}, 409)
        except ServiceUnavailable as err:
            log.warning("the receiver was not switched: %s", err)
            return answer({"error": "supervisor_unavailable"}, 503)
        log.info("the receiver was switched %s in the admin UI", "on" if on else "off")
        # After the answer has left. The Supervisor ends this process, so nobody waits for it.
        asyncio.get_running_loop().call_later(1.0, _in_a_thread, switch.restart)
        return answer({"restarting": True}, 202)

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
            # How this app reaches its broker and how well that link is
            # protected: the same three fields the Overview shows, no address.
            "connection": connection(),
            # How the app reached the Supervisor last: "socket", "tcp", or "" where it
            # has not, or where there is none.
            "supervisor": access.used if access is not None else "",
            "receiver": await admin_.diagnostics(),
        }
        response = answer(document)
        # Offered as a file to keep, never rendered in the page.
        response.headers["Content-Disposition"] = f'attachment; filename="{DIAGNOSTICS_FILENAME}"'
        return response

    return [
        web.get("/api/receiver", overview),
        web.post("/api/receiver/switch", turn),
        web.post("/api/receiver/nodes", guarded(add)),
        web.post("/api/receiver/nodes/{source_id}/rotate", guarded(rotate)),
        web.patch("/api/receiver/nodes/{source_id}", guarded(update)),
        web.delete("/api/receiver/nodes/{source_id}", guarded(remove)),
        web.post("/api/receiver/diagnostics", guarded(diagnostics)),
    ]


_LOCAL_ERROR_TEXT = 160
# An address a Biscuit may name in an error: ``mac_mode`` does not reach it there.
# Its own lines are full of colons, so more pairs before or after belong to it.
_HARDWARE_ADDRESS = re.compile(
    r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5,}(?![0-9A-Fa-f])"
)
_MAX_CONFIRM = 64
_KEY = re.compile(r"[a-z0-9_]{1,64}")
# A CommandError token (``unknown_key``, ``terms_not_accepted`` …) is a fixed
# snake_case literal from our own code, safe to show.
_SAFE_REASON = re.compile(r"[a-z_]{1,48}")


def _catalogue() -> list[dict[str, Any]]:
    """The command catalogue the Devices view renders, from the shared core.

    One list drives both paths: the same core is vendored into the integration,
    and the server that runs a command (the integration for a proxied Biscuit,
    the runner for a local one) is the authority, so an unknown key is refused
    there. The view groups by category, offers the offensive keys only for a
    Biscuit whose attack master switch is on, and hints the operator-settable
    parameters of each command (``params``) so a scan can be varied, e.g.
    ``sniffbt`` with ``type=airtag``. The core validates the arguments again.
    """
    return [
        {
            "key": s.key,
            "category": s.category,
            "summary": s.summary,
            "class": s.kind.value,
            "attack": s.attack,
            "requires_args": bool(s.requires_args),
            "fixed_params": s.fixed_params,
            "params": [
                {
                    "name": p.name,
                    "kind": p.kind.value,
                    "required": bool(p.required),
                    "allowed": sorted(p.allowed) if p.allowed else None,
                }
                for p in s.params
            ],
            "permanent": s.permanent,
            "active": bool(s.active),
            "capture": bool(s.capture),
        }
        for s in CATALOGUE
    ]


def _needs_confirmation(key: str) -> bool:
    spec = INDEX.get(key)
    return spec is not None and (spec.attack or bool(spec.permanent))


def _run_fields(
    runner: Runner, body: dict[str, Any], caller: Caller, **about: str
) -> tuple[str, str, str]:
    """``(key, args, confirm)`` from a run request body, or a refusal.

    A command that is refused here gets no further, so it is put on record here,
    with what ``about`` says of the Biscuit.
    """
    key = body.get("key")
    args = body.get("args", "")
    confirm = body.get("confirm", "")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ReceiverError(400, "bad_request")
    wrong = ""
    if not isinstance(args, str):
        wrong = "bad_request"
    elif len(args) > MAX_ARGS:
        wrong = "args_too_long"
    elif not isinstance(confirm, str) or len(confirm) > _MAX_CONFIRM:
        wrong = "bad_request"
    elif (spec := INDEX.get(key)) is not None and spec.permanent and confirm != key:
        wrong = "confirmation_required"
    if wrong:
        runner.note_from_interface(audit.REFUSED, key, caller, wrong, **about)
        raise ReceiverError(400, wrong)
    return key, args, confirm


def _problem(text: object) -> str:
    """The last thing that went wrong, as short address-free text the page may show."""
    shown = "".join(ch for ch in str(text or "") if ch.isprintable())
    return _HARDWARE_ADDRESS.sub("(address)", shown)[:_LOCAL_ERROR_TEXT]


def _link(state: dict[str, Any]) -> dict[str, Any]:
    """The app's own link: what it is doing, and about which Biscuit."""
    link = state.get("link") or {}
    return {
        "state": str(link.get("state") or "disconnected"),
        "address": str(link.get("address") or ""),
        "released_for": int(link.get("released_for") or 0),
        # Whether a link that is lost, or released, is taken up again.
        "restores": bool(link.get("restores")),
    }


def _local_devices(runner: Runner, turns_ended: bool) -> dict[str, Any]:
    """The Biscuits this app's own Bluetooth reaches, as the Devices view shows them."""
    state = runner.state_snapshot()
    counts = state.get("counts", {}) or {}
    return {
        "transport": str(state.get("transport") or ""),
        "connected": str(state.get("connected") or ""),
        "link": _link(state),
        "scan_state": str(state.get("scan_state") or "idle"),
        "counts": {kind: int(counts.get(kind, 0)) for kind in ("bt", "ap", "sta")},
        # The Biscuit the live list is about, while there is anything in it, or
        # to be said about its scans: that can still be read after it has gone.
        "heard_from": runner.heard_from if len(runner.heard) or turns_ended else "",
        # This bridge's own attack master switch and whether the terms are
        # accepted, so the view offers the offensive controls the same way it
        # does for a proxied Biscuit. The runner's planner is the authority.
        "attacks_enabled": bool(state.get("attacks_enabled")),
        "terms_accepted": bool(state.get("terms_accepted")),
        "topics": sorted(TOPIC_IDS),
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
        "problem": _problem(runner.problem),
    }


# The HTTP status for each ha_devices error code.
_HA_STATUS = {
    "bad_request": 400,
    "ha_device_not_found": 404,
    "capture_busy": 409,
    "command_refused": 422,
    "restart_refused": 409,
    "integration_missing": 503,
    "integration_outdated": 503,
    "app_outdated": 503,
    "ha_unauthorized": 503,
    "ha_unavailable": 503,
    "biscuit_unreachable": 504,
    "outcome_unknown": 504,
    "stopped_meanwhile": 409,
}


# With these the integration had the command, and has put it on record itself.
_ON_RECORD_IN_HA = frozenset({"command_refused", "biscuit_unreachable"})
# With these it had not, and the app puts it on record. With any other, it may have.
_NEVER_ARRIVED = frozenset(
    {
        "bad_request",
        "integration_outdated",
        "app_outdated",
        "integration_missing",
        "ha_device_not_found",
        "ha_unauthorized",
        "stopped_meanwhile",
    }
)


# How long one of several scans may have its turn, in seconds. Shorter, and the
# Biscuit has not been through the Wi-Fi channels; longer, and the list has
# forgotten what the first turn heard by the time it comes round again.
_TURN_SECONDS = range(15, 301)
_MAX_TOPICS_TEXT = 512


def _control_routes(
    runner: Runner,
    ha: HaDevices | None,
    ha_setup: HaSetup | None,
    rota: ScanRota,
    boards: BoardService | None,
) -> list[web.RouteDef]:
    """The Devices view: Biscuits on this app's Bluetooth and behind Home Assistant.

    Full control on both paths, the same a Biscuit gets through the integration
    (ADR-0016). A proxied Biscuit is driven through the integration's gated
    ``run_command`` path (``ha_devices``); a local one goes through the runner's
    queue and the shared planner. On both, an attack is refused unless the
    terms are accepted, the master switch is on and a ``confirm`` echoes the
    key, and it is audited. Attacks over MQTT stay refused (the runner checks
    the command's source); this is the interface, not MQTT.

    ``heard`` is what a Biscuit has heard lately, one entry for each device,
    for the live list (ADR-0028). It is personal data: administrators only,
    never cached, and held in memory at its source.

    ``setup`` in the list says what is left to do before Home Assistant can
    reach a Biscuit (ADR-0034). One such step is offered here, a restart of
    Home Assistant, to an administrator who confirms it.

    ``scan`` starts what it takes to hear the topics it is given: one scan, or
    several that take turns (``scan_rota``, ADR-0035). It takes topics, never a
    command, and no topic is an attack. Any other command to the same Biscuit
    ends the turns.
    """

    def answer(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    # The name and the address of the Biscuits behind Home Assistant, by their name in the rota.
    seen: dict[str, tuple[str, str]] = {}

    def taking_turns(listed: list[dict[str, Any]]) -> list[dict[str, str]]:
        """The Biscuits that scans take turns on, and that Home Assistant does not list now.

        The turns wait for it here, and it must be possible to stop them. They
        do not wait for one that is listed under another id: The Cookie Jar has
        taken it over from Biscuit Recon, and the old id does not come back. Why
        they ended, there or before, is then said of the new one.
        """
        now = {_through_ha(device["device_id"]): device for device in listed}
        there = {device["address"]: target for target, device in now.items() if device["address"]}
        for target in rota.remembered():
            _, address = seen.get(target, ("", ""))
            if target not in now and address in there:
                rota.renamed(target, there[address])
        for gone in seen.keys() - set(rota.remembered()):
            del seen[gone]
        seen.update({target: (device["name"], device["address"]) for target, device in now.items()})
        waiting = [t for t in rota.running() if t != _LOCAL and t not in now]
        names = {target: seen.get(target, ("", "")) for target in waiting}
        return [
            {"device_id": target.removeprefix(_through_ha("")), "name": name, "address": address}
            for target, (name, address) in names.items()
        ]

    def local_turns() -> dict[str, Any] | None:
        """What was chosen for the Biscuit on this app's own Bluetooth, and not for another."""
        return rota.status(_LOCAL, runner.connected or runner.heard_from)

    def note_lost(err: HaDevicesError, device_id: str, key: str, caller: Caller) -> None:
        """Put on record a command that the integration may not have on its own."""
        if err.code not in _ON_RECORD_IN_HA:
            event = audit.REFUSED if err.code in _NEVER_ARRIVED else audit.FAILED
            runner.note_from_interface(event, key, caller, err.code, node="", device=device_id)

    async def devices(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        remote: dict[str, Any] = {"enabled": ha is not None}
        if ha is not None:
            try:
                remote["devices"] = await ha.devices()
                remote["reachable"] = True
            except HaDevicesError as err:
                remote.update(reachable=False, error=err.code, devices=[])
            remote["taking_turns"] = taking_turns(remote["devices"])
            if ha_setup is not None and remote.get("error", "") in (
                "",
                INTEGRATION_MISSING,
                INTEGRATION_OUTDATED,
                APP_OUTDATED,
            ):
                try:
                    remote["setup"] = await ha_setup.next_step(
                        found=remote["reachable"], biscuits=len(remote["devices"])
                    )
                except HaDevicesError as err:
                    # The list stands by itself; the next request asks again.
                    log.debug("what is left to set up is not known: %s", err.code)
        local_rota = local_turns()
        return answer(
            {
                # This app's version, which its integration has too.
                "version": __version__,
                "local": _local_devices(runner, bool(local_rota and local_rota["ended"])),
                "homeassistant": remote,
                "catalogue": _catalogue(),
                "topics": [
                    {"id": t.id, "radio": t.radio, "title": t.title, "hint": t.hint} for t in TOPICS
                ],
                # Those that are no Biscuit, with topics of their own (webui_app/boards.py).
                "boards": None if boards is None else boards.overview(),
            }
        )

    async def restart(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        try:
            body = await _json_object(request, frozenset({"confirm"}))
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        if body.get("confirm") != "restart":
            return answer({"error": "bad_request"}, 400)
        log.info("restarting Home Assistant, as asked for in the interface")
        try:
            await ha.restart()
        except HaDevicesError as err:
            return answer({"error": err.code}, _HA_STATUS.get(err.code, 502))
        return answer({"restarting": True})

    async def remote_command(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        device_id = request.match_info["device_id"]
        target = _through_ha(device_id)
        caller = _caller(request, audit.PROXIED)
        try:
            body = await _json_object(request, frozenset({"key", "args", "confirm"}))
            key, args, confirm = _run_fields(runner, body, caller, node="", device=device_id)
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        # A Stop does not wait for what is on its way, which can take half a minute,
        # where that is still carried out first.
        stops = key in INDEX and INDEX[key].stops
        at_once = stops and ha.in_order(device_id)
        objection = None if stops else rota.objection(target)
        try:
            async with rota.halt(target) if at_once else rota.handover(target):
                # The integration refuses an attack that lacks one of its three
                # interlocks, and puts the attempt on record. One from before this
                # command was known to be an attack would run it.
                if not await ha.gates(device_id, key):
                    raise HaDevicesError(INTEGRATION_OUTDATED)
                sent = await ha.command(
                    device_id,
                    key,
                    args=args,
                    confirm=confirm,
                    user=caller.user,
                    objection=objection,
                )
        except HaDevicesError as err:
            note_lost(err, device_id, key, caller)
            # Whether a Stop that did not arrive has ended the turns all the same.
            reply: dict[str, Any] = {"error": err.code, "rota": rota.status(target)}
            if err.reason and err.code == "command_refused":
                reply["reason"] = err.reason
            return answer(reply, _HA_STATUS.get(err.code, 502))
        return answer({"sent": sent})

    async def local_command(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        try:
            body = await _json_object(
                request, frozenset({"command", "key", "args", "confirm", "address"})
            )
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        command = body.get("command")
        if not isinstance(command, str):
            return answer({"error": "bad_request"}, 400)
        if command == "run":
            return await _local_run(runner, rota, body, _caller(request), answer)
        if command in CONN_COMMANDS:
            return await _local_conn(runner, rota, command, body, answer)
        return answer({"error": "bad_request"}, 400)

    async def remote_heard(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        device_id = request.match_info["device_id"]
        target = _through_ha(device_id)
        mark = rota.mark(target)
        try:
            heard = await ha.heard(device_id)
        except HaDevicesError as err:
            # The turns are this app's, whether or not Home Assistant answers.
            return answer(
                {"error": err.code, "rota": rota.status(target)}, _HA_STATUS.get(err.code, 502)
            )
        rota.saw(target, mark, heard.pop("scan_told"))
        return answer({**heard, "rota": rota.status(target)})

    async def remote_heard_clear(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        try:
            await _json_object(request, frozenset())
            await ha.heard_clear(request.match_info["device_id"])
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        except HaDevicesError as err:
            return answer({"error": err.code}, _HA_STATUS.get(err.code, 502))
        return answer({"cleared": True})

    async def local_heard(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        doing = runner.doing()
        rota.saw(_LOCAL, rota.mark(_LOCAL), doing.pop("scan_told"))
        return answer(
            {
                **runner.heard.snapshot(HEARD_LIMIT),
                **doing,
                "rota": local_turns(),
                # A command to this transport is only queued, so why it failed
                # is known after its answer: said here, next to the list.
                "problem": _problem(runner.problem),
            }
        )

    async def local_heard_clear(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        try:
            await _json_object(request, frozenset())
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        runner.heard.clear()
        return answer({"cleared": True})

    async def scan_plan(request: web.Request) -> web.StreamResponse:
        """The turns it would take to hear some topics; starts nothing."""
        if (refused := _not_admin(request)) is not None:
            return refused
        text = request.rel_url.query.get("listen", "")
        if len(text) > _MAX_TOPICS_TEXT:
            return answer({"error": "bad_request"}, 400)
        wanted = frozenset(text.split(","))
        try:
            scans = turns(wanted)
        except ValueError:
            return answer({"error": "bad_request"}, 400)
        return answer({"turns": [[t for t in scan.hears if t in wanted] for scan in scans]})

    async def start_scan(
        request: web.Request, target: str, line: Line, whose: str = ""
    ) -> web.StreamResponse:
        try:
            listen, seconds = _scan_fields(
                await _json_object(request, frozenset({"listen", "seconds"}))
            )
            started = await rota.start(target, line, listen, seconds, whose=whose)
            return answer({"rota": started}, 201)
        except ReceiverError as err:
            return answer({"error": err.code}, err.status)
        except ScanError as err:
            reply: dict[str, Any] = {"error": err.code, "rota": rota.status(target, whose)}
            if err.code == "command_refused" and err.reason:
                reply["reason"] = err.reason if _SAFE_REASON.fullmatch(err.reason) else "refused"
            return answer(reply, _HA_STATUS.get(err.code, 502))

    async def remote_scan(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        device_id = request.match_info["device_id"]
        caller = _caller(request, audit.PROXIED)

        def lost(err: HaDevicesError, key: str) -> None:
            note_lost(err, device_id, key, caller)

        target = _through_ha(device_id)
        line = HomeAssistantLine(
            ha, device_id, user=caller.user, lost=lost, objection=rota.objection(target)
        )
        return await start_scan(request, target, line)

    async def local_scan(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        line = LocalLine(runner, _caller(request))
        return await start_scan(request, _LOCAL, line, runner.connected)

    return [
        web.get("/api/control/devices", devices),
        web.post("/api/control/homeassistant/restart", restart),
        web.get("/api/control/scans/plan", scan_plan),
        web.post("/api/control/devices/ha/{device_id}/command", remote_command),
        web.post("/api/control/devices/ha/{device_id}/scan", remote_scan),
        web.get("/api/control/devices/ha/{device_id}/heard", remote_heard),
        web.post("/api/control/devices/ha/{device_id}/heard/clear", remote_heard_clear),
        web.post("/api/control/devices/local/command", local_command),
        web.post("/api/control/devices/local/scan", local_scan),
        web.get("/api/control/devices/local/heard", local_heard),
        web.post("/api/control/devices/local/heard/clear", local_heard_clear),
    ]


# What the rota calls each Biscuit.
_LOCAL = "local"


def _through_ha(device_id: str) -> str:
    return "ha:" + device_id


def _scan_fields(body: dict[str, Any]) -> tuple[frozenset[str], int]:
    """``(topics, seconds)`` from a request to listen for something, or a refusal."""
    listen, seconds = body.get("listen"), body.get("seconds")
    if (
        not isinstance(listen, list)
        or not listen
        or not all(isinstance(topic, str) and topic in TOPIC_IDS for topic in listen)
        or type(seconds) is not int
        or seconds not in _TURN_SECONDS
    ):
        raise ReceiverError(400, "bad_request")
    return frozenset(listen), seconds


async def _local_run(
    runner: Runner,
    rota: ScanRota,
    body: dict[str, Any],
    caller: Caller,
    answer: Callable[..., web.Response],
) -> web.Response:
    """Run a catalogue command on this app's own Biscuit, through the planner."""
    if set(body) - {"command", "key", "args", "confirm", "address"}:
        return answer({"error": "bad_request"}, 400)
    # Which Biscuit it is meant for: another one can be connected by now.
    address = body.get("address")
    if address is not None and not isinstance(address, str):
        return answer({"error": "bad_request"}, 400)
    try:
        key, args, confirm = _run_fields(runner, body, caller)
    except ReceiverError as err:
        return answer({"error": err.code}, err.status)

    def another() -> str:
        meant = address is None or not runner.connected or runner.connected == address
        return "" if meant else OTHER_BISCUIT

    payload = {"command": "run", "key": key, "args": args, "confirm": confirm}
    # Pre-check with the runner's own gating state, so a refusal (an unknown
    # key, or an attack without the interlocks) is reported at once instead of
    # vanishing into the queue. The runner re-plans and is the authority.
    state = runner.state_snapshot()
    try:
        plan(
            payload,
            attacks_enabled=bool(state.get("attacks_enabled")),
            terms_accepted=bool(state.get("terms_accepted")),
        )
    except CommandError as exc:
        token = str(exc)
        reason = token if _SAFE_REASON.fullmatch(token) else "refused"
        runner.note_from_interface(audit.REFUSED, key, caller, reason)
        return answer({"error": "command_refused", "reason": reason}, 422)
    # A confirmation is for one Biscuit, so it has to say for which.
    wrong = "confirmation_required" if address is None and _needs_confirmation(key) else another()
    if wrong:
        runner.note_from_interface(audit.REFUSED, key, caller, wrong)
        return answer({"error": wrong}, 409 if wrong == OTHER_BISCUIT else 400)
    async with rota.handover(_LOCAL):
        # Asked again when its turn comes: a connect may be waiting before it.
        await runner.submit_command(payload, caller, objection=another)
    return answer({"queued": key}, 202)


async def _local_conn(
    runner: Runner,
    rota: ScanRota,
    command: str,
    body: dict[str, Any],
    answer: Callable[..., web.Response],
) -> web.Response:
    """Search for Biscuits in range, connect to one, or let go of it."""
    if command in ("discover", "disconnect", "release"):
        if set(body) - {"command"}:
            return answer({"error": "bad_request"}, 400)
        # The bridge searches by itself every ``discover_interval``; this asks
        # for a search now. Only a bridge whose transport is Bluetooth has a
        # radio to search with, and the view offers it on no other.
        if command == "discover" and runner.state_snapshot().get("transport") != "ble":
            return answer({"error": "bad_request"}, 400)
        if command == "discover":  # leaves the connected Biscuit, and its scan, alone
            await runner.submit_command({"command": command})
        else:
            async with rota.handover(_LOCAL):
                await runner.submit_command({"command": command})
        return answer({"queued": command}, 202)
    # connect: only to a Biscuit this app has found, or goes back to by itself;
    # the view offers no free text.
    if set(body) - {"command", "address"}:
        return answer({"error": "bad_request"}, 400)
    address = body.get("address")
    if not isinstance(address, str) or not address:
        return answer({"error": "bad_request"}, 400)
    known = {d.address for d in runner.devices} | {_link(runner.state_snapshot())["address"]}
    if address not in known:
        return answer({"error": "unknown_device"}, 404)
    async with rota.handover(_LOCAL, connects=True):
        await runner.submit_command({"command": "connect", "address": address})
    return answer({"queued": "connect"}, 202)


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
                said = {"reason": err.reason} if err.reason else {}
                return answer({"error": err.code, **said}, err.status)

        return handler

    async def stats(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.stats())

    async def live(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.live(request.query))

    async def health(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.health())

    async def reindex(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.reindex(actor=_actor(request)))

    async def rebuilt(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.rebuilt())

    async def rebuild(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"confirm"}))
        return answer(await admin_.rebuild(body.get("confirm"), actor=_actor(request)), 202)

    async def uploads(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.uploads(request.rel_url.query))

    async def add_upload(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        # Not a type that a form on another site could send, on top of the write guard.
        if request.content_type != "application/octet-stream":
            raise ReceiverError(415, "file_required")
        added = await admin_.add_upload(
            request.content.iter_chunked(_COPY_CHUNK), actor=_actor(request)
        )
        return answer(added, 201 if added["status"] == "accepted" else 200)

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
            request,
            frozenset({"note", "review_status", "map_excluded", "upload_id", "source_row"}),
            _MAX_NOTE_BODY_BYTES,
        )
        return answer(
            await admin_.annotate(request.match_info["observation_id"], body, actor=_actor(request))
        )

    async def findings(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.findings(request.rel_url.query))

    async def finding(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.finding(request.match_info["key"]))

    async def decide(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"status", "note"}), _MAX_NOTE_BODY_BYTES)
        return answer(await admin_.decide(request.match_info["key"], body, actor=_actor(request)))

    async def detection(admin_: ReceiverAdmin, _request: web.Request) -> web.Response:
        return answer(await admin_.detection())

    async def devices(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.devices(request.rel_url.query))

    async def device(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.device(request.rel_url.query))

    async def sessions(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.sessions(request.rel_url.query))

    async def audit(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.audit(request.rel_url.query))

    async def map_summary(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.map_summary(request.rel_url.query))

    async def map_view(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.map_view(request.rel_url.query))

    async def map_tracks(admin_: ReceiverAdmin, request: web.Request) -> web.Response:
        return answer(await admin_.map_tracks(request.rel_url.query))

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
        web.get("/api/data/live", guarded(live)),
        web.get("/api/data/health", guarded(health)),
        web.post("/api/data/reindex", guarded(reindex)),
        web.get("/api/data/rebuild", guarded(rebuilt)),
        web.post("/api/data/rebuild", guarded(rebuild)),
        web.get("/api/data/uploads", guarded(uploads)),
        web.post("/api/data/uploads", guarded(add_upload)),
        web.get("/api/data/uploads/{upload_id}", guarded(upload)),
        web.post("/api/data/uploads/{upload_id}/original", guarded(original)),
        web.delete("/api/data/uploads/{upload_id}", guarded(delete_upload)),
        web.get("/api/data/observations", guarded(observations)),
        web.get("/api/data/observations/{observation_id}", guarded(observation)),
        web.patch("/api/data/observations/{observation_id}", guarded(annotate)),
        web.get("/api/data/findings", guarded(findings)),
        web.get("/api/data/findings/{key}", guarded(finding)),
        web.patch("/api/data/findings/{key}", guarded(decide)),
        web.get("/api/data/detection", guarded(detection)),
        web.get("/api/data/devices", guarded(devices)),
        web.get("/api/data/devices/profile", guarded(device)),
        web.get("/api/data/sessions", guarded(sessions)),
        web.get("/api/data/audit", guarded(audit)),
        web.get("/api/data/map/summary", guarded(map_summary)),
        web.get("/api/data/map/view", guarded(map_view)),
        web.get("/api/data/map/tracks", guarded(map_tracks)),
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


CAPTURE_FILENAME = "cookie-jar-capture.txt"

_CAPTURE_STATUS = {
    "already_running": 409,
    "not_ready": 409,
    "nothing_selected": 400,
    "bad_selection": 400,
}


def _capture_routes(
    capture: CaptureService | None, ha: HaDevices | None, rota: ScanRota
) -> list[web.RouteDef]:
    """Record a short window of a Biscuit's lines, review it, download a choice.

    The service holds redacted lines only (ADR-0027), so no answer here can
    carry a raw one. Every change is logged with who made it, never with
    content; the integration's audit log has its side.
    """

    def answer(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    def record(request: web.Request, event: str) -> None:
        # An id has no line break in it. CodeQL cannot see that, and does see this.
        who = (audit.user_id(_actor(request)) or "unknown").replace("\r", "").replace("\n", "")
        log.info("capture %s by user %s", event, who)

    def guarded(
        action: Callable[[CaptureService, web.Request], Awaitable[web.Response]],
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def handler(request: web.Request) -> web.StreamResponse:
            if (refused := _not_admin(request)) is not None:
                return refused
            if capture is None:
                return answer({"error": "capture_disabled"}, 404)
            try:
                return await action(capture, request)
            except CaptureError as err:
                return answer({"error": err.code}, _CAPTURE_STATUS[err.code])
            except ReceiverError as err:  # a request body that was not understood
                return answer({"error": err.code}, err.status)
            except HaDevicesError as err:
                return answer({"error": err.code}, _HA_STATUS.get(err.code, 502))

        return handler

    async def overview(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        if capture is None:
            return answer({"enabled": False})
        return answer({"enabled": True, "max_seconds": MAX_SECONDS, **capture.status()})

    async def start(service: CaptureService, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"device_id", "seconds", "scan"}))
        device_id, seconds = body.get("device_id"), body.get("seconds")
        scan = body.get("scan", "")
        if ha is None:
            return answer({"error": "ha_not_enabled"}, 404)
        if not isinstance(device_id, str) or type(seconds) is not int or not isinstance(scan, str):
            return answer({"error": "bad_request"}, 400)
        if scan and scan not in SCANS:
            return answer({"error": "bad_request"}, 400)
        target = _through_ha(device_id)
        source = BiscuitCapture(
            ha,
            device_id,
            scan=scan,
            user=audit.user_id(_actor(request)),
            objection=rota.objection(target),
        )
        if scan:
            async with rota.handover(target):
                await service.start(source, seconds=seconds)
            source.stop_scan = rota.stopper(target, source.stop_scan)
        else:  # only listens to what the Biscuit is doing already
            await service.start(source, seconds=seconds)
        record(request, "started")
        return answer(service.status(), 201)

    async def stop(service: CaptureService, request: web.Request) -> web.Response:
        await service.stop()
        record(request, "stopped")
        return answer(service.status())

    async def clear(service: CaptureService, request: web.Request) -> web.Response:
        service.clear()
        record(request, "discarded")
        return answer(service.status())

    async def lines(service: CaptureService, _request: web.Request) -> web.Response:
        return answer(
            {
                "lines": [
                    {
                        "ms": item.ms,
                        "dir": item.direction,
                        "text": item.line.text,
                        "reasons": item.line.reasons,
                    }
                    for item in service.review()
                ]
            }
        )

    async def download(service: CaptureService, request: web.Request) -> web.Response:
        body = await _json_object(request, frozenset({"include"}), _MAX_SELECTION_BODY_BYTES)
        include = body.get("include")
        if not isinstance(include, list) or len(include) > MAX_LINES:
            return answer({"error": "bad_selection"}, 400)
        if any(type(index) is not int for index in include):
            return answer({"error": "bad_selection"}, 400)
        chosen = set(include)
        data = service.download(chosen)
        record(request, f"downloaded ({len(chosen)} redacted lines)")
        return web.Response(
            body=data,
            content_type="application/octet-stream",
            headers={
                "Content-Security-Policy": _DOWNLOAD_CSP,
                "Content-Disposition": f'attachment; filename="{CAPTURE_FILENAME}"',
                "Cache-Control": "no-store",
            },
        )

    return [
        web.get("/api/capture", overview),
        web.post("/api/capture/start", guarded(start)),
        web.post("/api/capture/stop", guarded(stop)),
        web.post("/api/capture/clear", guarded(clear)),
        web.get("/api/capture/lines", guarded(lines)),
        web.post("/api/capture/download", guarded(download)),
    ]


def _connection_view(connection: dict[str, Any]) -> dict[str, object]:
    """The broker connection as the operator may see it: profile, tier, account kind."""
    return {
        "profile": str(connection.get("profile", "")),
        "tier": str(connection.get("tier", "")),
        "shared_account": connection.get("shared_account") is True,
    }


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
    }


# Not one of the runner's: it is about a request, and shown to whoever made it.
_ROLE_UNKNOWN_FINDING: dict[str, object] = {
    "code": "HOST-02",
    "problem": "Home Assistant's Supervisor does not say whether you are an administrator, "
    "and the pages with data and controls are for administrators",
    "fix": f"Update the Supervisor to {SUPERVISOR_WITH_GROUPS} or later, then load this page again",
    "rechecked": True,
}


def _overview_snapshot(runner: Runner) -> dict[str, Any]:
    """Read-only, presentation-shaped projection of the runner state.

    Deliberately a narrow allow-list of fields rather than the full snapshot, so
    the UI surface cannot grow to leak internal state by accident.
    """
    state = runner.state_snapshot()
    counts = state.get("counts", {}) or {}
    connection = state.get("connection") or {}
    return {
        "name": state.get("name"),
        "version": __version__,
        "transport": state.get("transport"),
        "connected": state.get("connected"),
        "link": _link(state)["state"],
        "scan_state": state.get("scan_state"),
        # Weaker sightings are dropped before they are counted, so the counts
        # mean little without it. It can be changed over MQTT.
        "min_rssi": state.get("min_rssi"),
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
        "connection": _connection_view(connection),
        "attacks_enabled": bool(state.get("attacks_enabled")),
        "counts": {
            "bt": counts.get("bt", 0),
            "ap": counts.get("ap", 0),
            "sta": counts.get("sta", 0),
        },
    }


def _changes_document(changelog: Changelog) -> dict[str, object]:
    """The release notes, with the release this app is running marked."""
    releases = changelog.releases()
    return {
        "version": __version__,
        "available": releases is not None,
        "releases": [
            {**release, "installed": release["version"] == __version__}
            for release in releases or ()
        ],
    }


def build_shell_app(
    runner: Runner,
    receiver_admin: ReceiverAdmin | None = None,
    ha_devices: HaDevices | None = None,
    *,
    map_settings: MapSettings | None = None,
    changelog: Changelog | None = None,
    capture: CaptureService | None = None,
    ha_setup: HaSetup | None = None,
    names_groups: Callable[[], Awaitable[bool]] | None = None,
    access: Access | None = None,
    boards: BoardService | None = None,
    radio: Radio | None = None,
    debug: DebugLog | None = None,
    recorder: Recorder | None = None,
) -> web.Application:
    """Build the unified-UI sub-app with its own security middleware.

    Mount under the parent app, e.g.::

        parent.add_subapp("/app/", build_shell_app(runner))

    ``receiver_admin`` is the client for the wardrive receiver's admin socket,
    or ``None`` where no receiver runs beside the bridge. ``ha_devices`` is the
    client for the Biscuits Home Assistant reaches, or ``None`` outside a
    Supervisor (ADR-0016). ``map_settings`` names the map's tile server, if
    the operator configured one; its origin is the only one added to the
    policy's ``img-src``. ``changelog`` is the release notes source; by
    default the copy staged into the image (ADR-0017). ``capture`` records a
    Biscuit's lines, or is ``None`` where the operator has not turned that on.
    ``ha_setup`` knows what is left to do in Home Assistant (ADR-0034).
    ``names_groups`` says whether the Supervisor names a user's groups
    (``supervisor.GroupsFromSupervisor``); without it nobody who comes through
    ingress is an administrator. ``access`` is how the app reaches the Supervisor.
    ``boards`` are the boards other than a Biscuit, or ``None`` where there is no
    place to keep their list (ADR-0070). ``radio`` is the way to the software radio
    beside the bridge, or ``None`` where there is none to be had (ADR-0060).
    ``debug`` is the debug log with its switch (ADR-0084). ``recorder`` keeps what the
    app's own devices hear, or is ``None`` where there is no receiver (ADR-0093).
    """
    settings = map_settings or MapSettings()
    notes = changelog if changelog is not None else Changelog()
    rota = ScanRota()
    tile_origin = settings.tiles.origin if settings.tiles is not None else None
    app = web.Application(
        middlewares=[
            security_middleware(tile_origin),
            same_origin_writes,
            _tell_the_role(names_groups),
            _revalidate_assets,
        ]
    )

    async def index(_req: web.Request) -> web.StreamResponse:
        return web.FileResponse(
            _STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-cache"},
        )

    async def overview(request: web.Request) -> web.StreamResponse:
        about = {"radio": "none" if radio is None else radio.state}
        shown = _overview_snapshot(runner) | about
        without_a_way = any(found["code"] == CUT_OFF for found in shown["setup"])
        if request[_ROLE_REFUSAL] == ROLE_UNKNOWN and not without_a_way:
            # Every other view is closed to this person, so the reason stands here. An app
            # that cannot reach the Supervisor at all says so already, and what to do.
            shown["setup"] = [_ROLE_UNKNOWN_FINDING, *shown["setup"]]
        return web.json_response(shown)

    async def changes(_req: web.Request) -> web.StreamResponse:
        return web.json_response(_changes_document(notes), headers={"Cache-Control": "no-cache"})

    async def map_config(request: web.Request) -> web.StreamResponse:
        if (refused := _not_admin(request)) is not None:
            return refused
        return web.json_response(_map_config(settings), headers={"Cache-Control": "no-store"})

    app.add_routes(
        [
            web.get("/", index),
            web.get("/api/overview", overview),
            web.get("/api/changes", changes),
            web.get("/api/data/map/config", map_config),
            *_receiver_routes(
                receiver_admin,
                lambda: _connection_view(runner.state_snapshot().get("connection") or {}),
                access,
                ReceiverSwitch(access) if access is not None else None,
            ),
            *_control_routes(runner, ha_devices, ha_setup, rota, boards),
            *BoardRoutes(boards, not_admin=_not_admin, json_object=_json_object).routes(),
            *_data_routes(receiver_admin),
            *_capture_routes(capture, ha_devices, rota),
            *debug_routes.routes(
                debug,
                lambda *about: runner.note(*about),
                not_admin=_not_admin,
                json_object=_json_object,
                download_policy=_DOWNLOAD_CSP,
            ),
            *keeping.routes(
                recorder,
                lambda *about: runner.note(*about),
                not_admin=_not_admin,
                json_object=_json_object,
            ),
            *([] if radio is None else radio.routes(_not_admin)),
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

    async def end_turns(_app: web.Application) -> None:
        await rota.aclose()

    app.on_cleanup.append(end_turns)
    if radio is not None:
        app.on_shutdown.append(radio.shut)
        app.on_cleanup.append(radio.close)
    return app
