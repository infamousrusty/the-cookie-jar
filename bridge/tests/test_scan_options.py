"""Parameterised scan syntax and the operator-argument allow-list.

Covers the user-facing request: perform scans with a validated ``type`` (and
the broader ``args`` allow-list that keeps an operator from morphing one
command into another or injecting into the BLE frame).
"""

import pytest

from biscuit_bridge.catalogue import BT_SCAN_TYPES, INDEX, build_cmd
from biscuit_bridge.commands import CommandError, plan

# -- sniffbt type={all,airtag,flipper,flock,axon,meshtastic} ---------------


@pytest.mark.parametrize("bt_type", sorted(BT_SCAN_TYPES))
def test_sniffbt_type_via_run(bt_type):
    p = plan({"command": "run", "key": "sniffbt", "args": f"type={bt_type}"})
    assert p.bucket == "device"
    assert not p.is_attack
    assert p.ble_command == f"CMD:sniffbt:type={bt_type}"


@pytest.mark.parametrize("bt_type", sorted(BT_SCAN_TYPES))
def test_sniffbt_type_via_device_command(bt_type):
    p = plan({"command": "start_bt_scan", "type": bt_type})
    assert p.ble_command == f"CMD:sniffbt:type={bt_type}"


def test_sniffbt_requires_a_type():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "sniffbt"})
    assert str(ei.value) == "args_required"


@pytest.mark.parametrize("bad", ["spoof", "ALL", "flipper;deauth"])
def test_sniffbt_rejects_undocumented_type(bad):
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "sniffbt", "args": f"type={bad}"})
    assert str(ei.value) == "bad_value"


def test_start_bt_scan_rejects_undocumented_type():
    with pytest.raises(CommandError) as ei:
        plan({"command": "start_bt_scan", "type": "spoof"})
    assert str(ei.value) == "bad_type"


def test_bt_scan_type_source_is_shared():
    # The two scan paths read the same allow-list, so they cannot drift.
    assert INDEX["sniffbt"].params[0].allowed == BT_SCAN_TYPES


# -- argument allow-list: no injection, no command-morphing ----------------


def test_unknown_parameter_rejected():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "sniffbt", "args": "type=all,foo=bar"})
    assert str(ei.value) == "unknown_param"


@pytest.mark.parametrize(
    "args",
    [
        "type=beacon",  # a scan key cannot be re-typed
        "mode=targeted",  # identity param is not operator-settable
    ],
)
def test_identity_params_not_operator_settable(args):
    with pytest.raises(CommandError) as ei:
        plan(
            {
                "command": "run",
                "key": "atk_deauth_basic",
                "confirm": "atk_deauth_basic",
                "args": args,
            },
            attacks_enabled=True,
            terms_accepted=True,
        )
    assert str(ei.value) == "unknown_param"


@pytest.mark.parametrize("payload", ["type=all\ninjected", "type=all\rCMD:attack:"])
def test_frame_break_rejected(payload):
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "sniffbt", "args": payload})
    assert str(ei.value) in {"bad_value", "unknown_param", "malformed_args"}


def test_value_length_capped():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "portal_delete", "args": "file=" + "a" * 200})
    assert str(ei.value) == "value_too_long"


def test_duplicate_parameter_rejected():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "sniffbt", "args": "type=all,type=airtag"})
    assert str(ei.value) == "duplicate_param"


def test_malformed_args_rejected():
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "sniffbt", "args": "garbage"})
    assert str(ei.value) == "malformed_args"


# -- structured value kinds ------------------------------------------------


def test_channels_list_validated():
    p = plan({"command": "run", "key": "sniff_pmkid_channels", "args": "channels=1,6,11"})
    assert p.ble_command == "CMD:sniffpmkid:channels=1,6,11"


@pytest.mark.parametrize("bad", ["channels=0", "channels=1,6,999", "channels=a", "channels="])
def test_channels_rejects_bad(bad):
    with pytest.raises(CommandError):
        plan({"command": "run", "key": "sniff_pmkid_channels", "args": bad})


def test_deauth_targets_grammar():
    p = plan(
        {
            "command": "run",
            "key": "atk_deauth_targeted",
            "confirm": "atk_deauth_targeted",
            "args": "targets=AA:BB:CC:00:11:22,DE:AD:BE:EF:00:01,6;11:22:33:44:55:66,1",
        },
        attacks_enabled=True,
        terms_accepted=True,
    )
    assert p.ble_command == (
        "CMD:attack:type=deauth,mode=targeted,"
        "targets=AA:BB:CC:00:11:22,DE:AD:BE:EF:00:01,6;11:22:33:44:55:66,1"
    )


def test_beacon_ssids_grammar():
    p = plan(
        {
            "command": "run",
            "key": "atk_beacon_list",
            "confirm": "atk_beacon_list",
            "args": "ssids=HomeNet;Guest;Office",
        },
        attacks_enabled=True,
        terms_accepted=True,
    )
    assert p.ble_command == "CMD:attack:type=beacon,mode=list,ssids=HomeNet;Guest;Office"


def test_bt_airtag_requires_mac_and_optional_payload():
    p = plan(
        {
            "command": "run",
            "key": "atk_bt_airtag",
            "confirm": "atk_bt_airtag",
            "args": "mac=AA:BB:CC:DD:EE:FF,payload=deadbeef",
        },
        attacks_enabled=True,
        terms_accepted=True,
    )
    assert p.ble_command == "CMD:attack:type=bt_airtag,mac=AA:BB:CC:DD:EE:FF,payload=deadbeef"


@pytest.mark.parametrize("args", ["mac=not-a-mac", "mac=AA:BB:CC:DD:EE:FF,payload=xyz"])
def test_bt_airtag_rejects_bad_values(args):
    with pytest.raises(CommandError) as ei:
        plan(
            {"command": "run", "key": "atk_bt_airtag", "confirm": "atk_bt_airtag", "args": args},
            attacks_enabled=True,
            terms_accepted=True,
        )
    assert str(ei.value) == "bad_value"


@pytest.mark.parametrize("bad", ["file=../etc/passwd", "file=a/b.html", "file=.hidden"])
def test_portal_file_rejects_traversal(bad):
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "portal_delete", "args": bad})
    assert str(ei.value) == "bad_value"


def test_portal_start_full_grammar():
    p = plan(
        {
            "command": "run",
            "key": "portal_start",
            "confirm": "portal_start",
            "args": "ssid=FreeWiFi,bssid=AA:BB:CC:DD:EE:FF,channel=6,file=login.html,deauth=true",
        },
        attacks_enabled=True,
        terms_accepted=True,
    )
    assert p.is_attack and p.audit
    assert p.ble_command == (
        "CMD:portalstart:ssid=FreeWiFi,bssid=AA:BB:CC:DD:EE:FF,"
        "channel=6,file=login.html,deauth=true"
    )


def test_ssid_with_delimiter_rejected():
    with pytest.raises(CommandError) as ei:
        plan(
            {
                "command": "run",
                "key": "portal_start",
                "confirm": "portal_start",
                "args": "ssid=bad,ssid,file=x.html",
            },
            attacks_enabled=True,
            terms_accepted=True,
        )
    # "bad" parsed as ssid value then ",ssid" breaks structure -> unknown/bad
    assert str(ei.value) in {"bad_value", "unknown_param"}


def test_build_cmd_ignores_undeclared_validated_keys():
    # build_cmd only emits declared params, in declared order.
    assert build_cmd(INDEX["sniffbt"], {"type": "flock"}) == "CMD:sniffbt:type=flock"
