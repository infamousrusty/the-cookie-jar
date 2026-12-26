"""What the two services refuse before anything reaches a Biscuit: a device
that is not one, and a command that is not in the catalogue."""

from __future__ import annotations

from pathlib import Path

import attr
import pytest
from fakes import ADDRESS
from harness import OLDEST, MockConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from custom_components.the_cookie_jar.const import AUDIT_LOG_FILENAME, CONF_ADDRESS, DOMAIN

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture
async def entry(hass, link):
    entry = MockConfigEntry(domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def biscuit_device(hass, entry) -> str:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


def someone_elses_device(hass) -> str:
    other = MockConfigEntry(domain="another_integration", title="Lamp")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("another_integration", "lamp-1")}
    )
    return device.id


@pytest.mark.skipif(OLDEST, reason="this release has not split the devices yet")
async def test_the_id_from_before_home_assistant_split_the_device_still_works(hass, link, entry):
    """What an automation names, written while the old integration had the Biscuit too."""
    before = "a" * 32
    device = dr.async_get(hass)._devices.data.get(biscuit_device(hass, entry))
    dr.async_get(hass)._devices[device.id] = attr.evolve(device, composite_device_id=before)
    data = {"device_id": before}
    await hass.services.async_call(DOMAIN, "stop_scan", data, blocking=True)
    assert link.client.writes


@pytest.mark.parametrize("service", ["run_command", "stop_scan"])
async def test_a_device_id_home_assistant_does_not_know_is_refused(hass, link, entry, service):
    data = {"device_id": "no-such-device"} | (
        {"key": "scan_all"} if service == "run_command" else {}
    )
    with pytest.raises(HomeAssistantError, match="unknown device"):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
    assert link.client.writes == []


@pytest.mark.parametrize("service", ["run_command", "stop_scan"])
async def test_another_integrations_device_is_refused(hass, link, entry, service):
    data = {"device_id": someone_elses_device(hass)} | (
        {"key": "scan_all"} if service == "run_command" else {}
    )
    with pytest.raises(HomeAssistantError, match="not a Biscuit"):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
    assert link.client.writes == []


@pytest.mark.parametrize("key", ["no_such_command", "CMD:reboot:", "scan_all\nCMD:reboot:", ""])
async def test_a_key_outside_the_catalogue_is_refused_and_nothing_is_sent(hass, link, entry, key):
    with pytest.raises(HomeAssistantError, match="command refused"):
        await hass.services.async_call(
            DOMAIN,
            "run_command",
            {"device_id": biscuit_device(hass, entry), "key": key},
            blocking=True,
        )
    assert link.client.writes == []
    # Not a catalogued command, so there is no command to audit.
    assert not Path(hass.config.path(AUDIT_LOG_FILENAME)).exists()
