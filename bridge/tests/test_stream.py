"""Limits of the shared stream framing: bounded memory, bounded work, no
mis-framed records, and a bounded rate for work a peer can solicit.

The input here is what a hostile or faulty Biscuit could send. Each test names
the property it protects.
"""

from __future__ import annotations

import time

import pytest

from biscuit_bridge.parser import MAX_LINE_LEN, BTObservation, Unknown, parse_line
from biscuit_bridge.stream import (
    MAX_LINE_BYTES,
    TIME_SYNC_MIN_INTERVAL,
    LineAssembler,
    MinInterval,
)

# -- LineAssembler: framing ---------------------------------------------------


def test_complete_lines_are_returned_in_order():
    lines = LineAssembler().feed(b"STATUS:1:Ready\nRSP:stopscan:OK\n")
    assert lines == ["STATUS:1:Ready", "RSP:stopscan:OK"]


def test_a_line_split_across_chunks_is_joined():
    asm = LineAssembler()
    assert asm.feed(b"DATA:BT:Tag,AA:BB:CC") == []
    assert asm.pending == len(b"DATA:BT:Tag,AA:BB:CC")
    assert asm.feed(b":DD:EE:FF,-60,BLE\nRSP") == ["DATA:BT:Tag,AA:BB:CC:DD:EE:FF,-60,BLE"]
    assert asm.pending == 3


def test_byte_at_a_time_delivery_gives_the_same_lines():
    payload = "DATA:AP:Café,AA:BB:CC:DD:EE:FF,6,-50,WPA2\r\nSTATUS:1:Ready\n".encode()
    asm = LineAssembler()
    lines = [line for i in range(len(payload)) for line in asm.feed(payload[i : i + 1])]
    assert lines == ["DATA:AP:Café,AA:BB:CC:DD:EE:FF,6,-50,WPA2", "STATUS:1:Ready"]
    assert asm.pending == 0


def test_a_multibyte_character_split_across_chunks_survives():
    # The old per-chunk decode turned each half into U+FFFD.
    encoded = "DATA:AP:Zoë,AA:BB:CC:DD:EE:FF,1,-40,OPEN\n".encode()
    cut = encoded.index("ë".encode()) + 1  # between the two bytes of "ë"
    asm = LineAssembler()
    assert asm.feed(encoded[:cut]) == []
    assert asm.feed(encoded[cut:]) == ["DATA:AP:Zoë,AA:BB:CC:DD:EE:FF,1,-40,OPEN"]


def test_invalid_utf8_is_replaced_not_raised():
    assert LineAssembler().feed(b"ERROR:\xff\xfe bad\n") == ["ERROR:�� bad"]


def test_blank_lines_and_surrounding_whitespace_are_dropped():
    assert LineAssembler().feed(b"\n\r\n   \n  STATUS:1:Ready \r\n\n") == ["STATUS:1:Ready"]


@pytest.mark.parametrize("data", [bytearray(b"A\nB\n"), memoryview(b"A\nB\n")])
def test_accepts_the_buffer_types_transports_hand_over(data):
    assert LineAssembler().feed(data) == ["A", "B"]


def test_empty_chunk_is_a_no_op():
    asm = LineAssembler()
    assert asm.feed(b"") == []
    assert asm.pending == 0


# -- LineAssembler: bounds ----------------------------------------------------


def test_the_cap_covers_every_line_the_parser_could_accept():
    assert MAX_LINE_BYTES == 4 * MAX_LINE_LEN
    widest = "\U0001f36a" * MAX_LINE_LEN  # 4 bytes per character
    assert len(widest.encode()) == MAX_LINE_BYTES
    assert LineAssembler().feed(widest.encode() + b"\n") == [widest]


def test_a_line_exactly_at_the_cap_is_kept_and_one_byte_over_is_dropped():
    asm = LineAssembler(max_line_bytes=8)
    assert asm.feed(b"12345678\n") == ["12345678"]
    assert asm.feed(b"123456789\n") == []
    assert (asm.dropped_lines, asm.dropped_bytes) == (1, 9)


def test_the_cap_applies_to_a_line_built_up_over_several_chunks():
    asm = LineAssembler(max_line_bytes=8)
    assert asm.feed(b"1234") == []
    assert asm.feed(b"5678") == []
    assert asm.pending == 8
    assert asm.feed(b"9") == []  # ninth byte: over the cap before any newline
    assert asm.pending == 0
    assert (asm.dropped_lines, asm.dropped_bytes) == (1, 9)


def test_memory_stays_bounded_under_a_newline_free_flood():
    asm = LineAssembler(max_line_bytes=64)
    for _ in range(2000):
        assert asm.feed(b"A" * 200) == []
        assert asm.pending <= 64
    assert asm.dropped_lines == 1  # one endless line, counted once
    assert asm.dropped_bytes == 2000 * 200


def test_the_tail_of_an_oversized_line_is_never_parsed_as_a_record():
    # The old UART bound kept the last bytes of an oversized line; a hostile
    # device name could then smuggle a forged record past the line framing.
    forged = b"DATA:BT:Forged,AA:BB:CC:DD:EE:FF,-40,BLE"
    asm = LineAssembler(max_line_bytes=128)
    assert asm.feed(b"X" * 4096) == []
    assert asm.feed(forged + b"\n") == []  # still the same oversized line
    assert asm.feed(b"STATUS:1:Ready\n") == ["STATUS:1:Ready"]  # resynchronised
    assert asm.dropped_lines == 1
    assert asm.dropped_bytes == 4096 + len(forged)


def test_an_oversized_line_in_one_chunk_does_not_take_its_neighbours_with_it():
    asm = LineAssembler(max_line_bytes=16)
    lines = asm.feed(b"STATUS:1:Ready\n" + b"X" * 17 + b"\nRSP:stopscan:OK\n")
    assert lines == ["STATUS:1:Ready", "RSP:stopscan:OK"]
    assert (asm.dropped_lines, asm.dropped_bytes) == (1, 17)


def test_reset_forgets_a_partial_line_and_a_discard_in_progress():
    asm = LineAssembler(max_line_bytes=8)
    asm.feed(b"DATA:")
    asm.reset()
    assert asm.pending == 0
    assert asm.feed(b"OK\n") == ["OK"]  # not "DATA:OK"

    asm.feed(b"X" * 9)  # starts discarding
    asm.reset()
    assert asm.feed(b"OK\n") == ["OK"]  # not swallowed as the oversized line's tail
    assert asm.dropped_lines == 1  # counters survive a reset


def test_work_per_chunk_does_not_grow_with_the_amount_already_received():
    """Quadratic behaviour would make the second half far slower than the first."""
    asm = LineAssembler()
    chunk = b"A" * 180  # a BLE-notification-sized chunk with no newline

    def timed(rounds: int) -> float:
        started = time.perf_counter()
        for _ in range(rounds):
            asm.feed(chunk)
        return time.perf_counter() - started

    first = timed(20_000)
    second = timed(20_000)
    assert second < first * 5 + 0.05  # generous: guards the order of growth only


def test_a_non_positive_cap_is_refused():
    with pytest.raises(ValueError, match="max_line_bytes"):
        LineAssembler(max_line_bytes=0)


def test_assembled_lines_feed_the_parser_unchanged():
    asm = LineAssembler()
    [bt] = asm.feed(b"DATA:BT:Tag,AA:BB:CC:DD:EE:FF,-60,BLE\n")
    assert isinstance(parse_line(bt), BTObservation)
    # A line within the byte cap but over the parser's character cap still
    # reaches the parser, which rejects it: the two limits do not leave a gap.
    [long_line] = asm.feed(b"A" * (MAX_LINE_LEN + 1) + b"\n")
    result = parse_line(long_line)
    assert isinstance(result, Unknown)
    assert result.reason == "oversize"


# -- MinInterval --------------------------------------------------------------


def test_first_action_is_allowed_then_suppressed_inside_the_interval():
    gate = MinInterval(10.0)
    assert gate.allow(100.0) is True
    assert gate.allow(100.0) is False
    assert gate.allow(109.999) is False
    assert gate.suppressed == 2


def test_action_is_allowed_again_exactly_at_the_interval():
    gate = MinInterval(10.0)
    assert gate.allow(100.0) is True
    assert gate.allow(110.0) is True
    assert gate.allow(119.0) is False  # measured from the last allowed action


def test_suppressed_requests_do_not_extend_the_interval():
    gate = MinInterval(10.0)
    assert gate.allow(0.0) is True
    for now in range(1, 10):
        assert gate.allow(float(now)) is False
    assert gate.allow(10.0) is True  # a steady stream cannot starve the reply


def test_a_flood_is_reduced_to_one_action_per_interval():
    gate = MinInterval(TIME_SYNC_MIN_INTERVAL)
    allowed = sum(gate.allow(i / 100) for i in range(6000))  # 60 s at 100 per second
    assert allowed == 6
    assert gate.suppressed == 5994


def test_reset_lets_the_next_action_through():
    gate = MinInterval(10.0)
    assert gate.allow(0.0) is True
    gate.reset()
    assert gate.allow(0.1) is True


@pytest.mark.parametrize("interval", [0, -1.0])
def test_a_non_positive_interval_is_refused(interval):
    with pytest.raises(ValueError, match="interval"):
        MinInterval(interval)
