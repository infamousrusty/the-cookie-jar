"""The options flow as Home Assistant runs it: the master switch for attack
commands and the terms acceptance that must come before it.

Three interlocks stand in front of an attack command: a recorded acceptance of
the region's terms for this device, the master switch, and a per-command
confirmation. The first two are set here. These tests drive the real flow in a
real core and then call the service, so they show the interlocks holding end
to end, including when the acceptance record on disk has been damaged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import voluptuous as vol
from fakes import ADDRESS
from harness import MockConfigEntry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from on_record import on_record

from custom_components.the_cookie_jar import legal_store
from custom_components.the_cookie_jar.const import (
    ACCEPTANCE_LOG_FILENAME,
    CONF_ADDRESS,
    DEFAULT_MIN_RSSI,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_KEEP_CONNECTED,
    OPT_MAC_MODE,
    OPT_MIN_RSSI,
    OPT_REGION,
)
from custom_components.the_cookie_jar.core import legal
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

ATTACK = "atk_deauth_basic"
OTHER_ADDRESS = "11:22:33:44:55:66"


@pytest.fixture
async def entry(hass, link):
    """A loaded entry with no options, as it is straight after a claim."""
    entry = MockConfigEntry(domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def open_options(hass, entry) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    return result


async def save_options(hass, entry, **values) -> dict:
    """Open the options and submit the first form with these values."""
    form = await open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(form["flow_id"], user_input=values)
    await hass.async_block_till_done()
    return result


async def answer_terms(hass, flow_id, *, accepted_by="Jane Doe", accept=True) -> dict:
    result = await hass.config_entries.options.async_configure(
        flow_id, user_input={"accepted_by": accepted_by, "accept": accept}
    )
    await hass.async_block_till_done()
    return result


async def arm(hass, entry, *, region="uk_eu") -> None:
    """Switch attacks on, accepting the terms on the way."""
    terms = await save_options(hass, entry, attacks_enabled=True, region=region)
    assert terms["step_id"] == "terms"
    assert (await answer_terms(hass, terms["flow_id"]))["type"] is FlowResultType.CREATE_ENTRY


async def run_attack(hass, entry, *, confirm=ATTACK) -> None:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    await hass.services.async_call(
        DOMAIN,
        "run_command",
        {
            "device_id": device.id,
            "key": ATTACK,
            "args": "targets=AA:BB:CC:DD:EE:FF,6",
            "confirm": confirm,
        },
        blocking=True,
    )


def ledger_path(hass) -> Path:
    return Path(hass.config.path(ACCEPTANCE_LOG_FILENAME))


def ledger_entries(hass) -> list[dict]:
    path = ledger_path(hass)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# -- the first form ---------------------------------------------------------------


async def test_the_form_starts_from_the_safe_choices(hass, entry):
    form = await open_options(hass, entry)
    defaults = form["data_schema"]({})
    assert defaults[OPT_ATTACKS_ENABLED] is False
    assert defaults[OPT_MAC_MODE] == "hashed"
    assert defaults[OPT_MIN_RSSI] == DEFAULT_MIN_RSSI


@pytest.mark.parametrize(
    ("country", "region"),
    [
        ("GB", "uk_eu"),
        ("DE", "uk_eu"),
        ("US", "us"),
        ("JP", "international"),
        (None, "international"),
    ],
)
async def test_the_region_offered_follows_the_country_home_assistant_is_set_to(
    hass, entry, country, region
):
    hass.config.country = country
    form = await open_options(hass, entry)
    assert form["data_schema"]({})[OPT_REGION] == region


async def test_a_region_saved_earlier_is_offered_again_whatever_the_country(hass, entry):
    hass.config.country = "GB"
    assert (await save_options(hass, entry, region="us"))["type"] is FlowResultType.CREATE_ENTRY
    form = await open_options(hass, entry)
    assert form["data_schema"]({})[OPT_REGION] == "us"


async def test_options_without_attacks_are_saved_with_no_terms_and_no_record(hass, entry):
    result = await save_options(hass, entry, mac_mode="truncated", min_rssi=-80, region="us")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        OPT_ATTACKS_ENABLED: False,
        OPT_REGION: "us",
        OPT_MAC_MODE: "truncated",
        OPT_MIN_RSSI: -80,
        OPT_KEEP_CONNECTED: True,
    }
    assert not ledger_path(hass).exists()
    assert on_record(hass) == []


async def test_the_form_shows_that_staying_connected_is_off(hass, entry):
    """Else it would be on again as soon as another option is saved."""
    await save_options(hass, entry, **{OPT_KEEP_CONNECTED: False})
    form = await open_options(hass, entry)
    assert form["data_schema"]({})[OPT_KEEP_CONNECTED] is False


@pytest.mark.parametrize(
    "values",
    [
        {OPT_MIN_RSSI: -121},
        {OPT_MIN_RSSI: 1},
        {OPT_MIN_RSSI: "-80"},
        {OPT_MAC_MODE: "plain"},
        {OPT_REGION: "mars"},
        {OPT_ATTACKS_ENABLED: "yes"},
    ],
)
async def test_a_value_outside_what_the_form_offers_is_rejected(hass, entry, values):
    form = await open_options(hass, entry)
    with pytest.raises((InvalidData, vol.Invalid)):
        await hass.config_entries.options.async_configure(form["flow_id"], user_input=values)
    assert entry.options == {}


# -- the terms step ---------------------------------------------------------------


@pytest.mark.parametrize("region", sorted(legal.REGIONS))
async def test_switching_attacks_on_shows_the_terms_for_this_device_and_region(hass, entry, region):
    result = await save_options(hass, entry, attacks_enabled=True, region=region)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "terms"
    shown = result["description_placeholders"]
    variant = legal.TERMS[region]
    assert shown["region"] == legal.REGIONS[region]
    assert shown["version"] == str(variant.version)
    assert shown["device"] == ADDRESS
    # The text put in front of the person is the text whose hash is recorded.
    assert legal.text_sha256(shown["terms"]) == variant.sha256
    # Showing the terms arms nothing and records nothing.
    assert entry.options == {}
    assert not ledger_path(hass).exists()


@pytest.mark.parametrize(
    ("answer", "errors"),
    [
        ({"accepted_by": "Jane Doe", "accept": False}, {"base": "must_accept"}),
        ({"accepted_by": "", "accept": True}, {"accepted_by": "accepted_by_required"}),
        ({"accepted_by": " \t ", "accept": True}, {"accepted_by": "accepted_by_required"}),
        ({"accepted_by": "", "accept": False}, {"base": "must_accept"}),
    ],
)
async def test_the_terms_are_not_accepted_without_a_tick_and_a_name(hass, entry, answer, errors):
    terms = await save_options(hass, entry, attacks_enabled=True, region="uk_eu")
    result = await answer_terms(hass, terms["flow_id"], **answer)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "terms"
    assert result["errors"] == errors
    assert entry.options == {}
    assert not ledger_path(hass).exists()
    assert on_record(hass) == []
    # The same flow can still be completed properly.
    assert (await answer_terms(hass, terms["flow_id"]))["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[OPT_ATTACKS_ENABLED] is True


async def test_accepting_records_it_once_in_the_ledger_and_the_audit_log_then_arms(hass, entry):
    terms = await save_options(
        hass, entry, attacks_enabled=True, region="uk_eu", min_rssi=-70, keep_connected=False
    )
    result = await answer_terms(hass, terms["flow_id"], accepted_by="  Jane Doe, owner ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Everything chosen on the first form is saved, not only the switch.
    assert entry.options == {
        OPT_ATTACKS_ENABLED: True,
        OPT_REGION: "uk_eu",
        OPT_MAC_MODE: "hashed",
        OPT_MIN_RSSI: -70,
        OPT_KEEP_CONNECTED: False,
    }

    [recorded] = ledger_entries(hass)
    variant = legal.TERMS["uk_eu"]
    assert recorded["device_id"] == ADDRESS
    assert recorded["region"] == "uk_eu"
    assert recorded["terms_version"] == variant.version
    assert recorded["terms_sha256"] == variant.sha256
    assert recorded["accepted_by"] == "Jane Doe, owner"
    assert recorded["source"] == "ha_integration"
    assert recorded["prev_hash"] == legal.GENESIS_HASH
    assert AcceptanceLedger(hass.config.config_dir).verify() is True

    [event] = on_record(hass)
    assert event["event"] == "terms_accepted"
    assert event["device"] == ADDRESS
    assert event["accepted_by"] == "Jane Doe, owner"
    assert event["record_hash"] == recorded["record_hash"]
    assert event["terms_sha256"] == variant.sha256


async def test_an_acceptance_on_record_is_not_asked_for_again(hass, entry):
    await arm(hass, entry)
    assert (await save_options(hass, entry, attacks_enabled=False, region="uk_eu"))[
        "type"
    ] is FlowResultType.CREATE_ENTRY
    assert entry.options[OPT_ATTACKS_ENABLED] is False

    again = await save_options(hass, entry, attacks_enabled=True, region="uk_eu")
    assert again["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[OPT_ATTACKS_ENABLED] is True
    assert len(ledger_entries(hass)) == 1


async def test_another_region_needs_its_own_acceptance(hass, entry):
    await arm(hass, entry, region="uk_eu")
    result = await save_options(hass, entry, attacks_enabled=True, region="us")
    assert result["step_id"] == "terms"
    assert result["description_placeholders"]["region"] == legal.REGIONS["us"]
    # Until that is accepted, the saved options still name the accepted region.
    assert entry.options[OPT_REGION] == "uk_eu"

    assert (await answer_terms(hass, result["flow_id"]))["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[OPT_REGION] == "us"
    assert [e["region"] for e in ledger_entries(hass)] == ["uk_eu", "us"]
    assert AcceptanceLedger(hass.config.config_dir).verify() is True


async def test_another_devices_acceptance_does_not_count(hass, entry):
    await hass.async_add_executor_job(
        lambda: AcceptanceLedger(hass.config.config_dir).record(
            device_id=OTHER_ADDRESS, region="uk_eu", accepted_by="Someone else"
        )
    )
    result = await save_options(hass, entry, attacks_enabled=True, region="uk_eu")
    assert result["step_id"] == "terms"
    assert entry.options == {}


async def test_terms_that_do_not_match_their_anchor_cannot_be_accepted(hass, entry, monkeypatch):
    real = legal_store.load_terms_text
    monkeypatch.setattr(legal_store, "load_terms_text", lambda region: real(region) + "\nedited")
    terms = await save_options(hass, entry, attacks_enabled=True, region="uk_eu")
    result = await answer_terms(hass, terms["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "terms_hash_mismatch"}
    assert entry.options == {}
    assert not ledger_path(hass).exists()


# -- a damaged acceptance record ----------------------------------------------------


def _edit_a_field(path: Path) -> None:
    path.write_text(path.read_text(encoding="utf-8").replace("Jane Doe", "Mallory"), "utf-8")


def _append_invalid_json(path: Path) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")


def _append_a_line_that_is_not_an_object(path: Path) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write("[]\n")


def _append_bytes_that_are_not_text(path: Path) -> None:
    with path.open("ab") as fh:
        fh.write(b"\xff\xfe\x00\n")


def _forge_an_entry_with_no_chain(path: Path) -> None:
    variant = legal.TERMS["uk_eu"]
    forged = {
        "device_id": ADDRESS,
        "region": "uk_eu",
        "terms_version": variant.version,
        "terms_sha256": variant.sha256,
        "accepted_by": "nobody",
    }
    path.write_text(json.dumps(forged) + "\n", encoding="utf-8")


DAMAGE = [
    _edit_a_field,
    _append_invalid_json,
    _append_a_line_that_is_not_an_object,
    _append_bytes_that_are_not_text,
    _forge_an_entry_with_no_chain,
]


@pytest.mark.parametrize("damage", DAMAGE, ids=lambda f: f.__name__.strip("_"))
async def test_a_damaged_record_is_no_acceptance_and_is_never_added_to(hass, entry, damage):
    await arm(hass, entry)
    await save_options(hass, entry, attacks_enabled=False, region="uk_eu")
    await hass.async_add_executor_job(damage, ledger_path(hass))
    damaged = ledger_path(hass).read_bytes()
    audit_before = on_record(hass)

    # The earlier acceptance no longer counts, so the terms are asked for...
    result = await save_options(hass, entry, attacks_enabled=True, region="uk_eu")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "terms"

    # ...and accepting them is refused with a message, not an unhandled error:
    # a record that cannot be trusted is not extended.
    result = await answer_terms(hass, result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "terms"
    assert result["errors"] == {"base": "ledger_unusable"}
    assert entry.options[OPT_ATTACKS_ENABLED] is False
    assert ledger_path(hass).read_bytes() == damaged
    assert on_record(hass) == audit_before


async def test_a_record_that_cannot_be_written_arms_nothing(hass, entry):
    ledger_path(hass).mkdir()  # a directory where the record should be
    terms = await save_options(hass, entry, attacks_enabled=True, region="uk_eu")
    result = await answer_terms(hass, terms["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "ledger_unusable"}
    assert entry.options == {}
    assert on_record(hass) == []


@pytest.mark.parametrize(
    "key", ["must_accept", "accepted_by_required", "terms_hash_mismatch", "ledger_unusable"]
)
def test_every_terms_error_has_a_message_in_both_string_files(key):
    """An error key with no string is shown to the user as the bare key."""
    root = Path(__file__).resolve().parents[2] / "custom_components" / "the_cookie_jar"
    for name in ("strings.json", "translations/en.json"):
        errors = json.loads((root / name).read_text(encoding="utf-8"))["options"]["error"]
        assert errors.get(key), f"{name}: {key}"


# -- the three interlocks, at the moment a command is sent -------------------------


async def test_an_attack_is_sent_only_with_all_three_interlocks(hass, link, entry):
    await arm(hass, entry)
    link.client.writes.clear()

    with pytest.raises(HomeAssistantError, match="refused"):
        await run_attack(hass, entry, confirm="")
    with pytest.raises(HomeAssistantError, match="refused"):
        await run_attack(hass, entry, confirm="yes")
    assert link.client.writes == []

    await run_attack(hass, entry)
    [sent] = link.client.writes
    assert sent.startswith(b"CMD:")
    audited = [e for e in on_record(hass) if e.get("command") == ATTACK]
    assert [e["event"] for e in audited] == ["refused", "refused", "attempt", "sent"]


async def test_an_acceptance_alone_does_not_arm_attacks(hass, link, entry):
    await arm(hass, entry)
    await save_options(hass, entry, attacks_enabled=False, region="uk_eu")
    link.client.writes.clear()
    with pytest.raises(HomeAssistantError, match="refused"):
        await run_attack(hass, entry)
    assert link.client.writes == []


async def test_the_switch_alone_does_not_arm_attacks(hass, link):
    """Options written without the flow (a restored backup, an edited file)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Biscuit",
        data={CONF_ADDRESS: ADDRESS},
        options={OPT_ATTACKS_ENABLED: True, OPT_REGION: "uk_eu"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="refused"):
        await run_attack(hass, entry)
    assert link.client.writes == []
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("damage", DAMAGE, ids=lambda f: f.__name__.strip("_"))
async def test_an_armed_attack_is_refused_once_the_record_is_damaged(hass, link, entry, damage):
    await arm(hass, entry)
    await run_attack(hass, entry)  # works while the record is intact
    link.client.writes.clear()

    await hass.async_add_executor_job(damage, ledger_path(hass))
    with pytest.raises(HomeAssistantError, match="refused"):
        await run_attack(hass, entry)
    assert link.client.writes == []
    assert on_record(hass)[-1]["event"] == "refused"


async def test_an_acceptance_for_one_region_does_not_cover_a_command_in_another(hass, link, entry):
    await arm(hass, entry, region="uk_eu")
    # The region changes underneath the acceptance (options edited outside the flow).
    hass.config_entries.async_update_entry(entry, options={**entry.options, OPT_REGION: "us"})
    await hass.async_block_till_done()
    link.client.writes.clear()
    with pytest.raises(HomeAssistantError, match="refused"):
        await run_attack(hass, entry)
    assert link.client.writes == []
