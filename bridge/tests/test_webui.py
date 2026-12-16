"""Integration tests for the add-on web UI endpoints (no BLE/MQTT needed).

Written without any pytest async plugin: each test drives an aiohttp TestServer
inside asyncio.run, so the suite stays self-contained (just pytest + aiohttp).
"""

import asyncio

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402

# What the page's own script sends with every command.
WRITE = {WRITE_HEADER: "1"}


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


def test_index_served():
    async def body(client, runner):
        resp = await client.get("/")
        assert resp.status == 200
        assert "Biscuit Recon" in await resp.text()

    _run(_with_client(body))


def test_the_landing_page_shows_set_up_findings_as_text_only():
    # Ingress opens this page first, so what stops the broker connection has
    # to be said here too. Hidden until there is a finding; filled with text
    # nodes, never markup, although the text is the bridge's own.
    async def body(client, runner):
        page = await (await client.get("/")).text()
        assert '<div class="card" id="setupcard" role="alert" style="display:none' in page
        script = page[page.index("function showSetup(") : page.index("let CATALOGUE")]
        assert "showSetup(s.setup || [])" in page
        assert "textContent" in script
        assert "innerHTML" not in script and "esc(" not in script

    _run(_with_client(body))


def test_state_endpoint():
    async def body(client, runner):
        resp = await client.get("/api/state")
        assert resp.status == 200
        data = await resp.json()
        assert data["node_id"] == "node-01"
        assert data["devices"][0]["address"] == "AA:BB:CC:DD:EE:FF"

    _run(_with_client(body))


def test_command_enqueued():
    async def body(client, runner):
        resp = await client.post("/api/command", json={"command": "discover"}, headers=WRITE)
        assert resp.status == 200
        assert (await resp.json())["queued"] is True
        assert runner.submitted == [{"command": "discover"}]

    _run(_with_client(body))


def test_command_bad_json_rejected():
    async def body(client, runner):
        resp = await client.post(
            "/api/command", data="not json", headers={"Content-Type": "application/json", **WRITE}
        )
        assert resp.status == 400

    _run(_with_client(body))


def test_catalogue_endpoint():
    async def body(client, runner):
        resp = await client.get("/api/catalogue")
        assert resp.status == 200
        data = await resp.json()
        keys = {e["key"] for e in data}
        assert "scan_ap" in keys and "atk_rickroll" in keys
        atk = next(e for e in data if e["key"] == "atk_rickroll")
        assert atk["attack"] is True

    _run(_with_client(body))
