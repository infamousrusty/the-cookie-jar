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
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.webui import INTERFACE_PATH, build_app  # noqa: E402
from biscuit_bridge.webui_app import security_headers, security_middleware  # noqa: E402

WRITE = {WRITE_HEADER: "1"}

# Where ingress serves the app's ``/``, as a browser sees it.
INGRESS_ROOT = "https://ha.example/api/hassio_ingress/Zm9vYmFy/"


class StubRunner:
    def __init__(self):
        self.submitted = []

    def state_snapshot(self):
        return {
            "node_id": "node-01",
            "name": "Cookie Jar Node 01",
            "transport": "ble",
            "devices": [{"address": "AA:BB:CC:DD:EE:FF", "name": "Biscuit", "rssi": -50}],
            "connected": "",
            "scan_state": "idle",
            "min_rssi": -95,
            "counts": {"bt": 0, "ap": 0, "sta": 0},
            "last_error": "",
        }

    async def submit_command(self, payload, _caller=None, **_more):
        self.submitted.append(payload)


def _assert_security_headers(headers):
    expected = security_headers()
    assert "default-src 'self'" in expected["Content-Security-Policy"]
    assert "unsafe-inline" not in expected["Content-Security-Policy"]
    assert len(expected) == 6
    assert {name: headers.get(name) for name in expected} == expected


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

    _assert_security_headers(_run(_with_client(body)))


def test_a_fault_is_answered_with_the_security_headers_and_nothing_about_it(caplog):
    # The web server's own answer to an exception would carry none of them.
    async def body(client, runner):
        def broken():
            raise RuntimeError("the secret detail")

        runner.state_snapshot = broken
        async with client.get("/app/api/overview") as resp:
            return resp.status, dict(resp.headers), await resp.text()

    status, headers, text = _run(_with_client(body))
    assert status == 500
    _assert_security_headers(headers)
    assert text == '{"error": "internal_error"}'
    # The log has it, against the route.
    (record,) = [r for r in caplog.records if "failed" in r.getMessage()]
    assert record.getMessage() == "GET /app/api/overview failed"
    assert record.exc_info is not None


def test_a_fault_after_part_of_an_answer_was_sent_is_left_to_the_server():
    # A second answer on the same connection would be read as part of the
    # first. The connection ends instead, so the client sees it is incomplete.
    async def broken_stream(request):
        response = web.StreamResponse(headers={"Content-Length": "10"})
        await response.prepare(request)
        await response.write(b"half")
        raise RuntimeError("the source went away")

    async def body():
        app = web.Application(middlewares=[security_middleware()])
        app.add_routes([web.get("/", broken_stream)])
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            async with client.get("/") as resp:
                assert resp.status == 200
                with pytest.raises(aiohttp.ClientPayloadError):
                    await resp.read()
        finally:
            await client.close()

    _run(body())
