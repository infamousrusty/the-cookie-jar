"""The app's client for Biscuits that Home Assistant reaches (ADR-0016).

A stand-in for Home Assistant's WebSocket API (as the Supervisor's proxy
serves it) answers the two ``biscuit_recon`` commands. The tests drive the
client directly, and through the Devices view's routes.

Subjects: the handshake and the token; that only the passive commands can be
sent and only validated fields are; that answers are reduced to known fields
of known types; that every failure becomes a known code and never echoes what
Home Assistant said; and that a dropped connection is reopened.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import ha_devices  # noqa: E402
from biscuit_bridge.ha_devices import HaDevices, HaDevicesError, validate_command  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402

TOKEN = "supervisor-token-" + "x" * 40
DEVICE_ID = "0123456789abcdef0123456789abcdef"
WRITE = {"X-Cookie-Jar-Request": "1"}


def biscuit(**overrides: Any) -> dict[str, Any]:
    device = {
        "device_id": DEVICE_ID,
        "name": "Cookie C5",
        "address": "AA:BB:CC:DD:EE:FF",
        "firmware": "v1.7.52",
        "connected": True,
        "available": True,
        "connection_path": "proxy",
        "proxy": "cs-1",
        "reachability": "connectable",
        "seconds_since_seen": 4.2,
        "scan_state": "idle",
        "counts": {"bt": 3, "ap": 1, "sta": 0},
    }
    device.update(overrides)
    return device


class FakeHomeAssistant:
    """Home Assistant's WebSocket API, as far as these two commands go."""

    def __init__(self) -> None:
        self.devices: list[Any] = [biscuit()]
        self.received: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.connections = 0
        self.accept_token = True
        self.hello: dict[str, Any] = {"type": "auth_required", "ha_version": "2026.12.2"}
        # command type -> the whole answer (without id), or None for the default
        self.answers: dict[str, Any] = {}
        self.close_after_auth = False
        self.stray_before_answer = False
        self.silent = False

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.connections += 1
        await ws.send_json(self.hello)
        auth = await ws.receive_json()
        self.tokens.append(auth.get("access_token"))
        if not self.accept_token or auth.get("access_token") != TOKEN:
            await ws.send_json({"type": "auth_invalid", "message": "Invalid access"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok", "ha_version": "2026.12.2"})
        if self.close_after_auth:
            await ws.close()
            return ws
        async for msg in ws:
            message = json.loads(msg.data)
            self.received.append(message)
            if self.silent:
                continue
            if self.stray_before_answer:
                await ws.send_json({"id": message["id"] + 100, "type": "event", "event": {}})
            answer = self.answers.get(message["type"])
            if answer is None:
                if message["type"] == "biscuit_recon/devices":
                    answer = {
                        "type": "result",
                        "success": True,
                        "result": {"devices": self.devices},
                    }
                else:
                    answer = {
                        "type": "result",
                        "success": True,
                        "result": {"sent": message["command"]},
                    }
            if isinstance(answer, str):
                await ws.send_str(answer)
            else:
                await ws.send_json({"id": message["id"], **answer})
        return ws


def run(scenario):
    """Start the stand-in, hand ``scenario`` a client for it, clean up."""

    async def main():
        fake = FakeHomeAssistant()
        app = web.Application()
        app.router.add_get("/core/websocket", fake.handle)
        server = TestServer(app)
        await server.start_server()
        client = HaDevices(TOKEN, str(server.make_url("/core/websocket")), timeout=2.0)
        try:
            return await scenario(fake, client, server)
        finally:
            await client.close()
            await server.close()

    return asyncio.run(main())


# -- the handshake --------------------------------------------------------------


def test_authenticates_with_the_supervisor_token_once_per_connection():
    async def scenario(fake, client, _server):
        await client.devices()
        await client.devices()
        assert fake.tokens == [TOKEN]
        assert fake.connections == 1

    run(scenario)


def test_a_refused_token_is_reported_as_unauthorized():
    async def scenario(fake, client, _server):
        fake.accept_token = False
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == "ha_unauthorized"

    run(scenario)


def test_an_unexpected_greeting_is_a_bad_response():
    async def scenario(fake, client, _server):
        fake.hello = {"type": "something_else"}
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == "ha_bad_response"

    run(scenario)


def test_nothing_listening_is_unavailable():
    async def main():
        client = HaDevices(TOKEN, "ws://127.0.0.1:9/core/websocket", timeout=2.0)
        try:
            with pytest.raises(HaDevicesError) as err:
                await client.devices()
            assert err.value.code == "ha_unavailable"
        finally:
            await client.close()

    asyncio.run(main())


def test_a_connection_closed_after_auth_is_unavailable_then_reopened():
    async def scenario(fake, client, _server):
        fake.close_after_auth = True
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == "ha_unavailable"
        fake.close_after_auth = False
        assert len(await client.devices()) == 1
        assert fake.connections == 2

    run(scenario)


def test_a_silent_home_assistant_times_out_as_unavailable():
    async def scenario(fake, client, _server):
        fake.silent = True
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == "ha_unavailable"

    run(scenario)


def test_a_stray_message_is_skipped():
    async def scenario(fake, client, _server):
        fake.stray_before_answer = True
        assert len(await client.devices()) == 1

    run(scenario)


def test_the_token_is_not_in_the_representation():
    assert TOKEN not in repr(HaDevices(TOKEN))


def test_from_environment_needs_a_token(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert HaDevices.from_environment() is None
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    client = HaDevices.from_environment()
    assert client is not None
    with pytest.raises(ValueError):
        HaDevices("")


# -- what is sent ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "sent"),
    [
        ({"command": "start_bt_scan"}, {"command": "start_bt_scan"}),
        (
            {"command": "start_bt_scan", "scan_type": "all"},
            {"command": "start_bt_scan", "scan_type": "all"},
        ),
        (
            {"command": "start_wifi_scan", "mode": "all"},
            {"command": "start_wifi_scan", "mode": "all"},
        ),
        ({"command": "stop_scan"}, {"command": "stop_scan"}),
    ],
)
def test_a_passive_command_is_sent_with_only_its_fields(kwargs, sent):
    async def scenario(fake, client, _server):
        command = kwargs.pop("command")
        assert await client.command(DEVICE_ID, command, **kwargs) == command
        [message] = fake.received
        expected = {"type": "biscuit_recon/command", "device_id": DEVICE_ID, **sent}
        assert message == {"id": message["id"], **expected}

    run(scenario)


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ((DEVICE_ID, "run"), "command"),
        ((DEVICE_ID, "connect"), "command"),
        ((DEVICE_ID, "atk_rickroll"), "command"),
        (("../../etc", "stop_scan"), "device_id"),
        ((DEVICE_ID.upper(), "stop_scan"), "device_id"),
        ((7, "stop_scan"), "device_id"),
        ((DEVICE_ID, "start_bt_scan", "deauth"), "scan_type"),
        ((DEVICE_ID, "stop_scan", "all"), "scan_type"),
        ((DEVICE_ID, "start_wifi_scan", None, "sta;x"), "mode"),
        ((DEVICE_ID, "start_bt_scan", None, "all"), "mode"),
    ],
)
def test_anything_else_is_refused_before_it_is_sent(args, field):
    with pytest.raises(HaDevicesError) as err:
        validate_command(*args)
    assert (err.value.code, err.value.reason) == ("bad_request", field)


def test_a_refused_command_never_reaches_home_assistant():
    async def scenario(fake, client, _server):
        with pytest.raises(HaDevicesError):
            await client.command(DEVICE_ID, "run")
        assert fake.received == []
        assert fake.connections == 0

    run(scenario)


def test_an_answer_for_another_command_is_a_bad_response():
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/command"] = {
            "type": "result",
            "success": True,
            "result": {"sent": "start_bt_scan"},
        }
        with pytest.raises(HaDevicesError) as err:
            await client.command(DEVICE_ID, "stop_scan")
        assert err.value.code == "ha_bad_response"

    run(scenario)


# -- what comes back ------------------------------------------------------------


def test_devices_are_reduced_to_known_fields_of_known_types():
    async def scenario(fake, client, _server):
        fake.devices = [
            biscuit(
                extra="secret",
                last_bt={"mac": "11:22:33:44:55:66"},
                name="Cookie\x1b[31m C5",
                address="not an address",
                connection_path="teleport",
                seconds_since_seen="soon",
                counts={"bt": -1, "ap": True, "sta": 2, "other": 9},
                connected="yes",
            ),
            {"device_id": "short"},
            "not a device",
        ]
        [device] = await client.devices()
        assert set(device) == set(biscuit())
        assert device["name"] == "Cookie[31m C5"
        assert device["address"] == ""
        assert device["connection_path"] == "unknown"
        assert device["seconds_since_seen"] is None
        assert device["counts"] == {"bt": 0, "ap": 0, "sta": 2}
        assert device["connected"] is False
        assert "11:22:33:44:55:66" not in json.dumps(device)

    run(scenario)


def test_devices_are_listed_by_name_and_capped():
    async def scenario(fake, client, _server):
        fake.devices = [biscuit(device_id=f"{i:032x}", name=f"B{i:03d}") for i in range(100, 0, -1)]
        devices = await client.devices()
        assert len(devices) == 64
        assert [d["name"] for d in devices] == sorted(d["name"] for d in devices)

    run(scenario)


@pytest.mark.parametrize(
    "answer",
    [
        {"type": "result", "success": True, "result": {"devices": "many"}},
        {"type": "result", "success": True, "result": None},
        {"type": "pong"},
        "not json",
        "[1, 2]",
    ],
)
def test_a_malformed_list_is_a_bad_response(answer):
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/devices"] = answer
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == "ha_bad_response"

    run(scenario)


@pytest.mark.parametrize(
    ("error", "code", "reason"),
    [
        ({"code": "unknown_command", "message": "Unknown command."}, "integration_missing", ""),
        ({"code": "unauthorized", "message": "Unauthorized"}, "ha_unauthorized", ""),
        ({"code": "not_found", "message": "unknown_device"}, "device_not_found", ""),
        ({"code": "unreachable", "message": "send_failed"}, "biscuit_unreachable", ""),
        ({"code": "command_refused", "message": "bad_type"}, "command_refused", "bad_type"),
        ({"code": "command_refused", "message": "<script>"}, "command_refused", ""),
        ({"code": "invalid_format", "message": "extra keys"}, "command_refused", ""),
        ({"code": "home_assistant_error", "message": "internal"}, "ha_bad_response", ""),
        ("garbage", "ha_bad_response", ""),
    ],
)
def test_errors_map_to_known_codes_and_never_echo(error, code, reason):
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/command"] = {"type": "result", "success": False, "error": error}
        with pytest.raises(HaDevicesError) as err:
            await client.command(DEVICE_ID, "stop_scan")
        assert (err.value.code, err.value.reason) == (code, reason)

    run(scenario)


# -- the Devices view's routes --------------------------------------------------


class StubRunner:
    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []
        self.devices = [type("D", (), {"address": "11:22:33:44:55:66"})()]

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "transport": "ble",
            "devices": [{"address": "11:22:33:44:55:66", "name": "Local", "rssi": -60}],
            "connected": "",
            "scan_state": "idle",
            "counts": {"bt": 0, "ap": 0, "sta": 0},
            "last_error": "discover: No Bluetooth adapters found.\n",
            "attacks_enabled": True,
        }

    async def submit_command(self, payload: dict[str, Any]) -> None:
        self.submitted.append(payload)


def routes(scenario, *, with_ha: bool = True):
    async def inner(fake, client, _server):
        runner = StubRunner()
        app = build_app(runner, ha_devices=client if with_ha else None)
        async with TestClient(TestServer(app)) as http:
            return await scenario(fake, runner, http)

    return run(inner)


def test_the_view_lists_both_paths():
    async def scenario(_fake, _runner, http):
        resp = await http.get("/app/api/control/devices")
        assert resp.status == 200
        assert resp.headers["Cache-Control"] == "no-store"
        body = await resp.json()
        assert body["homeassistant"] == {
            "enabled": True,
            "reachable": True,
            "devices": [biscuit()],
        }
        assert body["local"]["devices"] == [
            {"address": "11:22:33:44:55:66", "name": "Local", "rssi": -60}
        ]
        assert body["local"]["problem"] == "discover: No Bluetooth adapters found."
        assert "attacks_enabled" not in json.dumps(body)
        assert body["options"] == {"bt_scan_types": ["all"], "wifi_scan_modes": ["ap", "all"]}

    routes(scenario)


def test_the_view_says_when_home_assistant_is_not_answering():
    async def scenario(fake, _runner, http):
        fake.accept_token = False
        body = await (await http.get("/app/api/control/devices")).json()
        assert body["homeassistant"] == {
            "enabled": True,
            "reachable": False,
            "error": "ha_unauthorized",
            "devices": [],
        }

    routes(scenario)


def test_without_a_supervisor_the_remote_path_is_off():
    async def scenario(_fake, _runner, http):
        body = await (await http.get("/app/api/control/devices")).json()
        assert body["homeassistant"] == {"enabled": False}
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command",
            json={"command": "stop_scan"},
            headers=WRITE,
        )
        assert resp.status == 404

    routes(scenario, with_ha=False)


def test_a_remote_command_is_sent():
    async def scenario(fake, _runner, http):
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command",
            json={"command": "start_wifi_scan", "mode": "all"},
            headers=WRITE,
        )
        assert resp.status == 200
        assert await resp.json() == {"sent": "start_wifi_scan"}
        assert fake.received[-1]["mode"] == "all"

    routes(scenario)


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        ({"command": "run", "key": "atk_rickroll"}, 400, "unknown_field"),
        ({"command": "run"}, 400, "bad_request"),
        ({"command": "start_bt_scan", "scan_type": "deauth"}, 400, "bad_request"),
    ],
)
def test_a_remote_attack_or_bad_field_is_refused(body, status, error):
    async def scenario(fake, _runner, http):
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command", json=body, headers=WRITE
        )
        assert resp.status == status
        assert (await resp.json())["error"] == error
        assert fake.received == []

    routes(scenario)


def test_a_remote_refusal_carries_only_a_known_reason():
    async def scenario(fake, _runner, http):
        fake.answers["biscuit_recon/command"] = {
            "type": "result",
            "success": False,
            "error": {"code": "command_refused", "message": "bad_mode"},
        }
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command",
            json={"command": "start_wifi_scan", "mode": "ap"},
            headers=WRITE,
        )
        assert resp.status == 422
        assert await resp.json() == {"error": "command_refused", "reason": "bad_mode"}

    routes(scenario)


def test_a_remote_command_without_the_write_header_is_refused():
    async def scenario(fake, _runner, http):
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command", json={"command": "stop_scan"}
        )
        assert resp.status == 403
        assert fake.received == []

    routes(scenario)


@pytest.mark.parametrize(
    ("body", "queued"),
    [
        ({"command": "start_bt_scan", "type": "all"}, None),
        ({"command": "start_wifi_scan", "mode": "ap"}, None),
        ({"command": "stop_scan"}, {"command": "stop_scan"}),
        (
            {"command": "connect", "address": "11:22:33:44:55:66"},
            {"command": "connect", "address": "11:22:33:44:55:66"},
        ),
        ({"command": "disconnect"}, {"command": "disconnect"}),
    ],
)
def test_a_local_command_is_queued(body, queued):
    async def scenario(_fake, runner, http):
        resp = await http.post("/app/api/control/devices/local/command", json=body, headers=WRITE)
        assert resp.status == 202
        assert runner.submitted == [queued or body]

    routes(scenario)


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}, 400),
        ({"command": "run"}, 400),
        ({"command": "set_min_rssi"}, 400),
        ({"command": "start_bt_scan", "type": "deauth"}, 400),
        ({"command": "start_wifi_scan", "mode": "sta"}, 400),
        ({"command": "stop_scan", "mode": "ap"}, 400),
        ({"command": "connect", "address": "AA:AA:AA:AA:AA:AA"}, 404),
    ],
)
def test_a_local_attack_or_unknown_target_is_refused(body, status):
    async def scenario(_fake, runner, http):
        resp = await http.post("/app/api/control/devices/local/command", json=body, headers=WRITE)
        assert resp.status == status
        assert runner.submitted == []

    routes(scenario)


def test_the_module_offers_only_the_core_device_commands():
    from biscuit_bridge.commands import DEVICE_COMMANDS

    assert set(ha_devices.DEVICE_COMMANDS) == DEVICE_COMMANDS


# -- configuration ---------------------------------------------------------------


def test_the_setting_is_off_by_default_and_must_be_a_boolean(tmp_path, monkeypatch):
    from biscuit_bridge.config import load

    monkeypatch.setenv("MAC_HASH_KEY", "00" * 32)
    path = tmp_path / "bridge.toml"
    path.write_text("", encoding="utf-8")
    assert load(str(path)).homeassistant.devices is False
    path.write_text("[homeassistant]\ndevices = true\n", encoding="utf-8")
    assert load(str(path)).homeassistant.devices is True
    path.write_text('[homeassistant]\ndevices = "yes"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"homeassistant\.devices"):
        load(str(path))
