"""The app's client for Biscuits that Home Assistant reaches (ADR-0016).

A stand-in for Home Assistant's WebSocket API (as the Supervisor's proxy
serves it) answers the two ``the_cookie_jar`` commands. The tests drive the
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

from biscuit_bridge import __version__, handshake  # noqa: E402
from biscuit_bridge.catalogue import INDEX, STOP_COMMANDS  # noqa: E402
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


UNKNOWN_COMMAND = {
    "type": "result",
    "success": False,
    "error": {"code": "unknown_command", "message": "Unknown command."},
}
NOT_FOUND = {
    "type": "result",
    "success": False,
    "error": {"code": "not_found", "message": "unknown_device"},
}


class FakeHomeAssistant:
    """Home Assistant's WebSocket API, as far as these two commands go."""

    def __init__(self) -> None:
        self.devices: list[Any] = [biscuit()]
        self.api: Any = handshake.API  # which version of the commands it speaks; None: says none
        self.oldest: Any = handshake.API_OLDEST  # and the oldest it works with
        self.received: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.connections = 0
        self.accept_token = True
        self.integration = "the_cookie_jar"  # the name its commands have
        # What `manifest/get` says is loaded, by domain: a version, or not there.
        self.loaded: dict[str, str] = {}
        self.left_behind: Any = []  # config entries under the old name
        self.added: Any = []  # and under its name
        # Biscuits the old integration has while the new one runs as well.
        self.not_taken_over: list[Any] = []
        self.hello: dict[str, Any] = {"type": "auth_required", "ha_version": "2026.12.2"}
        # command type -> the whole answer (without id), a function of the
        # message that gives one, or None for the default
        self.answers: dict[str, Any] = {}
        self.close_after_auth = False
        self.stray_before_answer = False
        self.close_on = ""  # a message type it answers by going away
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
            if message["type"] == self.close_on:
                await ws.close()
                break
            if self.stray_before_answer:
                await ws.send_json({"id": message["id"] + 100, "type": "event", "event": {}})
            domain, _, command = message["type"].partition("/")
            answer = self.answers.get(message["type"])
            if message["type"] == "manifest/get":
                version = self.loaded.get(message["integration"])
                answer = (
                    {"type": "result", "success": True, "result": {"version": version}}
                    if version is not None
                    else {"type": "result", "success": False, "error": {"code": "not_found"}}
                )
            elif message["type"] == "config_entries/get":
                entries = {"biscuit_recon": self.left_behind, "the_cookie_jar": self.added}
                result = entries[message["domain"]]
                answer = {"type": "result", "success": True, "result": result}
            elif message["type"] == "call_service":
                answer = answer or {"type": "result", "success": True, "result": {}}
            elif domain == "biscuit_recon" and self.not_taken_over:
                if command == "devices":
                    devices = {"devices": self.not_taken_over}
                    answer = {"type": "result", "success": True, "result": devices}
                elif all(d["device_id"] != message["device_id"] for d in self.not_taken_over):
                    answer = NOT_FOUND
            elif domain != self.integration:
                answer = UNKNOWN_COMMAND
            if callable(answer):
                answer = answer(message)
            if answer is None:
                if command == "devices":
                    listed: dict[str, Any] = {"devices": self.devices}
                    if domain == "the_cookie_jar" and self.api is not None:
                        listed.update(api=self.api, oldest=self.oldest)
                    answer = {"type": "result", "success": True, "result": listed}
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

    @property
    def asked(self) -> list[dict[str, Any]]:
        """What was asked of it but for the list, which comes first on every connection."""
        return [m for m in self.received if not m["type"].endswith("/devices")]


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
        [message] = fake.asked
        assert message == {
            "id": message["id"],
            "type": "the_cookie_jar/command",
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
        fake.answers["the_cookie_jar/command"] = {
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
        {"type": "result", "success": True, "result": {"api": 1, "devices": "many"}},
        {"type": "result", "success": True, "result": {"api": 1}},
        {"type": "result", "success": True, "result": None},
        {"type": "pong"},
        "not json",
        "[1, 2]",
    ],
)
def test_a_malformed_list_is_a_bad_response(answer):
    async def scenario(fake, client, _server):
        fake.answers["the_cookie_jar/devices"] = answer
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
        fake.answers["the_cookie_jar/command"] = {
            "type": "result",
            "success": False,
            "error": error,
        }
        with pytest.raises(HaDevicesError) as err:
            await client.command(DEVICE_ID, "stopscan")
        assert (err.value.code, err.value.reason) == (code, reason)

    run(scenario)


# -- the integration under its old name (ADR-0034) ---------------------------------


def test_an_integration_not_renamed_yet_is_driven_all_the_same():
    async def scenario(fake, client, _server):
        fake.integration = "biscuit_recon"
        fake.answers["biscuit_recon/observations"] = heard_answer()
        assert [d["device_id"] for d in await client.devices()] == [DEVICE_ID]
        assert await client.command(DEVICE_ID, "stopscan") == "stopscan"
        assert (await client.heard(DEVICE_ID))["items"] == []
        # Each thing is done once. Whether the new one is there by now is asked every
        # time; it is given nothing to do before it has said that it fits.
        assert [m["type"] for m in fake.received] == [
            "the_cookie_jar/devices",
            "biscuit_recon/devices",
            "the_cookie_jar/command",  # a Stop goes to whoever takes it
            "biscuit_recon/command",
            "the_cookie_jar/devices",
            "biscuit_recon/observations",
        ]

    run(scenario)


def test_the_new_name_is_used_as_soon_as_home_assistant_knows_it():
    async def scenario(fake, client, _server):
        fake.integration = "biscuit_recon"
        await client.command(DEVICE_ID, "stopscan")
        fake.integration = "the_cookie_jar"
        fake.received.clear()
        await client.command(DEVICE_ID, "stopscan")
        assert [m["type"] for m in fake.received] == ["the_cookie_jar/command"]

    run(scenario)


def test_while_biscuits_are_taken_over_one_by_one_none_is_lost():
    other = "b" * 32

    async def scenario(fake, client, _server):
        attic = biscuit(device_id=other, name="Attic", address="AA:BB:CC:00:00:02")
        fake.not_taken_over = [attic]
        fake.answers["the_cookie_jar/command"] = lambda message: (
            None if message["device_id"] == DEVICE_ID else NOT_FOUND
        )
        assert [d["device_id"] for d in await client.devices()] == [other, DEVICE_ID]
        fake.received.clear()
        assert await client.command(other, "stopscan") == "stopscan"
        assert await client.command(DEVICE_ID, "stopscan") == "stopscan"
        assert [(m["type"], m["device_id"]) for m in fake.received] == [
            ("the_cookie_jar/command", other),
            ("biscuit_recon/command", other),
            ("the_cookie_jar/command", DEVICE_ID),
        ]
        # One that neither has is not found, whatever the old name says.
        for left in (fake.not_taken_over, []):
            fake.not_taken_over = left
            with pytest.raises(HaDevicesError) as err:
                await client.command("c" * 32, "stopscan")
            assert err.value.code == "ha_device_not_found"

    run(scenario)


def test_a_biscuit_in_both_is_shown_once_as_the_new_integrations():
    """Home Assistant 2024.12 makes one device of the two, with one id; later ones do not."""

    async def scenario(fake, client, _server):
        for device_id in (DEVICE_ID, "b" * 32):
            fake.not_taken_over = [biscuit(device_id=device_id, connected=False)]
            (only,) = await client.devices()
            assert (only["device_id"], only["connected"]) == (DEVICE_ID, True)

    run(scenario)


def test_each_says_which_version_of_the_commands_it_speaks():
    async def scenario(fake, client, _server):
        assert client.fit is None  # not asked yet
        await client.devices()
        assert client.fit == "yes"
        said = {m["type"]: {k: v for k, v in m.items() if k != "id"} for m in fake.received}
        assert said["the_cookie_jar/devices"] == {
            "type": "the_cookie_jar/devices",
            "api": handshake.API,
            "oldest": handshake.API_OLDEST,
            "version": __version__,
        }
        # The one under the old name takes no such fields, and refuses a message with them.
        assert said["biscuit_recon/devices"] == {"type": "biscuit_recon/devices"}

    run(scenario)


@pytest.mark.parametrize("api", [None, 0, -1, "1", True, 1.0])
def test_an_integration_too_old_for_this_app_is_not_used(api):
    async def scenario(fake, client, _server):
        fake.api = api
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert (err.value.code, client.fit) == ("integration_outdated", "older")
        for ask in (client.heard(DEVICE_ID), client.command(DEVICE_ID, "scan_ap")):
            with pytest.raises(HaDevicesError) as err:
                await ask
            assert err.value.code == "integration_outdated"
        assert len(fake.received) == 1
        # Judged again each time: it may have been updated since.
        fake.api = handshake.API
        assert len(await client.devices()) == 1
        assert client.fit == "yes"

    run(scenario)


def test_one_that_refuses_what_the_app_says_of_itself_is_too_old():
    """Home Assistant does not pass on a message with a field that the integration lacks."""

    async def scenario(fake, client, _server):
        fake.answers["the_cookie_jar/devices"] = {
            "type": "result",
            "success": False,
            "error": {"code": "invalid_format", "message": "extra keys not allowed"},
        }
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert (err.value.code, client.fit) == ("integration_outdated", "older")

    run(scenario)


def test_an_integration_that_gave_up_this_app_is_not_used():
    async def scenario(fake, client, _server):
        fake.api, fake.oldest = handshake.API + 2, handshake.API + 1
        for ask in (client.devices, lambda: client.command(DEVICE_ID, "scan_ap")):
            with pytest.raises(HaDevicesError) as err:
                await ask()
            assert (err.value.code, client.fit) == ("app_outdated", "behind")
        assert not fake.asked

    run(scenario)


STOPS = sorted(key for key, spec in INDEX.items() if spec.command in STOP_COMMANDS)


@pytest.mark.parametrize("api", [None, 9])
@pytest.mark.parametrize("known", [False, True])
def test_stopping_is_never_held_back(api, known):
    """Whatever the versions, and whether or not they have been compared."""

    async def scenario(fake, client, _server):
        fake.api = fake.oldest = api
        if known:
            with pytest.raises(HaDevicesError):
                await client.devices()
        fake.received.clear()
        for key in STOPS:
            assert await client.command(DEVICE_ID, key) == key
        assert [m["key"] for m in fake.received] == STOPS
        for ended in ("capture/stop", "capture/clear", "observations/clear"):
            fake.answers[f"the_cookie_jar/{ended}"] = {
                "type": "result",
                "success": True,
                "result": {},
            }
        await client.capture_stop(DEVICE_ID)
        await client.capture_clear(DEVICE_ID)
        await client.heard_clear(DEVICE_ID)
        assert len(fake.received) == len(STOPS) + 3

    assert {"stopscan", "stopscan_f", "portal_stop", "karma_stop"} <= set(STOPS)
    run(scenario)


def test_the_versions_are_compared_before_anything_else_is_asked():
    """Also by a page that was open before the app was updated, and once per connection."""

    async def scenario(fake, client, server):
        await client.command(DEVICE_ID, "scan_ap")
        await client.command(DEVICE_ID, "scan_ap")
        kinds = [m["type"].partition("/")[2] for m in fake.received]
        assert kinds == ["devices", "command", "command"]
        # Home Assistant was restarted, and has an earlier integration since.
        fake.api, fake.close_on = None, "the_cookie_jar/command"
        with pytest.raises(HaDevicesError, match="ha_unavailable"):
            await client.command(DEVICE_ID, "scan_ap")
        fake.close_on = ""
        with pytest.raises(HaDevicesError, match="integration_outdated"):
            await client.command(DEVICE_ID, "scan_ap")
        assert len(fake.asked) == 3

    run(scenario)


def test_an_integration_that_appears_later_is_compared_first():
    """It registers its commands once it is set up, on a connection that is open by then."""

    async def scenario(fake, client, _server):
        fake.integration = ""
        with pytest.raises(HaDevicesError, match="integration_missing"):
            await client.command(DEVICE_ID, "scan_ap")
        fake.integration = "the_cookie_jar"
        fake.api = fake.oldest = 9
        for ask in (
            client.command(DEVICE_ID, "scan_ap"),
            client.heard(DEVICE_ID),
            client.capture_start(DEVICE_ID, seconds=1, lines=1),
        ):
            with pytest.raises(HaDevicesError, match="app_outdated"):
                await ask
        assert [m["type"] for m in fake.asked] == ["biscuit_recon/command"]
        assert fake.connections == 1

    run(scenario)


def test_what_was_compared_on_one_connection_is_not_done_on_the_next():
    """One request finds Home Assistant gone while another waits for its turn."""

    async def scenario(fake, client, _server):
        await client.devices()
        fake.close_on = "the_cookie_jar/devices"
        drop = client._drop

        async def dropped():
            await drop()
            # It is back at once, and has another integration.
            fake.close_on = ""
            fake.api = fake.oldest = 9

        client._drop = dropped
        first, second = await asyncio.gather(
            client.devices(), client.command(DEVICE_ID, "scan_ap"), return_exceptions=True
        )
        assert (str(first), str(second)) == ("ha_unavailable", "ha_unavailable")
        assert fake.asked == []
        with pytest.raises(HaDevicesError, match="app_outdated"):
            await client.command(DEVICE_ID, "scan_ap")
        # A Stop does not depend on it.
        await client.close()
        assert await client.command(DEVICE_ID, "stopscan") == "stopscan"

    run(scenario)


def test_an_integration_ahead_of_this_app_is_used():
    async def scenario(fake, client, _server):
        fake.api = handshake.API + 1
        assert len(await client.devices()) == 1
        assert client.fit == "newer"

    run(scenario)


def test_nothing_is_said_of_an_integration_that_does_not_answer():
    async def scenario(fake, client, _server):
        fake.api = None
        with pytest.raises(HaDevicesError):
            await client.devices()
        fake.integration = "biscuit_recon"
        await client.devices()
        assert client.fit == ""

    run(scenario)


def test_what_a_biscuit_does_is_not_known_when_nothing_says_it():
    """Not "idle": that would be a statement, and possibly a wrong one."""

    async def scenario(fake, client, _server):
        for said in (None, 7):
            fake.devices = [{**biscuit(), "scan_state": said}]
            assert (await client.devices())[0]["scan_state"] == ""

    run(scenario)


def test_an_older_integration_beside_the_new_one_is_called_older():
    """It has the Biscuit and not the command; the new one has it the other way round."""
    other = "b" * 32

    async def scenario(fake, client, _server):
        fake.not_taken_over = [biscuit(device_id=other, address="AA:BB:CC:00:00:02")]
        fake.answers["the_cookie_jar/observations"] = NOT_FOUND
        fake.answers["biscuit_recon/observations"] = UNKNOWN_COMMAND
        for device_id, code in ((other, "integration_outdated"), ("c" * 32, "ha_device_not_found")):
            with pytest.raises(HaDevicesError) as err:
                await client.heard(device_id)
            assert err.value.code == code

    run(scenario)


def test_biscuits_set_up_in_home_assistant_are_counted_by_name():
    async def scenario(fake, client, _server):
        assert (await client.added(), await client.left_behind()) == (0, 0)
        fake.left_behind = [{"source": "user"}, {"source": "ignore"}, {"source": "bluetooth"}, 1]
        fake.added = [{"source": "user", "disabled_by": "user"}]
        assert (await client.added(), await client.left_behind()) == (1, 2)
        fake.left_behind = {"user": 1}
        with pytest.raises(HaDevicesError) as err:
            await client.left_behind()
        assert err.value.code == "ha_bad_response"

    run(scenario)


def test_a_refusal_is_not_asked_again_under_the_other_name():
    async def scenario(fake, client, _server):
        fake.answers["the_cookie_jar/command"] = {
            "type": "result",
            "success": False,
            "error": {"code": "command_refused", "message": "terms_not_accepted"},
        }
        with pytest.raises(HaDevicesError):
            await client.command(DEVICE_ID, "atk_rickroll", confirm="atk_rickroll")
        assert len(fake.asked) == 1

    run(scenario)


def test_only_the_new_name_is_called_old_for_refusing_the_versions():
    """Biscuit Recon is not told them, so a refusal of its list is about something else."""

    async def scenario(fake, client, _server):
        fake.integration = "biscuit_recon"
        refused = {"success": False, "error": {"code": "invalid_format", "message": "extra keys"}}
        fake.answers["biscuit_recon/devices"] = {"type": "result", **refused}
        with pytest.raises(HaDevicesError, match="command_refused"):
            await client.devices()
        assert client.fit == ""

    run(scenario)


def test_neither_name_known_means_the_integration_is_missing():
    async def scenario(fake, client, _server):
        fake.integration = ""
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == "integration_missing"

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
        fake.answers["the_cookie_jar/observations"] = heard_answer(heard_item(), total=400)
        heard = await client.heard(DEVICE_ID)
        [message] = fake.asked
        assert message == {
            "id": message["id"],
            "type": "the_cookie_jar/observations",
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
        fake.answers["the_cookie_jar/observations"] = {
            "type": "result",
            "success": True,
            "result": answer,
        }
        assert await client.heard(DEVICE_ID) == answer

    run(scenario)


def test_a_heard_device_is_reduced_to_known_fields_of_known_types():
    async def scenario(fake, client, _server):
        fake.answers["the_cookie_jar/observations"] = heard_answer(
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
        assert (heard["total"], heard["connected"], heard["scan_state"]) == (1, False, "")
        assert heard["problem"] == ""

    run(scenario)


def test_no_more_heard_devices_are_taken_than_were_asked_for():
    async def scenario(fake, client, _server):
        fake.answers["the_cookie_jar/observations"] = heard_answer(
            *(heard_item(ref=f"{i:016x}") for i in range(301))
        )
        assert len((await client.heard(DEVICE_ID))["items"]) == 300

    run(scenario)


@pytest.mark.parametrize("result", [None, [], {"items": "many"}, {}])
def test_a_malformed_list_of_heard_devices_is_a_bad_response(result):
    async def scenario(fake, client, _server):
        fake.answers["the_cookie_jar/observations"] = {
            "type": "result",
            "success": True,
            "result": result,
        }
        with pytest.raises(HaDevicesError) as err:
            await client.heard(DEVICE_ID)
        assert err.value.code == "ha_bad_response"

    run(scenario)


def test_one_that_is_not_there_yet_is_not_called_outdated():
    """Home Assistant answers before it has set its integrations up."""

    async def scenario(fake, client, _server):
        fake.integration = ""
        for ask in (client.heard, client.heard_clear):
            with pytest.raises(HaDevicesError, match="integration_missing"):
                await ask(DEVICE_ID)

    run(scenario)


def test_an_integration_that_does_not_know_the_command_is_called_outdated():
    """It gave out the device, so it is there: the operator has to update it."""

    async def scenario(fake, _runner, http):
        fake.answers["the_cookie_jar/observations"] = UNKNOWN_COMMAND
        fake.answers["the_cookie_jar/observations/clear"] = UNKNOWN_COMMAND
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
        fake.answers["the_cookie_jar/observations"] = heard_answer(heard_item())
        fake.answers["the_cookie_jar/observations/clear"] = {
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
        assert [m["type"] for m in fake.asked] == [
            "the_cookie_jar/observations",
            "the_cookie_jar/observations/clear",
        ]

        fake.answers["the_cookie_jar/observations"] = {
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
        fake.answers["the_cookie_jar/command"] = {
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
