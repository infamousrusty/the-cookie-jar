"""What the two services refuse before anything reaches a Biscuit: a device
that is not one, a command that is not in the catalogue, and an attack that is
missing one of its three interlocks."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

import attr
import pytest
from fakes import ADDRESS
from harness import OLDEST, MockConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from custom_components.the_cookie_jar.const import (
    AUDIT_LOG_FILENAME,
    CONF_ADDRESS,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture
def options() -> dict:
    return {}


@pytest.fixture
async def entry(hass, link, options):
    entry = MockConfigEntry(
        domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS}, options=options
    )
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


# These record handshakes, and send deauthentication frames to get them.
DEAUTH_CAPTURES = {
    "sniff_pmkid_d": b"CMD:sniffpmkid:-d",
    "sniff_pmkid_dl": b"CMD:sniffpmkid:-d -l",
}
SWITCHED_ON = {OPT_ATTACKS_ENABLED: True, OPT_REGION: "uk_eu"}


async def accept_terms(hass) -> None:
    ledger = AcceptanceLedger(hass.config.config_dir)
    await hass.async_add_executor_job(
        lambda: ledger.record(device_id=ADDRESS, region="uk_eu", accepted_by="test")
    )


async def run_and_read_audit(hass, entry, key, confirm, refusal=None) -> dict:
    """Run it with the action, and return the one audit record this leaves."""
    data = {"device_id": biscuit_device(hass, entry), "key": key, "confirm": confirm}
    expected = pytest.raises(HomeAssistantError, match=refusal) if refusal else nullcontext()
    with expected:
        await hass.services.async_call(DOMAIN, "run_command", data, blocking=True)
    [line] = Path(hass.config.path(AUDIT_LOG_FILENAME)).read_text().splitlines()
    return json.loads(line)


@pytest.mark.parametrize("key", DEAUTH_CAPTURES)
@pytest.mark.parametrize(
    ("options", "accepted", "confirmed", "reason"),
    [
        (SWITCHED_ON, False, True, "terms_not_accepted"),
        ({OPT_REGION: "uk_eu"}, True, True, "attacks_disabled"),
        (SWITCHED_ON, True, False, "attack_requires_confirm"),
    ],
)
async def test_a_capture_that_deauthenticates_is_refused_without_all_three_interlocks(
    hass, link, entry, key, accepted, confirmed, reason
):
    if accepted:
        await accept_terms(hass)
    record = await run_and_read_audit(
        hass, entry, key, key if confirmed else "", refusal=f"command refused: {reason}"
    )
    assert link.client.writes == []
    assert entry.runtime_data.scan.known is False
    assert (record["command"], record["ble"], record["detail"]) == (key, "(refused)", reason)
    assert (record["attack"], record["ok"]) == (True, False)


@pytest.mark.parametrize("options", [SWITCHED_ON])
async def test_a_refused_attack_is_audited_however_its_key_was_written(hass, link, entry):
    """``plan`` reads it without the spaces round it, and so must what records a refusal."""
    record = await run_and_read_audit(
        hass, entry, "  sniff_pmkid_d ", "", refusal="command refused: terms_not_accepted"
    )
    assert link.client.writes == []
    assert (record["command"].strip(), record["attack"]) == ("sniff_pmkid_d", True)


@pytest.mark.parametrize("key", DEAUTH_CAPTURES)
@pytest.mark.parametrize("options", [SWITCHED_ON])
async def test_a_capture_that_deauthenticates_runs_with_all_three_and_is_audited(
    hass, link, entry, key
):
    await accept_terms(hass)
    record = await run_and_read_audit(hass, entry, key, key)
    assert link.client.writes == [DEAUTH_CAPTURES[key]]
    assert (record["command"], record["attack"], record["ok"]) == (key, True, True)
