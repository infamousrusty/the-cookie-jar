"""Unified add-on admin UI (ingress-served).

This package is the staged replacement for the single-page ``webui.py`` view.
It is mounted as an aiohttp **sub-application** under ``/app/`` so its strict
Content-Security-Policy and security headers apply *only* to the unified shell
and never to the legacy index (which still relies on inline script/style and is
retired in a later stage). See ``docs/unified-ui.md``.

Public surface:
    build_shell_app(runner) -> aiohttp.web.Application
        An isolated sub-app with its own security middleware, static assets and
        a minimal read-only ``api/overview`` endpoint. Attach it with
        ``parent.add_subapp("/app/", build_shell_app(runner))``.
"""

from __future__ import annotations

from .server import build_shell_app

__all__ = ["build_shell_app"]
