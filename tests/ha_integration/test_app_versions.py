"""The app and the integration in different versions, joined in a real Home Assistant.

The app's own client talks to this integration's own commands over a real
WebSocket. Each half has a copy of ``handshake.py``, which the tests set apart as
later releases would (ADR-0034).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from test_capture_in_app import app_client, expected_lingering_timers  # noqa: F401
from test_websocket import ATTACK, add_entry, call, device_id

BRIDGE = Path(__file__).resolve().parents[2] / "bridge"
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from biscuit_bridge import __version__ as APP_VERSION  # noqa: E402
from biscuit_bridge import ha_setup  # noqa: E402
from biscuit_bridge import handshake as app  # noqa: E402
from biscuit_bridge.ha_devices import HaDevicesError  # noqa: E402
from custom_components.the_cookie_jar.const import DOMAIN  # noqa: E402
from custom_components.the_cookie_jar.core import handshake as integration  # noqa: E402

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture
async def entry(hass, link):
    entry = await add_entry(hass)
    yield entry
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def config_api(hass):
    """Home Assistant's list of config entries; ask for it before ``app_client``."""
    assert await async_setup_component(hass, "config", {})


def said(hass) -> ir.IssueEntry | None:
    """What Home Assistant's Repairs say of the two versions."""
    return ir.async_get(hass).async_get_issue(DOMAIN, "app_version")


async def test_one_release_works_with_itself(hass, entry, config_api, app_client):  # noqa: F811
    """Every command the app has for a Biscuit, understood by the integration."""
    [biscuit] = await app_client.devices()
    assert (app_client.fit, said(hass)) == ("yes", None)
    device = device_id(hass, entry)
    assert (biscuit["device_id"], biscuit["scan_state"]) == (device, "idle")
    assert await app_client.command(device, "scan_ap") == "scan_ap"
    assert (await app_client.heard(device))["scan_state"] == "scan_ap"
    await app_client.heard_clear(device)
    with pytest.raises(HaDevicesError, match="command_refused"):
        await app_client.command(device, ATTACK, confirm=ATTACK)
    assert await app_client.command(device, "stopscan") == "stopscan"
    await app_client.capture_start(device, seconds=10, lines=100)
    assert (await app_client.capture_fetch(device, 0)).finished is False
    await app_client.capture_stop(device)
    await app_client.capture_clear(device)
    assert await app_client.loaded_version() == APP_VERSION
    assert (await app_client.added(), await app_client.left_behind()) == (1, 0)


async def test_an_app_that_is_ahead_and_still_works_with_it(hass, entry, app_client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app, "API", 2)
    assert len(await app_client.devices()) == 1
    assert app_client.fit == "yes"
    issue = said(hass)
    assert (issue.translation_key, issue.is_fixable) == ("app_newer", False)
    assert issue.translation_placeholders == {"app": APP_VERSION, "integration": APP_VERSION}
    # Updated since: the next list takes the note away.
    monkeypatch.setattr(app, "API", 1)
    await app_client.devices()
    assert said(hass) is None


async def test_an_app_that_no_longer_works_with_it(hass, entry, app_client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app, "API", 2)
    monkeypatch.setattr(app, "API_OLDEST", 2)
    with pytest.raises(HaDevicesError, match="integration_outdated"):
        await app_client.devices()
    assert said(hass).translation_key == "app_newer"
    await only_stop_goes_through(hass, entry, app_client, "integration_outdated")


async def only_stop_goes_through(hass, entry, client, refusal: str) -> None:
    device = device_id(hass, entry)
    with pytest.raises(HaDevicesError, match=refusal):
        await client.command(device, "scan_ap")
    assert await client.command(device, "stopscan") == "stopscan"


async def test_an_integration_that_no_longer_works_with_the_app(
    hass,
    entry,
    app_client,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(integration, "API", 2)
    monkeypatch.setattr(integration, "API_OLDEST", 2)
    with pytest.raises(HaDevicesError, match="app_outdated"):
        await app_client.devices()
    assert said(hass).translation_key == "app_older"
    await only_stop_goes_through(hass, entry, app_client, "app_outdated")


async def test_an_integration_that_is_ahead_and_still_works_with_the_app(
    hass,
    entry,
    app_client,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(integration, "API", 2)
    assert len(await app_client.devices()) == 1
    assert (app_client.fit, said(hass)) == ("newer", None)


async def test_the_app_running_is_enough_for_the_note(hass, entry, app_client, monkeypatch):  # noqa: F811
    """Nobody has to open the app's page for Home Assistant to say it, or to take it back."""

    async def until(note):
        async with asyncio.timeout(10):
            while (issue.translation_key if (issue := said(hass)) else None) != note:
                await asyncio.sleep(0.01)

    monkeypatch.setattr(ha_setup, "_NOW_AND_THEN", 0.01)
    running = asyncio.create_task(ha_setup.HaSetup(app_client).introduce())
    for api, note in ((2, "app_newer"), (1, None), (2, "app_newer")):
        monkeypatch.setattr(app, "API", api)
        await until(note)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running


@pytest.mark.parametrize(
    "fields",
    [
        {"api": 0, "oldest": 1},
        {"api": "1", "oldest": 1},
        {"api": 10_000, "oldest": 1},
        {"api": 1, "oldest": 0},
        {"api": 1},
        {"oldest": 1},
        {"version": 1},
        {"version": "x" * 65},
    ],
)
async def test_a_version_that_is_none_is_refused(hass, hass_ws_client, entry, fields):
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/devices", **fields)
    assert reply["error"]["code"] == "invalid_format"
    assert said(hass) is None


async def test_nothing_is_said_of_a_caller_that_names_no_version(hass, hass_ws_client, entry):
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/devices")
    answer = {key: reply["result"][key] for key in ("api", "oldest", "version")}
    assert answer == {
        "api": integration.API,
        "oldest": integration.API_OLDEST,
        "version": APP_VERSION,
    }
    assert said(hass) is None


@pytest.mark.parametrize("fit", ["older", "newer"])
async def test_the_note_has_words_for_both_versions(hass, entry, fit):
    words = await async_get_translations(hass, "en", "issues", {DOMAIN})
    prefix = f"component.{DOMAIN}.issues.app_{fit}"
    assert words[f"{prefix}.title"]
    text = words[f"{prefix}.description"].format(app="1.0.0", integration="1.1.0")
    assert "1.0.0" in text and "1.1.0" in text and "{" not in text
