"""Tests for the command catalogue and the attack-gating safety controls."""

import pytest

from biscuit_bridge.catalogue import CATALOGUE, INDEX, build_cmd
from biscuit_bridge.commands import CommandError, plan

# -- catalogue integrity ---------------------------------------------------


def test_catalogue_keys_unique():
    keys = [s.key for s in CATALOGUE]
    assert len(keys) == len(set(keys))


def test_build_cmd_shapes():
    assert build_cmd(INDEX["scan_ap"]) == "CMD:scanap:"
    assert build_cmd(INDEX["sniffbt_all"]) == "CMD:sniffbt:type=all"
    assert build_cmd(INDEX["atk_rickroll"]) == "CMD:attack:type=rickroll"
    # Operator params are composed onto the immutable identity params; the
    # identity params (type/mode) are not operator-settable.
    assert (
        build_cmd(INDEX["atk_deauth_basic"], {"targets": "AA:BB:CC:00:11:22,6"})
        == "CMD:attack:type=deauth,mode=basic,targets=AA:BB:CC:00:11:22,6"
    )


def test_attack_entries_are_flagged():
    # Every Wi-Fi/BLE attack and the offensive Evil-Portal actions are attacks.
    assert INDEX["atk_deauth_basic"].attack
    assert INDEX["atk_bt_all"].attack
    assert INDEX["portal_start"].attack
    assert INDEX["karma_start"].attack
    # Plain scanning is not an attack.
    assert not INDEX["scan_ap"].attack
    assert not INDEX["sniffbt_all"].attack


# -- running catalogue commands (non-attack) -------------------------------


def test_run_scan_command():
    p = plan({"command": "run", "key": "scan_all"})
    assert p.bucket == "device"
    assert p.ble_command == "CMD:scanall:"
    assert not p.is_attack


def test_run_unknown_key():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "nope"})
    assert str(ei.value) == "unknown_key"


def test_run_requires_args_when_templated():
    # All three interlocks satisfied, but the required operator parameter
    # (targets) is missing.
    with pytest.raises(CommandError) as ei:
        plan(
            {"command": "run", "key": "atk_deauth_basic", "confirm": "atk_deauth_basic"},
            attacks_enabled=True,
            terms_accepted=True,
        )
    assert str(ei.value) == "args_required"


def test_run_arg_validation_happens_after_the_interlocks():
    # A gated command is refused on the interlocks before its args are parsed,
    # so an unauthorised caller gets no argument feedback.
    with pytest.raises(CommandError) as ei:
        plan(
            {"command": "run", "key": "atk_deauth_basic", "confirm": "atk_deauth_basic"},
            attacks_enabled=True,
            terms_accepted=False,
        )
    assert str(ei.value) == "terms_not_accepted"


# -- attack gating: the core safety control --------------------------------


def test_attack_refused_when_master_switch_off():
    with pytest.raises(CommandError) as ei:
        plan(
            {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
            attacks_enabled=False,
            terms_accepted=True,
        )
    assert str(ei.value) == "attacks_disabled"


def test_attack_refused_without_confirmation():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "atk_rickroll"}, attacks_enabled=True, terms_accepted=True)
    assert str(ei.value) == "attack_requires_confirm"


def test_attack_refused_with_wrong_confirmation():
    with pytest.raises(CommandError) as ei:
        plan(
            {"command": "run", "key": "atk_rickroll", "confirm": "yes"},
            attacks_enabled=True,
            terms_accepted=True,
        )
    assert str(ei.value) == "attack_requires_confirm"


def test_attack_allowed_only_with_switch_and_matching_confirm():
    p = plan(
        {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
        attacks_enabled=True,
        terms_accepted=True,
    )
    assert p.bucket == "attack"
    assert p.is_attack
    assert p.audit
    assert p.ble_command == "CMD:attack:type=rickroll"


def test_attack_default_attacks_enabled_is_false():
    # The default (no attacks_enabled passed) must block attacks.
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "atk_bt_all", "confirm": "atk_bt_all"}, terms_accepted=True)
    assert str(ei.value) == "attacks_disabled"


# -- sensitive non-attack commands are audited but not confirm-gated -------


def test_sensitive_management_command_audited_not_gated():
    p = plan({"command": "run", "key": "fw_updateall"})
    assert p.bucket == "device"
    assert p.audit is True
    assert p.is_attack is False
