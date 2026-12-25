"""Unit tests for the bounded capture buffer (pure, no Home Assistant needed).

The buffer is integration-owned (it backs the admin-gated line tap and the
interface thread's live view), so it is tested here with the rest of the
integration rather than in the bridge suite, but it imports nothing from Home
Assistant and drives no event loop.
"""

from __future__ import annotations

import pytest

from custom_components.the_cookie_jar.capture_buffer import RX, TX, CaptureBuffer, CaptureItem


def test_construction_rejects_non_positive_caps():
    with pytest.raises(ValueError):
        CaptureBuffer(max_lines=0, max_bytes=1024)
    with pytest.raises(ValueError):
        CaptureBuffer(max_lines=10, max_bytes=0)


def test_append_assigns_contiguous_sequence_and_counts_bytes():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    assert buf.last_seq == 0
    assert buf.append(RX, "hello", ms=5) is True
    assert buf.append(TX, "scanall", ms=12) is True
    assert buf.lines == 2
    assert buf.last_seq == 2
    assert buf.bytes == len(b"hello") + len(b"scanall")
    items, _, _ = buf.since(0, 10)
    assert [(i.seq, i.direction, i.line, i.ms) for i in items] == [
        (1, RX, "hello", 5),
        (2, TX, "scanall", 12),
    ]
    assert all(isinstance(i, CaptureItem) for i in items)


def test_append_counts_utf8_bytes_not_characters():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    buf.append(RX, "\u00e9\u00e9", ms=0)  # two 2-byte characters
    assert buf.bytes == 4


def test_append_rejects_unknown_direction_and_clamps_negative_ms():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    with pytest.raises(ValueError):
        buf.append("both", "x", ms=0)
    buf.append(RX, "x", ms=-50)
    items, _, _ = buf.since(0, 10)
    assert items[0].ms == 0


def test_line_cap_latches_truncated_and_drops_everything_after():
    buf = CaptureBuffer(max_lines=2, max_bytes=1024)
    assert buf.append(RX, "one", ms=0) is True
    assert buf.append(RX, "two", ms=1) is True
    assert buf.truncated is False
    assert buf.append(RX, "three", ms=2) is False  # line cap reached
    assert buf.truncated is True
    assert buf.append(RX, "", ms=3) is False  # dropped once truncated latches
    assert buf.lines == 2


def test_byte_cap_drops_the_line_that_would_overflow():
    buf = CaptureBuffer(max_lines=100, max_bytes=8)
    assert buf.append(RX, "12345", ms=0) is True  # 5 bytes
    assert buf.append(RX, "678", ms=1) is True  # 8 bytes total, exactly at cap
    assert buf.bytes == 8
    assert buf.append(RX, "9", ms=2) is False  # one more byte would overflow
    assert buf.truncated is True
    assert buf.lines == 2


def test_since_pages_by_cursor_and_reports_done():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    for n in range(1, 6):  # seq 1..5
        buf.append(RX, f"line{n}", ms=n)

    first, cursor, done = buf.since(0, 2)
    assert [i.seq for i in first] == [1, 2]
    assert cursor == 2
    assert done is False

    second, cursor, done = buf.since(cursor, 2)
    assert [i.seq for i in second] == [3, 4]
    assert cursor == 4
    assert done is False

    third, cursor, done = buf.since(cursor, 2)
    assert [i.seq for i in third] == [5]
    assert cursor == 5
    assert done is True


def test_since_exact_limit_at_end_is_done():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    for n in range(1, 5):  # seq 1..4
        buf.append(RX, f"l{n}", ms=n)
    items, cursor, done = buf.since(2, 2)  # seq 3,4 — the remainder
    assert [i.seq for i in items] == [3, 4]
    assert cursor == 4
    assert done is True


def test_since_empty_buffer_and_cursor_past_end():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    items, cursor, done = buf.since(0, 10)
    assert items == []
    assert cursor == 0
    assert done is True

    buf.append(RX, "only", ms=0)
    items, cursor, done = buf.since(5, 10)  # cursor beyond last_seq
    assert items == []
    assert cursor == 1  # reports the last stored seq
    assert done is True


def test_since_clamps_negative_cursor_and_rejects_bad_limit():
    buf = CaptureBuffer(max_lines=10, max_bytes=1024)
    buf.append(RX, "a", ms=0)
    items, _, _ = buf.since(-10, 10)
    assert [i.seq for i in items] == [1]
    with pytest.raises(ValueError):
        buf.since(0, 0)


def test_clear_resets_items_bytes_and_truncated():
    buf = CaptureBuffer(max_lines=1, max_bytes=1024)
    buf.append(RX, "a", ms=0)
    buf.append(RX, "b", ms=1)  # trips the line cap
    assert buf.truncated is True
    buf.clear()
    assert buf.lines == 0
    assert buf.bytes == 0
    assert buf.last_seq == 0
    assert buf.truncated is False
    # the window starts fresh at seq 1 again
    assert buf.append(RX, "fresh", ms=0) is True
    assert buf.last_seq == 1
