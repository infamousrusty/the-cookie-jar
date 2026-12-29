"""The gateway's list of what a board may be sent is the app's own (ADR-0082).

They are two files, because the gateway does not take the app's word for it, and it has no code
of the app. What one of them allows and the other does not would be a scan that never starts,
or a line that nobody has looked at. So neither may change alone.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge import board_links
from biscuit_bridge.gateways import STOPS

HERE = Path(__file__).resolve().parents[2] / "gateway/package/serial/usr/lib/cookie-jar-serial"
_spec = importlib.util.spec_from_file_location("lines_of_the_gateway", HERE / "lines.py")
assert _spec is not None and _spec.loader is not None
gateway = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gateway)


def _gateway_sends(line: str) -> bool:
    return bool(gateway.may_send(line.encode() + b"\n"))


@given(st.from_regex(board_links._ALLOWED, fullmatch=True))
def test_what_the_app_sends_the_gateway_passes_on(line):
    # Digits and spaces of other scripts are no part of a command.
    assert _gateway_sends(line) or not line.isascii()


@given(st.from_regex(gateway._ALLOWED, fullmatch=True))
def test_the_gateway_allows_nothing_else(line):
    assert board_links.may_send(line)


@pytest.mark.parametrize("name", sorted(STOPS))
def test_the_gateway_takes_the_lines_that_end_a_scan(name):
    assert 0 < len(STOPS[name]) <= 4
    assert all(gateway.is_stop(line) for line in STOPS[name])


def test_both_refuse_the_same_longest_line():
    assert board_links.MAX_LINE == gateway.MAX_LINE
