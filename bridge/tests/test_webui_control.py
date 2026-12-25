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
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import __version__  # noqa: E402
from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER, WRITE_HEADER  # noqa: E402
from biscuit_bridge.heard import HeardTable  # noqa: E402
from biscuit_bridge.parser import BTObservation  # noqa: E402
from biscuit_bridge.receiver_admin import ReceiverError  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402
from biscuit_bridge.webui_app import server  # noqa: E402

WRITE = {WRITE_HEADER: "1"}
DEVICE = "abcdef0123456789"


class StubRunner:
    """Enough state for the control routes; it must never be driven here."""

    def __init__(self) -> None:
        self.submitted: list[dict] = []
        self.heard = HeardTable()
        self.heard_from = ""
        self.connected = ""
        self.scan_state = "idle"
        self.last_error = ""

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
        self.heard_calls: list[tuple] = []

    async def heard(self, device_id):
        self.heard_calls.append(("list", device_id))
        return {"items": []}

    async def heard_clear(self, device_id):
        self.heard_calls.append(("clear", device_id))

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
    ("POST", "/app/api/control/homeassistant/restart", True),
    ("POST", f"/app/api/control/devices/ha/{DEVICE}/command", True),
    ("POST", "/app/api/control/devices/local/command", True),
    # What a Biscuit has heard (ADR-0028): personal data, and emptying it.
    ("GET", f"/app/api/control/devices/ha/{DEVICE}/heard", False),
    ("POST", f"/app/api/control/devices/ha/{DEVICE}/heard/clear", True),
    ("GET", "/app/api/control/devices/local/heard", False),
    ("POST", "/app/api/control/devices/local/heard/clear", True),
)


def test_every_control_route_is_in_the_list_above():
    app = build_app(StubRunner(), (), None, FakeHa())
    [shell] = [r._app for r in app.router.resources() if hasattr(r, "_app")]
    served = {
        (route.method, route.resource.canonical.replace("{device_id}", DEVICE))
        for route in shell.router.routes()
        if "/api/control/" in route.resource.canonical and route.method != "HEAD"
    }
    assert served == {(method, path) for method, path, _ in _CONTROL_ROUTES}


def test_every_control_route_refuses_a_non_administrator():
    runner, ha = StubRunner(), FakeHa()
    runner.heard.bluetooth(BTObservation("02:00:00:00:00:01", -50, "BLE", "Phone"), "x")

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
    assert ha.heard_calls == []
    assert runner.submitted == []
    assert len(runner.heard) == 1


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


# -- what this app's own Biscuit has heard (ADR-0028) ----------------------------

LOCAL_HEARD = "/app/api/control/devices/local/heard"


def _heard_runner() -> StubRunner:
    runner = StubRunner()
    runner.heard.bluetooth(BTObservation("02:00:00:00:00:01", -50, "BLE", "Phone"), "shown-id")
    runner.heard_from = "AA:BB:CC:00:00:01"
    runner.connected = "AA:BB:CC:00:00:01"
    runner.scan_state = "sniffbt_all"
    return runner


def test_the_list_of_the_local_biscuit():
    runner = _heard_runner()

    async def body(client):
        async with client.get(LOCAL_HEARD) as resp:
            assert resp.headers["Cache-Control"] == "no-store"
            return resp.status, await resp.json()

    status, data = _run(_serve(runner, None, body))
    assert status == 200
    [item] = data.pop("items")
    assert (item["kind"], item["id"], item["name"]) == ("bt", "shown-id", "Phone")
    assert data == {
        "total": 1,
        "crowded_out": 0,
        "keep_seconds": 1800,
        "connected": True,
        "scan_state": "sniffbt_all",
        "problem": "",
    }


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("busy with 02:00:00:00:00:01", "busy with (address)"),
        ("deauth:02:00:00:00:00:01", "deauth:(address)"),
        ("02-00-00-00-00-01: timeout", "(address): timeout"),
        ("x:02:00:00:00:00:01:6:fail", "x:(address):6:fail"),
        ("wifi_busy at 10:20", "wifi_busy at 10:20"),
    ],
)
def test_an_error_is_shown_without_the_address_in_it(said, shown):
    assert server._problem(said) == shown


def test_why_a_command_failed_is_said_with_the_list():
    """A local command is only queued, so its own answer cannot say it."""
    runner = _heard_runner()
    runner.last_error = "busy with 02:00:00:00:00:01\x07" + "!" * 500

    async def body(client):
        async with client.get(LOCAL_HEARD) as resp:
            return await resp.json()

    problem = _run(_serve(runner, None, body))["problem"]
    assert problem.startswith("busy with (address)!") and len(problem) <= 160


def test_the_devices_view_names_the_biscuit_whose_list_is_held():
    """So that it can still be read after that Biscuit has gone; not once it is empty."""
    runner = _heard_runner()

    async def body(client):
        async with client.get("/app/api/control/devices") as resp:
            before = (await resp.json())["local"]["heard_from"]
        async with client.post(LOCAL_HEARD + "/clear", json={}, headers=WRITE) as resp:
            assert (resp.status, await resp.json()) == (200, {"cleared": True})
        async with client.get("/app/api/control/devices") as resp:
            return before, (await resp.json())["local"]["heard_from"]

    assert _run(_serve(runner, None, body)) == ("AA:BB:CC:00:00:01", "")
    assert len(runner.heard) == 0


def test_clearing_takes_no_fields_and_needs_the_write_header():
    runner, ha = _heard_runner(), FakeHa()

    async def body(client):
        answers = []
        for path in (LOCAL_HEARD, f"/app/api/control/devices/ha/{DEVICE}/heard"):
            async with client.post(path + "/clear", json={"all": True}, headers=WRITE) as resp:
                answers.append((resp.status, await resp.json()))
            async with client.post(path + "/clear", json={}) as resp:
                answers.append((resp.status, await resp.json()))
        return answers

    assert (
        _run(_serve(runner, ha, body))
        == [
            (400, {"error": "unknown_field"}),
            (403, {"error": "missing_request_header"}),
        ]
        * 2
    )
    assert len(runner.heard) == 1
    assert ha.heard_calls == []


@pytest.mark.parametrize(
    "document",
    [
        "{",
        '{"include": ' + "9" * 5000 + "}",  # more digits than Python converts
        "[" * 32_000,  # nested past what the parser follows
        "\xff",
    ],
)
def test_a_body_made_to_break_the_parser_is_refused(document):
    """At the largest limit a route allows, so that the parser gets to see it."""

    async def handler(request):
        try:
            await server._json_object(
                request, frozenset({"include"}), server._MAX_SELECTION_BODY_BYTES
            )
        except ReceiverError as err:
            return web.json_response({"error": err.code}, status=err.status)
        return web.json_response({})  # pragma: no cover - it is refused

    async def scenario():
        app = web.Application()
        app.router.add_post("/", handler)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/",
                data=document.encode("latin-1"),
                headers={"Content-Type": "application/json"},
            )
            return resp.status, await resp.json()

    assert _run(scenario()) == (400, {"error": "invalid_json"})
