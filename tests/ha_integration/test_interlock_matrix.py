"""Who may run what: every command, through the integration's doors, in every state.

The counterpart of ``bridge/tests/test_interlock_matrix.py``, held to the same two
tables in ``bridge/tests/fixtures/``. A command reaches a Biscuit of the
integration through the app (a WebSocket command), through the ``run_command``
action, or through a button on its page. A button cannot run an attack, whatever
the options say.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from conftest import REPO
from fakes import ADDRESS
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.biscuit_recon as integration
from custom_components.biscuit_recon import button
from custom_components.biscuit_recon.const import (
    AUDIT_LOG_FILENAME,
    CONF_ADDRESS,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.biscuit_recon.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

FIXTURES = REPO / "bridge" / "tests" / "fixtures"
ENTRIES = json.loads((FIXTURES / "biscuit_frames.v1.json").read_text(encoding="utf-8"))["catalogue"]
MATRIX = json.loads((FIXTURES / "interlock_matrix.v1.json").read_text(encoding="utf-8"))
BY_STATE = {
    (row["terms"], row["switch"], row["confirmation"]): row["answer"]
    for row in MATRIX["attacks"]["by_state"]
}
CONFIRMATIONS = ("none", "another's", "its own")
SENT = "sent"
REGION = "uk_eu"
REFUSED = "command refused: "

Door = Callable[[str, str, str], Awaitable[str]]


def expected(door: str, key: str, state: tuple[bool, bool, str]) -> str:
    if ENTRIES[key]["class"] != "attack":
        return MATRIX["other_commands"]
    return MATRIX["attacks"]["never"].get(door) or BY_STATE[state]


def confirmation(kind: str, key: str) -> str:
    another = "atk_beacon_random" if key != "atk_beacon_random" else "atk_rickroll"
    return {"none": "", "another's": another, "its own": key}[kind]


def records(hass) -> list[tuple]:
    """The audit log: command, attack, ok, the frame, detail."""
    path = Path(hass.config.path(AUDIT_LOG_FILENAME))
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [
        tuple(json.loads(line)[name] for name in ("command", "attack", "ok", "ble", "detail"))
        for line in lines
    ]


def outcome(key: str, answer: str) -> tuple[str, list[bytes], list[tuple]]:
    """What the answer has to come with: the frame sent, and the audit record."""
    entry, frame = ENTRIES[key], ENTRIES[key]["cases"][0]["frame"]
    attack = entry["class"] == "attack"
    if answer == SENT:
        record = (key, attack, True, frame, "sent")
        return SENT, [frame.encode()], [record] if entry["audited"] else []
    return answer, [], [(key, attack, False, "(refused)", answer)]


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
                "type": "biscuit_recon/command",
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
                hass, entry, key, args=args, confirm=confirm, allow_gated=False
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
            assert (answer, link.client.writes[frames:], records(hass)[lines:]) == outcome(
                key, expected(door, key, (terms, switch, kind))
            ), f"{key}, confirmation: {kind}"


def test_a_button_only_starts_what_listens_or_stops():
    keys = [described.command_key for described in button.offered_buttons()]
    assert [ENTRIES[key]["class"] for key in keys if key is not None] == ["listen", "listen"]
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
            hass, biscuit, key, args=ENTRIES[key]["cases"][0]["args"], confirm=key
        )
    assert on_record == list(range(1, len(audited) + 1))
