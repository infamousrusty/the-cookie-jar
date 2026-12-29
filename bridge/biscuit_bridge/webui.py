"""The web interface's listener: who may connect, and where ``/`` leads.

The interface itself is the unified admin UI in ``webui_app``: one aiohttp
sub-application, mounted under ``/app/``, with its own strict
Content-Security-Policy, its own write guard and its own administrator checks.
This module owns the listener around it:

* **Who may connect.** There is no login here: Home Assistant ingress
  authenticates the user. So the listener refuses any peer that is not on
  ``webui.allowed_peers`` (the ingress gateway, in the add-on) before a request
  reaches any handler; see ``access.py``.
* **Where ``/`` leads.** The address Home Assistant opens for the app, and a
  bare ``host:port`` on a standalone bridge, is ``/``. It answers with a
  redirect to ``app/`` so that the one interface is what opens. The redirect is
  *relative*: under ingress the app is reached below a path prefix it is never
  told (``/api/hassio_ingress/<token>/``), and a browser resolves a relative
  ``Location`` against the address it asked for, so the same answer is right
  with and without that prefix.
* **The same response headers.** The interface's security headers are also put
  on what this top-level application answers itself: the redirect, a 404, a
  fault. Only two answers go without: the refusal of a peer that may not
  connect (above), and what the web server says to a request it cannot parse.

There is no other page and no other API on this listener. The single-page
view that used to be served at ``/``, with its ``api/state``, ``api/catalogue``
and ``api/command`` routes, is gone: everything it did is in the interface
(Overview, Devices), behind the stricter checks listed above.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiohttp import web

from . import webui_app
from .access import IpNetwork, check_listener, peer_address, peer_allowed
from .stream import MinInterval

if TYPE_CHECKING:  # pragma: no cover - typing only
    from aiohttp.typedefs import Middleware

    from .boards import BoardService
    from .capture import CaptureService
    from .debug_log import DebugLog
    from .ha_devices import HaDevices
    from .ha_setup import HaSetup
    from .map_tiles import MapSettings
    from .receiver_admin import ReceiverAdmin
    from .recorder import Recorder
    from .supervisor import Access
    from .webui_app.radio import Radio

log = logging.getLogger("biscuit_bridge.webui")

# Where the interface is mounted, and so where ``/`` sends a browser. Relative
# on purpose (see the module docstring); the sub-app is mounted at the same
# name with a leading slash.
INTERFACE_PATH = "app/"


# A refused peer can retry as fast as it likes; the log line cannot.
_REFUSAL_LOG_INTERVAL_SECONDS = 60.0

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _peer(request: web.Request) -> str | None:
    return peer_address(request.transport)


def _peer_guard(allowed: tuple[IpNetwork, ...]) -> Middleware:
    """Middleware: answer 403 to any peer that is not on the allow-list.

    Installed on the top-level app, so it runs before every handler, the
    unified UI sub-app and its static files included.
    """
    gate = MinInterval(_REFUSAL_LOG_INTERVAL_SECONDS)

    @web.middleware
    async def guard(request: web.Request, handler: _Handler) -> web.StreamResponse:
        peer = _peer(request)
        if peer_allowed(peer, allowed):
            return await handler(request)
        refused_since = gate.suppressed
        if gate.allow(time.monotonic()):
            gate.suppressed = 0
            log.warning(
                "refused a web UI request from %s: not in webui.allowed_peers "
                "(%d more refused since the last report)",
                peer or "an unknown peer",
                refused_since,
            )
        # Nothing about the UI is disclosed to a peer that may not use it.
        raise web.HTTPForbidden(text="Forbidden\n")

    return guard


def build_app(
    runner,
    allowed_peers: tuple[IpNetwork, ...] = (),
    receiver_admin: ReceiverAdmin | None = None,
    ha_devices: HaDevices | None = None,
    *,
    map_settings: MapSettings | None = None,
    capture: CaptureService | None = None,
    ha_setup: HaSetup | None = None,
    names_groups: Callable[[], Awaitable[bool]] | None = None,
    access: Access | None = None,
    boards: BoardService | None = None,
    radio: Radio | None = None,
    debug: DebugLog | None = None,
    recorder: Recorder | None = None,
) -> web.Application:
    # Order matters: a peer that may not use the interface learns nothing from
    # it, not even its response headers. Everyone else gets the interface's
    # security headers on whatever this application answers by itself; the
    # sub-app sets its own (with the map's tile origin, if one is configured)
    # and these never replace them.
    app = web.Application(middlewares=[_peer_guard(allowed_peers), webui_app.security_middleware()])

    async def to_interface(_request: web.Request) -> web.StreamResponse:
        # Temporary and never stored: where the interface lives is this
        # version's choice, not something a browser should remember.
        raise web.HTTPFound(INTERFACE_PATH, headers={"Cache-Control": "no-store"})

    # "/" and the interface's address without its closing slash. Relative to
    # either, ``app/`` names the interface ("…/app" resolves it to "…/app/"),
    # which matters because the shell's own addresses are relative. Added
    # before the sub-app, which would otherwise answer "…/app" with a 404.
    app.add_routes(
        [web.get("/", to_interface), web.get("/" + INTERFACE_PATH.rstrip("/"), to_interface)]
    )
    app.add_subapp(
        "/" + INTERFACE_PATH,
        webui_app.build_shell_app(
            runner,
            receiver_admin,
            ha_devices,
            map_settings=map_settings,
            capture=capture,
            ha_setup=ha_setup,
            names_groups=names_groups,
            access=access,
            boards=boards,
            radio=radio,
            debug=debug,
            recorder=recorder,
        ),
    )
    return app


async def start(
    runner,
    host: str,
    port: int,
    allowed_peers: tuple[IpNetwork, ...] = (),
    receiver_admin: ReceiverAdmin | None = None,
    ha_devices: HaDevices | None = None,
    *,
    map_settings: MapSettings | None = None,
    capture: CaptureService | None = None,
    ha_setup: HaSetup | None = None,
    names_groups: Callable[[], Awaitable[bool]] | None = None,
    access: Access | None = None,
    boards: BoardService | None = None,
    radio: Radio | None = None,
    debug: DebugLog | None = None,
    recorder: Recorder | None = None,
) -> web.AppRunner:
    # The configuration loader has checked this already; a listener is too
    # easy to start from other code to rely on that alone.
    check_listener(host, allowed_peers)
    app = build_app(
        runner,
        allowed_peers,
        receiver_admin,
        ha_devices,
        map_settings=map_settings,
        capture=capture,
        ha_setup=ha_setup,
        names_groups=names_groups,
        access=access,
        boards=boards,
        radio=radio,
        debug=debug,
        recorder=recorder,
    )
    # No per-request access log. Every legitimate request comes from the one
    # gateway address, so the log would identify nobody, and it would let a
    # refused peer write a line per request, which the guard's own report is
    # rate-limited to avoid.
    aiorunner = web.AppRunner(app, access_log=None)
    await aiorunner.setup()
    site = web.TCPSite(aiorunner, host, port)
    await site.start()
    log.info(
        "web UI on %s:%s (%s)",
        host,
        port,
        "peers allowed: " + ", ".join(str(network) for network in allowed_peers)
        if allowed_peers
        else "loopback only",
    )
    return aiorunner
