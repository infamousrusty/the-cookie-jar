"""Who may run what: every command, through the integration's doors, in every state.

The counterpart of ``bridge/tests/test_interlock_matrix.py``, held to the same two
tables in ``bridge/tests/fixtures/``. A command reaches a Biscuit of the
integration through the app (a WebSocket command, administrators only), through the
``run_command`` action, or through a button on its page. A button cannot run an
attack, whatever the options say. Somebody who is not an administrator can run what
is for everyone and nothing else (ADR-0036).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import pytest
from conftest import REPO
from fakes import ADDRESS
from harness import MockConfigEntry, MockUser
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from on_record import on_record

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar import button
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.the_cookie_jar.core import audit
from custom_components.the_cookie_jar.core.audit import Caller
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

FIXTURES = REPO / "bridge" / "tests" / "fixtures"
ENTRIES = json.loads((FIXTURES / "biscuit_frames.v1.json").read_text(encoding="utf-8"))["catalogue"]
MATRIX = json.loads((FIXTURES / "interlock_matrix.v1.json").read_text(encoding="utf-8"))
BY_STATE = {
    (row["terms"], row["switch"], row["confirmation"]): row["answer"]
    for row in MATRIX["attacks"]["by_state"]
}
FOR_EVERYONE = MATRIX["other_commands"]["for_everyone"]
OF_THE_REST = MATRIX["other_commands"]["the_rest"]
CONFIRMATIONS = ("none", "another's", "its own")
SENT = "sent"
REGION = "uk_eu"
REFUSED = "command refused: "
BY_BUTTON = Caller(audit.BUTTON)

Door = Callable[[str, str, str], Awaitable[str]]


def expected(door: str, key: str, state: tuple[bool, bool, str]) -> str:
    if ENTRIES[key]["class"] != "attack":
        return SENT if key in FOR_EVERYONE else OF_THE_REST.get(door, SENT)
    return MATRIX["attacks"]["never"].get(door) or BY_STATE[state]


def confirmation(kind: str, key: str) -> str:
    another = "atk_beacon_random" if key != "atk_beacon_random" else "atk_rickroll"
    return {"none": "", "another's": another, "its own": key}[kind]


def records(hass) -> list[tuple]:
    """The audit log: event, command, class, source, the frame, detail."""
    assert {record["device"] for record in on_record(hass)} <= {ADDRESS}
    about = ("event", "command", "class", "source", "frame", "detail")
    return [tuple(record[name] for name in about) for record in on_record(hass)]


def outcome(
    door: str, key: str, answer: str, *, again: bool = False
) -> tuple[str, list[bytes], list[tuple]]:
    """What the answer has to come with: the frame sent, and what is on record.

    ``again``: just after the same command. Of an active scan that is only counted.
    """
    entry, case = ENTRIES[key], ENTRIES[key]["cases"][0]
    source = {"app": "proxied"}.get(door, door)
    frames, records = [], [("refused", key, entry["class"], source, "", answer)]
    if answer == SENT:
        about = (key, entry["class"], source, case.get("shown", case["frame"]), "")
        frames = [case["frame"].encode()]
        records = [("attempt", *about), ("sent", *about)] if entry["audited"] else []
    if again and entry["class"] == "active":
        records = []
    return answer, frames, records


@pytest.fixture
async def biscuit(hass, link, request):
    """A loaded Biscuit, with the two lasting interlocks as the test asks."""
    terms, switch = request.param
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Biscuit",
        data={CONF_ADDRESS: ADDRESS},
        options={OPT_REGION: REGION, OPT_ATTACKS_ENABLED: switch},
    )
    entry.add_to_hass(hass)
    if terms:
        ledger = AcceptanceLedger(hass.config.config_dir)
        await hass.async_add_executor_job(
            lambda: ledger.record(device_id=ADDRESS, region=REGION, accepted_by="A Person")
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _door(hass, hass_ws_client, entry, door: str) -> Door:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)

    async def through_the_app(key: str, args: str, confirm: str) -> str:
        await client.send_json_auto_id(
            {
                "type": "the_cookie_jar/command",
                "device_id": device.id,
                "key": key,
                "args": args,
                "confirm": confirm,
            }
        )
        reply = await client.receive_json()
        if reply["success"]:
            assert reply["result"] == {"sent": key}
            return SENT
        assert reply["error"]["code"] == "command_refused"
        return reply["error"]["message"]

    async def as_an_action(key: str, args: str, confirm: str) -> str:
        data = {"device_id": device.id, "key": key, "args": args, "confirm": confirm}
        return await _answer(hass.services.async_call(DOMAIN, "run_command", data, blocking=True))

    async def by_a_button(key: str, args: str, confirm: str) -> str:
        # What a button does when pressed, with any command. Which commands there
        # are buttons for is the next test's subject.
        return await _answer(
            integration.async_run_command(
                hass, entry, key, args=args, confirm=confirm, allow_gated=False, caller=BY_BUTTON
            )
        )

    client = await hass_ws_client(hass) if door == "app" else None
    return {"app": through_the_app, "action": as_an_action, "button": by_a_button}[door]


async def _answer(asked: Awaitable[None]) -> str:
    try:
        await asked
    except HomeAssistantError as refusal:
        assert str(refusal).startswith(REFUSED)
        return str(refusal).removeprefix(REFUSED)
    return SENT


@pytest.mark.parametrize(
    "biscuit",
    [(False, False), (False, True), (True, False), (True, True)],
    ids=lambda s: f"terms {'accepted' if s[0] else 'open'}, switch {'on' if s[1] else 'off'}",
    indirect=True,
)
@pytest.mark.parametrize("door", ["app", "action", "button"])
async def test_every_command_in_every_state(hass, hass_ws_client, link, biscuit, request, door):
    terms, switch = request.node.callspec.params["biscuit"]
    ask = await _door(hass, hass_ws_client, biscuit, door)
    for key, entry in ENTRIES.items():
        for kind in CONFIRMATIONS:
            frames, lines = len(link.client.writes), len(records(hass))
            answer = await ask(key, entry["cases"][0]["args"], confirmation(kind, key))
            should = expected(door, key, (terms, switch, kind))
            assert (answer, link.client.writes[frames:], records(hass)[lines:]) == outcome(
                door, key, should, again=kind != CONFIRMATIONS[0]
            ), f"{key}, confirmation: {kind}"


async def _somebody(hass, who: str) -> Context:
    """A call by an administrator, by others who can sign in, or by nobody (an automation)."""
    if who == "automation":
        return Context()
    if who == "somebody unknown":
        return Context(user_id="0" * 32)
    if who == "administrator":
        return Context(user_id=(await hass.auth.async_get_owner()).id)
    group = {"household": GROUP_ID_USER, "read only": GROUP_ID_READ_ONLY}[who]
    user = MockUser(name=who, groups=[await hass.auth.async_get_group(group)])
    return Context(user_id=user.add_to_hass(hass).id)


@pytest.fixture
def owner(hass, local_auth) -> MockUser:
    return MockUser(is_owner=True).add_to_hass(hass)


@pytest.mark.parametrize("biscuit", [(True, True)], ids=["every interlock open"], indirect=True)
@pytest.mark.parametrize(
    ("who", "may"),
    [
        ("administrator", True),
        ("automation", True),
        ("household", False),
        ("read only", False),
        ("somebody unknown", False),
    ],
)
async def test_every_command_as_an_action_of_everybody(hass, link, owner, biscuit, who, may):
    """Even with every interlock open and the right confirmation."""
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), biscuit.entry_id)
    context = await _somebody(hass, who)
    refusal = OF_THE_REST["action, not an administrator"]
    for key, entry in ENTRIES.items():
        frames, lines = len(link.client.writes), len(records(hass))
        data = {"device_id": device.id, "args": entry["cases"][0]["args"], "confirm": key}
        answer = SENT
        try:
            await hass.services.async_call(
                DOMAIN, "run_command", {**data, "key": f" {key} "}, blocking=True, context=context
            )
        except Unauthorized as error:
            assert isinstance(error, UnknownUser) is (who == "somebody unknown")
            answer = refusal
        assert (answer, link.client.writes[frames:], records(hass)[lines:]) == outcome(
            "action", key, SENT if may or key in FOR_EVERYONE else refusal
        ), key


@pytest.mark.parametrize("biscuit", [(False, False)], ids=["as installed"], indirect=True)
async def test_everybody_may_stop_and_look_for_bluetooth_devices(hass, link, owner, biscuit):
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), biscuit.entry_id)
    for who in ("household", "read only", "automation"):
        context = await _somebody(hass, who)
        for action in ("start_bt_scan", "stop_scan"):
            await hass.services.async_call(
                DOMAIN, action, {"device_id": device.id}, blocking=True, context=context
            )
    assert link.client.writes[-6:] == [b"CMD:sniffbt:type=all", b"CMD:stopscan:"] * 3


@pytest.mark.parametrize("biscuit", [(False, False)], ids=["as installed"], indirect=True)
async def test_an_administrator_can_offer_more_with_an_automation(hass, link, owner, biscuit):
    """What the release note says: a helper button works, a script does not."""
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), biscuit.entry_id)
    wardrive = {
        "action": f"{DOMAIN}.run_command",
        "data": {"device_id": device.id, "key": "wardrive"},
    }
    assert await async_setup_component(hass, "input_button", {"input_button": {"drive": None}})
    assert await async_setup_component(
        hass, "script", {"script": {"drive": {"sequence": wardrive}}}
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "triggers": {"trigger": "state", "entity_id": "input_button.drive"},
                "actions": wardrive,
            }
        },
    )
    await hass.async_block_till_done()
    context = await _somebody(hass, "household")
    before = len(link.client.writes)
    with pytest.raises(Unauthorized):
        await hass.services.async_call("script", "drive", {}, blocking=True, context=context)
    assert link.client.writes[before:] == []
    await hass.services.async_call(
        "input_button", "press", {"entity_id": "input_button.drive"}, blocking=True, context=context
    )
    await hass.async_block_till_done()
    assert link.client.writes[before:] == [b"CMD:wardrive:"]


def test_a_button_only_starts_what_listens_or_stops():
    keys = [described.command_key for described in button.offered_buttons()]
    assert [ENTRIES[key]["class"] for key in keys if key is not None] == ["passive", "passive"]
    assert keys.count(None) == 1, "one button stops the scan"


@pytest.mark.parametrize("biscuit", [(True, True)], ids=["open"], indirect=True)
async def test_a_command_is_on_record_before_it_is_sent(hass, link, biscuit, monkeypatch):
    """So that what the Biscuit was asked to do is known, whatever happens next."""
    on_record = []
    send = link.client.write_gatt_char

    async def noted(*args, **kwargs):
        on_record.append(len(records(hass)))
        await send(*args, **kwargs)

    monkeypatch.setattr(link.client, "write_gatt_char", noted)
    audited = [key for key, entry in ENTRIES.items() if entry["audited"]]
    for key in audited:
        await integration.async_run_command(
            hass,
            biscuit,
            key,
            args=ENTRIES[key]["cases"][0]["args"],
            confirm=key,
            caller=Caller(audit.ACTION),
        )
    # The attempts so far, what came of those before, and this one.
    assert on_record == list(range(1, 2 * len(audited), 2))
