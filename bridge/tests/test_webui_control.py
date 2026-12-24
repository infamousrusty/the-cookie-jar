"""The unified admin UI's Biscuit control routes (``api/control/*``).

Full control of a Biscuit from the app, the same it gets through the
integration (ADR-0016). These routes reach device control, so they are
administrator-only, checked in the handler as well as by the ingress panel
(``access.admin_refusal``). The gating of an individual command (terms,
master switch, confirm) is the planner's and the integration's job and is
tested there (``test_attacks``, ``test_ha_devices``, the HA integration's
``test_websocket``); here we hold the administrator gate on the surface.

Self-contained style: an aiohttp TestServer inside ``asyncio.run``.
"""

import asyncio
import json

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import __version__  # noqa: E402
from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER, WRITE_HEADER  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402

WRITE = {WRITE_HEADER: "1"}
DEVICE = "abcdef0123456789"


class StubRunner:
    """Enough state for the control routes; it must never be driven here."""

    def __init__(self) -> None:
        self.submitted: list[dict] = []

    def state_snapshot(self) -> dict:
        return {
            "name": "Node",
            "transport": "ble",
            "connected": "",
            "scan_state": "idle",
            "counts": {"bt": 0, "ap": 0, "sta": 0},
            "attacks_enabled": False,
            "terms_accepted": False,
            "devices": [],
            "last_error": "",
        }

    @property
    def devices(self):  # pragma: no cover - not reached by a refused request
        return ()

    async def submit_command(self, payload: dict) -> None:  # pragma: no cover
        self.submitted.append(payload)


class FakeHa:
    """A stand-in for the Home Assistant device client; records any call."""

    def __init__(self) -> None:
        self.devices_calls = 0
        self.commands: list[tuple] = []

    async def devices(self) -> list[dict]:
        self.devices_calls += 1
        return [{"device_id": DEVICE, "name": "Biscuit", "attacks_enabled": False}]

    async def command(self, device_id, key, *, args="", confirm=""):
        self.commands.append((device_id, key, args, confirm))
        return key


def _run(coro):
    return asyncio.run(coro)


async def _serve(runner, ha, coro_fn):
    server = TestServer(build_app(runner, (), None, ha))
    client = TestClient(server)
    await client.start_server()
    try:
        return await coro_fn(client)
    finally:
        await client.close()


# (method, path, needs the write header) for every control route.
_CONTROL_ROUTES = (
    ("GET", "/app/api/control/devices", False),
    ("POST", f"/app/api/control/devices/ha/{DEVICE}/command", True),
    ("POST", "/app/api/control/devices/local/command", True),
)


def test_every_control_route_refuses_a_non_administrator():
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        answers = []
        for method, path, needs_write in _CONTROL_ROUTES:
            headers = {REMOTE_USER_GROUPS_HEADER: "system-users"}
            if needs_write:
                headers |= WRITE
            async with client.request(method, path, json={}, headers=headers) as resp:
                answers.append((path, resp.status, await resp.json()))
        return answers

    answers = _run(_serve(runner, ha, body))
    assert all(
        status == 403 and data == {"error": "admin_required"} for _p, status, data in answers
    ), answers
    # Refused before the handler touched Home Assistant or the runner.
    assert ha.devices_calls == 0
    assert ha.commands == []
    assert runner.submitted == []


def test_an_administrator_reaches_the_devices_view():
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        async with client.get(
            "/app/api/control/devices",
            headers={REMOTE_USER_GROUPS_HEADER: "system-admin"},
        ) as resp:
            return resp.status, await resp.json()

    status, data = _run(_serve(runner, ha, body))
    assert status == 200
    assert set(data) == {"version", "local", "homeassistant", "catalogue"}
    # The app's own version: the view names it when the integration in Home
    # Assistant is missing or older than the app.
    assert data["version"] == __version__
    assert data["homeassistant"]["enabled"] is True
    assert data["homeassistant"]["reachable"] is True
    assert ha.devices_calls == 1
    # The catalogue drives the view; every entry declares its attack flag.
    assert data["catalogue"]
    assert all("attack" in entry and "key" in entry for entry in data["catalogue"])


def test_a_header_free_deployment_is_let_through():
    # No groups header (an older Supervisor, or outside Home Assistant): the
    # panel restriction and the peer allow-list stand alone, so the server-side
    # admin check does not refuse. Mirrors access.admin_refusal(None) is None.
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        async with client.get("/app/api/control/devices") as resp:
            return resp.status

    assert _run(_serve(runner, ha, body)) == 200


def test_the_devices_view_without_home_assistant_says_so():
    runner = StubRunner()

    async def body(client):
        async with client.get(
            "/app/api/control/devices",
            headers={REMOTE_USER_GROUPS_HEADER: "system-admin"},
        ) as resp:
            return await resp.json()

    server = TestServer(build_app(runner, (), None, None))
    data = _run(_with(server, body))
    assert data["homeassistant"] == {"enabled": False}


async def _with(server, coro_fn):
    client = TestClient(server)
    await client.start_server()
    try:
        return await coro_fn(client)
    finally:
        await client.close()


def test_a_cross_site_write_is_refused_before_the_admin_check():
    # The same-origin guard runs ahead of the handler, so a POST without the
    # write header is refused whatever the user is.
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        async with client.post(
            "/app/api/control/devices/local/command",
            data=json.dumps({"command": "disconnect"}),
            headers={"Content-Type": "application/json", REMOTE_USER_GROUPS_HEADER: "system-admin"},
        ) as resp:
            return resp.status

    assert _run(_serve(runner, ha, body)) == 403
    assert runner.submitted == []
