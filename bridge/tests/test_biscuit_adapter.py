"""Biscuit reference adapter tests (ADR-0021, ADR-P13).

The transcript corpus below is SYNTHETIC, derived from the documented line
formats in docs/biscuit-ble-protocol.md; it is not a recorded real-hardware
capture (spike S1). Swap the lines for recorded device output when available.
"""

from __future__ import annotations

import pytest

from biscuit_bridge.adapters.biscuit import DECLARED, BiscuitAdapter
from biscuit_bridge.parser import Unknown, parse_line
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import Adapter, DecodeContext, FirmwareInfo
from biscuit_bridge.platform.errors import CommandError


def _ctx() -> DecodeContext:
    return DecodeContext(
        rx_ts="2026-12-23T19:00:00.000Z",
        device_id=ids.new_device_id(),
        adapter="biscuit",
        transport="ble",
        firmware=None,
    )


@pytest.fixture
def adapter() -> BiscuitAdapter:
    return BiscuitAdapter()


# -- identity and capabilities ----------------------------------------------


def test_satisfies_adapter_protocol(adapter) -> None:
    assert isinstance(adapter, Adapter)
    assert adapter.name == "biscuit"


def test_no_identity_or_probe_request(adapter) -> None:
    assert adapter.identify_request() is None
    assert adapter.probe_request() is None


def test_parse_identity_from_status(adapter) -> None:
    assert adapter.parse_identity(["STATUS:1:Ready"]) == FirmwareInfo(adapter="biscuit")


def test_parse_identity_from_telemetry(adapter) -> None:
    assert adapter.parse_identity(['{"v":1,"c5Connected":true}']) == FirmwareInfo(adapter="biscuit")


def test_parse_identity_none_without_evidence(adapter) -> None:
    assert adapter.parse_identity(["??noise", "DATA:AP:x"]) is None


def test_declared_and_verified_capabilities(adapter) -> None:
    fw = FirmwareInfo(adapter="biscuit")
    assert adapter.declared_capabilities(fw) == DECLARED
    assert adapter.verified_capabilities(fw, []) == DECLARED
    # The reference adapter declares only the passive scan surface, no attacks.
    assert "wifi.attack.deauth" not in DECLARED
    assert "net.port.scan" not in DECLARED


# -- encode ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability", "args", "expected"),
    [
        ("wifi.scan.ap", {}, b"CMD:scanap:"),
        ("wifi.scan.sta", {}, b"CMD:scansta:"),
        ("wifi.scan.all", {}, b"CMD:scanall:"),
        ("wifi.sniff.beacon", {}, b"CMD:sniffbeacon:"),
        ("wifi.sniff.probe", {}, b"CMD:sniffprobe:"),
        ("ble.scan", {}, b"CMD:sniffbt:type=all"),
        ("ble.scan", {"type": "airtag"}, b"CMD:sniffbt:type=airtag"),
        ("ble.scan", {"type": "meshtastic"}, b"CMD:sniffbt:type=meshtastic"),
    ],
)
def test_encode(adapter, capability, args, expected) -> None:
    assert adapter.encode(capability, args) == expected


def test_encode_undeclared_capability_is_not_offered(adapter) -> None:
    with pytest.raises(CommandError) as ei:
        adapter.encode("wifi.attack.deauth", {})
    assert ei.value.code == "not_offered"


def test_encode_rejects_bad_ble_scan_type(adapter) -> None:
    with pytest.raises(CommandError) as ei:
        adapter.encode("ble.scan", {"type": "bogus"})
    assert ei.value.code == "bad_value"


def test_encode_rejects_unknown_param(adapter) -> None:
    with pytest.raises(CommandError) as ei:
        adapter.encode("wifi.scan.ap", {"channel": "6"})
    assert ei.value.code == "unknown_param"


# -- decode ------------------------------------------------------------------


def test_decode_ap_observation(adapter) -> None:
    ctx = _ctx()
    (env,) = adapter.decode("DATA:AP:MyNet,AA:BB:CC:DD:EE:FF,6,-50,[WPA2_PSK]", ctx)
    assert env.type == "observation"
    assert env.device_id == ctx.device_id
    assert env.adapter == "biscuit" and env.transport == "ble"
    assert ids.is_ulid(env.event_id)
    p = env.payload
    assert p["kind"] == "wifi_ap"
    assert p["id"] == "AA:BB:CC:DD:EE:FF" and p["id_mode"] == "raw"
    assert p["ssid"] == "MyNet" and p["channel"] == 6 and p["rssi"] == -50
    assert p["security"] == "[WPA2_PSK]"


def test_decode_sta_with_mac(adapter) -> None:
    (env,) = adapter.decode("DATA:STA:AA:BB:CC:DD:EE:01,-70", _ctx())
    assert env.payload["kind"] == "wifi_sta"
    assert env.payload["id"] == "AA:BB:CC:DD:EE:01" and env.payload["rssi"] == -70


def test_decode_sta_with_channel(adapter) -> None:
    (env,) = adapter.decode("DATA:STA:AA:BB:CC:DD:EE:01,AA:BB:CC:DD:EE:02,6,2", _ctx())
    assert env.payload["id"] == "AA:BB:CC:DD:EE:01"
    assert (env.payload["channel"], env.payload["rssi"]) == (6, 2)


def test_decode_sta_without_mac_is_dropped(adapter) -> None:
    assert adapter.decode("DATA:STA:field1,field2", _ctx()) == []


def test_decode_probe_is_a_station_without_the_network_it_asks_for(adapter) -> None:
    (env,) = adapter.decode("DATA:PROBE:02:00:00:00:00:01,SomeNet,6,-70", _ctx())
    p = env.payload
    assert (p["kind"], p["id"], p["channel"], p["rssi"]) == (
        "wifi_sta",
        "02:00:00:00:00:01",
        6,
        -70,
    )
    assert "SomeNet" not in repr(env)


def test_decode_beacon_tracker_and_ibeacon(adapter) -> None:
    (beacon,) = adapter.decode("DATA:BEACON:MyNet,02:00:00:00:00:01,6,-50,[OPEN]", _ctx())
    assert (beacon.payload["kind"], beacon.payload["ssid"]) == ("wifi_ap", "MyNet")
    (tracker,) = adapter.decode("DATA:FINDMY:02:00:00:00:00:02,-60,DULT,1", _ctx())
    assert (tracker.payload["kind"], tracker.payload["ble_type"]) == ("ble", "DULT")
    uuid = "0A0B0C0D-0000-4000-8000-00000000000F"
    (ibeacon,) = adapter.decode(f"DATA:IBEACON:02:00:00:00:00:03,-60,{uuid},1,65535", _ctx())
    assert ibeacon.payload["kind"] == "ble"
    assert uuid not in repr(ibeacon.payload)  # for the live list alone


@pytest.mark.parametrize(
    "record",
    [
        "DEAUTH:02:00:00:00:00:01,FF:FF:FF:FF:FF:FF,02:00:00:00:00:01,6,-60,deauth",
        "PWN:Rex,02:00:00:00:00:01,6,-60,pwnagotchi,12",
        "PINE:Net,02:00:00:00:00:01,6,-60,oui",
        "FLOCK:02:00:00:00:00:01,Camera,-60,SN1,name",
        "FLOCKSIG:02:00:00:00:00:01,-60,6,WIE4,FY1",
        "META:02:00:00:00:00:01,Glasses,-60,01AB,company",
        "NYANBOX:02:00:00:00:00:01,Badge,-60,7,1.2,Novice,1,0",
        "BISCUIT:02:00:00:00:00:01,Kitchen,-60,name,Mini",
        "STATS:1,2,3,4,5,-90,-30",
    ],
)
def test_decode_drops_what_the_contract_has_no_kind_for(adapter, record) -> None:
    assert not isinstance(parse_line("DATA:" + record), Unknown)
    assert adapter.decode("DATA:" + record, _ctx()) == []


def test_decode_ble_and_classic(adapter) -> None:
    (ble,) = adapter.decode("DATA:BT:Tag,11:22:33:44:55:66,-60,BLE", _ctx())
    assert ble.payload["kind"] == "ble"
    assert ble.payload["name"] == "Tag" and ble.payload["ble_type"] == "BLE"
    (classic,) = adapter.decode("DATA:BT:Spk,11:22:33:44:55:77,-40,CLASSIC", _ctx())
    assert classic.payload["kind"] == "bt_classic" and classic.payload["ble_type"] == "CLASSIC"


def test_decode_frames(adapter) -> None:
    ctx = _ctx()
    (ack,) = adapter.decode("RSP:stopscan:OK", ctx)
    assert ack.type == "command_ack" and ack.payload == {
        "command": "stopscan",
        "result": "OK",
        "ok": True,
    }
    (status,) = adapter.decode("STATUS:1:Ready", ctx)
    assert status.type == "status" and status.payload == {"code": "1", "text": "Ready"}
    (err,) = adapter.decode("ERROR:boom", ctx)
    assert err.type == "error" and err.payload == {"error": "boom"}
    (tel,) = adapter.decode('{"v":1,"c5Connected":true}', ctx)
    assert tel.type == "telemetry" and tel.payload["c5Connected"] is True
    (treq,) = adapter.decode("TIME:REQUEST:", ctx)
    assert treq.type == "status" and treq.payload == {"biscuit": "time_request"}


def test_decode_unknown_line_is_dropped(adapter) -> None:
    assert adapter.decode("??not a known prefix", _ctx()) == []


def test_decode_drops_observation_failing_trust_boundary(adapter) -> None:
    # Channel 999 parses but is out of the observation's allowed range, so the
    # record is dropped rather than raised.
    assert adapter.decode("DATA:AP:Bad,AA:BB:CC:DD:EE:FF,999,-50,OPEN", _ctx()) == []


def test_a_stop_is_the_same_command_as_the_scan_buttons_send(adapter) -> None:
    assert adapter.encode_stop() == adapter._frame({"command": "run", "key": "stopscan"})
