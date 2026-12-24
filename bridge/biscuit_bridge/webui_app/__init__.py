"""Unified add-on admin UI (ingress-served): the app's one interface.

Mounted by ``webui.py`` as an aiohttp **sub-application** under ``/app/``,
which ``/`` redirects to. It carries its own strict Content-Security-Policy and
security headers, its own guard on state-changing requests and its own
administrator checks, so it is safe wherever it is mounted. See
``docs/unified-ui.md``.

Public surface:
    build_shell_app(runner, receiver_admin=None, ha_devices=None, ...) -> aiohttp.web.Application
        The sub-app: the shell, its static assets and its API. Attach it with
        ``parent.add_subapp("/app/", build_shell_app(runner))``.
    security_middleware(tile_origin=None)
        The middleware that sets the security headers. The listener installs
        it too, so that what it answers itself (the redirect from ``/``, a
        404) carries them.
    same_origin_writes
        The middleware that refuses a state-changing request a cross-site page
        could have sent.
"""

from __future__ import annotations

from .server import build_shell_app, same_origin_writes, security_headers, security_middleware

__all__ = ["build_shell_app", "same_origin_writes", "security_headers", "security_middleware"]
