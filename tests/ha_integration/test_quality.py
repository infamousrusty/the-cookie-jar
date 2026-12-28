"""What ``quality_scale.yaml`` says of the integration, held to what it does.

Home Assistant's own check of that file (hassfest) skips custom integrations. The
rules that other tests cover are named there: the config flow in test_config_flow.py
and test_renamed.py, unique ids and names in test_setup.py, and so on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fakes import ADDRESS
from harness import MockConfigEntry
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar.const import CONF_ADDRESS, DOMAIN
from custom_components.the_cookie_jar.diagnostics import async_get_config_entry_diagnostics

FOLDER = Path(integration.__file__).parent
SCALE = yaml.safe_load((FOLDER / "quality_scale.yaml").read_text(encoding="utf-8"))["rules"]
# As Home Assistant's script/hassfest/quality_scale.py had them in December 2026.
BRONZE = {
    "action-setup",
    "appropriate-polling",
    "brands",
    "common-modules",
    "config-flow",
    "config-flow-test-coverage",
    "dependency-transparency",
    "docs-actions",
    "docs-conditions",
    "docs-high-level-description",
    "docs-installation-instructions",
    "docs-removal-instructions",
    "docs-triggers",
    "entity-event-setup",
    "entity-unique-id",
    "has-entity-name",
    "runtime-data",
    "test-before-configure",
    "test-before-setup",
    "unique-config-entry",
}
ACTIONS = {"run_command", "start_bt_scan", "stop_scan"}

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


def test_every_rule_of_the_first_level_is_met_or_said_not_to_apply():
    assert set(SCALE) >= BRONZE
    for rule, verdict in SCALE.items():
        if verdict != "done":
            assert verdict["status"] == "exempt", rule
            assert verdict["comment"].strip(), rule


@pytest.mark.parametrize("flow", ["config", "options"])
def test_every_field_of_a_form_is_explained(flow):
    texts = json.loads((FOLDER / "strings.json").read_text(encoding="utf-8"))[flow]
    forms = {name: step for name, step in texts["step"].items() if "data" in step}
    assert forms
    for name, step in forms.items():
        assert set(step["data_description"]) == set(step["data"]), name


async def test_the_actions_exist_while_no_biscuit_is_loaded(hass):
    """Home Assistant can then check an automation that uses one, and say what is wrong."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert set(hass.services.async_services()[DOMAIN]) == ACTIONS


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("run_command", {"key": "scan_ap"}),
        ("start_bt_scan", {"type": "airtag"}),
        ("stop_scan", {}),
    ],
)
@pytest.mark.parametrize("known", [True, False], ids=["not_loaded", "another_device"])
async def test_an_action_for_a_biscuit_that_is_not_there_is_a_mistake_of_the_caller(
    hass, link, action, data, known
):
    assert await async_setup_component(hass, DOMAIN, {})
    ours = DOMAIN if known else "another"
    entry = MockConfigEntry(domain=ours, data={CONF_ADDRESS: ADDRESS}, unique_id=ADDRESS)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(ours, ADDRESS)}
    )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, action, {"device_id": device.id, **data}, blocking=True
        )
    assert link.clients == []


@pytest.mark.parametrize("wrong", [{"key": "nothing"}, {"key": "scan_ap", "args": "nothing=1"}])
async def test_so_is_a_command_that_does_not_exist(hass, link, wrong):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ADDRESS: ADDRESS}, unique_id=ADDRESS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    with pytest.raises(ServiceValidationError, match="command refused"):
        await hass.services.async_call(
            DOMAIN, "run_command", {"device_id": device.id, **wrong}, blocking=True
        )
    assert link.client.writes == []


async def test_diagnostics_of_a_biscuit_that_is_not_loaded(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ADDRESS: ADDRESS},
        unique_id=ADDRESS,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    assert entry.state is ConfigEntryState.NOT_LOADED
    said = await async_get_config_entry_diagnostics(hass, entry)
    assert (said["entry"]["state"], said["health"]) == ("not_loaded", None)
    assert ADDRESS not in str(said)
