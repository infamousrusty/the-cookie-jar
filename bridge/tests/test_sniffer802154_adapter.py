"""What the 802.15.4 adapter makes of each line, and what it can send."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge.adapters.sniffer802154 import DWELL_S, Sniffer802154Adapter
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext, FirmwareInfo, Step
from biscuit_bridge.platform.errors import CommandError

CTX = DecodeContext("2026-12-27T11:00:00.000Z", ids.new_device_id(), "sniffer802154", "serial")
# Network 1A62, from the short address 4C84 to the coordinator; then a payload.
FRAME = "618807621a0000844cc0ffee"


def _line(frame: str = FRAME, power: int = -64, lqi: int = 200) -> str:
    return f"received: {frame}abcd power: {power} lqi: {lqi} time: 15822687"


def _decode(adapter: Sniffer802154Adapter, line: str) -> list[dict]:
    return [dict(e.payload or {}) for e in adapter.decode(line, CTX) if e.type == "observation"]


@pytest.fixture
def adapter() -> Sniffer802154Adapter:
    return Sniffer802154Adapter()


# -- what is sent ------------------------------------------------------------------


def test_every_byte_that_can_be_sent(adapter):
    start = "sleep\r\nchannel {0}\r\nchannel\r\nreceive\r\n"
    for channel in range(11, 27):
        sent = adapter.encode("ieee802154.scan", {"channel": str(channel)})
        assert sent == start.format(channel).encode()
        assert adapter.due(10.0**6, CTX) == Step()
    assert adapter.encode("ieee802154.scan", {}) == start.format(11).encode()
    assert adapter.due(100.0, CTX) == Step()
    assert adapter.due(100.0 + DWELL_S - 0.01, CTX) == Step()
    for turn, channel in enumerate([*range(12, 27), 11, 12], start=1):
        step = adapter.due(100.0 + turn * DWELL_S, CTX)
        assert list(step.writes) == [start.format(channel).encode()]
    assert adapter.encode_stop() == b"sleep\r\n"
    assert adapter.due(10.0**6, CTX) == Step()
    assert adapter.identify_request() == (b"\r\nshell echo off\r\nsleep\r\nversion\r\nchannel\r\n")
    assert adapter.probe_request() is None


@pytest.mark.parametrize(
    ("capability", "args", "code"),
    [
        ("wifi.scan.ap", {}, "not_offered"),
        ("ieee802154.scan", {"dwell": "1"}, "unknown_param"),
        ("ieee802154.scan", {"channel": "10"}, "bad_value"),
        ("ieee802154.scan", {"channel": "27"}, "bad_value"),
        ("ieee802154.scan", {"channel": "11\r\nreceive"}, "bad_value"),
        ("ieee802154.scan", {"channel": "\uff11\uff12"}, "bad_value"),
    ],
)
def test_nothing_else_can_be_sent(adapter, capability, args, code):
    with pytest.raises(CommandError) as refused:
        adapter.encode(capability, args)
    assert refused.value.code == code


# -- which firmware ----------------------------------------------------------------


def test_identity(adapter):
    assert adapter.parse_identity(["version: command not found", "11"]) == FirmwareInfo(
        "sniffer802154", "nRF Sniffer for 802.15.4"
    )
    own = adapter.parse_identity(["cookiejar-sniffer802154 1.2.3 (esp32h2)", "26"])
    assert own == FirmwareInfo("sniffer802154", "Cookie Jar 802.15.4 sniffer", "1.2.3", "esp32h2")
    for lines in (["version: command not found"], ["11"], ["11", "GhostESP v2.2.2"], []):
        assert adapter.parse_identity(lines) is None


# -- what is read ------------------------------------------------------------------


def test_a_device_with_a_short_address(adapter):
    adapter.decode("15", CTX)
    (seen,) = _decode(adapter, _line())
    assert (seen["kind"], seen["id"], seen["rssi"]) == ("ieee802154", "1A62/4C84", -64)
    assert (seen["channel"], seen["frequency_mhz"]) == (15, 2425)
    assert seen["detail"]["scope"] == "network"
    assert "c0ffee" not in str(seen).lower()


def test_without_the_answer_of_the_device_the_channel_is_not_guessed(adapter):
    adapter.encode("ieee802154.scan", {"channel": "20"})
    (seen,) = _decode(adapter, _line())
    assert seen["channel"] is None
    assert seen["frequency_mhz"] is None


def test_the_checksum_is_not_taken_for_an_address(adapter):
    # The sender's address is cut off, and the checksum would complete it.
    assert _decode(adapter, _line(FRAME[:-10])) == []


@pytest.mark.parametrize("dbm", range(-100, -21))
def test_the_older_scale_is_told_apart_and_read(dbm):
    printed = int.from_bytes(bytes([dbm + 174]), signed=True)
    (old,) = _decode(Sniffer802154Adapter(), _line(power=printed))
    (new,) = _decode(Sniffer802154Adapter(), _line(power=dbm))
    assert old["rssi"] == new["rssi"] == dbm


def test_the_older_scale_is_remembered(adapter):
    assert _decode(adapter, _line(power=114))[0]["rssi"] == -60
    # A device beside the antenna: 160 on the scale, which printed is -96.
    assert _decode(adapter, _line(power=-96))[0]["rssi"] == -14


@pytest.mark.parametrize(
    "line",
    [
        "",
        "10",
        "27",
        "111",
        "received:",
        _line() + "x",
        "x" + _line(),
        _line().replace("received: ", "received: 0"),
        _line().replace(" time: 15822687", ""),
        _line("6188"),
        _line("00" * 126),
        _line(lqi=256),
        _line(power=200)[:-3] + "z",
    ],
)
def test_what_is_not_a_whole_line_is_left_out(adapter, line):
    assert adapter.decode(line, CTX) == []


def test_a_signal_that_no_radio_reports_is_left_out(adapter):
    assert _decode(adapter, _line(power=200))[0]["rssi"] is None


@given(st.text(max_size=300), st.binary(max_size=130), st.integers(-999, 999), st.integers(0, 999))
def test_any_text_and_any_frame(text, frame, power, lqi):
    adapter = Sniffer802154Adapter()
    adapter.decode(text, CTX)
    for seen in _decode(adapter, _line(frame.hex(), power, lqi)):
        assert set(seen["detail"]) == {
            "scope",
            "frame_type",
            "pan_id",
            "link_quality",
            "secured",
        }
