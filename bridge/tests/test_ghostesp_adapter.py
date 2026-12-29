"""What the GhostESP adapter makes of each line, and what it can send."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge.adapters.ghostesp import DECLARED, GhostEspAdapter
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext, FirmwareInfo
from biscuit_bridge.platform.errors import CommandError

CTX = DecodeContext("2026-12-27T11:00:00.000Z", ids.new_device_id(), "ghostesp", "serial")
AP = (
    "WD:AP ts=12345 bssid=02:00:00:00:00:0A ssid_hex=4578616d706c65"
    " rssi=-61 ch=149 auth=WPA2 hidden=0"
)
BLE = "WD:BLE ts=12345 mac=0B:00:00:00:00:02 name_hex=546167 rssi=-70 type=scan_rsp mfg="


def _decode(line: str) -> list[tuple[str, dict]]:
    return [(e.type, dict(e.payload or {})) for e in GhostEspAdapter().decode(line, CTX)]


def _one(line: str) -> dict:
    ((kind, payload),) = _decode(line)
    assert kind == "observation"
    return payload


# -- what is sent ------------------------------------------------------------------


def test_every_byte_that_can_be_sent():
    adapter = GhostEspAdapter()
    assert {capability: adapter.encode(capability, {}) for capability in DECLARED} == {
        "wifi.scan.ap": b"stop\nwdstream stop\nwdstream start -wifi -ch auto\n",
        "ble.scan": b"stop\nwdstream stop\nwdstream start -ble\n",
        "wifi.scan.sta": b"stop\nwdstream stop\nscansta\n",
    }
    assert adapter.encode_stop() == b"stop\nwdstream stop\n"
    assert adapter.identify_request() == b"\nversion\n"
    assert adapter.probe_request() == b"wdstream status\n"


@pytest.mark.parametrize(
    ("capability", "args", "code"),
    [
        ("wifi.attack.deauth", {}, "not_offered"),
        ("wifi.sniff.probe", {}, "not_offered"),
        ("wifi.scan.ap", {"channel": "6\nreboot"}, "unknown_param"),
        ("ble.scan", {"type": "airtag"}, "unknown_param"),
    ],
)
def test_nothing_else_can_be_sent(capability, args, code):
    with pytest.raises(CommandError) as refused:
        GhostEspAdapter().encode(capability, args)
    assert refused.value.code == code


# -- which firmware ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "version", "board"),
    [
        ("GhostESP v2.2.2 (esp32c5)", "2.2.2", "esp32c5"),
        ("ghost:/ $ GhostESP v2.2.3-pre4 (CYD 2.4 Dual)", "2.2.3-pre4", "CYD 2.4 Dual"),
        ("\x1b[32mGhostESP 2.3\x1b[0m", "2.3", None),
    ],
)
def test_identity(line, version, board):
    seen = GhostEspAdapter().parse_identity(["booting", line])
    assert seen == FirmwareInfo("ghostesp", "GhostESP", version, board)


def test_no_identity():
    adapter = GhostEspAdapter()
    assert adapter.parse_identity(["ESP32 Marauder v1.22.0", "GhostESP", "", "v2.2.2"]) is None
    assert adapter.declared_capabilities(FirmwareInfo("ghostesp")) == DECLARED


# -- what is read ------------------------------------------------------------------


def test_a_network():
    seen = _one(AP)
    assert (seen["kind"], seen["id"], seen["ssid"]) == ("wifi_ap", "02:00:00:00:00:0A", "Example")
    assert (seen["rssi"], seen["channel"], seen["security"]) == (-61, 149, "WPA2")
    assert seen["detail"] is None


def test_a_bluetooth_address_is_turned_around():
    """The firmware prints ``addr.val[0]`` first, which is its last byte."""
    seen = _one(BLE)
    assert (seen["kind"], seen["id"], seen["name"]) == ("ble", "02:00:00:00:00:0B", "Tag")
    assert seen["raw"] is None
    assert _one(BLE + "004C")["raw"] == "company=004C"


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        (b"", None),
        (b"  ", None),
        ("Café".encode(), "Café"),
        ("Cafe\u0301".encode(), "Café"),
        (b"Caf\xe9", "Caf?"),
        (b"\xff" * 32, "?" * 32),
        (b"a\nWD:AP bssid=02", "aWD:AP bssid=02"),
        (b"\x1b[2Ja", "[2Ja"),
        # Normalised it would be longer than a network name can be.
        ("\u0958".encode() * 10, "\u0915\u093c" * 5),
    ],
)
def test_names_are_anybodys_text(name, shown):
    assert _one(AP.replace("4578616d706c65", name.hex()))["ssid"] == shown


@pytest.mark.parametrize("before", ["", "ghost:/ $ ", "\x1b[1;32mghost\x1b[0m:/ $ \x1b[K", "\r"])
def test_a_record_may_follow_the_prompt(before):
    assert _one(before + AP) == _one(AP)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "Scan finished, 12 networks",
        "wdstream start -wifi -ch auto",
        "WD:NEW a=1",
        "WD:AP",
        AP[:-30],
        AP.replace("rssi=-61 ", ""),
        AP.replace("rssi=-61", "rssi=-61 rssi=-10"),
        AP.replace("rssi=-61", "rssi=x"),
        AP.replace("rssi=-61", "rssi=-999"),
        AP.replace("ch=149", "ch=0"),
        AP.replace("02:00:00:00:00:0A", "00:00:00:00:00:00"),
        AP.replace("02:00:00:00:00:0A", "02:00:00:00:00"),
        AP.replace("4578616d706c65", "4578616d706c6"),
        AP.replace("4578616d706c65", "zz"),
        AP.replace("4578616d706c65", "00" * 33),
        "x" * 130 + AP,
        BLE.replace("mac=0B", "mac=XB"),
        BLE.replace(" mfg=", ""),
        BLE.replace("rssi=-70", "rssi="),
    ],
)
def test_what_is_not_a_whole_record_is_left_out(line):
    assert _decode(line) == []


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("WD:BEGIN type=wifi interval=2000 channel=auto", ("status", {"scan": "running"})),
        (
            "WD:STATUS aps=12 bles=0 ch=36 uptime=1m02s",
            (
                "status",
                {"scan": "running", "access_points": 12, "bluetooth": 0, "channel": 36},
            ),
        ),
        (
            "WD:STATUS running=0 aps=12 bles=3",
            (
                "status",
                {"scan": "idle", "access_points": 12, "bluetooth": 3, "channel": None},
            ),
        ),
        ("WD:END reason=stop", ("status", {"scan": "idle", "reason": "stop"})),
        ("WD:END reason=else", ("status", {"scan": "idle", "reason": "unknown"})),
        ("WD:ERROR error=already_running", ("error", {"error": "already_running"})),
        ("WD:ERROR op=scan err=ESP_ERR_WIFI_STATE", ("error", {"error": "scan"})),
        ("WD:ERROR error=bad_arg arg=-x", ("error", {"error": "bad_arg"})),
        ("WD:ERROR error=something_new", ("error", {"error": "unknown"})),
        ("WD:ERROR", ("error", {"error": "unknown"})),
    ],
)
def test_what_the_stream_says_of_itself(line, expected):
    assert _decode(line) == [expected]


@given(st.text(max_size=200), st.sampled_from(["", "WD:AP ", "WD:BLE ", "WD:STATUS ", "WD:ERROR "]))
def test_any_text_is_read_or_left_out(text, start):
    for event in GhostEspAdapter().decode(start + text, CTX):
        assert event.type in {"observation", "status", "error"}


@given(st.integers(0, len(AP)), st.integers(0, len(AP)))
def test_a_record_that_lost_a_piece_never_becomes_another_device(a, b):
    first, last = sorted((a, b))
    for kind, seen in _decode(AP[:first] + AP[last:]):
        if kind == "observation":
            assert seen["id"] == "02:00:00:00:00:0A"


# -- Wi-Fi clients, from the lines meant for a person ------------------------------------


CLIENT = [
    "New Station:",
    "Station: 02:00:00:00:00:0C,",
    "STA Vendor: Example, Inc.,",
    "Associated AP: Example,",
    "AP BSSID: 02:00:00:00:00:0a,",
    "AP Vendor: Unknown",
]


def _all(lines: list[str]) -> list[tuple[str, dict]]:
    adapter = GhostEspAdapter()
    return [(e.type, dict(e.payload or {})) for line in lines for e in adapter.decode(line, CTX)]


def test_a_client_and_the_network_it_is_on():
    ((kind, seen),) = _all(CLIENT)
    assert kind == "observation"
    assert (seen["kind"], seen["id"], seen["rssi"]) == ("wifi_sta", "02:00:00:00:00:0C", None)
    assert seen["raw"] == "bssid=02:00:00:00:00:0A"
    assert seen["ssid"] is None
    assert len(_all(["\x1b[1;32mghost\x1b[0m:/ $ " + CLIENT[1], *CLIENT[2:]])) == 1


@pytest.mark.parametrize(
    "lines",
    [
        CLIENT[2:],  # no client
        CLIENT[:4],  # no network
        [CLIENT[1], "something else", *CLIENT[2:]],  # not one after the other
        [CLIENT[1], "AP BSSID: FF:FF:FF:FF:FF:FF,"],
        ["Station: FF:FF:FF:FF:FF:FF,", CLIENT[4]],
        # A network that is named to look like another client.
        [*CLIENT[:3], "Associated AP: Station: 02:00:00:00:00:0E,,", CLIENT[1]],
    ],
)
def test_half_a_client_is_none(lines):
    assert _all(lines) == []


def test_a_name_that_looks_like_an_address_line_changes_nothing():
    forged = [*CLIENT[:3], "Associated AP: AP BSSID: 02:00:00:00:00:0E,,", *CLIENT[4:]]
    ((_, seen),) = _all(forged)
    assert seen["raw"] == "bssid=02:00:00:00:00:0A"


def test_that_it_listens_for_clients_is_said():
    assert _all(["Started Station Scan (Channel Hopping Enabled)..."]) == [
        ("status", {"scan": "running"})
    ]
