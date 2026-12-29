"""What the Evil-M5 adapter makes of the console's answers, and what it can send."""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge.adapters.evil_m5 import (
    ANSWER_TIMEOUT_S,
    DECLARED,
    MAX_NETWORKS,
    SCAN_TIMEOUT_S,
    EvilM5Adapter,
)
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext, FirmwareInfo, Step
from biscuit_bridge.platform.errors import CommandError

CTX = DecodeContext("2026-12-27T11:00:00.000Z", ids.new_device_id(), "evil_m5", "serial")
MENU, BUSY = '{"inMenu":true,"op":false}', '{"inMenu":false,"op":true}'
ANSWER = [
    "------Wifi-Info----",
    "SSID: Example",
    "Channel: 6",
    "Security: WPA2/WPA3",
    "Signal: -61 dBm",
    "MAC: 02:00:00:00:00:0A",
    "-------------------",
]
NO_MORE = "detail_ssid: index out of range (run scan_wifi first)"
ALLOWED = re.compile(rb"(?:json on|json off|state|scan_wifi|home|detail_ssid \d{1,2})\n")


class Talk:
    """The adapter, a clock, and what was written and published."""

    def __init__(self) -> None:
        self.adapter = EvilM5Adapter()
        self.now = 100.0
        self.events: list[tuple[str, dict]] = []
        self.sent = self.adapter.encode("wifi.scan.ap", {})

    def hear(self, *lines: str) -> None:
        for line in lines:
            self._keep(self.adapter.decode(line, CTX))

    def wait(self, seconds: float = 0.0) -> bytes:
        self.now += seconds
        step = self.adapter.due(self.now, CTX)
        self._keep(step.events)
        return b"".join(step.writes)

    def _keep(self, events) -> None:
        self.events += [(e.type, dict(e.payload or {})) for e in events]

    def reading(self) -> Talk:
        self.hear(MENU)
        self.wait()
        self.hear(MENU)
        assert self.wait() == b"json off\ndetail_ssid 0\n"
        return self


def test_a_whole_scan():
    talk = Talk()
    assert talk.sent == b"json on\nstate\n"
    assert talk.wait() == b""
    talk.hear("JSON on", MENU)
    assert talk.wait() == b"scan_wifi\n"
    assert talk.wait(0.5) == b""
    assert talk.wait(0.5) == b"state\n"
    talk.hear("[RUN] Scan WiFi", BUSY)
    assert talk.wait(1.0) == b"state\n"
    talk.hear("-------------------", "0: Example", MENU)
    assert talk.wait() == b"json off\ndetail_ssid 0\n"
    talk.hear("JSON off", *ANSWER)
    assert talk.wait() == b"detail_ssid 1\n"
    talk.hear(NO_MORE)
    assert talk.wait(100.0) == b""
    assert [kind for kind, _ in talk.events] == ["status", "observation", "status"]
    seen = talk.events[1][1]
    assert (seen["id"], seen["ssid"], seen["security"]) == (
        "02:00:00:00:00:0A",
        "Example",
        "WPA2/WPA3",
    )
    assert (seen["rssi"], seen["channel"]) == (-61, 6)
    assert talk.events[2][1] == {"scan": "idle", "access_points": 1}
    assert talk.adapter.encode("wifi.scan.ap", {}) == b"json on\nstate\n"


@pytest.mark.parametrize(
    ("capability", "args", "code"),
    [("ble.scan", {}, "not_offered"), ("wifi.scan.ap", {"channel": "1"}, "unknown_param")],
)
def test_nothing_else_can_be_asked_for(capability, args, code):
    with pytest.raises(CommandError) as refused:
        EvilM5Adapter().encode(capability, args)
    assert refused.value.code == code


def test_a_device_that_stops_answering_is_let_go():
    talk = Talk()
    talk.wait()
    assert talk.wait(ANSWER_TIMEOUT_S) == b"json off\n"
    assert talk.events == [("error", {"error": "timeout"})]
    assert talk.wait(100.0) == b""

    talk = Talk()
    talk.hear(MENU)
    talk.wait()
    assert talk.wait(SCAN_TIMEOUT_S) == b"home\njson off\n"

    talk = Talk().reading()
    assert talk.wait(ANSWER_TIMEOUT_S) == b"json off\n"


def test_a_device_that_never_says_no_more():
    talk = Talk().reading()
    asked = 1
    while True:
        talk.hear(*ANSWER)
        if not (sent := talk.wait()):
            break
        assert ALLOWED.fullmatch(sent)
        asked += 1
    assert asked == MAX_NETWORKS
    assert talk.events[-1] == ("status", {"scan": "idle", "access_points": MAX_NETWORKS})


def _changed(line: int, text: str) -> list[str]:
    return [*ANSWER[:line], text, *ANSWER[line + 1 :]]


@pytest.mark.parametrize(
    "answer",
    [
        ANSWER[:2] + ANSWER[3:],
        [*ANSWER[:2], "Channel: 1", *ANSWER[2:]],
        [ANSWER[1], ANSWER[0], *ANSWER[2:]],
        _changed(1, "Name: Example"),
        _changed(2, "Channel: 0"),
        _changed(2, "Channel: x"),
        _changed(3, "Security: "),
        _changed(4, "Signal: -400 dBm"),
        _changed(5, "MAC: 00:00:00:00:00:00"),
        _changed(5, "MAC: ::::::::::::::::::"[:22]),
    ],
)
def test_an_answer_with_anything_else_in_it_does_not_count(answer):
    talk = Talk().reading()
    talk.hear(*answer)
    assert [kind for kind, _ in talk.events] == ["status"]


@pytest.mark.parametrize(
    ("line", "ssid"), [("SSID: N/A", None), ("SSID:", None), ("SSID: MAC: x", "MAC: x")]
)
def test_names(line, ssid):
    talk = Talk().reading()
    talk.hear(*_changed(1, line))
    assert talk.events[-1][1]["ssid"] == ssid


def test_a_kind_of_security_that_the_device_does_not_know():
    talk = Talk().reading()
    talk.hear(*_changed(3, "Security: ?"))
    assert talk.events[-1][1]["security"] is None


@pytest.mark.parametrize("line", ["{", "[]", "{}", '{"inMenu":1}', "[" * 400, "{" * 400, "inMenu"])
def test_a_state_that_does_not_say(line):
    talk = Talk()
    talk.hear(line)
    assert talk.wait() == b""
    assert talk.events == []


def test_identity():
    adapter = EvilM5Adapter()
    assert adapter.identify_request() == b"\njson off\nversion\n"
    assert adapter.probe_request() is None
    seen = adapter.parse_identity(["JSON off", "Evil-Cardputer V2 (V1-mirror) 2026"])
    assert seen == FirmwareInfo("evil_m5", "Evil-M5", "2")
    assert adapter.verified_capabilities(seen, []) == DECLARED
    old = adapter.parse_identity(["Evil-Cardputer V1.4.9 2025"])
    assert old is not None
    assert adapter.verified_capabilities(old, []) == frozenset()
    assert adapter.parse_identity(["GhostESP v2.2.2"]) is None


LINES = st.sampled_from([MENU, BUSY, NO_MORE, *ANSWER, "JSON on", "{", ""]) | st.text(max_size=40)


@given(st.lists(st.tuples(LINES, st.floats(0, 30)), max_size=60), st.booleans())
def test_whatever_it_hears_it_writes_only_its_six_commands(heard, stop):
    talk = Talk()
    for line, seconds in heard:
        talk.hear(line)
        for sent in talk.wait(seconds).splitlines(keepends=True):
            assert ALLOWED.fullmatch(sent)
    if stop:
        assert talk.adapter.encode_stop() in {b"home\njson off\n", b"json off\n"}
        assert talk.adapter.due(talk.now + 100, CTX) == Step()
