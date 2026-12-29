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
from types import SimpleNamespace

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from hearing import hear  # noqa: E402

from biscuit_bridge import __version__, access, preflight  # noqa: E402
from biscuit_bridge.access import (  # noqa: E402
    REMOTE_USER_GROUPS_HEADER,
    REMOTE_USER_ID_HEADER,
    WRITE_HEADER,
)
from biscuit_bridge.audit import Caller  # noqa: E402
from biscuit_bridge.catalogue import INDEX  # noqa: E402
from biscuit_bridge.config import BridgeConfig  # noqa: E402
from biscuit_bridge.ha_devices import HaDevicesError  # noqa: E402
from biscuit_bridge.heard import HeardTable  # noqa: E402
from biscuit_bridge.parser import BTObservation  # noqa: E402
from biscuit_bridge.receiver_admin import ReceiverError  # noqa: E402
from biscuit_bridge.scans import TOPIC_IDS  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402
from biscuit_bridge.webui_app import server  # noqa: E402

WRITE = {WRITE_HEADER: "1"}
DEVICE = "abcdef0123456789"
BOARD = "d_0"


class StubRunner:
    """Enough state for the control routes; it notes what it was asked to do."""

    def __init__(self) -> None:
        self.submitted: list[dict] = []
        self.objections: list = []  # what each of these is asked when its turn comes
        self.carried_out: list[dict] = []
        self.refusal = ""  # the error code the next scans get
        self.devices: list = []
        self.heard = HeardTable()
        self.heard_from = ""
        self.connected = ""
        self.scan = SimpleNamespace(told="")  # of the present link
        self.scan_state = "idle"
        self.problem = ""
        self.last_error = ""
        self.audited: list[tuple] = []
        self.callers: list[Caller | None] = []  # who each of these came from

    def doing(self) -> dict:
        return {
            "connected": True,
            "scan_state": self.scan_state,
            "scan_known": True,
            "scan_told": self.scan_state,
        }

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
        }

    def note_from_interface(self, event, key, caller, code, **about) -> None:
        if key in INDEX and INDEX[key].audited:
            self.audited.append((event, key, code, about.get("device", LOCAL)))
            self.callers.append(caller)

    async def submit_command(self, payload: dict, caller=None, *, objection=None) -> None:
        self.submitted.append(payload)
        self.objections.append(objection)
        self.callers.append(caller)

    async def carry_out(self, payload: dict, caller, *, objection) -> str:
        assert objection() == ""
        self.callers.append(caller)
        self.carried_out.append(payload)
        if not self.refusal:
            self.scan_state = payload["key"]
        return self.refusal


class FakeHa:
    """A stand-in for the Home Assistant device client; records any call."""

    def __init__(self) -> None:
        self.devices_calls = 0
        self.commands: list[tuple] = []
        self.users: list[str | None] = []
        self.heard_calls: list[tuple] = []
        self.scan_state = "idle"
        self.gated = True  # its integration knows which commands are attacks
        self.keeps_order = True
        self.gates_refusal: HaDevicesError | None = None  # when it has to be asked
        self.refusal: HaDevicesError | None = None  # what the next commands get
        self.heard_refusal: HaDevicesError | None = None  # what every question gets
        self.reloading = False  # and lists no Biscuit meanwhile
        self.device_id = DEVICE  # what Home Assistant calls the Biscuit
        self.address = ADDRESS
        self.answer_heard = asyncio.Event()
        self.answer_heard.set()
        self.held: asyncio.Event | None = None  # until then only a Stop is answered

    async def heard(self, device_id):
        self.heard_calls.append(("list", device_id))
        answer = {
            "items": [],
            "connected": True,
            "scan_state": self.scan_state,
            "scan_known": True,
            "scan_told": self.scan_state,
        }
        await self.answer_heard.wait()
        if self.heard_refusal is not None:
            raise self.heard_refusal
        return answer

    async def heard_clear(self, device_id):
        self.heard_calls.append(("clear", device_id))

    async def devices(self) -> list[dict]:
        self.devices_calls += 1
        if self.heard_refusal is not None:
            raise self.heard_refusal
        if self.reloading:
            return []
        return [
            {
                "device_id": self.device_id,
                "name": "Biscuit",
                "address": self.address,
                "attacks_enabled": False,
            }
        ]

    def in_order(self, _device_id) -> bool:
        return self.keeps_order

    async def gates(self, _device_id, key) -> bool:
        if self.gates_refusal is not None and key.startswith("sniff_pmkid_d"):
            raise self.gates_refusal
        return self.gated

    async def command(self, device_id, key, *, args="", confirm="", user=None, objection=None):
        if objection is not None and (why := objection()):
            raise HaDevicesError(why)
        self.commands.append((device_id, key, args, confirm))
        self.users.append(user)
        if self.held is not None and key != "stopscan":
            await self.held.wait()
        if self.refusal is not None:
            raise self.refusal
        self.scan_state = "idle" if key == "stopscan" else key
        return key


def _run(coro):
    return asyncio.run(coro)


async def _serve(runner, ha, coro_fn, **more):
    server = TestServer(build_app(runner, (), None, ha, **more))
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
    ("GET", "/app/api/control/scans/plan", False),
    ("POST", f"/app/api/control/devices/ha/{DEVICE}/command", True),
    ("POST", "/app/api/control/devices/local/command", True),
    ("POST", f"/app/api/control/devices/ha/{DEVICE}/scan", True),
    ("POST", "/app/api/control/devices/local/scan", True),
    # What a Biscuit has heard (ADR-0028): personal data, and emptying it.
    ("GET", f"/app/api/control/devices/ha/{DEVICE}/heard", False),
    ("POST", f"/app/api/control/devices/ha/{DEVICE}/heard/clear", True),
    ("GET", "/app/api/control/devices/local/heard", False),
    ("POST", "/app/api/control/devices/local/heard/clear", True),
    # Other boards (test_board_routes).
    ("POST", "/app/api/control/boards", True),
    ("POST", "/app/api/control/boards/look", True),
    ("POST", "/app/api/control/boards/ask", True),
    ("GET", "/app/api/control/boards/plan", False),
    ("POST", f"/app/api/control/boards/{BOARD}/name", True),
    ("POST", f"/app/api/control/boards/{BOARD}/enabled", True),
    ("POST", f"/app/api/control/boards/{BOARD}/remove", True),
    ("GET", f"/app/api/control/devices/board/{BOARD}/heard", False),
    ("POST", f"/app/api/control/devices/board/{BOARD}/heard/clear", True),
    ("POST", f"/app/api/control/devices/board/{BOARD}/scan", True),
    ("POST", f"/app/api/control/devices/board/{BOARD}/command", True),
    ("GET", "/app/api/control/devices/boards/heard", False),
    ("POST", "/app/api/control/devices/boards/heard/clear", True),
    ("POST", "/app/api/control/devices/boards/scan", True),
    ("POST", "/app/api/control/devices/boards/command", True),
)


def test_every_control_route_is_in_the_list_above():
    app = build_app(StubRunner(), (), None, FakeHa())
    [shell] = [r._app for r in app.router.resources() if hasattr(r, "_app")]
    served = {
        (route.method, route.resource.canonical.format(device_id=DEVICE, board_id=BOARD))
        for route in shell.router.routes()
        if "/api/control/" in route.resource.canonical and route.method != "HEAD"
    }
    assert served == {(method, path) for method, path, _ in _CONTROL_ROUTES}


@pytest.fixture
def ingress(monkeypatch):
    """This machine's address stands for the ingress gateway's.

    What counts is the address of the connection itself.
    """
    monkeypatch.setattr(access, "_GATEWAY", access.parse_peers(["127.0.0.1"]))


def supervisor(names_groups):
    """What the app has heard about the Supervisor: whether it names the user's groups."""

    async def ask():
        return names_groups

    return ask


ADMIN = {REMOTE_USER_GROUPS_HEADER: "system-admin"}


@pytest.mark.parametrize(
    ("who", "names_groups", "code"),
    [
        ({REMOTE_USER_GROUPS_HEADER: "system-users"}, True, "admin_required"),
        # Ingress names the user, and not what they may do.
        ({REMOTE_USER_ID_HEADER: "0123456789abcdef" * 2}, True, "role_unknown"),
        # Groups that the Supervisor does not vouch for.
        (ADMIN, False, "role_unknown"),
    ],
)
def test_every_control_route_refuses_a_non_administrator(ingress, who, names_groups, code):
    runner, ha = StubRunner(), FakeHa()
    hear(runner.heard, BTObservation("02:00:00:00:00:01", -50, "BLE", "Phone"), "x")

    async def body(client):
        answers = []
        for method, path, needs_write in _CONTROL_ROUTES:
            headers = {**who, **(WRITE if needs_write else {})}
            async with client.request(method, path, json={}, headers=headers) as resp:
                answers.append((path, resp.status, await resp.json()))
        return answers

    answers = _run(_serve(runner, ha, body, names_groups=supervisor(names_groups)))
    assert all(status == 403 and data == {"error": code} for _p, status, data in answers), answers
    # Refused before the handler touched Home Assistant or the runner.
    assert ha.devices_calls == 0
    assert ha.commands == []
    assert ha.heard_calls == []
    assert runner.submitted == []
    assert runner.carried_out == []
    assert len(runner.heard) == 1


def test_every_write_needs_the_header_a_cross_site_page_cannot_send():
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        answers = []
        for method, path, needs_write in _CONTROL_ROUTES:
            if needs_write:
                async with client.request(method, path, json={}) as resp:
                    answers.append((path, resp.status, await resp.json()))
        return answers

    answers = _run(_serve(runner, ha, body))
    assert all(
        (status, data) == (403, {"error": "missing_request_header"}) for _p, status, data in answers
    ), answers
    assert ha.commands == ha.heard_calls == runner.submitted == runner.carried_out == []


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
    assert set(data) == {"version", "local", "homeassistant", "catalogue", "topics", "boards"}
    # The app's own version: the view names it when the integration in Home
    # Assistant is missing or older than the app.
    assert data["version"] == __version__
    assert data["homeassistant"]["enabled"] is True
    assert data["homeassistant"]["reachable"] is True
    assert ha.devices_calls == 1
    # The catalogue drives the view; every entry declares its attack flag.
    assert data["catalogue"]
    assert all("attack" in entry and "key" in entry for entry in data["catalogue"])
    # And what can be listened for, in words. This app's own Biscuit takes all of it.
    assert all(set(topic) == {"id", "radio", "title", "hint"} for topic in data["topics"])
    assert all(topic["title"] for topic in data["topics"])
    assert {topic["id"] for topic in data["topics"]} == TOPIC_IDS
    assert data["local"]["topics"] == sorted(TOPIC_IDS)


def test_a_bridge_that_runs_by_itself_has_no_users_to_tell_apart():
    # Neither header, and not from ingress's address: whoever may connect
    # (the listener's address, its peer allow-list) is let through.
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        async with client.get("/app/api/control/devices") as resp:
            return resp.status

    assert _run(_serve(runner, ha, body)) == 200


def test_ingress_lets_an_administrator_through_whom_the_supervisor_names(ingress):
    ha = FakeHa()

    async def body(client):
        answers = []
        for headers in ({}, ADMIN):
            async with client.get("/app/api/control/devices", headers=headers) as resp:
                answers.append((resp.status, (await resp.json()).get("error")))
        return answers

    answers = _run(_serve(StubRunner(), ha, body, names_groups=supervisor(True)))
    assert answers == [(403, "role_unknown"), (200, None)]
    assert ha.devices_calls == 1


def test_ingress_has_no_administrators_where_nobody_can_be_asked(ingress):
    async def body(client):
        async with client.get("/app/api/control/devices", headers=ADMIN) as resp:
            return resp.status, await resp.json()

    assert _run(_serve(StubRunner(), FakeHa(), body)) == (403, {"error": "role_unknown"})


def test_a_sign_in_page_of_ones_own_is_not_taken_for_ingress():
    """A bridge behind it is let through as before: its users have no groups to name."""

    async def body(client):
        headers = {REMOTE_USER_ID_HEADER: "somebody@example.org"}
        async with client.get("/app/api/control/devices", headers=headers) as resp:
            return resp.status

    assert _run(_serve(StubRunner(), FakeHa(), body)) == 200


def test_the_overview_says_why_the_other_views_are_closed(ingress):
    async def body(client):
        found = []
        for groups in ({}, {REMOTE_USER_GROUPS_HEADER: "system-users"}, ADMIN):
            async with client.get("/app/api/overview", headers=groups) as resp:
                found.append([(each["code"], each["fix"]) for each in (await resp.json())["setup"]])
        return found

    unknown, *known = _run(_serve(StubRunner(), FakeHa(), body, names_groups=supervisor(True)))
    assert known == [[], []]  # whose role is known, administrator or not
    [(code, fix)] = unknown
    assert code == "HOST-02"
    assert access.SUPERVISOR_WITH_GROUPS in fix


def test_an_app_without_a_way_to_the_supervisor_names_one_thing_to_do(ingress):
    """To update the app. That the role is unknown follows from it, and has another remedy."""
    runner = StubRunner()
    (cut_off,) = preflight.cut_off(BridgeConfig(addon=True), ())
    snapshot = runner.state_snapshot
    runner.state_snapshot = lambda: {**snapshot(), "setup": [cut_off.as_dict()]}

    async def body(client):
        async with client.get("/app/api/overview") as resp:
            return [found["code"] for found in (await resp.json())["setup"]]

    assert _run(_serve(runner, FakeHa(), body, names_groups=supervisor(False))) == ["HOST-03"]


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
    hear(runner.heard, BTObservation("02:00:00:00:00:01", -50, "BLE", "Phone"), "shown-id")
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
        "full": [],
        "keep_seconds": 1800,
        "connected": True,
        "scan_state": "sniffbt_all",
        "scan_known": True,
        "problem": "",
        "frames": None,
        "rota": None,
    }


def test_the_list_of_a_biscuit_in_home_assistant_is_the_same():
    """What only the app needs, to take turns, is not for the page."""

    async def body(client):
        async with client.get(THROUGH_HA + "/heard") as resp:
            return await resp.json()

    data = _listen(body, ha=FakeHa())
    assert data == {
        "items": [],
        "connected": True,
        "scan_state": "idle",
        "scan_known": True,
        "rota": None,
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
    runner.problem = "busy with 02:00:00:00:00:01\x07" + "!" * 500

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


# -- listening for what the operator ticks -----------------------------------------

THROUGH_HA = f"/app/api/control/devices/ha/{DEVICE}"
LOCAL = "/app/api/control/devices/local"
ADDRESS = "AA:BB:CC:00:00:01"
SEVERAL = {"listen": ["frames", "probes"], "seconds": 300}
on_both_paths = pytest.mark.parametrize("biscuit", [THROUGH_HA, LOCAL], ids=["ha", "local"])


async def _post(client, path, body):
    async with client.post(path, json=body, headers=WRITE) as resp:
        assert resp.headers["Cache-Control"] == "no-store"
        return resp.status, await resp.json()


async def _rota(client, biscuit):
    """What is said about the turns beside the list of this Biscuit."""
    async with client.get(biscuit + "/heard") as resp:
        assert resp.status == 200
        return (await resp.json())["rota"]


def _listen(body, *, runner=None, ha=None):
    """Run ``body`` with a Biscuit connected on both paths."""
    runner = runner or StubRunner()
    runner.connected = ADDRESS
    runner.devices = [SimpleNamespace(address=ADDRESS)]
    return _run(_serve(runner, ha or FakeHa(), body))


PERMANENT = sorted(key for key, spec in INDEX.items() if spec.permanent)


@pytest.mark.parametrize("path", [LOCAL + "/command", THROUGH_HA + "/command"])
@pytest.mark.parametrize("key", PERMANENT)
def test_what_changes_a_biscuit_for_good_is_not_sent_without_its_confirmation(key, path):
    ha, runner = FakeHa(), StubRunner()
    args = "file=page.html" if INDEX[key].requires_args else ""
    own = {"command": "run", "address": ADDRESS} if path.startswith(LOCAL) else {}
    run = {"key": key, "args": args, **own}

    async def body(client):
        answers = []
        for confirm in ({}, {"confirm": ""}, {"confirm": "yes"}, {"confirm": key}):
            async with client.post(path, json={**run, **confirm}, headers=WRITE) as resp:
                answers.append((resp.status, (await resp.json()).get("error")))
        return answers

    answers = _listen(body, ha=ha, runner=runner)
    assert answers[:3] == [(400, "confirmation_required")] * 3
    assert answers[3][0] in (200, 202)
    assert len(ha.commands) + len(runner.submitted) == 1
    assert [(event, code) for event, _, code, _ in runner.audited] == [
        ("refused", "confirmation_required")
    ] * 3


OTHER = "02:00:00:00:00:77"


@pytest.mark.parametrize("key", ["fw_updateall", "atk_rickroll"])
def test_a_confirmation_that_does_not_say_for_which_biscuit_is_none(key, monkeypatch):
    runner = StubRunner()
    state = runner.state_snapshot()
    monkeypatch.setattr(
        runner, "state_snapshot", lambda: {**state, "attacks_enabled": True, "terms_accepted": True}
    )

    async def body(client):
        return await _post(
            client, LOCAL + "/command", {"command": "run", "key": key, "confirm": key}
        )

    assert _listen(body, runner=runner) == (400, {"error": "confirmation_required"})
    assert runner.submitted == []
    assert runner.audited == [("refused", key, "confirmation_required", LOCAL)]


@pytest.mark.parametrize("key", ["scan_ap", "fw_updateall"])
def test_a_command_is_for_the_biscuit_it_names(key):
    """Its page can be older than the connection: another tab, or MQTT, has changed it."""
    runner = StubRunner()

    async def body(client):
        run = {"command": "run", "key": key, "confirm": key}
        answers = []
        for address in (OTHER, ["x"], ADDRESS):
            answers.append(await _post(client, LOCAL + "/command", {**run, "address": address}))
        return answers

    assert _listen(body, runner=runner) == [
        (409, {"error": "other_biscuit"}),
        (400, {"error": "bad_request"}),
        (202, {"queued": key}),
    ]
    assert len(runner.submitted) == 1
    # And asked again when its turn comes.
    [objection] = runner.objections
    assert objection() == ""
    runner.connected = OTHER
    assert objection() == "other_biscuit"
    runner.connected = ""  # that has an answer of its own: not_connected
    assert objection() == ""


def _started(biscuit, runner, ha):
    """The scans this Biscuit was given, as ``(key, args)``."""
    if biscuit == THROUGH_HA:
        assert runner.carried_out == []
        return [(key, args) for _device, key, args, _confirm in ha.commands]
    assert ha.commands == []
    assert all(payload["command"] == "run" for payload in runner.carried_out)
    return [(payload["key"], payload["args"]) for payload in runner.carried_out]


@pytest.mark.parametrize(
    ("listen", "answer"),
    [
        ("networks", (200, {"turns": [["networks"]]})),
        # Its scan hears more than this; only what was asked for is named.
        (
            "probes,bluetooth,networks",
            (200, {"turns": [["networks", "bluetooth"], ["probes"]]}),
        ),
        (None, (400, {"error": "bad_request"})),
        ("", (400, {"error": "bad_request"})),
        ("networks,", (400, {"error": "bad_request"})),
        ("networks,atk_rickroll", (400, {"error": "bad_request"})),
        (",".join(["networks"] * 60), (400, {"error": "bad_request"})),
    ],
)
def test_the_turns_are_told_beforehand_and_nothing_is_started(listen, answer):
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        params = {} if listen is None else {"listen": listen}
        async with client.get("/app/api/control/scans/plan", params=params) as resp:
            return resp.status, await resp.json()

    assert _listen(body, runner=runner, ha=ha) == answer
    assert ha.commands == runner.carried_out == runner.submitted == []


@on_both_paths
def test_several_scans_are_started_in_turns_and_shown_with_the_list(biscuit):
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        listen = {"listen": ["probes", "networks", "clients"], "seconds": 300}
        return await _post(client, biscuit + "/scan", listen), await _rota(client, biscuit)

    (status, started), shown = _listen(body, runner=runner, ha=ha)
    assert (status, set(started)) == (201, {"rota"})
    for rota in (started["rota"], shown):
        assert 0 < rota.pop("left") <= 300
        assert rota == {
            "chosen": ["networks", "clients", "probes"],
            "turns": [["networks", "clients"], ["probes"]],
            "now": 0,
            "next": 1,
            "seconds": 300,
            "waiting": "",
            "refused": [],
            "ended": "",
            "ended_age": None,
        }
    assert _started(biscuit, runner, ha) == [("scan_all", "")]


@on_both_paths
@pytest.mark.parametrize("seconds", [15, 300])
def test_one_scan_is_started_with_its_arguments(biscuit, seconds):
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        return await _post(client, biscuit + "/scan", {"listen": ["flipper"], "seconds": seconds})

    status, data = _listen(body, runner=runner, ha=ha)
    assert (status, data["rota"]["turns"], data["rota"]["left"]) == (201, [["flipper"]], None)
    assert _started(biscuit, runner, ha) == [("sniffbt", "type=flipper")]


@on_both_paths
@pytest.mark.parametrize(
    ("sent", "error"),
    [
        ({}, "bad_request"),
        ({"seconds": 60}, "bad_request"),
        ({"listen": [], "seconds": 60}, "bad_request"),
        ({"listen": "networks", "seconds": 60}, "bad_request"),
        ({"listen": {"networks": True}, "seconds": 60}, "bad_request"),
        ({"listen": ["networks", "atk_rickroll"], "seconds": 60}, "bad_request"),
        ({"listen": ["scan_ap"], "seconds": 60}, "bad_request"),  # a command, not a topic
        ({"listen": ["networks", 5], "seconds": 60}, "bad_request"),
        ({"listen": [["networks"]], "seconds": 60}, "bad_request"),
        ({"listen": ["networks"]}, "bad_request"),
        ({"listen": ["networks"], "seconds": None}, "bad_request"),
        ({"listen": ["networks"], "seconds": True}, "bad_request"),
        ({"listen": ["networks"], "seconds": "60"}, "bad_request"),
        ({"listen": ["networks"], "seconds": 60.0}, "bad_request"),
        ({"listen": ["networks"], "seconds": 14}, "bad_request"),
        ({"listen": ["networks"], "seconds": 301}, "bad_request"),
        ({"listen": ["networks"], "seconds": 60, "key": "scan_ap"}, "unknown_field"),
    ],
)
def test_a_request_to_listen_that_is_not_understood_starts_nothing(biscuit, sent, error):
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        return await _post(client, biscuit + "/scan", sent), await _rota(client, biscuit)

    assert _listen(body, runner=runner, ha=ha) == ((400, {"error": error}), None)
    assert _started(biscuit, runner, ha) == []


@pytest.mark.parametrize(
    ("refusal", "status", "answer"),
    [
        (("ha_unavailable",), 503, {"error": "ha_unavailable"}),
        (("ha_unauthorized",), 503, {"error": "ha_unauthorized"}),
        (("integration_missing",), 503, {"error": "integration_missing"}),
        (("ha_device_not_found",), 404, {"error": "ha_device_not_found"}),
        (("biscuit_unreachable",), 504, {"error": "biscuit_unreachable"}),
        (("ha_bad_response",), 502, {"error": "ha_bad_response"}),
        (("bad_request", "device_id"), 400, {"error": "bad_request"}),
        (("command_refused",), 422, {"error": "command_refused"}),
        (
            ("command_refused", "bad_value"),
            422,
            {"error": "command_refused", "reason": "bad_value"},
        ),
    ],
)
def test_a_scan_that_home_assistant_does_not_start_is_answered_like_a_command(
    refusal, status, answer
):
    ha = FakeHa()
    ha.refusal = HaDevicesError(*refusal)

    async def body(client):
        return [
            await _post(client, THROUGH_HA + "/command", {"key": "scan_ap"}),
            await _post(client, THROUGH_HA + "/scan", SEVERAL),
            await _rota(client, THROUGH_HA),
        ]

    # What came to nothing also tells whether it ended any turns.
    answer["rota"] = None
    assert _listen(body, ha=ha) == [(status, answer), (status, answer), None]


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [("not_connected", "not_connected"), ("busy with 02:00:00:00:00:01", "refused")],
)
def test_a_local_scan_that_does_not_start_says_why_without_an_address(refusal, reason):
    runner = StubRunner()
    runner.refusal = refusal

    async def body(client):
        return await _post(client, LOCAL + "/scan", SEVERAL), await _rota(client, LOCAL)

    expected = (422, {"error": "command_refused", "reason": reason, "rota": None})
    assert _listen(body, runner=runner) == (expected, None)


def test_without_home_assistant_there_is_no_biscuit_to_scan_with_there():
    async def body(client):
        return await _post(client, THROUGH_HA + "/scan", SEVERAL)

    assert _run(_serve(StubRunner(), None, body)) == (404, {"error": "ha_not_enabled"})


@on_both_paths
def test_the_list_tells_that_somebody_else_took_the_biscuit(biscuit):
    runner, ha = StubRunner(), FakeHa()

    async def body(client):
        answers = []
        for listen in (["frames", "probes"], ["probes"]):
            await _post(client, biscuit + "/scan", {"listen": listen, "seconds": 300})
            assert (await _rota(client, biscuit))["ended"] == ""
            runner.scan_state = ha.scan_state = "idle"  # stopped in Home Assistant
            answers.append(await _rota(client, biscuit))
        return answers

    turns_ended, one_scan = _listen(body, runner=runner, ha=ha)
    assert (turns_ended["ended"], turns_ended["chosen"]) == ("taken_over", ["probes", "frames"])
    assert one_scan is None


def test_an_answer_about_the_scan_before_does_not_end_the_new_turns():
    """The page asks every few seconds, and Home Assistant takes its time."""
    ha = FakeHa()

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", {"listen": ["networks"], "seconds": 300})
        ha.answer_heard.clear()
        asked = asyncio.create_task(_rota(client, THROUGH_HA))
        while not ha.heard_calls:
            await asyncio.sleep(0.001)
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        ha.answer_heard.set()
        return await asked

    rota = _listen(body, ha=ha)
    assert (rota["chosen"], rota["ended"]) == (["probes", "frames"], "")


@pytest.mark.parametrize(
    ("biscuit", "command", "status", "go_on"),
    [
        (THROUGH_HA, {"key": "stopscan"}, 200, False),
        (THROUGH_HA, {"key": "scan_ap"}, 200, False),
        (THROUGH_HA, {"key": "not a key"}, 400, True),
        (LOCAL, {"command": "run", "key": "stopscan"}, 202, False),
        (LOCAL, {"command": "disconnect"}, 202, False),
        (LOCAL, {"command": "connect", "address": ADDRESS}, 202, False),
        (LOCAL, {"command": "connect", "address": "AA:BB:CC:00:00:02"}, 404, True),
        # The planner refuses it: the terms are not accepted.
        (LOCAL, {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}, 422, True),
        # A search leaves the connected Biscuit, and its scan, alone.
        (LOCAL, {"command": "discover"}, 202, True),
    ],
)
def test_a_command_ends_the_turns_of_its_biscuit_if_it_was_sent(biscuit, command, status, go_on):
    async def body(client):
        for each in (THROUGH_HA, LOCAL):
            await _post(client, each + "/scan", SEVERAL)
        answered, _data = await _post(client, biscuit + "/command", command)
        assert answered == status
        return {each: await _rota(client, each) is not None for each in (THROUGH_HA, LOCAL)}

    [other] = {THROUGH_HA, LOCAL} - {biscuit}
    assert _listen(body) == {biscuit: go_on, other: True}


@pytest.mark.parametrize(
    ("refusal", "go_on"),
    [
        ("command_refused", True),
        # Home Assistant is only starting, and would else find them going on.
        ("integration_missing", False),
        ("ha_device_not_found", False),
        ("biscuit_unreachable", False),
        ("ha_unavailable", False),
        ("outcome_unknown", False),
    ],
)
@pytest.mark.parametrize("key", ["scan_ap", "stopscan"])
def test_a_command_that_fails_ends_the_turns_unless_it_was_refused(key, refusal, go_on):
    ha = FakeHa()

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        ha.refusal = HaDevicesError(refusal)
        await _post(client, THROUGH_HA + "/command", {"key": key})
        return await _rota(client, THROUGH_HA) is not None

    # A Stop ends them before anybody can refuse it.
    assert _listen(body, ha=ha) is (go_on and key != "stopscan")


@pytest.mark.parametrize("key", ["atk_rickroll", "sniff_pmkid_d", "sniff_pmkid_dl"])
@pytest.mark.parametrize("confirm", [None, "", "yes", "scan_ap"])
def test_an_attack_without_its_confirmation_goes_on_record_in_home_assistant(key, confirm):
    """The integration refuses it and notes the attempt, and the app hides neither."""
    ha, runner = FakeHa(), StubRunner()
    ha.refusal = HaDevicesError("command_refused", "attack_requires_confirm")
    sent = {"key": key} if confirm is None else {"key": key, "confirm": confirm}

    async def body(client):
        return await _post(client, THROUGH_HA + "/command", sent)

    refused = {"error": "command_refused", "reason": "attack_requires_confirm", "rota": None}
    assert _listen(body, ha=ha, runner=runner) == (422, refused)
    assert ha.commands == [(DEVICE, key, "", confirm or "")]
    assert runner.audited == []


@pytest.mark.parametrize("sent", [{}, {"confirm": "yes"}, {"confirm": "sniff_pmkid_d"}])
def test_an_attack_refused_on_the_apps_own_bluetooth_goes_on_record(sent):
    runner = StubRunner()

    async def body(client):
        command = {"command": "run", "key": "sniff_pmkid_d", **sent}
        return await _post(client, LOCAL + "/command", command)

    status, data = _listen(body, runner=runner)
    assert (status, data["reason"]) == (422, "terms_not_accepted")
    assert runner.audited == [("refused", "sniff_pmkid_d", "terms_not_accepted", LOCAL)]
    assert runner.submitted == []


@pytest.mark.parametrize("keeps_order", [True, False])
def test_a_stop_goes_at_once_where_what_came_before_it_is_still_carried_out_first(keeps_order):
    """Half a minute can pass until Home Assistant has reached the Biscuit."""
    ha = FakeHa()
    ha.keeps_order = keeps_order

    async def sent(client, count):
        async with asyncio.timeout(5):
            while len(ha.commands) < count:
                await asyncio.sleep(0.001)

    async def body(client):
        ha.held = asyncio.Event()
        scan = asyncio.create_task(_post(client, THROUGH_HA + "/command", {"key": "scan_ap"}))
        await sent(client, 1)
        stop = asyncio.create_task(_post(client, THROUGH_HA + "/command", {"key": "stopscan"}))
        if keeps_order:
            assert (await stop)[0] == 200
            assert not scan.done()
        else:
            await asyncio.sleep(0.1)
            assert len(ha.commands) == 1
        ha.held.set()
        assert ((await scan)[0], (await stop)[0]) == (200, 200)
        return [key for _device, key, *_ in ha.commands]

    assert _listen(body, ha=ha) == ["scan_ap", "stopscan"]


def test_the_turns_are_told_also_while_home_assistant_does_not_answer():
    """They are the app's own, and the page must not show them as they were."""
    ha = FakeHa()

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        ha.heard_refusal = HaDevicesError("ha_unavailable")
        answers = []
        for _ in range(2):
            async with client.get(THROUGH_HA + "/heard") as resp:
                answers.append((resp.status, await resp.json()))
            ha.refusal = HaDevicesError("ha_unavailable")
            await _post(client, THROUGH_HA + "/command", {"key": "stopscan"})
        return answers

    (status, during), (_, stopped) = _listen(body, ha=ha)
    assert (status, during["error"]) == (503, "ha_unavailable")
    assert during["rota"]["chosen"] == ["probes", "frames"]
    assert stopped == {"error": "ha_unavailable", "rota": None}


@pytest.mark.parametrize("why", ["reloading", "integration_missing", "ha_unavailable"])
def test_a_biscuit_that_is_not_listed_can_be_stopped_while_scans_take_turns_on_it(why):
    """Home Assistant is starting. A page that is opened now must offer the Stop too."""
    ha = FakeHa()

    async def listed(client):
        async with client.get("/app/api/control/devices") as resp:
            remote = (await resp.json())["homeassistant"]
            return [device["name"] for device in remote["devices"]], remote["taking_turns"]

    async def body(client):
        answers = [await listed(client)]
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        answers.append(await listed(client))
        ha.reloading = why == "reloading"
        ha.heard_refusal = None if ha.reloading else HaDevicesError(why)
        answers.append(await listed(client))
        await _post(client, THROUGH_HA + "/command", {"key": "stopscan"})
        answers.append(await listed(client))
        return answers

    before, there, gone, stopped = _listen(body, ha=ha)
    assert before == there == (["Biscuit"], [])
    assert gone == ([], [{"device_id": DEVICE, "name": "Biscuit", "address": ADDRESS}])
    assert stopped == ([], [])


@pytest.mark.parametrize("since", [None, {"listen": ["networks"], "seconds": 60}])
def test_turns_do_not_wait_for_a_biscuit_that_has_another_id_now(since):
    """The Cookie Jar took it over from Biscuit Recon. It is the same one, listed once."""
    ha, taken_over = FakeHa(), "0123456789abcdef"
    now = THROUGH_HA.replace(DEVICE, taken_over)

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        async with client.get("/app/api/control/devices") as resp:
            assert (await resp.json())["homeassistant"]["taking_turns"] == []
        ha.device_id = taken_over
        if since:
            await _post(client, now + "/scan", since)
        async with client.get("/app/api/control/devices") as resp:
            remote = (await resp.json())["homeassistant"]
        assert [device["device_id"] for device in remote["devices"]] == [taken_over]
        assert remote["taking_turns"] == []
        assert await _rota(client, THROUGH_HA) is None
        return await _rota(client, now)

    rota = _listen(body, ha=ha)
    # What was chosen can be listened for again, unless something else was since.
    assert (rota["chosen"], rota["ended"]) == (
        (["networks"], "") if since else (["probes", "frames"], "restarted")
    )


@pytest.mark.parametrize("address", ["", "02:00:00:00:00:02"])
def test_turns_wait_for_their_biscuit_beside_another_one(address):
    """It is told apart by its address, where that is known."""
    ha = FakeHa()
    ha.address = address and ADDRESS

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        waiting = []
        for device_id in (DEVICE, "0123456789abcdef"):
            ha.device_id, ha.address = device_id, ha.address if device_id == DEVICE else address
            async with client.get("/app/api/control/devices") as resp:
                waiting.append((await resp.json())["homeassistant"]["taking_turns"])
        return waiting

    waiting = {"device_id": DEVICE, "name": "Biscuit", "address": address and ADDRESS}
    assert _listen(body, ha=ha) == [[], [waiting]]


def test_why_turns_ended_before_is_kept_for_a_biscuit_that_has_another_id_now():
    """Home Assistant was restarted, which ends them, and then it was taken over."""
    ha, taken_over = FakeHa(), "0123456789abcdef"

    async def listed(client):
        async with client.get("/app/api/control/devices") as resp:
            assert (await resp.json())["homeassistant"]["taking_turns"] == []

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        await listed(client)
        ha.scan_state = ""
        before = await _rota(client, THROUGH_HA)
        await listed(client)
        ha.reloading = True  # neither integration has it while it changes sides
        await listed(client)
        ha.reloading, ha.device_id = False, taken_over
        await listed(client)
        assert await _rota(client, THROUGH_HA) is None
        return before, await _rota(client, THROUGH_HA.replace(DEVICE, taken_over))

    before, after = _listen(body, ha=ha)
    assert before["ended"] == "restarted"
    assert after == before


def test_why_the_turns_ended_can_be_read_when_the_list_is_empty_again():
    """The link was lost overnight, and what was heard is forgotten by the morning."""
    runner = StubRunner()

    async def named(client):
        async with client.get("/app/api/control/devices") as resp:
            return (await resp.json())["local"]["heard_from"]

    async def body(client):
        runner.heard_from = "02:00:00:00:00:01"
        await _post(client, LOCAL + "/scan", SEVERAL)
        answers = [await named(client)]
        runner.scan_state = "idle"
        assert (await _rota(client, LOCAL))["ended"] == "taken_over"
        answers.append(await named(client))
        await _post(client, LOCAL + "/command", {"command": "disconnect"})
        answers.append(await named(client))
        return answers

    assert _listen(body, runner=runner) == ["", "02:00:00:00:00:01", ""]


def test_why_the_turns_ended_is_kept_until_something_else_was_done():
    """Nobody has to tick everything again because the first press came to nothing."""
    ha = FakeHa()

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        ha.scan_state = "idle"  # stopped in Home Assistant
        answers = [await _rota(client, THROUGH_HA)]
        ha.refusal = HaDevicesError("biscuit_unreachable")
        for path, sent in (("/scan", SEVERAL), ("/command", {"key": "stopscan"})):
            assert (await _post(client, THROUGH_HA + path, sent))[0] == 504
            answers.append(await _rota(client, THROUGH_HA))
        ha.refusal = None
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        answers.append(await _rota(client, THROUGH_HA))
        ha.scan_state = "idle"
        await _rota(client, THROUGH_HA)
        await _post(client, THROUGH_HA + "/command", {"key": "stopscan"})
        return [*answers, await _rota(client, THROUGH_HA)]

    *over, again, stopped = _listen(body, ha=ha)
    assert [(rota["ended"], rota["chosen"]) for rota in over] == [
        ("taken_over", ["probes", "frames"])
    ] * 3
    assert (again["ended"], stopped) == ("", None)


def test_a_scan_that_does_not_start_ends_the_turns_before_it():
    ha = FakeHa()

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        ha.refusal = HaDevicesError("biscuit_unreachable")
        await _post(client, THROUGH_HA + "/scan", {"listen": ["networks"], "seconds": 60})
        return await _rota(client, THROUGH_HA)

    assert _listen(body, ha=ha) is None


def test_turns_that_a_lost_connection_ended_can_go_on_when_it_is_made_again():
    """The page says to connect again under Devices. Another Biscuit has none of it."""
    runner = StubRunner()

    async def body(client):
        await _post(client, LOCAL + "/scan", SEVERAL)
        runner.scan_state, runner.connected, runner.heard_from = "idle", "", ADDRESS
        answers = [await _rota(client, LOCAL)]
        connect = {"command": "connect", "address": ADDRESS}
        assert (await _post(client, LOCAL + "/command", connect))[0] == 202
        for connected in (ADDRESS, "02:00:00:00:00:77", ADDRESS):
            runner.connected = connected
            answers.append(await _rota(client, LOCAL))
        await _post(client, LOCAL + "/command", {"command": "disconnect"})
        return [*answers, await _rota(client, LOCAL)]

    lost, there, other, back, let_go = _listen(body, runner=runner)
    assert [rota["ended"] for rota in (lost, there, back)] == ["taken_over"] * 3
    assert (other, let_go) == (None, None)


@pytest.mark.parametrize(
    ("code", "status", "event"),
    [
        ("integration_missing", 503, "refused"),
        ("ha_device_not_found", 404, "refused"),
        ("ha_unauthorized", 503, "refused"),
        ("bad_request", 400, "refused"),
        ("integration_outdated", 503, "refused"),
        ("app_outdated", 503, "refused"),
        # A Stop came first, and it was held back in the app.
        ("stopped_meanwhile", 409, "refused"),
        # It may have been sent: Home Assistant did not say.
        ("outcome_unknown", 504, "failed"),
        ("ha_unavailable", 503, "failed"),
        ("ha_bad_response", 502, "failed"),
        # The integration had it, and has it in its own log.
        ("biscuit_unreachable", 504, None),
        ("command_refused", 422, None),
    ],
)
@pytest.mark.parametrize("key", ["atk_rickroll", "wardrive", "scan_ap"])
def test_a_command_that_home_assistant_did_not_get_is_noted_by_the_app(key, code, status, event):
    ha, runner = FakeHa(), StubRunner()
    ha.refusal = HaDevicesError(code)

    async def body(client):
        return await _post(client, THROUGH_HA + "/command", {"key": key, "confirm": key})

    assert _listen(body, ha=ha, runner=runner)[0] == status
    noted = [(event, key, code, DEVICE)]
    assert runner.audited == (noted if event and key != "scan_ap" else [])


@pytest.mark.parametrize(
    ("more", "reason"),
    [
        ({"args": "x" * 481}, "args_too_long"),
        ({"args": 5}, "bad_request"),
        ({"confirm": "x" * 65}, "bad_request"),
    ],
)
@on_both_paths
def test_an_attack_that_is_not_understood_is_noted_too(biscuit, more, reason):
    ha, runner = FakeHa(), StubRunner()

    async def body(client):
        sent = {"key": "atk_rickroll", **more}
        if biscuit == LOCAL:
            sent["command"] = "run"
        return await _post(client, biscuit + "/command", sent)

    assert _listen(body, ha=ha, runner=runner) == (400, {"error": reason})
    where = LOCAL if biscuit == LOCAL else DEVICE
    assert runner.audited == [("refused", "atk_rickroll", reason, where)]
    assert (ha.commands, runner.submitted) == ([], [])


def test_an_attack_ends_the_turns_also_when_nobody_can_say_whether_it_is_known_for_one():
    ha, runner = FakeHa(), StubRunner()
    ha.gates_refusal = HaDevicesError("ha_unavailable")

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        sent = {"key": "sniff_pmkid_d", "confirm": "sniff_pmkid_d"}
        return await _post(client, THROUGH_HA + "/command", sent)

    answered = _listen(body, ha=ha, runner=runner)
    assert answered == (503, {"error": "ha_unavailable", "rota": None})
    assert runner.audited == [("failed", "sniff_pmkid_d", "ha_unavailable", DEVICE)]
    assert [key for _, key, _, _ in ha.commands] == ["sniff_probe"]


@pytest.mark.parametrize("gated", [True, False])
def test_an_attack_needs_an_integration_that_knows_it_for_one(gated):
    ha, runner = FakeHa(), StubRunner()
    ha.gated = gated

    async def body(client):
        await _post(client, THROUGH_HA + "/scan", SEVERAL)
        sent = {"key": "sniff_pmkid_d", "confirm": "sniff_pmkid_d"}
        answered = await _post(client, THROUGH_HA + "/command", sent)
        return answered, await _rota(client, THROUGH_HA) is not None

    (status, data), turns_go_on = _listen(body, ha=ha, runner=runner)
    assert status == (200 if gated else 503)
    assert gated or (data.pop("rota")["ended"], data) == ("", {"error": "integration_outdated"})
    noted = ("refused", "sniff_pmkid_d", "integration_outdated", DEVICE)
    assert runner.audited == ([] if gated else [noted])
    assert [key for _, key, _, _ in ha.commands] == ["sniff_probe", *["sniff_pmkid_d"] * gated]
    assert turns_go_on is not gated


def test_a_scan_in_turns_that_home_assistant_did_not_get_is_noted_too():
    """When it is one that is on record at all: this one transmits."""
    ha, runner = FakeHa(), StubRunner()
    ha.refusal = HaDevicesError("ha_unavailable")

    async def body(client):
        for topic in ("probes", "flock"):
            await _post(client, THROUGH_HA + "/scan", {"listen": [topic], "seconds": 60})

    _listen(body, ha=ha, runner=runner)
    assert [key for _, key, _, _ in ha.commands] == ["sniff_probe", "flockwardrive"]
    assert runner.audited == [("failed", "flockwardrive", "ha_unavailable", DEVICE)]


USER = "0123456789abcdef" * 2


@pytest.mark.parametrize(
    ("header", "user"), [(USER, USER), (None, None), ("A Person", None), (USER + "0", None)]
)
def test_what_is_put_on_record_names_the_user_by_their_id(header, user):
    """The Supervisor sets the header. What is not an id of Home Assistant is left out."""
    ha, runner = FakeHa(), StubRunner()
    ha.refusal = HaDevicesError("ha_unavailable")
    headers = {**WRITE, **({REMOTE_USER_ID_HEADER: header} if header else {})}
    run = {"command": "run", "key": "stopscan"}

    async def body(client):
        for path, sent in (
            (LOCAL + "/command", run),
            (LOCAL + "/scan", SEVERAL),
            (LOCAL + "/command", {**run, "key": "atk_rickroll"}),
            (LOCAL + "/command", {**run, "key": "atk_rickroll", "args": 5}),
            (THROUGH_HA + "/command", {"key": "atk_rickroll"}),
            (THROUGH_HA + "/command", {"key": "atk_rickroll", "args": 5}),
            (THROUGH_HA + "/scan", {"listen": ["flock"], "seconds": 60}),
        ):
            async with client.post(path, json=sent, headers=headers):
                pass

    _listen(body, ha=ha, runner=runner)
    assert runner.callers == [Caller("interface", user)] * 4 + [Caller("proxied", user)] * 3
    # And Home Assistant is told: a command that was well formed, and a scan in turns.
    assert ha.users == [user] * 2


def test_the_turns_end_with_the_app():
    async def scenario():
        async def body(client):
            for each in (THROUGH_HA, LOCAL):
                await _post(client, each + "/scan", SEVERAL)

        await _serve(StubRunner(), FakeHa(), body)
        for _ in range(5):
            await asyncio.sleep(0)
        assert asyncio.all_tasks() == {asyncio.current_task()}

    _run(scenario())
