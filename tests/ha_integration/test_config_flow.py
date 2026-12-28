"""Claiming a Biscuit through the config flow, inside a real Home Assistant core.

The claim connects to the device and verifies what the user typed, and it
fails closed. What these tests pin is that each way of failing says what is
actually wrong: nothing hears the device, only a scanner that cannot open
connections hears it, the connection was attempted and failed, or the device
answered and a value did not verify.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import voluptuous as vol
from bleak.backends.device import BLEDevice
from fakes import ADDRESS, Scanner
from harness import MockConfigEntry
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.the_cookie_jar import config_flow
from custom_components.the_cookie_jar.config_flow import canonical_address
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    CONF_CLAIM_BY_MAC,
    CONF_FIRMWARE,
    CONF_SERIAL,
    DIS_FIRMWARE_CHAR,
    DIS_SERIAL_CHAR,
    DIS_SOFTWARE_CHAR,
    DOMAIN,
    SERVICE_UUID,
    SETTINGS_CHAR,
    STATUS_CHAR,
)
from custom_components.the_cookie_jar.coordinator import (
    BiscuitUnreachableError,
    Reachability,
    async_probe_device,
)

WITHOUT_A_BISCUIT = {"boards": "No Biscuit, only other boards"}
FIRMWARE = "v1.7.52"
SERIAL = "BSK-0001"
FLOW_LOGGER = "custom_components.the_cookie_jar.config_flow"

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture(autouse=True)
async def _unload_created_entries(hass):
    """A completed claim sets the entry up; close its connection afterwards."""
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def start_claim(hass, address: str = ADDRESS) -> str:
    """Open the manual flow for ``address`` and return the claim step's flow id."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: address}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "claim"
    return result["flow_id"]


async def submit_claim(hass, flow_id: str, *, firmware=FIRMWARE, serial="", by_mac=True):
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_FIRMWARE: firmware, CONF_SERIAL: serial, CONF_CLAIM_BY_MAC: by_mac},
    )
    await hass.async_block_till_done()
    return result


# -- the typed address ---------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [
        ("AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:FF"),
        ("aa:bb:cc:dd:ee:ff", "AA:BB:CC:DD:EE:FF"),
        ("  aa-bb-cc-dd-ee-ff\n", "AA:BB:CC:DD:EE:FF"),
        ("aabb.ccdd.eeff", "AA:BB:CC:DD:EE:FF"),
        ("AABBCCDDEEFF", "AA:BB:CC:DD:EE:FF"),
        # Not a MAC: left as typed (trimmed), never reshaped into one.
        ("AA:BB:CC:DD:EE", "AA:BB:CC:DD:EE"),
        ("AA:BB:CC:DD:EE:FF:00", "AA:BB:CC:DD:EE:FF:00"),
        ("AA:BB:CC:DD:EE:GG", "AA:BB:CC:DD:EE:GG"),
        (
            " 6E400001-B5A3-F393-E0A9-E50E24DCCA9E ",
            "6E400001-B5A3-F393-E0A9-E50E24DCCA9E",
        ),
        ("", ""),
    ],
)
def test_a_typed_address_is_put_in_the_form_the_bluetooth_stack_keys_on(typed, canonical):
    assert canonical_address(typed) == canonical


async def test_an_address_typed_in_lower_case_claims_the_device(hass, link):
    link.readable = {DIS_FIRMWARE_CHAR: FIRMWARE.encode()}
    flow_id = await start_claim(hass, "aa-bb-cc-dd-ee-ff")
    result = await submit_claim(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ADDRESS] == ADDRESS
    assert result["result"].unique_id == ADDRESS


async def test_a_configured_biscuit_cannot_be_added_again_in_another_spelling(hass, link):
    MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, data={CONF_ADDRESS: ADDRESS}).add_to_hass(
        hass
    )
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS.lower()}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# -- the list of known Biscuits ---------------------------------------------------


def heard(address: str, name: str, uuid: str = SERVICE_UUID):
    return SimpleNamespace(address=address, name=name, service_uuids=[uuid])


async def choices(hass, *infos):
    """The addresses offered while Home Assistant hears ``infos``, and the default."""
    with patch.object(config_flow, "async_discovered_service_info", return_value=infos):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    ((marker, field),) = result["data_schema"].schema.items()
    default = None if marker.default is vol.UNDEFINED else marker.default()
    if field is str:
        return None, default
    assert field.config["custom_value"] is True  # any address can still be entered
    return {o["value"]: o["label"] for o in field.config["options"]}, default


async def test_biscuits_that_are_heard_are_offered_by_name(hass, link):
    other = "11:22:33:44:55:66"
    offered, default = await choices(
        hass, heard(ADDRESS, "Kitchen"), heard(other, ""), heard("01:02:03:04:05:06", "TV", "abcd")
    )
    assert offered == {
        ADDRESS: f"Kitchen ({ADDRESS})",
        other: f"Biscuit ({other})",
        **WITHOUT_A_BISCUIT,
    }
    assert default is None


async def test_the_only_biscuit_is_chosen_already_and_an_added_one_is_not_offered(hass, link):
    other = "11:22:33:44:55:66"
    MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS).add_to_hass(hass)
    offered, default = await choices(hass, heard(ADDRESS, "Kitchen"), heard(other, "Shed"))
    assert offered == {other: f"Shed ({other})"} and default == other


async def test_with_nothing_heard_the_address_is_typed(hass, link):
    assert await choices(hass) == (WITHOUT_A_BISCUIT, None)
    MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS).add_to_hass(hass)
    assert await choices(hass) == (None, None)


async def test_other_boards_need_no_biscuit(hass, link):
    """An entry that loads the integration for them, once (ADR-0070)."""
    done = []
    for _ in range(2):
        form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        done.append(
            await hass.config_entries.flow.async_configure(
                form["flow_id"], {CONF_ADDRESS: "boards"}
            )
        )
    added, again = done
    assert (added["type"], added["title"]) == (FlowResultType.CREATE_ENTRY, "Other boards")
    assert (again["type"], again["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert not added["result"].supports_options
    assert link.clients == []


async def test_a_biscuit_that_was_chosen_keeps_its_name(hass, link):
    link.readable = {DIS_FIRMWARE_CHAR: FIRMWARE.encode()}
    with patch.object(
        config_flow, "async_discovered_service_info", return_value=[heard(ADDRESS, "Kitchen")]
    ):
        flow_id = await start_claim(hass)
    assert (await submit_claim(hass, flow_id))["title"] == "Kitchen"


# -- not connecting: three causes, three messages ---------------------------------


async def test_a_biscuit_only_a_passive_proxy_hears_is_refused_with_that_reason(hass, link, caplog):
    """The failure this flow used to report as a generic "could not connect":
    the proxy forwards the advertisement and offers no connection."""
    link.reachable = False
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09", "passive-proxy")]
    flow_id = await start_claim(hass)
    with caplog.at_level(logging.WARNING, logger=FLOW_LOGGER):
        result = await submit_claim(hass, flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_connectable"}
    assert link.establishing == 0  # nothing was attempted
    assert "passive-proxy" in caplog.text
    assert "active: true" in caplog.text
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_a_biscuit_nothing_hears_is_refused_with_that_reason(hass, link, caplog):
    link.reachable = False
    flow_id = await start_claim(hass)
    with caplog.at_level(logging.WARNING, logger=FLOW_LOGGER):
        result = await submit_claim(hass, flow_id)
    assert result["errors"] == {"base": "not_seen"}
    assert link.establishing == 0
    assert "no Bluetooth adapter or proxy currently hears it" in caplog.text
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_a_connection_that_fails_is_refused_and_its_reason_is_logged(hass, link, caplog):
    link.establish_error = TimeoutError("no free connection slot")
    flow_id = await start_claim(hass)
    with caplog.at_level(logging.WARNING, logger=FLOW_LOGGER):
        result = await submit_claim(hass, flow_id)
    assert result["errors"] == {"base": "cannot_connect"}
    assert link.establishing == 1
    assert "TimeoutError" in caplog.text
    assert "no free connection slot" in caplog.text
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_a_claim_can_be_retried_once_the_proxy_offers_connections(hass, link):
    link.readable = {DIS_FIRMWARE_CHAR: FIRMWARE.encode()}
    link.reachable = False
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09", "passive-proxy")]
    flow_id = await start_claim(hass)
    assert (await submit_claim(hass, flow_id))["errors"] == {"base": "not_connectable"}
    link.reachable = True
    result = await submit_claim(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("key", ["not_seen", "not_connectable", "cannot_connect"])
def test_every_connection_error_has_a_message_in_both_string_files(key):
    """An error key with no string is shown to the user as the bare key."""
    root = Path(__file__).resolve().parents[2] / "custom_components" / "the_cookie_jar"
    for name in ("strings.json", "translations/en.json"):
        errors = json.loads((root / name).read_text(encoding="utf-8"))["config"]["error"]
        assert errors.get(key), f"{name}: {key}"


# -- connected: the values are verified --------------------------------------------


async def test_a_claim_by_mac_verifies_the_firmware_and_creates_the_entry(hass, link):
    link.readable = {DIS_FIRMWARE_CHAR: FIRMWARE.encode()}
    flow_id = await start_claim(hass)
    result = await submit_claim(hass, flow_id, firmware="1.7.52")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_ADDRESS: ADDRESS,
        CONF_SERIAL: "",
        CONF_FIRMWARE: FIRMWARE,
        CONF_CLAIM_BY_MAC: True,
    }
    assert link.clients[0].closed is True  # the probe released the single central slot


async def test_a_claim_with_a_serial_verifies_both_factors(hass, link):
    link.readable = {DIS_FIRMWARE_CHAR: FIRMWARE.encode(), DIS_SERIAL_CHAR: SERIAL.encode()}
    flow_id = await start_claim(hass)
    result = await submit_claim(hass, flow_id, serial="bsk-0001", by_mac=False)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SERIAL] == SERIAL
    assert result["data"][CONF_CLAIM_BY_MAC] is False


@pytest.mark.parametrize(
    ("readable", "claim", "error"),
    [
        ({}, {}, "firmware_unavailable"),
        ({DIS_FIRMWARE_CHAR: b"v1.7.0"}, {}, "firmware_mismatch"),
        (
            {DIS_FIRMWARE_CHAR: FIRMWARE.encode()},
            {"serial": SERIAL, "by_mac": False},
            "serial_unavailable",
        ),
        (
            {DIS_FIRMWARE_CHAR: FIRMWARE.encode(), DIS_SERIAL_CHAR: b"BSK-9999"},
            {"serial": SERIAL, "by_mac": False},
            "serial_mismatch",
        ),
    ],
)
async def test_a_value_that_does_not_verify_refuses_the_claim(hass, link, readable, claim, error):
    link.readable = readable
    flow_id = await start_claim(hass)
    result = await submit_claim(hass, flow_id, **claim)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert link.clients[0].closed is True
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.parametrize(
    ("claim", "error"),
    [
        ({"firmware": " "}, "firmware_required"),
        ({"serial": "", "by_mac": False}, "serial_required"),
    ],
)
async def test_a_missing_factor_is_refused_before_connecting(hass, link, claim, error):
    flow_id = await start_claim(hass)
    result = await submit_claim(hass, flow_id, **claim)
    assert result["errors"] == {"base": error}
    assert link.establishing == 0


def discovery(address: str = ADDRESS) -> BluetoothServiceInfoBleak:
    """An advertisement of a Biscuit, as the Bluetooth integration passes it on."""
    return BluetoothServiceInfoBleak(
        name="Cookie C5",
        address=address,
        rssi=-61,
        manufacturer_data={0xFFFF: b"BS\x05"},
        service_data={},
        service_uuids=[SERVICE_UUID],
        source="AA:BB:CC:00:00:09",
        device=BLEDevice(address, "Cookie C5", {}),
        advertisement=None,
        connectable=True,
        time=0.0,
        tx_power=None,
    )


def offers(hass) -> list[tuple[str, str]]:
    """The dialogs that are open for a Biscuit: which integration's, and its address."""
    return [
        (flow["handler"], flow["context"].get("unique_id"))
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_BLUETOOTH
    ]


async def test_a_discovered_biscuit_goes_to_the_claim_step(hass, link):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=discovery()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "claim"
    assert result["description_placeholders"] == {"name": "Cookie C5", "address": ADDRESS}


async def test_a_biscuit_that_is_also_discovered_can_be_chosen(hass, link):
    """Home Assistant discovers most Biscuits before anybody presses "add"."""
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=discovery()
    )
    link.readable = {DIS_FIRMWARE_CHAR: FIRMWARE.encode()}
    result = await submit_claim(hass, await start_claim(hass))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The dialog of the discovery has nothing left to ask.
    assert not offers(hass)


# -- where the probe reads the identity from ---------------------------------------


async def test_the_device_information_service_wins_over_a_guessed_json_key(hass, link):
    """A "version" key in the settings JSON is a schema number, not the firmware."""
    link.readable = {
        DIS_FIRMWARE_CHAR: FIRMWARE.encode(),
        DIS_SERIAL_CHAR: SERIAL.encode(),
        STATUS_CHAR: b'{"status":"idle","otaProtocol":3}',
        SETTINGS_CHAR: b'{"version":1,"serial":"from-json"}',
    }
    probe = await async_probe_device(hass, ADDRESS)
    assert (probe.firmware, probe.serial) == (FIRMWARE, SERIAL)
    # Both factors came from the standard service: the JSON was not needed.
    assert STATUS_CHAR not in link.reads
    assert SETTINGS_CHAR not in link.reads


async def test_the_json_characteristics_fill_in_what_the_standard_service_lacks(hass, link):
    link.readable = {
        DIS_FIRMWARE_CHAR: FIRMWARE.encode(),
        STATUS_CHAR: b"not json",
        SETTINGS_CHAR: b'{"device":{"serialNumber":"BSK-0002"},"fw":"ignored"}',
    }
    probe = await async_probe_device(hass, ADDRESS)
    assert (probe.firmware, probe.serial) == (FIRMWARE, "BSK-0002")


async def test_the_software_revision_stands_in_for_a_missing_firmware_revision(hass, link):
    link.readable = {DIS_SOFTWARE_CHAR: b" v1.7.0 "}
    probe = await async_probe_device(hass, ADDRESS)
    assert probe.firmware == "v1.7.0"
    assert probe.serial is None


async def test_a_device_that_exposes_nothing_probes_as_empty_and_is_released(hass, link):
    probe = await async_probe_device(hass, ADDRESS)
    assert (probe.firmware, probe.serial) == (None, None)
    assert link.clients[0].closed is True


async def test_the_probe_says_why_there_is_nothing_to_connect_through(hass, link):
    link.reachable = False
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09")]
    with pytest.raises(BiscuitUnreachableError) as raised:
        await async_probe_device(hass, ADDRESS)
    assert raised.value.reachability is Reachability.PASSIVE_ONLY
    assert raised.value.scanners == ("AA:BB:CC:00:00:09",)
    assert link.establishing == 0
