"""What the integration puts on record about commands, and when it cannot (docs/audit-log.md)."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fakes import ADDRESS, FakeClient
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from on_record import on_record
from test_capture_in_app import until
from test_websocket import (
    ATTACK,
    REGION,
    accept_terms,
    add_entry,
    call,
    device_id,
)

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar import link as link_keeper
from custom_components.the_cookie_jar.const import (
    AUDIT_LOG_FILENAME,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.the_cookie_jar.core import audit
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

PASSWORD = "a-made-up-passphrase"


@pytest.fixture
async def armed(hass, link):
    """A Biscuit with every interlock open."""
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION})
    await accept_terms(hass)
    yield entry
    assert await hass.config_entries.async_unload(entry.entry_id)


async def run(hass, entry, key: str, *, args: str = "", context: Context | None = None) -> str:
    """Call the action; why it came to nothing, "" when it was sent."""
    data = {"device_id": device_id(hass, entry), "key": key, "args": args, "confirm": key}
    try:
        await hass.services.async_call(DOMAIN, "run_command", data, blocking=True, context=context)
    except HomeAssistantError as error:
        return str(error)
    return ""


async def test_an_action_is_on_record_under_the_id_of_who_called_it(hass, link, armed):
    owner = await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    other = await hass.auth.async_create_user("Other", group_ids=[GROUP_ID_ADMIN])
    assert owner.is_owner and not other.is_owner  # an administrator like the owner
    assert await run(hass, armed, ATTACK, context=Context(user_id=other.id)) == ""
    assert await run(hass, armed, ATTACK, context=Context()) == ""  # an automation
    assert "bad_value" in await run(
        hass, armed, "atk_bt_airtag", args="target=x", context=Context(user_id=other.id)
    )
    records = on_record(hass)
    assert [(r["event"], r["source"], r["user"]) for r in records] == [
        ("attempt", "action", other.id),
        ("sent", "action", other.id),
        ("attempt", "action", None),
        ("sent", "action", None),
        ("refused", "action", other.id),
    ]
    assert len({r["id"] for r in records}) == 3
    assert {r["device"] for r in records} == {ADDRESS}
    assert "Other" not in str(records)


async def test_who_is_not_an_administrator_is_on_record_too(hass, link, armed):
    """Also when a script stands between, which runs as who started it."""
    await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    somebody = await hass.auth.async_create_user("Somebody", group_ids=[GROUP_ID_USER])
    before = len(link.client.writes)
    for context in (
        Context(user_id=somebody.id),
        Context(user_id=somebody.id, parent_id=Context().id),
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                "run_command",
                {"device_id": device_id(hass, armed), "key": "bond_clearall"},
                blocking=True,
                context=context,
            )
    assert len(link.client.writes) == before
    about = ("event", "detail", "source", "user", "device")
    assert [tuple(r[name] for name in about) for r in on_record(hass)] == [
        ("refused", "admin_required", "action", somebody.id, ADDRESS)
    ] * 2


async def test_the_bluetooth_scan_action_counts_as_an_action(hass, link, armed, monkeypatch):
    """And not as the app, whose scans would then go on in turns over it."""
    callers = []

    async def noted(*_args, caller, **_kwargs) -> None:
        callers.append(caller)

    monkeypatch.setattr(integration, "async_run_command", noted)
    data = {"device_id": device_id(hass, armed)}
    somebody = Context(user_id="0123456789abcdef" * 2)
    await hass.services.async_call(DOMAIN, "start_bt_scan", data, blocking=True, context=somebody)
    assert callers == [audit.Caller(audit.ACTION, somebody.user_id)]


@pytest.fixture
async def as_the_app(hass, hass_ws_client):
    """Asks as the app does, which signs in as the Supervisor, a system user."""
    supervisor = await hass.auth.async_create_system_user("Supervisor", group_ids=[GROUP_ID_ADMIN])
    token = await hass.auth.async_create_refresh_token(supervisor)
    client = await hass_ws_client(hass, hass.auth.async_create_access_token(token))

    async def ask(what: str, **fields) -> str:
        """The reason of a refusal, or "" when it was done."""
        reply = await call(client, type=f"the_cookie_jar/{what}", **fields)
        if reply["success"]:
            return ""
        return f"{reply['error']['code']}: {reply['error']['message']}"

    return ask


async def test_the_app_says_who_asked(hass, hass_ws_client, link, armed, as_the_app):
    """Somebody who signs in without the app is who they signed in as, whatever they say."""
    asked = await hass.auth.async_create_user("Asked", group_ids=[GROUP_ID_ADMIN])
    attack = {"device_id": device_id(hass, armed), "key": ATTACK, "confirm": ATTACK}
    window = {"device_id": attack["device_id"]}
    assert await as_the_app("command", **attack, user=asked.id) == ""
    assert await as_the_app("command", **attack) == ""  # a bridge that does not know it
    assert await as_the_app("capture/start", **window, user=asked.id) == ""
    somebody = await hass_ws_client(hass)
    reply = await call(somebody, type="the_cookie_jar/command", **attack, user=asked.id)
    assert reply["success"], reply
    records = [r for r in on_record(hass) if r["event"] != "sent"]
    assert {r["source"] for r in records} == {"proxied"}
    assert [r["user"] for r in records[:3]] == [asked.id, None, asked.id]
    assert audit.user_id(records[3]["user"]) and records[3]["user"] != asked.id


async def test_whom_the_app_names_has_to_be_an_administrator(hass, link, armed, as_the_app):
    """For what is not for everyone, as with the action (ADR-0036)."""
    await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    somebody = await hass.auth.async_create_user("Somebody", group_ids=[GROUP_ID_USER])
    left = await hass.auth.async_create_user("Left", group_ids=[GROUP_ID_ADMIN])
    await hass.auth.async_update_user(left, is_active=False)
    device = device_id(hass, armed)
    before = len(link.client.writes)
    for user in (somebody.id, left.id, "0123456789abcdef" * 2):
        for what, fields in (
            ("command", {"key": ATTACK, "confirm": ATTACK}),
            ("capture/start", {}),
        ):
            refusal = await as_the_app(what, device_id=device, user=user, **fields)
            assert refusal == "command_refused: admin_required"
        assert [(r["event"], r["detail"], r["user"]) for r in on_record(hass)[-2:]] == [
            ("refused", "admin_required", user)
        ] * 2
    assert len(link.client.writes) == before
    assert armed.runtime_data.capture.running is False
    assert await as_the_app("command", device_id=device, user=somebody.id, key="scan_ap") == ""


@pytest.mark.parametrize("user", ["", "A Person", "0123456789abcdef" * 2 + "\n", 5, None])
async def test_only_the_id_of_a_user_is_taken_for_one(hass, link, armed, as_the_app, user):
    refusal = await as_the_app(
        "command", device_id=device_id(hass, armed), key="scan_ap", user=user
    )
    assert refusal.startswith("invalid_format")


async def test_an_attack_that_cannot_be_put_on_record_is_not_sent(hass, link, armed):
    Path(hass.config.path(AUDIT_LOG_FILENAME)).mkdir()
    before = len(link.client.writes)
    assert await run(hass, armed, ATTACK) == f"command refused: {audit.AUDIT_UNAVAILABLE}"
    assert link.client.writes[before:] == []
    others = ["scan_all", "wardrive", "sniff_pmkid", "portal_list", "karma_stop", "stopscan"]
    for key in others:
        assert await run(hass, armed, key) == "", key
    assert len(link.client.writes[before:]) == len(others)


class Disk:
    """Forces lines to disk only when it is told to."""

    def __init__(self, monkeypatch) -> None:
        self.asked, self.goes_on = threading.Event(), threading.Event()
        monkeypatch.setattr(os, "fsync", self._fsync)

    def _fsync(self, _fd: int) -> None:
        self.asked.set()
        assert self.goes_on.wait(10)


@pytest.fixture
def disk(hass, armed, monkeypatch):
    disk = Disk(monkeypatch)
    yield disk
    disk.goes_on.set()


def events(hass) -> list[tuple[str, str, str]]:
    return [(r["command"], r["event"], r["detail"]) for r in on_record(hass)]


async def test_an_attack_waits_for_the_disk_and_nothing_else_does(
    hass, link, armed, disk, monkeypatch
):
    before = len(link.client.writes)
    attack = hass.async_create_task(run(hass, armed, ATTACK))
    await until(disk.asked.is_set)
    others = ["scan_all", "wardrive", "portal_list"]
    for key in others:
        assert await run(hass, armed, key) == "", key
    assert not attack.done() and len(link.client.writes[before:]) == len(others)
    disk.goes_on.set()
    assert await attack == ""
    assert len(link.client.writes[before:]) == len(others) + 1
    # And not for ever.
    monkeypatch.setattr(audit, "WAIT_SECONDS", 0.01)
    disk.goes_on.clear()
    assert await run(hass, armed, ATTACK) == f"command refused: {audit.AUDIT_UNAVAILABLE}"
    assert len(link.client.writes[before:]) == len(others) + 1
    disk.goes_on.set()
    assert events(hass)[-2:] == [
        (ATTACK, "attempt", ""),
        (ATTACK, "failed", audit.AUDIT_UNAVAILABLE),
    ]


@pytest.mark.parametrize("held", ["terms", "record"])
@pytest.mark.parametrize("stop", ["stop_scan", "the button", "stopscan", "karma_stop"])
async def test_a_stop_is_not_overtaken_by_an_attack_that_still_waits(
    hass, link, armed, disk, monkeypatch, stop, held
):
    """Whoever presses Stop means whatever was asked for before, sent or not."""
    if held == "terms":
        reads = AcceptanceLedger.is_accepted
        waits, _ = disk._fsync, disk.goes_on
        monkeypatch.setattr(AcceptanceLedger, "is_accepted", lambda *args: waits(0) or reads(*args))
    before = len(link.client.writes)
    attack = hass.async_create_task(run(hass, armed, ATTACK))
    await until(disk.asked.is_set)
    if stop == "stop_scan":
        data = {"device_id": device_id(hass, armed)}
        await hass.services.async_call(DOMAIN, "stop_scan", data, blocking=True)
    elif stop == "the button":
        [button] = [
            entity.entity_id
            for entity in er.async_entries_for_config_entry(er.async_get(hass), armed.entry_id)
            if entity.domain == "button" and "stop" in entity.unique_id
        ]
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    else:
        assert await run(hass, armed, stop) == ""
    stopped = link.client.writes[before:]
    assert len(stopped) == 1  # and the disk still hangs
    disk.goes_on.set()
    assert await attack == "command refused: stopped_meanwhile"
    assert link.client.writes[before:] == stopped
    assert (ATTACK, "failed", "stopped_meanwhile") in events(hass)
    # What is asked for afterwards is wanted.
    assert await run(hass, armed, ATTACK) == ""


@pytest.mark.parametrize("calls_off", ["stop_scan", "release"])
async def test_an_attack_that_waits_for_the_connection_can_still_be_called_off(
    hass, link, armed, calls_off
):
    link.hold = asyncio.Event()
    link.drop()
    # Something else is on its way as well, and is no attack: it goes out before the Stop.
    scan = hass.async_create_task(run(hass, armed, "scan_all"))
    await until(lambda: link.establishing == 2)
    attack = hass.async_create_task(run(hass, armed, ATTACK))
    await until(lambda: (ATTACK, "attempt", "") in events(hass))
    what = {"stop_scan": integration.async_stop_scan, "release": integration.async_release}
    calling_off = hass.async_create_task(what[calls_off](hass, armed))
    for _ in range(6):  # it has begun, and waits for the connection as well
        await asyncio.sleep(0)
    link.hold.set()
    assert await attack == "command refused: stopped_meanwhile"
    assert await scan == ""
    await calling_off
    stopped = [b"CMD:stopscan:"] if calls_off == "stop_scan" else []
    assert link.client.writes == [b"CMD:scanall:", *stopped]
    assert (ATTACK, "failed", "stopped_meanwhile") in events(hass)
    assert armed.runtime_data.connected is (calls_off == "stop_scan")
    assert (armed.runtime_data.released_for > 0) is (calls_off == "release")


async def test_an_attack_that_waits_for_its_record_does_not_take_a_released_biscuit_back(
    hass, link, armed, disk
):
    attack = hass.async_create_task(run(hass, armed, ATTACK))
    await until(disk.asked.is_set)
    await integration.async_release(hass, armed)
    disk.goes_on.set()
    assert await attack == "command refused: stopped_meanwhile"
    assert (link.establishing, armed.runtime_data.connected) == (1, False)
    assert armed.runtime_data.released_for > 0


async def test_an_attack_that_is_called_off_does_not_even_connect(hass, link, armed):
    link.hold = asyncio.Event()
    with patch.object(link_keeper, "CHECK_SECONDS", 0):
        link.drop()
        await until(lambda: link.establishing == 2)  # Home Assistant, by itself
    attack = hass.async_create_task(run(hass, armed, ATTACK))
    await until(lambda: (ATTACK, "attempt", "") in events(hass))
    await integration.async_release(hass, armed)
    assert await attack == "command refused: stopped_meanwhile"
    assert (link.establishing, len(link.clients)) == (2, 1)


@pytest.mark.parametrize("held", ["the record", "the link"])
async def test_an_action_that_is_cancelled_has_an_outcome(
    hass, link, armed, disk, monkeypatch, held
):
    """An automation that is started again while it runs, for one."""
    before = len(link.client.writes)
    if held == "the link":
        disk.goes_on.set()
        disk.asked.clear()

        async def never(*_args, **_kwargs):
            disk.asked.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(link.client, "write_gatt_char", never)
    waiting = hass.async_create_task(run(hass, armed, ATTACK))
    await until(lambda: disk.asked.is_set() and (held == "the record" or events(hass)))
    await asyncio.sleep(0.01)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    disk.goes_on.set()
    assert events(hass) == [(ATTACK, "attempt", ""), (ATTACK, "failed", "cancelled")]
    assert len(link.client.writes) == before


@pytest.mark.parametrize("key", [ATTACK, "wardrive", "bond_clearall"])
async def test_what_fails_on_the_way_is_not_on_record_as_sent(hass, link, armed, monkeypatch, key):
    async def lost(*_args, **_kwargs):
        raise OSError("the link went")

    monkeypatch.setattr(link.client, "write_gatt_char", lost)
    assert "could not send" in await run(hass, armed, key)
    attempt, failed = on_record(hass)
    assert (attempt["event"], failed["event"], failed["detail"]) == (
        "attempt",
        "failed",
        "send_failed",
    )
    assert attempt["id"] == failed["id"]


@pytest.mark.parametrize("works", [True, False], ids=["sent", "failed"])
@pytest.mark.parametrize(
    ("key", "more"), [("portal_remote", ""), ("portal_download", ",file=page.html")]
)
async def test_a_password_reaches_the_biscuit_and_nothing_else(
    hass, hass_ws_client, link, armed, monkeypatch, caplog, key, more, works
):
    async def lost(*_args, **_kwargs):
        raise OSError("the link went")

    args = f"ssid=Example,password={PASSWORD}{more}"
    client = await hass_ws_client(hass)
    if not works:
        monkeypatch.setattr(FakeClient, "write_gatt_char", lost)
    reply = await call(
        client,
        type="the_cookie_jar/capture/start",
        device_id=device_id(hass, armed),
        seconds=60,
        lines=100,
    )
    assert reply["success"], reply
    before = len(link.client.writes)
    said = []
    with caplog.at_level(logging.DEBUG, logger="custom_components.the_cookie_jar"):
        for wrong in ("", ",wrong=1"):
            said.append(await run(hass, armed, key, args=args + wrong))
            message = {"key": key, "args": args + wrong, "confirm": key}
            reply = await call(
                client,
                type="the_cookie_jar/command",
                device_id=device_id(hass, armed),
                **message,
            )
            said.append(str(reply))
    sent = link.client.writes[before:]
    assert [PASSWORD.encode() in frame for frame in sent] == ([True, True] if works else [])
    said.append(str(on_record(hass)))
    window = await call(
        client, type="the_cookie_jar/capture/fetch", device_id=device_id(hass, armed)
    )
    assert [line["dir"] for line in window["result"]["items"]] == ["tx", "tx"]
    said.append(str(window))
    ours = [r for r in caplog.records if r.name.startswith("custom_components.the_cookie_jar")]
    said.extend(record.getMessage() for record in ours)
    assert "password=(hidden)" in said[4] and any("AUDIT" in text for text in said[5:])
    assert not [text for text in said if PASSWORD in text]


async def test_arguments_that_are_too_long_are_refused_and_not_quoted(
    hass, hass_ws_client, link, armed, caplog
):
    """Home Assistant quotes what does not fit the description of a command in its log."""
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="the_cookie_jar/command",
        device_id=device_id(hass, armed),
        key="portal_remote",
        args=f"ssid={'x' * 5000},password={PASSWORD}",
        confirm="portal_remote",
    )
    assert reply["error"] == {"code": "command_refused", "message": "value_too_long"}
    assert events(hass) == [("portal_remote", "refused", "value_too_long")]
    # At DEBUG it shows whatever it receives, which nobody else can prevent.
    logged = [r.getMessage() for r in caplog.records if r.levelno > logging.DEBUG]
    assert logged and not [text for text in logged if PASSWORD in text]
