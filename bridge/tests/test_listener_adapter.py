"""What the adapter makes of the listener's lines, one by one.

The lines that the firmware really prints are in ``test_listener_firmware.py``, its
conversation with the app in ``test_board_adapters.py``.
"""

from __future__ import annotations

import json

import pytest

from biscuit_bridge.adapters.listener import ListenerAdapter
from biscuit_bridge.groups import MENUS
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext, FirmwareInfo
from biscuit_bridge.platform.errors import CommandError
from biscuit_bridge.scans import turns

CTX = DecodeContext(
    rx_ts="2026-12-29T12:00:00.000Z",
    device_id=ids.new_device_id(),
    adapter="listener",
    transport="serial",
)
WIFI = {"t": "wifi", "ms": 1, "mac": "02:11:22:33:44:55", "rssi": -61, "ch": 36, "auth": "WPA2"}
BLE = {"t": "ble", "ms": 1, "mac": "02:11:22:33:44:55", "rssi": -70, "addr_type": "random"}
ZIGBEE = {
    "t": "zigbee",
    "ms": 1,
    "id": "1A62/0001",
    "ch": 15,
    "net": "1A62",
    "encrypted": True,
    "frame": "data",
}


def _heard(line: dict | str, capability: str = "radio.scan.all") -> dict | None:
    adapter = ListenerAdapter()
    adapter.encode(capability, {})
    text = line if isinstance(line, str) else json.dumps(line, separators=(",", ":"))
    events = adapter.decode(text, CTX)
    assert len(events) <= 1
    if not events or events[0].type != "observation":
        return None
    return {k: v for k, v in events[0].payload.items() if v is not None}


def test_a_network() -> None:
    seen = _heard(WIFI | {"ssid_hex": "Café".encode().hex().upper(), "n": 3})
    assert seen is not None
    assert (seen["kind"], seen["id"], seen["ssid"]) == ("wifi_ap", "02:11:22:33:44:55", "Café")
    assert (seen["rssi"], seen["channel"], seen["security"]) == (-61, 36, "WPA2")
    assert seen["location_source"] == "none"


def test_an_open_network_and_where_it_was_heard() -> None:
    seen = _heard(WIFI | {"auth": "OPEN", "lat": 51.5, "lon": -0.125, "acc": 6})
    assert seen is not None
    assert seen["security"] == "Open"
    assert (seen["lat"], seen["lon"], seen["accuracy_m"]) == (51.5, -0.125, 6.0)
    assert seen["location_source"] == "device_gnss"


def test_a_bluetooth_device() -> None:
    seen = _heard(BLE | {"name_hex": "4C616D70", "company": 76, "uuids": "180F"})
    assert seen is not None
    assert (seen["kind"], seen["name"], seen["raw"]) == ("ble", "Lamp", "company=004C")


def test_a_zigbee_device() -> None:
    seen = _heard(ZIGBEE)
    assert seen is not None
    assert (seen["kind"], seen["id"], seen["frequency_mhz"]) == ("ieee802154", "1A62/0001", 2425)
    assert seen["detail"] == {
        "scope": "network",
        "frame_type": "data",
        "pan_id": "1A62",
        "link_quality": None,
        "secured": True,
    }
    long = {k: v for k, v in ZIGBEE.items() if k not in ("id", "net")}
    seen = _heard(long | {"mac": "00:12:4B:00:01:02:03:04"})
    assert seen is not None
    assert seen["detail"]["scope"] == "global"


@pytest.mark.parametrize(
    "wrong",
    [
        WIFI | {"mac": "02:11:22:33:44"},
        WIFI | {"mac": "FF:FF:FF:FF:FF:FF"},
        WIFI | {"mac": 5},
        WIFI | {"rssi": "-61"},
        WIFI | {"rssi": -61.5},
        WIFI | {"rssi": -400},
        WIFI | {"ssid_hex": "4C6"},
        WIFI | {"ssid_hex": 41},
        WIFI | {"lat": 51.5, "lon": -0.125},
        WIFI | {"lat": 951.5, "lon": 0, "acc": 5},
        WIFI | {"lat": "x", "lon": 0, "acc": 5},
        {"t": "wifi"},
        BLE | {"company": 70000},
        BLE | {"company": True},
        ZIGBEE | {"id": "nobody"},
        ZIGBEE | {"net": "x"},
        ZIGBEE | {"net": None},
        ZIGBEE | {"frame": "other"},
        ZIGBEE | {"encrypted": "no"},
        ZIGBEE | {"ch": "15"},
        ZIGBEE | {"t": ["zigbee"]},
        {"t": "status", "wifi": "joined"},
        '{"t":"wifi"',
        "[" * 5000,
        "[]",
        "wifi",
    ],
)
def test_what_is_not_as_the_format_says_is_left_out(wrong) -> None:
    assert _heard(wrong) is None


def test_only_what_was_asked_for_is_passed_on() -> None:
    assert _heard(BLE, "wifi.scan.ap") is None
    assert _heard(BLE, "ble.scan") is not None
    assert _heard(ZIGBEE, "wifi.ble.scan") is None
    adapter = ListenerAdapter()
    adapter.encode("ble.scan", {})
    assert adapter.encode_stop() == b"lines off\n"
    assert adapter.decode(json.dumps(BLE), CTX) == []


def test_the_s3_has_no_802154() -> None:
    adapter = ListenerAdapter()
    s3 = adapter.declared_capabilities(FirmwareInfo(adapter="listener", board="esp32s3"))
    c6 = adapter.declared_capabilities(FirmwareInfo(adapter="listener", board="esp32c6"))
    assert s3 == {"wifi.scan.ap", "ble.scan", "wifi.ble.scan"}
    assert c6 == {scan.key for scan in MENUS["listener"]}


def test_it_never_takes_turns() -> None:
    menu = MENUS["listener"]
    assert [scan.key for scan in turns(["networks"], menu)] == ["wifi.scan.ap"]
    assert [scan.key for scan in turns(["networks", "bluetooth"], menu)] == ["wifi.ble.scan"]
    for topics in (["networks", "zigbee"], ["networks", "bluetooth", "zigbee"]):
        assert [scan.key for scan in turns(topics, menu)] == ["radio.scan.all"]


def test_commands_that_it_does_not_have() -> None:
    adapter = ListenerAdapter()
    for capability, args in (("wifi.attack.deauth", {}), ("wifi.scan.ap", {"channel": "1"})):
        with pytest.raises(CommandError):
            adapter.encode(capability, args)


@pytest.mark.parametrize(
    "said",
    [
        '{"t":"hello","v":1,"fw":"my-scanner"}',
        '{"t":"hello","v":2,"fw":"cookiejar-listener"}',
        '{"t":"status","fw":"cookiejar-listener","v":1}',
        "cookiejar-listener 1.0.0",
    ],
)
def test_another_sender_of_lines_is_not_taken_for_it(said) -> None:
    assert ListenerAdapter().parse_identity([said]) is None
