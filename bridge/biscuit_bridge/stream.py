"""Bounded framing and pacing for the Biscuit's line-delimited byte stream.

Everything a Biscuit sends (BLE notifications, the inter-MCU UART tap) is
untrusted input from an external radio. The transports used to turn that
stream into lines with an unbounded text buffer, which had three faults:

  * a peer that never sends a newline grew the buffer without limit, and the
    ``while "\\n" in buffer`` / ``split`` loop re-scanned it on every chunk
    (quadratic work on the event loop);
  * each chunk was decoded on its own, so a multi-byte UTF-8 character split
    across two notifications was corrupted into replacement characters;
  * the UART reader's bound kept the *tail* of an oversized line, which could
    then be parsed as if it were a record that started there.

This module is the single implementation of that framing, shared by the
bridge transports and (vendored) by the Home Assistant integration. It has no
I/O and no dependencies, so its limits are unit-tested directly.

``LineAssembler``   bytes in, complete decoded lines out, with a hard cap.
``MinInterval``     "at most once per N seconds" gate for work a peer can
                    solicit (the reply to ``TIME:REQUEST:``, a log line).
"""

from __future__ import annotations

from .parser import MAX_LINE_LEN

# The parser rejects a line longer than MAX_LINE_LEN characters, and a UTF-8
# character is at most four bytes, so no line the parser could accept is
# longer than this. Anything longer is dropped before it is decoded.
MAX_LINE_BYTES = 4 * MAX_LINE_LEN

# A Biscuit asks for the time with TIME:REQUEST: and one answer is enough. The
# request costs the peer one short line and the reply costs a GATT write, so
# the reply is rate limited.
TIME_SYNC_MIN_INTERVAL = 10.0


class LineAssembler:
    """Reassemble newline-terminated lines from arbitrary byte chunks.

    * Buffers bytes, not text: a line is decoded once it is complete, so a
      character split across chunks survives.
    * A line longer than ``max_line_bytes`` is dropped whole. The assembler
      then discards input up to the next newline, so the remainder of the
      oversized line is never mistaken for the start of a record.
    * Work per ``feed`` is linear in the chunk plus at most ``max_line_bytes``
      of buffered data; memory is bounded by ``max_line_bytes``.

    Lines are returned stripped of surrounding whitespace; empty lines are
    skipped. Invalid UTF-8 is replaced, never raised.
    """

    def __init__(self, max_line_bytes: int = MAX_LINE_BYTES) -> None:
        if max_line_bytes < 1:
            raise ValueError("max_line_bytes must be at least 1")
        self._max = max_line_bytes
        self._buf = bytearray()
        self._discarding = False
        self.dropped_lines = 0
        self.dropped_bytes = 0

    @property
    def pending(self) -> int:
        """Bytes held for a line whose newline has not arrived yet."""
        return len(self._buf)

    def reset(self) -> None:
        """Forget partial input (call when the link is re-established).

        A partial line from the previous connection must not be joined to the
        first bytes of the next one. The drop counters are kept.
        """
        self._buf.clear()
        self._discarding = False

    def feed(self, data: bytes | bytearray | memoryview) -> list[str]:
        """Add a chunk and return the lines it completed, in order."""
        chunk = bytes(data)
        lines: list[str] = []
        start = 0
        while True:
            end = chunk.find(b"\n", start)
            if end < 0:
                self._hold(chunk[start:])
                return lines
            text = self._complete(chunk[start:end])
            if text:
                lines.append(text)
            start = end + 1

    def _complete(self, segment: bytes) -> str:
        """Close the current line with ``segment``; "" if it was dropped/empty."""
        if self._discarding:
            self.dropped_bytes += len(segment)
            self._discarding = False
            return ""
        size = len(self._buf) + len(segment)
        if size > self._max:
            self.dropped_lines += 1
            self.dropped_bytes += size
            self._buf.clear()
            return ""
        if self._buf:
            raw = bytes(self._buf) + segment
            self._buf.clear()
        else:
            raw = segment
        return raw.decode("utf-8", "replace").strip()

    def _hold(self, tail: bytes) -> None:
        """Keep the unterminated remainder of a chunk, within the cap."""
        if self._discarding:
            self.dropped_bytes += len(tail)
            return
        size = len(self._buf) + len(tail)
        if size > self._max:
            self.dropped_lines += 1
            self.dropped_bytes += size
            self._buf.clear()
            self._discarding = True
            return
        self._buf += tail


class MinInterval:
    """Allow an action at most once per ``interval`` seconds.

    The caller supplies the clock reading (use ``time.monotonic()``), which
    keeps this pure and makes the boundary testable.
    """

    def __init__(self, interval: float) -> None:
        if interval <= 0:
            raise ValueError("interval must be positive")
        self._interval = interval
        self._last: float | None = None
        self.suppressed = 0

    def allow(self, now: float) -> bool:
        if self._last is not None and now - self._last < self._interval:
            self.suppressed += 1
            return False
        self._last = now
        return True

    def reset(self) -> None:
        """Let the next action through (call when the link is re-established)."""
        self._last = None
