"""The web listener itself: where ``/`` leads and what is no longer served.

The interface is the unified admin UI under ``/app/``. The address Home
Assistant opens for the app is ``/``, so that has to land on the interface
without the operator typing anything, and it has to do so below a path prefix
the app is never told (ingress serves it at ``/api/hassio_ingress/<token>/``).

Written without any pytest async plugin: each test drives an aiohttp TestServer
inside asyncio.run, so the suite stays self-contained (just pytest + aiohttp).
"""

import asyncio
from urllib.parse import urljoin

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.webui import INTERFACE_PATH, build_app  # noqa: E402

WRITE = {WRITE_HEADER: "1"}

# Where ingress serves the app's ``/``, as a browser sees it.
INGRESS_ROOT = "https://ha.example/api/hassio_ingress/Zm9vYmFy/"


class StubRunner:
    def __init__(self):
        self.submitted = []

    def state_snapshot(self):
        return {
            "node_id": "node-01",
            "name": "Biscuit Recon Node 01",
            "transport": "ble",
            "devices": [{"address": "AA:BB:CC:DD:EE:FF", "name": "Biscuit", "rssi": -50}],
            "connected": "",
            "scan_state": "idle",
            "min_rssi": -95,
            "counts": {"bt": 0, "ap": 0, "sta": 0},
            "last_error": "",
        }

    async def submit_command(self, payload):
        self.submitted.append(payload)


def _run(coro):
    return asyncio.run(coro)


async def _with_client(coro_fn):
    runner = StubRunner()
    server = TestServer(build_app(runner))
    client = TestClient(server)
    await client.start_server()
    try:
        return await coro_fn(client, runner)
    finally:
        await client.close()


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_the_root_sends_the_browser_to_the_interface(method):
    async def body(client, runner):
        async with client.request(method, "/", allow_redirects=False) as resp:
            return resp.status, dict(resp.headers)

    status, headers = _run(_with_client(body))
    assert status == 302
    assert headers["Location"] == INTERFACE_PATH == "app/"
    # Not something a browser or a proxy should remember.
    assert headers["Cache-Control"] == "no-store"


def test_the_redirect_is_relative_so_it_holds_below_the_ingress_prefix():
    # The app does not know the prefix ingress serves it under. A browser
    # resolves a relative Location against the address it asked for; an
    # absolute path ("/app/") would leave the prefix and land on Home
    # Assistant's own pages.
    assert not INTERFACE_PATH.startswith(("/", "http:", "https:", "//"))
    assert urljoin(INGRESS_ROOT, INTERFACE_PATH) == INGRESS_ROOT + "app/"
    assert urljoin("http://127.0.0.1:8099/", INTERFACE_PATH) == "http://127.0.0.1:8099/app/"


def test_the_interface_address_without_its_slash_is_completed_the_same_way():
    # "…/app" is what someone types. The shell's own addresses are relative
    # ("assets/app.js", "api/overview"), so it must be served at "…/app/".
    async def body(client, runner):
        async with client.get("/app", allow_redirects=False) as resp:
            return resp.status, resp.headers["Location"]

    status, location = _run(_with_client(body))
    assert status == 302
    assert urljoin(INGRESS_ROOT + "app", location) == INGRESS_ROOT + "app/"


def test_following_the_root_arrives_at_the_shell():
    async def body(client, runner):
        async with client.get("/") as resp:
            return resp.status, resp.url.path, resp.content_type, await resp.text()

    status, path, content_type, text = _run(_with_client(body))
    assert (status, path, content_type) == (200, "/app/", "text/html")
    assert "The Cookie Jar" in text
    assert '<script type="module" src="assets/app.js">' in text


@pytest.mark.parametrize("path", ["/api/state", "/api/catalogue"])
def test_the_retired_page_api_is_gone(path):
    async def body(client, runner):
        async with client.get(path) as resp:
            return resp.status

    assert _run(_with_client(body)) == 404


def test_the_retired_command_route_is_gone_and_queues_nothing():
    async def body(client, runner):
        async with client.post("/api/command", json={"command": "discover"}, headers=WRITE) as resp:
            return resp.status, runner.submitted

    assert _run(_with_client(body)) == (404, [])


def test_the_root_takes_no_writes():
    async def body(client, runner):
        async with client.post("/", json={"command": "discover"}, headers=WRITE) as resp:
            return resp.status, runner.submitted

    assert _run(_with_client(body)) == (405, [])


@pytest.mark.parametrize("path", ["/", "/app", "/api/state", "/no/such/path"])
def test_what_the_listener_answers_itself_carries_the_security_headers(path):
    # The interface sets its own; the redirect and a 404 from the top-level
    # application must not go out without them either.
    async def body(client, runner):
        async with client.get(path, allow_redirects=False) as resp:
            return dict(resp.headers)

    headers = _run(_with_client(body))
    csp = headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "unsafe-inline" not in csp
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["X-Frame-Options"] == "SAMEORIGIN"
