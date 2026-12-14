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
* **No feature logic here yet.** Stage 1 ships the shell and a single read-only
  overview snapshot. Control and data views arrive in later stages behind
  ``control/*`` and ``data/*``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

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


def _overview_snapshot(runner: Runner) -> dict[str, object]:
    """Read-only, presentation-shaped projection of the runner state.

    Deliberately a narrow allow-list of fields rather than the full snapshot, so
    the UI surface cannot grow to leak internal state by accident.
    """
    state = runner.state_snapshot()
    counts = state.get("counts", {}) or {}
    return {
        "name": state.get("name"),
        "transport": state.get("transport"),
        "connected": state.get("connected"),
        "scan_state": state.get("scan_state"),
        "mqtt_connected": bool(state.get("mqtt_connected")),
        "attacks_enabled": bool(state.get("attacks_enabled")),
        "counts": {
            "bt": counts.get("bt", 0),
            "ap": counts.get("ap", 0),
            "sta": counts.get("sta", 0),
        },
    }


def build_shell_app(runner: Runner) -> web.Application:
    """Build the unified-UI sub-app with its own security middleware.

    Mount under the parent app, e.g.::

        parent.add_subapp("/app/", build_shell_app(runner))
    """
    app = web.Application(middlewares=[_security_headers])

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
