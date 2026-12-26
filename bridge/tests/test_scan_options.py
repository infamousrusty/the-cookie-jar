"""Parameterised scan syntax and the operator-argument allow-list.

Covers the user-facing request: perform scans with a validated ``type`` (and
the broader ``args`` allow-list that keeps an operator from morphing one
command into another or injecting into the BLE frame).
"""

from pathlib import Path

import pytest
import yaml

from biscuit_bridge.catalogue import BT_SCAN_TYPES, INDEX, build_cmd
from biscuit_bridge.commands import CommandError, plan

# -- sniffbt type=<one of BT_SCAN_TYPES> ------------------------------------

INTEGRATION = Path(__file__).resolve().parents[2] / "custom_components" / "the_cookie_jar"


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


def test_the_home_assistant_action_offers_every_type_and_no_other():
    services = yaml.safe_load((INTEGRATION / "services.yaml").read_text("utf-8"))
    field = services["start_bt_scan"]["fields"]["type"]
    assert sorted(field["selector"]["select"]["options"]) == sorted(BT_SCAN_TYPES)
    assert field["default"] in BT_SCAN_TYPES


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
    # An absurd value (beyond the whole frame ceiling) is refused outright.
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "portal_delete", "args": "file=" + "a" * 3000})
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
    # Declared order is payload, mac, target (the firmware's lookup precedence).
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
    assert p.ble_command == "CMD:attack:type=bt_airtag,payload=deadbeef,mac=AA:BB:CC:DD:EE:FF"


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


# -- commands added from the wiki reference (2026-12-16) -------------------


def _attack(key, args=""):
    return plan(
        {"command": "run", "key": key, "args": args, "confirm": key},
        attacks_enabled=True,
        terms_accepted=True,
    )


@pytest.mark.parametrize(
    ("key", "frame"), [("packetcount", "CMD:packetcount:"), ("sniff_pwn", "CMD:sniffpwn:")]
)
def test_a_scan_that_records_no_frame_is_not_audited(key, frame):
    p = plan({"command": "run", "key": key})
    assert (p.ble_command, p.audit, p.is_attack) == (frame, False, False)


# -- a capture that sends deauthentication frames is an attack --------------

DEAUTH_CAPTURES = {"sniff_pmkid_d": "CMD:sniffpmkid:-d", "sniff_pmkid_dl": "CMD:sniffpmkid:-d -l"}


@pytest.mark.parametrize("key", DEAUTH_CAPTURES)
def test_a_capture_that_disconnects_devices_runs_as_an_attack(key):
    p = _attack(key)
    assert (p.ble_command, p.bucket) == (DEAUTH_CAPTURES[key], "attack")
    assert p.is_attack and p.audit


@pytest.mark.parametrize("key", DEAUTH_CAPTURES)
@pytest.mark.parametrize(
    ("missing", "error"),
    [
        ({"terms_accepted": False}, "terms_not_accepted"),
        ({"attacks_enabled": False}, "attacks_disabled"),
        ({"confirm": ""}, "attack_requires_confirm"),
        ({"confirm": "sniff_pmkid"}, "attack_requires_confirm"),
    ],
)
def test_a_capture_that_disconnects_devices_needs_every_interlock(key, missing, error):
    given = {"terms_accepted": True, "attacks_enabled": True, "confirm": key} | missing
    payload = {"command": "run", "key": key, "confirm": given.pop("confirm")}
    with pytest.raises(CommandError) as ei:
        plan(payload, **given)
    assert str(ei.value) == error


@pytest.mark.parametrize(
    ("key", "args"), [("sniff_pmkid", ""), ("sniff_pmkid_channels", "channels=6")]
)
def test_a_capture_that_only_listens_is_audited_and_no_attack(key, args):
    p = plan({"command": "run", "key": key, "args": args})
    assert (p.audit, p.is_attack) == (True, False)


def test_flocksig_requires_all_three_args():
    p = plan(
        {"command": "run", "key": "flocksig", "args": "require_oui=true,band=both,full_sweep=false"}
    )
    assert p.ble_command == "CMD:flocksig:require_oui=true,band=both,full_sweep=false"


@pytest.mark.parametrize(
    "args",
    [
        "band=both,full_sweep=false",
        "require_oui=true,full_sweep=false",
        "require_oui=true,band=both",
    ],
)
def test_flocksig_rejects_missing_args(args):
    with pytest.raises(CommandError) as ei:
        plan({"command": "run", "key": "flocksig", "args": args})
    assert str(ei.value) == "args_required"


def test_flocksig_rejects_bad_band():
    with pytest.raises(CommandError) as ei:
        plan(
            {
                "command": "run",
                "key": "flocksig",
                "args": "require_oui=true,band=6,full_sweep=false",
            }
        )
    assert str(ei.value) == "bad_value"


def test_bond_clearall_is_audited_not_an_attack():
    p = plan({"command": "run", "key": "bond_clearall"})
    assert p.ble_command == "CMD:bondclearall:"
    assert p.audit is True and p.is_attack is False


def test_deauth_manual_mode():
    p = _attack("atk_deauth_manual", "targets=AA:BB:CC:DD:EE:01,DE:AD:BE:EF:00:02,6")
    assert p.ble_command == (
        "CMD:attack:type=deauth,mode=manual,targets=AA:BB:CC:DD:EE:01,DE:AD:BE:EF:00:02,6"
    )


def test_beacon_funny_mode():
    assert _attack("atk_beacon_funny").ble_command == "CMD:attack:type=beacon,mode=funny"


def test_badmsg_targeted_flag_ordering():
    p = _attack("atk_badmsg", "targeted=true,targets=AA:BB:CC:DD:EE:01,11:22:33:44:55:66,6,Net")
    assert p.ble_command == (
        "CMD:attack:type=badmsg,targeted=true,targets=AA:BB:CC:DD:EE:01,11:22:33:44:55:66,6,Net"
    )


def test_badmsg_targeted_optional():
    p = _attack("atk_sleep", "targets=AA:BB:CC:DD:EE:01,11:22:33:44:55:66,6,Net")
    assert p.ble_command == (
        "CMD:attack:type=sleep,targets=AA:BB:CC:DD:EE:01,11:22:33:44:55:66,6,Net"
    )


@pytest.mark.parametrize(
    "args,expected",
    [
        ("payload=deadbeef", "CMD:attack:type=bt_airtag,payload=deadbeef"),
        ("mac=AA:BB:CC:DD:EE:FF", "CMD:attack:type=bt_airtag,mac=AA:BB:CC:DD:EE:FF"),
        ("target=3", "CMD:attack:type=bt_airtag,target=3"),
    ],
)
def test_bt_airtag_identifier_forms(args, expected):
    assert _attack("atk_bt_airtag", args).ble_command == expected


def test_bt_airtag_requires_one_identifier():
    with pytest.raises(CommandError) as ei:
        _attack("atk_bt_airtag", "")
    assert str(ei.value) == "args_required"


@pytest.mark.parametrize("bad", ["target=999", "target=-1", "target=x"])
def test_bt_airtag_index_bounds(bad):
    with pytest.raises(CommandError) as ei:
        _attack("atk_bt_airtag", bad)
    assert str(ei.value) == "bad_value"


def test_full_target_list_up_to_the_firmware_maximum():
    targets = ";".join(["AA:BB:CC:DD:EE:01,6"] * 25)
    p = _attack("atk_deauth_basic", f"targets={targets}")
    assert p.ble_command.endswith(targets)


def test_target_list_over_the_maximum_is_refused():
    targets = ";".join(["AA:BB:CC:DD:EE:01,6"] * 26)
    with pytest.raises(CommandError):
        _attack("atk_deauth_basic", f"targets={targets}")
