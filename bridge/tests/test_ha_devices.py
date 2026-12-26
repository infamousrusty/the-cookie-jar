"""The app's client for Biscuits that Home Assistant reaches (ADR-0016).

A stand-in for Home Assistant's WebSocket API (as the Supervisor's proxy
serves it) answers the two ``biscuit_recon`` commands. The tests drive the
client directly, and through the Devices view's routes.

Subjects: the handshake and the token; that a command names a catalogue key
and carries only validated fields, so the app drives a Biscuit as fully as the
integration does; that the three offensive interlocks still hold (an attack is
refused unless the terms are accepted, the master switch is on and a confirm
echoes the key) and that the gate is the integration's and the runner's, not
this interface's; that answers are reduced to known fields of known types;
that every failure becomes a known code and never echoes what Home Assistant
said; and that a dropped connection is reopened.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge.ha_devices import (  # noqa: E402
    MAX_ARGS,
    HaDevices,
    HaDevicesError,
    validate_command,
)
from biscuit_bridge.heard import HeardTable  # noqa: E402
from biscuit_bridge.parser import (  # noqa: E402
    APObservation,
    BTObservation,
    STAObservation,
)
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
        "attacks_enabled": False,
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
        # command type -> the whole answer (without id), a function of the
        # message that gives one, or None for the default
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
            if callable(answer):
                answer = answer(message)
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
                        "result": {"sent": message["key"]},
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
    "kwargs",
    [
        {},  # a benign scan, no args, no confirm
        {"args": "type=all"},  # a scan with args
        {"confirm": "atk_rickroll"},  # an attack with its confirm echo
        {"args": "ssid=Free WiFi", "confirm": "portal_start"},
    ],
)
def test_a_command_is_sent_with_its_validated_fields(kwargs):
    async def scenario(fake, client, _server):
        key = kwargs.get("confirm") or "sniffbt_all"
        assert await client.command(DEVICE_ID, key, **kwargs) == key
        [message] = fake.received
        assert message == {
            "id": message["id"],
            "type": "biscuit_recon/command",
            "device_id": DEVICE_ID,
            "key": key,
            "args": kwargs.get("args", ""),
            "confirm": kwargs.get("confirm", ""),
        }

    run(scenario)


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ((DEVICE_ID, "Atk_Rickroll", "", ""), "key"),  # upper-case is not a key
        ((DEVICE_ID, "", "", ""), "key"),
        ((DEVICE_ID, "bad key!", "", ""), "key"),
        ((DEVICE_ID, 7, "", ""), "key"),
        (("../../etc", "stopscan", "", ""), "device_id"),
        ((DEVICE_ID.upper(), "stopscan", "", ""), "device_id"),
        ((7, "stopscan", "", ""), "device_id"),
        ((DEVICE_ID, "stopscan", "x" * 481, ""), "args"),
        ((DEVICE_ID, "stopscan", 7, ""), "args"),
        ((DEVICE_ID, "stopscan", "", "x" * 65), "confirm"),
        ((DEVICE_ID, "stopscan", "", 7), "confirm"),
    ],
)
def test_a_malformed_field_is_refused_before_it_is_sent(args, field):
    with pytest.raises(HaDevicesError) as err:
        validate_command(*args)
    assert (err.value.code, err.value.reason) == ("bad_request", field)


def test_absent_args_and_confirm_default_to_empty():
    assert validate_command(DEVICE_ID, "stopscan", None, None) == {
        "device_id": DEVICE_ID,
        "key": "stopscan",
        "args": "",
        "confirm": "",
    }


def test_a_malformed_command_never_reaches_home_assistant():
    async def scenario(fake, client, _server):
        with pytest.raises(HaDevicesError):
            await client.command(DEVICE_ID, "not a key!")
        assert fake.received == []
        assert fake.connections == 0

    run(scenario)


def test_an_answer_for_another_key_is_a_bad_response():
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/command"] = {
            "type": "result",
            "success": True,
            "result": {"sent": "sniffbt_all"},
        }
        with pytest.raises(HaDevicesError) as err:
            await client.command(DEVICE_ID, "stopscan")
        assert err.value.code == "ha_bad_response"

    run(scenario)


# -- what comes back ------------------------------------------------------------


def test_a_path_that_is_not_even_text_is_unknown():
    async def scenario(fake, client, _server):
        fake.devices = [biscuit(connection_path=["proxy"])]
        [device] = await client.devices()
        assert device["connection_path"] == "unknown"

    run(scenario)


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
                attacks_enabled="on",  # only a real ``True`` enables it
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
        assert device["attacks_enabled"] is False
        assert "11:22:33:44:55:66" not in json.dumps(device)

    run(scenario)


def test_the_attack_switch_is_passed_through_when_truly_on():
    async def scenario(fake, client, _server):
        fake.devices = [biscuit(attacks_enabled=True)]
        [device] = await client.devices()
        assert device["attacks_enabled"] is True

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
        ({"code": "not_found", "message": "unknown_device"}, "ha_device_not_found", ""),
        ({"code": "unreachable", "message": "send_failed"}, "biscuit_unreachable", ""),
        (
            {"code": "command_refused", "message": "terms_not_accepted"},
            "command_refused",
            "terms_not_accepted",
        ),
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
            await client.command(DEVICE_ID, "stopscan")
        assert (err.value.code, err.value.reason) == (code, reason)

    run(scenario)


# -- what a Biscuit has heard (ADR-0028) ------------------------------------------


def heard_item(**overrides: Any) -> dict[str, Any]:
    item = {
        "ref": "0123456789abcdef",
        "kind": "ap",
        "id": "AA:BB:CC:00:00:01",
        "name": "Net",
        "detail": "[WPA2_PSK]",
        "channel": 36,
        "band": "5GHz",
        "network": "",
        "rssi": -50,
        "best": -45,
        "seen": 3,
        "first_age": 10.0,
        "last_age": 1.5,
    }
    item.update(overrides)
    return item


def heard_answer(*items: Any, **overrides: Any) -> dict[str, Any]:
    result = {
        "items": list(items),
        "total": len(items),
        "crowded_out": 0,
        "keep_seconds": 1800,
        "connected": True,
        "scan_state": "scan_all",
        "problem": "",
        **overrides,
    }
    return {"type": "result", "success": True, "result": result}


def test_what_a_biscuit_heard_is_asked_for_by_device():
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/observations"] = heard_answer(heard_item(), total=400)
        heard = await client.heard(DEVICE_ID)
        [message] = fake.received
        assert message == {
            "id": message["id"],
            "type": "biscuit_recon/observations",
            "device_id": DEVICE_ID,
            "limit": 300,
        }
        assert heard == {
            "items": [heard_item()],
            "total": 400,
            "crowded_out": 0,
            "keep_seconds": 1800,
            "connected": True,
            "scan_state": "scan_all",
            "problem": "",
        }

    run(scenario)


def test_the_list_as_the_shared_table_writes_it_arrives_whole():
    """What the table says and what this client lets through are kept in step here."""
    table = HeardTable()
    table.access_point(APObservation("Home", "66:55:44:33:22:11", 36, -50, "[WPA2_PSK]"))
    table.bluetooth(BTObservation("02:00:00:00:00:01", -60, "BLE", "Speaker"), "shown")
    table.station(
        STAObservation(mac="02:00:00:00:00:02", bssid="66:55:44:33:22:11", channel=36, rssi=2),
        "other",
    )
    answer = {
        **table.snapshot(300),
        "connected": True,
        "scan_state": "scan_all",
        "problem": "wifi_busy",
    }

    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/observations"] = {
            "type": "result",
            "success": True,
            "result": answer,
        }
        assert await client.heard(DEVICE_ID) == answer

    run(scenario)


def test_a_heard_device_is_reduced_to_known_fields_of_known_types():
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/observations"] = heard_answer(
            heard_item(
                address="66:55:44:33:22:11",
                name="Net\x1b[31m" + "x" * 100,
                detail="y" * 100,
                channel="six",
                band=5,
                network="z" * 100,
                rssi=-9999,
                best=True,
                seen=-4,
            ),
            heard_item(ref="../x"),
            heard_item(kind="car"),
            heard_item(kind=["bt"]),
            heard_item(kind={}),
            heard_item(first_age="long"),
            heard_item(last_age=float("1e300")),
            "not a device",
            total="many",
            connected="yes",
            scan_state=None,
            problem=["x"],
            extra="secret",
        )
        heard = await client.heard(DEVICE_ID)
        assert set(heard) == set(heard_answer()["result"])
        [item] = heard["items"]
        assert set(item) == set(heard_item())
        assert item["name"] == ("Net[31m" + "x" * 100)[:64]
        assert item["detail"] == "y" * 32
        assert item["network"] == "z" * 32
        assert (item["channel"], item["band"]) == (None, "")
        assert (item["rssi"], item["best"], item["seen"]) == (None, None, 0)
        assert (heard["total"], heard["connected"], heard["scan_state"]) == (1, False, "idle")
        assert heard["problem"] == ""

    run(scenario)


def test_no_more_heard_devices_are_taken_than_were_asked_for():
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/observations"] = heard_answer(
            *(heard_item(ref=f"{i:016x}") for i in range(301))
        )
        assert len((await client.heard(DEVICE_ID))["items"]) == 300

    run(scenario)


@pytest.mark.parametrize("result", [None, [], {"items": "many"}, {}])
def test_a_malformed_list_of_heard_devices_is_a_bad_response(result):
    async def scenario(fake, client, _server):
        fake.answers["biscuit_recon/observations"] = {
            "type": "result",
            "success": True,
            "result": result,
        }
        with pytest.raises(HaDevicesError) as err:
            await client.heard(DEVICE_ID)
        assert err.value.code == "ha_bad_response"

    run(scenario)


def test_an_integration_that_does_not_know_the_command_is_called_outdated():
    """It gave out the device, so it is there: the operator has to update it."""

    async def scenario(fake, _runner, http):
        refusal = {
            "type": "result",
            "success": False,
            "error": {"code": "unknown_command", "message": "Unknown command."},
        }
        fake.answers["biscuit_recon/observations"] = refusal
        fake.answers["biscuit_recon/observations/clear"] = refusal
        path = f"/app/api/control/devices/ha/{DEVICE_ID}/heard"
        for resp in (
            await http.get(path),
            await http.post(path + "/clear", json={}, headers=WRITE),
        ):
            assert resp.status == 503
            assert await resp.json() == {"error": "integration_outdated"}

    routes(scenario)


def test_the_heard_routes_ask_home_assistant_and_pass_on_the_answer():
    async def scenario(fake, _runner, http):
        fake.answers["biscuit_recon/observations"] = heard_answer(heard_item())
        fake.answers["biscuit_recon/observations/clear"] = {
            "type": "result",
            "success": True,
            "result": {"cleared": True},
        }
        path = f"/app/api/control/devices/ha/{DEVICE_ID}/heard"
        resp = await http.get(path)
        assert resp.status == 200
        assert resp.headers["Cache-Control"] == "no-store"
        assert (await resp.json())["items"] == [heard_item()]
        resp = await http.post(path + "/clear", json={}, headers=WRITE)
        assert (resp.status, await resp.json()) == (200, {"cleared": True})
        assert [m["type"] for m in fake.received] == [
            "biscuit_recon/observations",
            "biscuit_recon/observations/clear",
        ]

        fake.answers["biscuit_recon/observations"] = {
            "type": "result",
            "success": False,
            "error": {"code": "not_found", "message": "unknown_device"},
        }
        resp = await http.get(path)
        assert (resp.status, await resp.json()) == (404, {"error": "ha_device_not_found"})
        for bad in ("nope", DEVICE_ID.upper()):
            resp = await http.get(f"/app/api/control/devices/ha/{bad}/heard")
            assert (resp.status, await resp.json()) == (400, {"error": "bad_request"})

    routes(scenario)


def test_without_a_supervisor_there_is_nothing_to_hear_through():
    async def scenario(_fake, _runner, http):
        path = f"/app/api/control/devices/ha/{DEVICE_ID}/heard"
        assert (await http.get(path)).status == 404
        assert (await http.post(path + "/clear", json={}, headers=WRITE)).status == 404

    routes(scenario, with_ha=False)


# -- the Devices view's routes --------------------------------------------------


class StubRunner:
    def __init__(self, *, attacks_enabled: bool = True, terms_accepted: bool = True) -> None:
        self.submitted: list[dict[str, Any]] = []
        self.devices = [type("D", (), {"address": "11:22:33:44:55:66"})()]
        self._attacks_enabled = attacks_enabled
        self._terms_accepted = terms_accepted
        self.heard = HeardTable()
        self.heard_from = ""

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "transport": "ble",
            "devices": [{"address": "11:22:33:44:55:66", "name": "Local", "rssi": -60}],
            "connected": "",
            "scan_state": "idle",
            "counts": {"bt": 0, "ap": 0, "sta": 0},
            "last_error": "discover: No Bluetooth adapters found.\n",
            "attacks_enabled": self._attacks_enabled,
            "terms_accepted": self._terms_accepted,
        }

    async def submit_command(self, payload: dict[str, Any]) -> None:
        self.submitted.append(payload)


def routes(scenario, *, with_ha: bool = True, runner: StubRunner | None = None):
    async def inner(fake, client, _server):
        the_runner = runner or StubRunner()
        app = build_app(the_runner, ha_devices=client if with_ha else None)
        async with TestClient(TestServer(app)) as http:
            return await scenario(fake, the_runner, http)

    return run(inner)


def test_the_view_lists_both_paths_and_the_catalogue():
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
        assert body["local"]["attacks_enabled"] is True
        assert body["local"]["terms_accepted"] is True
        # The whole catalogue is offered; the view groups by category and shows
        # the offensive keys only for a Biscuit whose switch is on.
        keys = {c["key"] for c in body["catalogue"]}
        assert {"sniffbt_all", "stopscan", "atk_rickroll"} <= keys
        attack = next(c for c in body["catalogue"] if c["key"] == "atk_rickroll")
        assert attack["attack"] is True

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
            json={"key": "stopscan"},
            headers=WRITE,
        )
        assert resp.status == 404

    routes(scenario, with_ha=False)


def test_a_remote_command_is_sent():
    async def scenario(fake, _runner, http):
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command",
            json={"key": "sniffbt_all"},
            headers=WRITE,
        )
        assert resp.status == 200
        assert await resp.json() == {"sent": "sniffbt_all"}
        assert fake.received[-1]["key"] == "sniffbt_all"

    routes(scenario)


def test_a_remote_attack_is_forwarded_for_the_integration_to_gate():
    async def scenario(fake, _runner, http):
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command",
            json={"key": "atk_rickroll", "confirm": "atk_rickroll"},
            headers=WRITE,
        )
        assert resp.status == 200
        assert await resp.json() == {"sent": "atk_rickroll"}
        # The interface forwards; the integration's gated path is the authority.
        assert fake.received[-1]["key"] == "atk_rickroll"
        assert fake.received[-1]["confirm"] == "atk_rickroll"

    routes(scenario)


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        ({"key": "stopscan", "mode": "ap"}, 400, "unknown_field"),
        ({"key": "bad key!"}, 400, "bad_request"),
        ({}, 400, "bad_request"),
    ],
)
def test_a_remote_malformed_request_is_refused(body, status, error):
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
            "error": {"code": "command_refused", "message": "terms_not_accepted"},
        }
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command",
            json={"key": "atk_rickroll", "confirm": "atk_rickroll"},
            headers=WRITE,
        )
        assert resp.status == 422
        assert await resp.json() == {"error": "command_refused", "reason": "terms_not_accepted"}

    routes(scenario)


def test_a_remote_command_without_the_write_header_is_refused():
    async def scenario(fake, _runner, http):
        resp = await http.post(
            f"/app/api/control/devices/ha/{DEVICE_ID}/command", json={"key": "stopscan"}
        )
        assert resp.status == 403
        assert fake.received == []

    routes(scenario)


@pytest.mark.parametrize(
    ("body", "queued"),
    [
        (
            {"command": "run", "key": "sniffbt_all"},
            {"command": "run", "key": "sniffbt_all", "args": "", "confirm": ""},
        ),
        (
            {"command": "run", "key": "stopscan"},
            {"command": "run", "key": "stopscan", "args": "", "confirm": ""},
        ),
        (
            {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
            {"command": "run", "key": "atk_rickroll", "args": "", "confirm": "atk_rickroll"},
        ),
        (
            {"command": "connect", "address": "11:22:33:44:55:66"},
            {"command": "connect", "address": "11:22:33:44:55:66"},
        ),
        ({"command": "disconnect"}, {"command": "disconnect"}),
        # A search for Biscuits in range, asked for now instead of waiting for
        # the bridge's own next round.
        ({"command": "discover"}, {"command": "discover"}),
    ],
)
def test_a_local_command_is_queued(body, queued):
    async def scenario(_fake, runner, http):
        resp = await http.post("/app/api/control/devices/local/command", json=body, headers=WRITE)
        assert resp.status == 202
        assert runner.submitted == [queued]

    routes(scenario)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        # An attack without its confirm echo is refused by the planner.
        ({"command": "run", "key": "atk_rickroll"}, "attack_requires_confirm"),
        # An unknown key is refused.
        ({"command": "run", "key": "not_a_key"}, "unknown_key"),
    ],
)
def test_a_local_run_is_refused_by_the_planner(body, reason):
    async def scenario(_fake, runner, http):
        resp = await http.post("/app/api/control/devices/local/command", json=body, headers=WRITE)
        assert resp.status == 422
        assert await resp.json() == {"error": "command_refused", "reason": reason}
        assert runner.submitted == []

    routes(scenario)


def test_a_local_attack_is_refused_when_the_terms_are_not_accepted():
    runner = StubRunner(attacks_enabled=True, terms_accepted=False)

    async def scenario(_fake, the_runner, http):
        resp = await http.post(
            "/app/api/control/devices/local/command",
            json={"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
            headers=WRITE,
        )
        assert resp.status == 422
        assert (await resp.json()) == {"error": "command_refused", "reason": "terms_not_accepted"}
        assert the_runner.submitted == []

    routes(scenario, runner=runner)


def test_a_local_attack_is_refused_when_the_master_switch_is_off():
    runner = StubRunner(attacks_enabled=False, terms_accepted=True)

    async def scenario(_fake, the_runner, http):
        resp = await http.post(
            "/app/api/control/devices/local/command",
            json={"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
            headers=WRITE,
        )
        assert resp.status == 422
        assert (await resp.json()) == {"error": "command_refused", "reason": "attacks_disabled"}
        assert the_runner.submitted == []

    routes(scenario, runner=runner)


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"command": "run"}, 400),  # no key
        ({"command": "run", "key": "bad key!"}, 400),
        ({"command": "run", "key": "stopscan", "address": "x"}, 400),  # stray field
        ({"command": "set_min_rssi"}, 400),  # not a run/conn command
        ({"command": "connect", "address": "AA:AA:AA:AA:AA:AA"}, 404),  # not discovered
        ({"command": "connect"}, 400),  # no address
        ({"command": "disconnect", "address": "x"}, 400),  # stray field
        ({"command": "discover", "address": "x"}, 400),  # stray field
        ({"command": ["discover"]}, 400),  # not a name at all
        ({"command": {}}, 400),
        ({}, 400),
    ],
)
def test_a_local_malformed_or_unknown_target_is_refused(body, status):
    async def scenario(_fake, runner, http):
        resp = await http.post("/app/api/control/devices/local/command", json=body, headers=WRITE)
        assert resp.status == status
        assert runner.submitted == []

    routes(scenario)


@pytest.mark.parametrize(
    ("sent", "status", "error"),
    [
        ({"data": "command=discover"}, 415, "json_required"),
        ({"data": b"{not json", "headers": {"Content-Type": "application/json"}}, 400, None),
        ({"data": b"[]", "headers": {"Content-Type": "application/json"}}, 400, None),
    ],
)
def test_a_local_command_that_is_not_a_json_object_is_refused(sent, status, error):
    async def scenario(_fake, runner, http):
        resp = await http.post(
            "/app/api/control/devices/local/command",
            data=sent["data"],
            headers={**WRITE, **sent.get("headers", {})},
        )
        assert resp.status == status
        if error is not None:
            assert await resp.json() == {"error": error}
        assert runner.submitted == []

    routes(scenario)


@pytest.mark.parametrize(
    ("path", "extra"),
    [("local/command", {"command": "run"}), (f"ha/{DEVICE_ID}/command", {})],
)
def test_arguments_that_are_too_long_are_refused_by_that_name(path, extra):
    async def scenario(fake, runner, http):
        resp = await http.post(
            f"/app/api/control/devices/{path}",
            json={**extra, "key": "sniffbt", "args": "x" * (MAX_ARGS + 1)},
            headers=WRITE,
        )
        assert resp.status == 400
        assert await resp.json() == {"error": "args_too_long"}
        assert runner.submitted == []
        assert fake.received == []

    routes(scenario)


def test_a_search_is_refused_on_a_bridge_that_has_no_bluetooth_transport():
    """A serial (UART) bridge has no radio to search with, so nothing is queued."""

    class SerialRunner(StubRunner):
        def state_snapshot(self) -> dict[str, Any]:
            return {**super().state_snapshot(), "transport": "uart", "devices": []}

    async def scenario(_fake, the_runner, http):
        resp = await http.post(
            "/app/api/control/devices/local/command", json={"command": "discover"}, headers=WRITE
        )
        assert resp.status == 400
        assert await resp.json() == {"error": "bad_request"}
        assert the_runner.submitted == []

    routes(scenario, runner=SerialRunner())


def test_a_local_command_without_the_write_header_is_refused():
    async def scenario(_fake, runner, http):
        resp = await http.post(
            "/app/api/control/devices/local/command", json={"command": "disconnect"}
        )
        assert resp.status == 403
        assert runner.submitted == []

    routes(scenario)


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
