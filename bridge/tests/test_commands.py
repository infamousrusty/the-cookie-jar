"""Unit tests for HA -> Biscuit command planning/translation."""

import pytest

from biscuit_bridge.commands import CommandError, plan

# -- device (BLE) commands: confirmed grammar ------------------------------


def test_start_wifi_scan_ap():
    p = plan({"command": "start_wifi_scan", "mode": "ap"})
    assert p.bucket == "device"
    assert p.ble_command == "CMD:scanap:"


def test_start_wifi_scan_all():
    p = plan({"command": "start_wifi_scan", "mode": "all"})
    assert p.ble_command == "CMD:scanall:"


def test_start_wifi_scan_defaults_to_ap():
    assert plan({"command": "start_wifi_scan"}).ble_command == "CMD:scanap:"


def test_start_bt_scan():
    p = plan({"command": "start_bt_scan"})
    assert p.bucket == "device"
    assert p.ble_command == "CMD:sniffbt:type=all"


def test_stop_scan():
    assert plan({"command": "stop_scan"}).ble_command == "CMD:stopscan:"


@pytest.mark.parametrize(
    "payload,reason",
    [
        ({"command": "start_wifi_scan", "mode": "deauth"}, "bad_mode"),
        ({"command": "start_bt_scan", "type": "spoof"}, "bad_type"),
        ({"command": ""}, "missing_command"),
        ({"command": "nope"}, "unknown_command"),
        ("notadict", "payload_not_object"),
    ],
)
def test_rejected_commands(payload, reason):
    with pytest.raises(CommandError) as ei:
        plan(payload)
    assert str(ei.value) == reason


# Undocumented/offensive firmware features must not translate to a frame.
@pytest.mark.parametrize("name", ["deauth", "beacon", "wardrive", "spoof", "foxhunt"])
def test_undocumented_commands_are_unknown(name):
    with pytest.raises(CommandError) as ei:
        plan({"command": name})
    assert str(ei.value) == "unknown_command"


# -- connection commands ---------------------------------------------------


def test_connect_requires_valid_address():
    p = plan({"command": "connect", "address": "AA:BB:CC:DD:EE:FF"})
    assert p.bucket == "conn"
    assert p.args["address"] == "AA:BB:CC:DD:EE:FF"


def test_connect_rejects_bad_address():
    with pytest.raises(CommandError) as ei:
        plan({"command": "connect", "address": "not an address"})
    assert str(ei.value) == "bad_address"


def test_discover_and_disconnect():
    assert plan({"command": "discover"}).bucket == "conn"
    assert plan({"command": "disconnect"}).bucket == "conn"


# -- local commands --------------------------------------------------------


def test_set_min_rssi_valid_and_invalid():
    assert plan({"command": "set_min_rssi", "value": -90}).args["value"] == -90
    with pytest.raises(CommandError):
        plan({"command": "set_min_rssi", "value": 50})
    with pytest.raises(CommandError):
        plan({"command": "set_min_rssi"})


def test_ping_is_local():
    assert plan({"command": "ping"}).bucket == "local"
