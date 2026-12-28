"""The server: who may ask, what every answer carries, and that it can only read."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from project_dashboard import server
from project_dashboard.model import Snapshot
from project_dashboard.settings import ServerSettings, Settings

Ask = Callable[[Any, server.Dashboard], Awaitable[None]]


def snapshot() -> Snapshot:
    return Snapshot("2026-12-28T00:00:00Z", "abc", {"repository": "a/b", "name": "x"}, {}, [])


class Collector:
    def __init__(self) -> None:
        self.runs = 0
        self.fails = False
        self.gate: asyncio.Event | None = None

    async def __call__(self) -> Snapshot:
        self.runs += 1
        if self.gate:
            await self.gate.wait()
        if self.fails:
            raise RuntimeError("/etc/secret-path: words that are nobody's business")
        return snapshot()


def with_server(
    folder: Path, ask: Ask, collector: Collector | None = None, *, first: bool = True,
    now: list[float] | None = None, **settings: Any,
) -> None:  # fmt: skip
    async def run() -> None:
        now_ = now or [1000.0]
        board = server.Dashboard(
            Settings(folder, ServerSettings(**settings)), collector or Collector(), lambda: now_[0]
        )
        if first:
            await board.refresh()
        app = server.application(board, refreshing=False)
        async with TestClient(TestServer(app)) as client:
            await ask(client, board)

    asyncio.run(run())


def test_every_answer_has_the_headers(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        for path in (
            "/",
            "/assets/app.js",
            "/api/snapshot",
            "/nowhere",
            "/assets/x.js",
            "/healthz",
        ):
            answer = await client.get(path)
            for name, value in server.HEADERS.items():
                assert answer.headers[name] == value, f"{path}: {name}"
        policy = server.HEADERS["Content-Security-Policy"]
        assert "unsafe" not in policy and "default-src 'none'" in policy

    with_server(tmp_path, ask)


def test_only_the_files_of_the_interface_are_served(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        for path in ("/assets/..%2fserver.py", "/assets/%2e%2e/server.py", "/assets/server.py",
                     "/assets/%2fetc%2fpasswd", "/../project.toml"):  # fmt: skip
            assert (await client.get(path)).status == 404, path
        assert (await client.get("/assets/app.css")).content_type == "text/css"

    with_server(tmp_path, ask)


def test_a_name_that_is_not_its_own_gets_nothing(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        for host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example"):
            answer = await client.get("/api/snapshot", headers={"Host": host})
            assert answer.status == 421
            assert "generated_at" not in await answer.text()
        for host in ("localhost:8765", "127.0.0.1", "[::1]:8765"):
            assert (await client.get("/api/snapshot", headers={"Host": host})).status == 200

    with_server(tmp_path, ask)


def test_a_password_is_needed_and_guessing_is_slowed(tmp_path: Path) -> None:
    secret = tmp_path / "password"
    secret.write_text("correct horse\n")
    now = [1000.0]

    async def ask(client: Any, _: Any) -> None:
        host = {"Host": "dash.example"}
        answer = await client.get("/api/snapshot", headers=host)
        assert answer.status == 401 and "Basic" in answer.headers["WWW-Authenticate"]
        assert (await client.get("/healthz", headers=host)).status == 200
        assert (await client.get("/", headers={"Host": "localhost"})).status == 421

        async def sign_in(password: str) -> int:
            given = base64.b64encode(f"me:{password}".encode()).decode()
            headers = {**host, "Authorization": f"Basic {given}"}
            return int((await client.get("/api/snapshot", headers=headers)).status)

        assert await sign_in("correct horse") == 200
        for _ in range(server.TRIES):
            assert await sign_in("wrong") == 401
        assert await sign_in("correct horse") == 429
        now[0] += server.TRIES_WINDOW + 1
        assert await sign_in("correct horse") == 200
        broken = await client.get("/", headers={**host, "Authorization": "Basic !!!"})
        assert broken.status == 401

    with_server(
        tmp_path / "state", ask, now=now, host="10.0.0.5", password_file=str(secret),
        behind_https_proxy=True, allowed_hosts=("dash.example",),
    )  # fmt: skip


def test_reading_again_needs_the_header_and_a_pause(tmp_path: Path) -> None:
    collector = Collector()
    now = [1000.0]

    async def ask(client: Any, board: server.Dashboard) -> None:
        own = {server.REFRESH_HEADER: "1"}
        assert (await client.post("/api/refresh")).status == 403
        other = await client.post("/api/refresh", headers={**own, "Sec-Fetch-Site": "cross-site"})
        assert other.status == 403
        assert (await client.post("/api/refresh", headers=own)).status == 429
        now[0] += server.REFRESH_PAUSE + 1
        collector.gate = asyncio.Event()
        assert (await client.post("/api/refresh", headers=own)).status == 202
        await asyncio.sleep(0)
        assert (await (await client.get("/api/status")).json())["collecting"] is True
        assert (await client.post("/api/refresh", headers=own)).status == 429
        collector.gate.set()
        while (await (await client.get("/api/status")).json())["collecting"]:
            await asyncio.sleep(0.01)
        assert collector.runs == 2

    with_server(tmp_path, ask, collector, now=now)


def test_nothing_else_can_be_written(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/", "/api/snapshot", "/api/status", "/api/sbom"):
                assert (await client.request(method, path)).status == 405

    with_server(tmp_path, ask)


def test_a_failed_collection_keeps_the_snapshot_and_tells_no_more_than_a_code(
    tmp_path: Path,
) -> None:
    collector = Collector()

    async def ask(client: Any, board: server.Dashboard) -> None:
        collector.fails = True
        await board.refresh()
        assert (await client.get("/api/snapshot")).status == 200
        text = await (await client.get("/api/status")).text()
        assert json.loads(text)["last_error"] == "collection_failed"
        assert "secret-path" not in text and "Traceback" not in text

    with_server(tmp_path, ask, collector)


def test_before_the_first_snapshot_it_says_so(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        answer = await client.get("/api/snapshot")
        assert answer.status == 503 and (await answer.json())["error"] == "not_collected_yet"
        assert (await client.get("/healthz")).status == 503

    with_server(tmp_path, ask, first=False)


def test_a_restart_shows_the_kept_snapshot_at_once(tmp_path: Path) -> None:
    async def nothing(client: Any, _: Any) -> None:
        return None

    async def ask(client: Any, _: Any) -> None:
        assert (await client.get("/api/snapshot")).status == 200

    with_server(tmp_path, nothing)
    with_server(tmp_path, ask, first=False)


def test_an_unchanged_snapshot_is_not_sent_twice(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        first = await client.get("/api/snapshot")
        assert first.headers["Cache-Control"].startswith("private")
        again = await client.get("/api/snapshot", headers={"If-None-Match": first.headers["ETag"]})
        assert again.status == 304
        plain = await client.get("/api/snapshot", headers={"Accept-Encoding": "identity"})
        assert "Content-Encoding" not in plain.headers
        assert (await plain.json())["schema"] == 1

    with_server(tmp_path, ask)


def test_the_sbom_is_offered_as_a_file(tmp_path: Path) -> None:
    async def ask(client: Any, _: Any) -> None:
        answer = await client.get("/api/sbom")
        assert answer.content_type == "application/vnd.cyclonedx+json"
        assert json.loads(await answer.text())["bomFormat"] == "CycloneDX"

    with_server(tmp_path, ask)


def test_a_missing_password_file_stops_the_start(tmp_path: Path) -> None:
    settings = Settings(tmp_path, ServerSettings(password_file=str(tmp_path / "none")))
    with pytest.raises(ValueError, match="none"):
        server.Dashboard(settings, Collector())
