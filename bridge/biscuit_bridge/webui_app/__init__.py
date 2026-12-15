"""Unified add-on admin UI (ingress-served).

This package is the staged replacement for the single-page ``webui.py`` view.
It is mounted as an aiohttp **sub-application** under ``/app/`` so its strict
Content-Security-Policy and security headers apply *only* to the unified shell
and never to the legacy index (which still relies on inline script/style and is
retired in a later stage). See ``docs/unified-ui.md``.

Public surface:
    build_shell_app(runner, receiver_admin=None) -> aiohttp.web.Application
        An isolated sub-app with its own security middleware, static assets and
        a minimal read-only ``api/overview`` endpoint. Attach it with
        ``parent.add_subapp("/app/", build_shell_app(runner))``.
    same_origin_writes
        The middleware that refuses a state-changing request a cross-site page
        could have sent. The legacy app installs it for its command route.
"""

from __future__ import annotations

from .server import build_shell_app, same_origin_writes

__all__ = ["build_shell_app", "same_origin_writes"]
