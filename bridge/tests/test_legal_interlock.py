"""The three-interlock gating in commands.plan(): terms + master + confirm.

These complement test_attacks.py (which covers the master-switch/confirm pair)
by asserting the first-run terms interlock and the order in which the three are
evaluated.
"""

import pytest

from biscuit_bridge.commands import CommandError, plan

ATK = {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}


def test_terms_block_attack_even_with_switch_and_confirm():
    # Master switch on and correct confirm, but terms not accepted -> refused.
    with pytest.raises(CommandError) as ei:
        plan(ATK, attacks_enabled=True, terms_accepted=False)
    assert str(ei.value) == "terms_not_accepted"


def test_terms_checked_before_master_switch():
    # Nothing satisfied: the most fundamental (legal) gate is reported first.
    with pytest.raises(CommandError) as ei:
        plan(ATK, attacks_enabled=False, terms_accepted=False)
    assert str(ei.value) == "terms_not_accepted"


def test_all_three_required_to_pass():
    p = plan(ATK, attacks_enabled=True, terms_accepted=True)
    assert p.bucket == "attack"
    assert p.is_attack and p.audit


def test_terms_only_is_not_enough():
    # Terms accepted but master switch off -> still blocked at the next gate.
    with pytest.raises(CommandError) as ei:
        plan(ATK, attacks_enabled=False, terms_accepted=True)
    assert str(ei.value) == "attacks_disabled"


def test_terms_default_is_fail_closed():
    # Not passing terms_accepted at all must block an attack.
    with pytest.raises(CommandError) as ei:
        plan(ATK, attacks_enabled=True)
    assert str(ei.value) == "terms_not_accepted"


def test_non_attack_run_ignores_terms():
    # Scanning is never gated by the legal interlock.
    p = plan({"command": "run", "key": "scan_all"}, terms_accepted=False)
    assert p.bucket == "device"
    assert not p.is_attack


def test_sensitive_nonattack_unaffected_by_terms():
    p = plan({"command": "run", "key": "fw_updateall"}, terms_accepted=False)
    assert p.audit is True
    assert p.is_attack is False
