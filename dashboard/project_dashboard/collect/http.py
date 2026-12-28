"""The one way out to the network: HTTPS to three named hosts, cached and bounded.

* **Hosts.** ``HOSTS`` is the whole list. A redirect is not followed, so an answer
  cannot send a request, or the credential on it, anywhere else.
* **Credential.** Added to requests for GitHub only, here, and kept out of every
  message: an error carries a status and a host, never a header or a body.
* **Rate limits.** GitHub's answer is taken at its word. A short wait is waited
  out; a long one ends the collection from that host until the limit resets.
* **Cache.** Answers are revalidated with their ETag, which costs nothing against
  GitHub's limit. When a source cannot be reached the last answer is used, and is
  marked as cached with the time it was read.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlencode, urlsplit

import aiohttp

from .. import clock

LOG = logging.getLogger("project_dashboard.http")

GITHUB = "api.github.com"
PYPI = "pypi.org"
OSV = "api.osv.dev"
HOSTS = frozenset({GITHUB, PYPI, OSV})

MAX_BODY = 20 * 1024 * 1024
MAX_PAGES = 20
ATTEMPTS = 3
SHORT_WAIT = 30.0
CACHE_DAYS = 30

ErrorKind = Literal["unauthorised", "forbidden", "not_found", "rate_limited", "unavailable"]


class SourceError(Exception):
    """A source that did not answer the question. ``detail`` is safe to show."""

    def __init__(self, kind: ErrorKind, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True)
class RawReply:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class Reply:
    data: Any
    retrieved_at: str
    freshness: Literal["live", "cached"]
    next_url: str = ""


class Transport(Protocol):
    async def send(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> RawReply: ...


class AiohttpTransport:
    """The real one. Honours the system's proxy settings and certificate store."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def send(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> RawReply:
        timeout = aiohttp.ClientTimeout(total=45, connect=10)
        async with self._session.request(
            method, url, headers=headers, data=body, allow_redirects=False, timeout=timeout
        ) as answer:
            content = bytearray()
            async for chunk in answer.content.iter_chunked(65536):
                content += chunk
                if len(content) > MAX_BODY:
                    raise SourceError("unavailable", f"{urlsplit(url).hostname}: answer too large")
            lowered = {k.lower(): v for k, v in answer.headers.items()}
            return RawReply(answer.status, lowered, bytes(content))


Authorise = Callable[[], Awaitable[str]]


async def anonymous() -> str:
    return ""


class Fetcher:
    def __init__(
        self,
        transport: Transport,
        cache_dir: Path,
        authorise: Authorise = anonymous,
        *,
        now: Callable[[], datetime] = clock.now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._transport = transport
        self._cache = cache_dir
        self._authorise = authorise
        self._now = now
        self._sleep = sleep
        self._gate = asyncio.Semaphore(6)
        self._closed_until: dict[str, float] = {}

    # --- What collectors use --------------------------------------------------

    async def github(self, path: str, **query: str | int) -> Reply:
        url = f"https://{GITHUB}/{path.lstrip('/')}"
        joint = "&" if "?" in path else "?"
        return await self.request("GET", url + (joint + urlencode(query) if query else ""))

    async def github_pages(
        self, path: str, *, key: str = "", limit: int = 1000, **query: str | int
    ) -> Reply:
        """Every page of a list, up to ``limit`` entries. The oldest page dates it."""
        rows: list[Any] = []
        reply = await self.github(path, per_page=100, **query)
        oldest, freshness = reply.retrieved_at, reply.freshness
        for _ in range(MAX_PAGES):
            page = reply.data.get(key) if key and isinstance(reply.data, dict) else reply.data
            if not isinstance(page, list):
                raise SourceError("unavailable", f"{GITHUB}: not the list that was asked for")
            rows.extend(page)
            if not reply.next_url or len(rows) >= limit:
                break
            reply = await self.request("GET", reply.next_url)
            oldest = min(oldest, reply.retrieved_at)
            freshness = "cached" if reply.freshness == "cached" else freshness
        return Reply(rows[:limit], oldest, freshness)

    async def request(self, method: str, url: str, body: Any = None) -> Reply:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or host not in HOSTS or parts.port or parts.username:
            raise SourceError("forbidden", "address outside the list of permitted hosts")
        payload = None if body is None else json.dumps(body, sort_keys=True).encode()
        slot = self._cache / (
            hashlib.sha256(b"\0".join([method.encode(), url.encode(), payload or b""])).hexdigest()
            + ".json"
        )
        kept = self._read_cache(slot)
        try:
            async with self._gate:
                return await self._fetch(method, url, host, payload, slot, kept)
        except SourceError as error:
            # Refused or gone is an answer: yesterday's data must not cover it up.
            if kept and error.kind in {"unavailable", "rate_limited"}:
                LOG.warning("%s: using the last answer (%s)", host, error.detail)
                return Reply(kept["data"], kept["retrieved_at"], "cached", kept.get("next", ""))
            raise

    # --- How ------------------------------------------------------------------

    async def _fetch(
        self,
        method: str,
        url: str,
        host: str,
        payload: bytes | None,
        slot: Path,
        kept: dict[str, Any] | None,
    ) -> Reply:
        problem = SourceError("unavailable", f"{host}: no answer")
        # Alerts about leaked secrets never reach the disk, not even redacted.
        keep = "/secret-scanning/" not in url
        for attempt in range(ATTEMPTS):
            if self._closed_until.get(host, 0) > self._now().timestamp():
                raise SourceError("rate_limited", f"{host}: rate limit reached")
            headers = await self._headers(host, payload, kept)
            try:
                raw = await self._transport.send(method, url, headers, payload)
            except (aiohttp.ClientError, TimeoutError, OSError) as error:
                problem = SourceError("unavailable", f"{host}: no answer ({type(error).__name__})")
                await self._sleep(2**attempt)
                continue
            if raw.status == 304 and kept:
                return self._keep(
                    slot, kept["data"], kept.get("etag", ""), kept.get("next", ""), True
                )
            if raw.status == 200:
                try:
                    data = json.loads(raw.body)
                except (ValueError, RecursionError) as error:
                    raise SourceError("unavailable", f"{host}: answer is not JSON") from error
                following = _next(raw.headers)
                return self._keep(slot, data, raw.headers.get("etag", ""), following, keep)
            wait = self._limit_wait(raw)
            if wait is not None:
                if wait <= SHORT_WAIT:
                    problem = SourceError("rate_limited", f"{host}: rate limit reached")
                    await self._sleep(wait)
                    continue
                self._closed_until[host] = self._now().timestamp() + wait
                raise SourceError("rate_limited", f"{host}: rate limit reached")
            if raw.status in {500, 502, 503, 504}:
                problem = SourceError("unavailable", f"{host}: HTTP {raw.status}")
                await self._sleep(2**attempt)
                continue
            kinds: dict[int, ErrorKind] = {401: "unauthorised", 403: "forbidden", 404: "not_found"}
            raise SourceError(kinds.get(raw.status, "unavailable"), f"{host}: HTTP {raw.status}")
        raise problem

    async def _headers(
        self, host: str, payload: bytes | None, kept: dict[str, Any] | None
    ) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "cookie-jar-project-dashboard"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if kept and kept.get("etag"):
            headers["If-None-Match"] = kept["etag"]
        if host == GITHUB:
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            token = await self._authorise()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def _limit_wait(self, raw: RawReply) -> float | None:
        """Seconds to wait, when the answer is about a rate limit."""
        if raw.status not in {403, 429}:
            return None
        after = raw.headers.get("retry-after", "")
        if after.isdigit():
            return float(after)
        reset = raw.headers.get("x-ratelimit-reset", "")
        if raw.headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
            return max(1.0, float(reset) - self._now().timestamp())
        return 60.0 if raw.status == 429 else None

    def _read_cache(self, slot: Path) -> dict[str, Any] | None:
        try:
            kept = json.loads(slot.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        good = (
            isinstance(kept, dict) and "data" in kept and isinstance(kept.get("retrieved_at"), str)
        )
        return kept if good else None

    def _keep(self, slot: Path, data: Any, etag: str, following: str, keep: bool) -> Reply:
        at = clock.stamp(self._now())
        if not keep:
            return Reply(data, at, "live", following)
        record = {"retrieved_at": at, "etag": etag, "next": following, "data": data}
        try:
            write_private(slot, json.dumps(record).encode())
        except OSError as error:
            LOG.warning("answer not cached: %s", error.strerror)
        return Reply(data, at, "live", following)

    def prune(self) -> None:
        """Forget answers that nothing has asked for in ``CACHE_DAYS``."""
        limit = time.time() - CACHE_DAYS * 86400
        for slot in self._cache.glob("*.json"):
            try:
                if slot.stat().st_mtime < limit:
                    slot.unlink()
            except OSError:
                continue


def _next(headers: dict[str, str]) -> str:
    found = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("link", ""))
    return found.group(1) if found else ""


def write_private(path: Path, content: bytes) -> None:
    """Replace a file in one step, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = path.with_name(f".{path.name}.{os.getpid()}")
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(content)
    part.replace(path)
