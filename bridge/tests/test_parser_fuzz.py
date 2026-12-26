"""Property-based fuzzing of the BLE/UART protocol parser.

``parse_line`` consumes untrusted device output (a Biscuit node is treated as an
untrusted host — see docs/security.md). Its security-critical invariant is that
it **never raises** and **always returns a ParseResult**, whatever bytes a
malfunctioning or hostile device emits. These Hypothesis tests assert that
invariant over random and structurally-plausible input; crash-inducing cases
Hypothesis finds are retained by its database as regressions.

A deeper coverage-guided harness (Atheris) lives in ``tests/fuzz/`` — see
CONTRIBUTING.md.

Run: python -m pytest bridge/tests/test_parser_fuzz.py -q
"""

from __future__ import annotations

import re

from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge.identity import MacMode, pseudonymise
from biscuit_bridge.parser import ParseResult, parse_line

MAC = "02:00:00:00:00:01"
MAC_SHAPE = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}")

# One of each record, all fields filled in.
RECORDS = {
    "DATA:BT:": ["Speaker", MAC, "-60", "BLE", "0201"],
    "DATA:AP:": ["Net", MAC, "6", "-60", "[OPEN]"],
    "DATA:STA:": [MAC, MAC, "6", "-60"],
    "DATA:BEACON:": ["Net", MAC, "6", "-60", "[OPEN]"],
    "DATA:PROBE:": [MAC, "Net", "6", "-60"],
    "DATA:DEAUTH:": [MAC, "FF:FF:FF:FF:FF:FF", MAC, "6", "-60", "deauth"],
    "DATA:PWN:": ["Rex", MAC, "6", "-60", "pwnagotchi", "12"],
    "DATA:PINE:": ["Net", MAC, "6", "-60", "oui"],
    "DATA:FLOCK:": [MAC, "Camera", "-60", "SN1", "name", "BLE"],
    "DATA:FLOCKSIG:": [MAC, "-60", "6", "WIE4", "FY1"],
    "DATA:META:": [MAC, "Glasses", "-60", "01AB", "company"],
    "DATA:NYANBOX:": [MAC, "Badge", "-60", "7", "1.2", "Novice", "1", "1"],
    "DATA:BISCUIT:": [MAC, "Kitchen", "-60", "name", "Mini"],
    "DATA:FINDMY:": [MAC, "-60", "AIRTAG", "1"],
    "DATA:IBEACON:": [MAC, "-60", "0a0b0c0d-0000-4000-8000-00000000000f", "1", "2", "-59", "3"],
    "DATA:STATS:": ["1", "2", "3", "4", "5", "-90", "-30"],
}

# Tokens that appear in the real grammar, so the fuzzer explores structurally
# plausible frames as well as pure noise.
PREFIXES = st.sampled_from(
    [
        *RECORDS,
        "RSP:",
        "STATUS:",
        "ERROR:",
        "TIME:REQUEST:",
        "TIME:SYNC:",
        "",
        ":",
        ",",
    ]
)


@given(st.text())
def test_parse_line_never_raises_on_arbitrary_text(line: str) -> None:
    result = parse_line(line)
    assert isinstance(result, ParseResult)


@given(prefix=PREFIXES, body=st.text(max_size=200))
def test_parse_line_handles_structured_noise(prefix: str, body: str) -> None:
    result = parse_line(prefix + body)
    assert isinstance(result, ParseResult)


@given(
    fields=st.lists(
        st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40),
        max_size=12,
    )
)
def test_parse_line_handles_arbitrary_comma_records(fields: list[str]) -> None:
    for prefix in RECORDS:
        result = parse_line(prefix + ",".join(fields))
        assert isinstance(result, ParseResult)


def _damaged(prefix: str) -> st.SearchStrategy[str]:
    """A record with some of its fields replaced by others that look like fields."""
    other = st.sampled_from(["", "-1", "0", "21", "256", "9" * 200, "x", MAC, "FF:FF"]) | st.text(
        max_size=8
    )
    fields = st.tuples(*(st.just(field) | other for field in RECORDS[prefix]))
    return fields.map(lambda values: prefix + ",".join(values))


@given(line=st.sampled_from(sorted(RECORDS)).flatmap(_damaged))
def test_what_is_read_from_a_damaged_record_is_possible(line: str) -> None:
    result = parse_line(line)
    assert isinstance(result, ParseResult)
    rssi, channel = getattr(result, "rssi", None), getattr(result, "channel", None)
    assert rssi is None or -120 <= rssi <= 20
    assert channel is None or 0 <= channel <= 255
    for address in (getattr(result, name, None) for name in ("mac", "bssid", "source")):
        assert address is None or MAC_SHAPE.fullmatch(address)


@given(st.binary(max_size=256))
def test_parse_line_handles_decoded_bytes(raw: bytes) -> None:
    # Mirrors the transport, which decodes bytes with errors="replace".
    result = parse_line(raw.decode("utf-8", "replace"))
    assert isinstance(result, ParseResult)


@given(mac=st.text(max_size=64), mode=st.sampled_from(list(MacMode)))
def test_pseudonymise_never_raises(mac: str, mode: MacMode) -> None:
    out = pseudonymise(mac, mode, key=b"0" * 32)
    assert isinstance(out, str)
