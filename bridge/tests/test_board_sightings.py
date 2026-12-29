"""What a board reports, as the live list takes it (``board_sightings.py``)."""

from __future__ import annotations

import pytest

from biscuit_bridge.board_sightings import observation
from biscuit_bridge.parser import APObservation, BTObservation, STAObservation
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.observation import LiveObservation

ONE = "02:00:00:00:00:01"
TWO = "02:00:00:00:00:02"


def report(kind: str, **fields):
    """As it comes over the bus."""
    about = {"rx_ts": "2026-01-01T00:00:00Z", "device_id": ids.new_device_id(), "adapter": "x"}
    return LiveObservation(kind=kind, id=ONE, id_mode="raw", **about, **fields).to_dict()


def seen(kind: str, **fields):
    return observation(report(kind, **fields))


def test_an_access_point_needs_a_channel_and_a_signal():
    full = {"ssid": "home", "channel": 6, "rssi": -50, "security": "WPA2"}
    found = seen("wifi_ap", **full)
    assert isinstance(found, APObservation)
    assert (found.bssid, found.ssid, found.channel, found.rssi) == (ONE, "home", 6, -50)
    for missing in ("channel", "rssi"):
        assert seen("wifi_ap", **{**full, missing: None}) is None


@pytest.mark.parametrize(
    ("raw", "network"), [(f"bssid={TWO}", TWO), ("", None), (f"bssid={TWO} and more", None)]
)
def test_a_client_is_listed_with_its_network_when_that_is_known(raw, network):
    found = seen("wifi_sta", channel=1, rssi=-60, raw=raw)
    assert isinstance(found, STAObservation)
    assert (found.mac, found.bssid) == (ONE, network)


@pytest.mark.parametrize(("kind", "called"), [("ble", "BLE"), ("bt_classic", "CLASSIC")])
def test_a_bluetooth_device_needs_a_signal(kind, called):
    found = seen(kind, rssi=-70)
    assert isinstance(found, BTObservation)
    assert (found.mac, found.dev_type, found.name) == (ONE, called, "")
    assert seen(kind) is None


def test_what_is_not_an_address_as_heard_or_not_a_known_kind_is_left_out():
    heard = report("ble", rssi=-70)
    assert observation({**heard, "id_mode": "hashed"}) is None
    assert observation({**heard, "kind": "lora_node"}) is None
    assert observation({}) is None
