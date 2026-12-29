"""ESP32 Marauder adapter tests (DEV-01, ADR-0021).

Encode is tested byte-exact against the documented Marauder CLI (CommandLine.*
at v1.22.0) and needs no hardware. Decode is deliberately minimal here: only
the boot banner has a stable documented format, so the tests assert that scan
output is NOT turned into fabricated observations. The observation decoder and
its real-hardware transcript corpus (Marauder spike S1) land in a follow-up.
"""

from __future__ import annotations

import pytest

from biscuit_bridge.adapters.marauder import (
    BT_SCAN_TYPES,
    DECLARED,
    MarauderAdapter,
)
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import Adapter, DecodeContext, FirmwareInfo
from biscuit_bridge.platform.capabilities import CAPABILITY_IDS, CapabilityClass, capability_class
from biscuit_bridge.platform.envelope import Envelope
from biscuit_bridge.platform.errors import CommandError


def _ctx() -> DecodeContext:
    return DecodeContext(
        rx_ts="2026-12-23T20:30:00.000Z",
        device_id=ids.new_device_id(),
        adapter="marauder",
        transport="serial",
        firmware=None,
    )


@pytest.fixture
def adapter() -> MarauderAdapter:
    return MarauderAdapter()


# -- identity and capabilities ----------------------------------------------


def test_satisfies_adapter_protocol(adapter) -> None:
    assert isinstance(adapter, Adapter)
    assert adapter.name == "marauder"


ANSWER = (
    '@MARAUDER:{"protocol":1,"tx":"cookiejar","command":"protocolinfo","status":"success",'
    '"code":"OK","firmware":"v1.22.0","capabilities":[]}'
)
BANNER = ["ESP32 Marauder", "", "v1.22.0", "", "By: justcallmekoko", "", "----"]


def test_it_is_asked_with_the_one_command_that_only_answers(adapter) -> None:
    assert adapter.identify_request() == b"\nprotocolinfo --machine cookiejar\n"
    assert adapter.probe_request() is None


@pytest.mark.parametrize("line", [ANSWER, "> " + ANSWER, "\x1b[0m> > " + ANSWER])
def test_the_answer_names_the_version(adapter, line) -> None:
    assert adapter.parse_identity(["#protocolinfo --machine cookiejar", line]) == FirmwareInfo(
        adapter="marauder", firmware="ESP32 Marauder", version="1.22.0"
    )


@pytest.mark.parametrize(
    "line",
    [
        ANSWER.replace("cookiejar", "other"),  # not to this question
        ANSWER.replace("protocolinfo", "sdstream"),
        ANSWER.replace("v1.22.0", "newest"),
        ANSWER.replace("}", ""),
        "@MARAUDER:[1]}",
        "-60 Ch: 1 " + ANSWER,
        "-60 Device: marauder",
        "ESSID: ESP32 Marauder",
    ],
)
def test_nothing_else_passes_for_an_answer(adapter, line) -> None:
    assert adapter.parse_identity([line]) is None


def test_the_banner_is_read_once_the_version_has_come(adapter) -> None:
    assert adapter.parse_identity(BANNER[:2]) is None
    assert adapter.parse_identity(BANNER[:3]) == FirmwareInfo(
        adapter="marauder", firmware="ESP32 Marauder", version="1.22.0"
    )


def test_parse_identity_banner_with_version(adapter) -> None:
    fw = adapter.parse_identity(["ESP32 Marauder v1.22.0", "Build: foo"])
    assert fw == FirmwareInfo(adapter="marauder", firmware="ESP32 Marauder", version="1.22.0")


def test_parse_identity_banner_without_a_version(adapter) -> None:
    fw = adapter.parse_identity(["ESP32 Marauder", *["--"] * 6])
    assert fw == FirmwareInfo(adapter="marauder", firmware="ESP32 Marauder", version=None)


def test_parse_identity_none_without_banner(adapter) -> None:
    assert adapter.parse_identity(["random serial noise", "0 APs found"]) is None


def test_parse_identity_empty(adapter) -> None:
    assert adapter.parse_identity([]) is None


def test_declared_and_verified_capabilities(adapter) -> None:
    fw = FirmwareInfo(adapter="marauder")
    assert adapter.declared_capabilities(fw) == DECLARED
    assert adapter.verified_capabilities(fw, []) == DECLARED


def test_declared_are_known_passive_capabilities() -> None:
    # Every declared id is a frozen platform capability and WP-A is passive only.
    assert DECLARED <= CAPABILITY_IDS
    assert all(capability_class(cap) is CapabilityClass.PASSIVE for cap in DECLARED)


def test_declared_excludes_active_and_intrusive() -> None:
    # Mismatched or gated capabilities are deliberately not offered (see module docstring).
    assert "net.port.scan" not in DECLARED
    assert "bt.classic.scan" not in DECLARED
    assert "wifi.attack.deauth" not in DECLARED


# -- encode ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability", "expected"),
    [
        ("wifi.scan.all", b"scanall\n"),
        ("wifi.sniff.beacon", b"sniffbeacon\n"),
        ("wifi.sniff.probe", b"sniffprobe\n"),
        ("remoteid.scan", b"remoteid scan\n"),
        ("gnss.read", b"gpsdata\n"),
    ],
)
def test_encode_fixed_commands(adapter, capability, expected) -> None:
    assert adapter.encode(capability, {}) == expected


def test_encode_ble_scan_without_type(adapter) -> None:
    assert adapter.encode("ble.scan", {}) == b"sniffbt\n"


def test_encode_ble_scan_empty_type_is_general(adapter) -> None:
    assert adapter.encode("ble.scan", {"type": ""}) == b"sniffbt\n"


@pytest.mark.parametrize("bt_type", sorted(BT_SCAN_TYPES))
def test_encode_ble_scan_with_each_type(adapter, bt_type) -> None:
    assert adapter.encode("ble.scan", {"type": bt_type}) == f"sniffbt -t {bt_type}\n".encode()


def test_encode_ble_scan_bad_type(adapter) -> None:
    with pytest.raises(CommandError) as exc:
        adapter.encode("ble.scan", {"type": "meshtastic"})
    assert exc.value.code == "bad_value"


def test_encode_rejects_unexpected_arg_on_fixed_command(adapter) -> None:
    with pytest.raises(CommandError) as exc:
        adapter.encode("wifi.scan.all", {"channel": "6"})
    assert exc.value.code == "unknown_param"


def test_encode_rejects_unexpected_arg_on_ble_scan(adapter) -> None:
    with pytest.raises(CommandError) as exc:
        adapter.encode("ble.scan", {"type": "airtag", "extra": "x"})
    assert exc.value.code == "unknown_param"


def test_encode_not_offered(adapter) -> None:
    for cap in ("wifi.attack.deauth", "net.port.scan", "bt.classic.scan", "wifi.scan.ap"):
        with pytest.raises(CommandError) as exc:
            adapter.encode(cap, {})
        assert exc.value.code == "not_offered"


# -- decode ------------------------------------------------------------------


def test_decode_banner_emits_status_with_version(adapter) -> None:
    events = adapter.decode("ESP32 Marauder v1.22.0", _ctx())
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Envelope)
    assert event.type == "status"
    assert event.payload == {"marauder": "banner", "version": "1.22.0"}
    assert ids.is_ulid(event.event_id)


def test_decode_banner_without_version(adapter) -> None:
    events = adapter.decode("ESP32 Marauder", _ctx())
    assert events[0].payload == {"marauder": "banner", "version": None}


@pytest.mark.parametrize(
    "line",
    [
        "RSSI: -42 CH: 6 BSSID: AA:BB:CC:DD:EE:FF ESSID: HomeNet",
        "0: AA:BB:CC:DD:EE:FF -70 airtag",
        "",
        "Scan stopped",
        "garbage \x01 bytes",
    ],
)
def test_decode_scan_output_is_dropped_not_fabricated(adapter, line) -> None:
    # No observation is invented from unconfirmed scan-line formats.
    assert adapter.decode(line, _ctx()) == []


def test_a_stop_is_one_fixed_command(adapter) -> None:
    assert adapter.encode_stop() == b"stopscan\n"
