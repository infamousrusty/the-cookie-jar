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

from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge.identity import MacMode, pseudonymise
from biscuit_bridge.parser import ParseResult, parse_line

# Tokens that appear in the real grammar, so the fuzzer explores structurally
# plausible frames as well as pure noise.
PREFIXES = st.sampled_from(
    [
        "DATA:BT:",
        "DATA:AP:",
        "DATA:STA:",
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
    for prefix in ("DATA:BT:", "DATA:AP:", "DATA:STA:"):
        result = parse_line(prefix + ",".join(fields))
        assert isinstance(result, ParseResult)


@given(st.binary(max_size=256))
def test_parse_line_handles_decoded_bytes(raw: bytes) -> None:
    # Mirrors the transport, which decodes bytes with errors="replace".
    result = parse_line(raw.decode("utf-8", "replace"))
    assert isinstance(result, ParseResult)


@given(mac=st.text(max_size=64), mode=st.sampled_from(list(MacMode)))
def test_pseudonymise_never_raises(mac: str, mode: MacMode) -> None:
    out = pseudonymise(mac, mode, key=b"0" * 32)
    assert isinstance(out, str)
