"""The read-only server: the interface, the snapshot, and one button that reads again.

* It listens on loopback unless the settings give a password and say that HTTPS is in
  front of it (``settings.load_settings`` refuses anything else).
* Every request must name a host it is meant for. Without that, a page on another site
  could point its own name at this address and read the answers (DNS rebinding).
* Nothing here changes anything at GitHub, and there is no route that could. The one
  POST starts a collection. It needs a header that another site's page cannot send, and
  works once a minute.
* Errors answer with a code. What went wrong is in the log.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import gzip
import hashlib
import hmac
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

from aiohttp import web

from . import build, sbom
from .model import Snapshot
from .settings import PACKAGE_DIR, Project, Settings, read_secret

LOG = logging.getLogger("project_dashboard.server")

STATIC = PACKAGE_DIR / "static"
REFRESH_HEADER = "X-Dashboard-Refresh"
REFRESH_PAUSE = 60.0
TRIES, TRIES_WINDOW = 10, 300.0

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
TYPES = {".css": "text/css", ".html": "text/html", ".js": "text/javascript"}

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
Collector = Callable[[], Awaitable[Snapshot]]


def _error(status: int, code: str) -> web.Response:
    return web.json_response({"error": code}, status=status)


class Dashboard:
    def __init__(
        self, settings: Settings, collector: Collector, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._settings = settings
        self._collect = collector
        self._clock = clock
        self._busy = asyncio.Lock()
        self._last_start = float("-inf")
        self._content = b""
        self._packed = b""
        self._tag = ""
        self._bill = b""
        self.last_error = ""
        self._failures: dict[str, list[float]] = {}
        self._password = (
            read_secret(settings.server.password_file, "server.password_file")
            if settings.server.password_file
            else ""
        )
        kept = build.load(settings.state_dir)
        if kept:
            self._set(kept)

    # --- Data -----------------------------------------------------------------------

    def _set(self, content: bytes) -> None:
        self._content = content
        self._packed = gzip.compress(content, 6, mtime=0)
        self._tag = f'"{hashlib.sha256(content).hexdigest()[:32]}"'

    async def refresh(self) -> bool:
        """Collect once. A failure keeps the snapshot that is there, and says so."""
        if self._busy.locked():
            return False
        async with self._busy:
            self._last_start = self._clock()
            try:
                snapshot = await self._collect()
                self._set(build.save(snapshot, self._settings.state_dir))
                self._bill = json.dumps(sbom.build(snapshot), indent=2).encode()
                self.last_error = ""
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("collection failed")
                self.last_error = "collection_failed"
            return True

    async def keep_fresh(self, app: web.Application) -> AsyncIterator[None]:
        async def loop() -> None:
            while True:
                await self.refresh()
                await asyncio.sleep(self._settings.server.refresh_minutes * 60)

        task = asyncio.create_task(loop())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    # --- Who may ask ------------------------------------------------------------------

    def _host_known(self, request: web.Request) -> bool:
        name = request.host.rsplit(":", 1)[0] if not request.host.endswith("]") else request.host
        if name in self._settings.server.allowed_hosts:
            return True
        return self._settings.server.loopback and name in {"localhost", "127.0.0.1", "[::1]"}

    def _locked_out(self, peer: str) -> bool:
        since = self._clock() - TRIES_WINDOW
        recent = [t for t in self._failures.get(peer, []) if t > since]
        if recent:
            self._failures[peer] = recent
        else:
            self._failures.pop(peer, None)
        return len(recent) >= TRIES

    def _signed_in(self, request: web.Request) -> bool:
        kind, _, value = request.headers.get("Authorization", "").partition(" ")
        if kind.lower() != "basic":
            return False
        try:
            given = base64.b64decode(value, validate=True).partition(b":")[2]
        except (binascii.Error, ValueError):
            return False
        return hmac.compare_digest(given, self._password.encode())

    @web.middleware
    async def guard(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        try:
            answer = await self._answer(request, handler)
        except web.HTTPException as error:
            answer = _error(error.status, "not_available")
        except Exception:
            LOG.exception("request failed: %s", request.path)
            answer = _error(500, "internal_error")
        answer.headers.update(HEADERS)
        answer.headers.setdefault("Cache-Control", "no-store")
        return answer

    async def _answer(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        if not self._host_known(request):
            return _error(421, "unknown_host")
        if self._password and request.path != "/healthz":
            # Behind the proxy every peer is the proxy, so this slows all guessing at once.
            peer = request.remote or ""
            if self._locked_out(peer):
                return _error(429, "too_many_attempts")
            if not self._signed_in(request):
                if "Authorization" in request.headers:
                    self._failures.setdefault(peer, []).append(self._clock())
                    LOG.warning("sign-in refused for %s", peer)
                answer = _error(401, "sign_in")
                answer.headers["WWW-Authenticate"] = 'Basic realm="Project dashboard"'
                return answer
        return await handler(request)

    # --- Routes ------------------------------------------------------------------------

    async def index(self, request: web.Request) -> web.StreamResponse:
        return self._file("index.html")

    async def asset(self, request: web.Request) -> web.StreamResponse:
        return self._file(request.match_info["name"])

    def _file(self, name: str) -> web.Response:
        known = {p.name: p for p in STATIC.iterdir() if p.suffix in TYPES}
        if name not in known:
            return _error(404, "not_found")
        path = known[name]
        return web.Response(
            body=path.read_bytes(),
            content_type=TYPES[path.suffix],
            charset="utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    async def snapshot(self, request: web.Request) -> web.StreamResponse:
        if not self._content:
            return _error(503, self.last_error or "not_collected_yet")
        headers = {
            "ETag": self._tag,
            "Cache-Control": "private, no-cache",
            "Vary": "Accept-Encoding",
        }
        if request.headers.get("If-None-Match") == self._tag:
            return web.Response(status=304, headers=headers)
        packed = "gzip" in request.headers.get("Accept-Encoding", "")
        if packed:
            headers["Content-Encoding"] = "gzip"
        return web.Response(
            body=self._packed if packed else self._content,
            content_type="application/json",
            headers=headers,
        )

    async def status(self, request: web.Request) -> web.StreamResponse:
        return web.json_response(
            {
                "collecting": self._busy.locked(),
                "last_error": self.last_error,
                "refresh_minutes": self._settings.server.refresh_minutes,
                "snapshot": self._tag.strip('"'),
            }
        )

    async def start_refresh(self, request: web.Request) -> web.StreamResponse:
        site = request.headers.get("Sec-Fetch-Site", "same-origin")
        if request.headers.get(REFRESH_HEADER) != "1" or site not in {"same-origin", "none"}:
            return _error(403, "refused")
        wait = self._last_start + REFRESH_PAUSE - self._clock()
        if self._busy.locked() or wait > 0:
            answer = _error(429, "already_collecting" if self._busy.locked() else "too_soon")
            answer.headers["Retry-After"] = str(max(1, int(wait)))
            return answer
        request.app[TASKS].add(task := asyncio.create_task(self.refresh()))
        task.add_done_callback(request.app[TASKS].discard)
        return web.json_response({"collecting": True}, status=202)

    async def bill(self, request: web.Request) -> web.StreamResponse:
        if not self._bill:
            return _error(503, "not_collected_yet")
        return web.Response(
            body=self._bill,
            content_type="application/vnd.cyclonedx+json",
            headers={"Content-Disposition": 'attachment; filename="the-cookie-jar.cdx.json"'},
        )

    async def health(self, request: web.Request) -> web.StreamResponse:
        """For a service manager: is it answering, and has it anything to show?"""
        ready = bool(self._content)
        return web.json_response({"ready": ready}, status=200 if ready else 503)


TASKS: web.AppKey[set[asyncio.Task[bool]]] = web.AppKey("tasks", set)


def application(dashboard: Dashboard, *, refreshing: bool = True) -> web.Application:
    app = web.Application(middlewares=[dashboard.guard], client_max_size=1024)
    app[TASKS] = set()
    app.add_routes(
        [
            web.get("/", dashboard.index),
            web.get("/assets/{name}", dashboard.asset),
            web.get("/api/snapshot", dashboard.snapshot),
            web.get("/api/status", dashboard.status),
            web.post("/api/refresh", dashboard.start_refresh),
            web.get("/api/sbom", dashboard.bill),
            web.get("/healthz", dashboard.health),
        ]
    )
    if refreshing:
        app.cleanup_ctx.append(dashboard.keep_fresh)
    return app


def run(repo: Path, project: Project, settings: Settings) -> int:
    dashboard = Dashboard(settings, lambda: build.collect(repo, project, settings))
    LOG.info("listening on http://%s:%d/", settings.server.host, settings.server.port)
    web.run_app(
        application(dashboard),
        host=settings.server.host,
        port=settings.server.port,
        print=None,
        access_log=None,
    )
    return 0
