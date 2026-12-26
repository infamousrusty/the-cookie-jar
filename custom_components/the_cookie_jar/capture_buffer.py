"""Bounded in-memory buffer for the diagnostic line tap (admin-gated capture).

A pure data structure with no Home Assistant or asyncio dependency, so its
bounds are unit-tested directly. The HA-aware session in :mod:`.capture` owns
the clock, the time window and retention; this class only holds the captured
items and serves them by cursor for paged fetches.

Captured lines are the Biscuit's raw, unredacted output and the commands sent
to it. They are personal data — a line may carry a network name, a hardware
address or coordinates — so they live only in memory, only while a capture
window is open or briefly after, and are dropped on clear, on unload and on
expiry by the session. This class never persists a line and never logs its
content.

The add-on redacts every line through its own pipeline before an operator can
review or download it; nothing here is considered safe to disclose as-is.
"""

from __future__ import annotations

from dataclasses import dataclass

# Direction of a captured line, relative to the integration.
RX = "rx"  # received from the Biscuit (an assembled line, before the parser)
TX = "tx"  # sent to the Biscuit (a command), so output can be tied to its cause


@dataclass(frozen=True, slots=True)
class CaptureItem:
    """One captured line with the framing a decoder needs to order and attribute it."""

    seq: int  # 1-based, strictly increasing within a single capture window
    ms: int  # milliseconds since the window started (>= 0)
    direction: str  # RX or TX
    line: str  # one assembled line, verbatim and unredacted


class CaptureBuffer:
    """Captured items in order, bounded by line count and total byte size.

    * :meth:`append` assigns the next sequence number and enforces the caps.
      Once either cap is reached ``truncated`` latches ``True`` and every
      further line is dropped, so a window ends at a definite, reportable
      boundary rather than silently shedding lines in the middle.
    * :meth:`since` serves the items after a cursor, for cursor-paged fetches.

    Byte accounting is the UTF-8 length of each line's text. The small, fixed
    ``seq``/``ms``/``direction`` framing is not counted. Sequence numbers are
    contiguous from 1 with no gaps (the buffer is append-only; :meth:`clear`
    resets the whole window), so an item's index is ``seq - 1``.
    """

    def __init__(self, *, max_lines: int, max_bytes: int) -> None:
        if max_lines < 1:
            raise ValueError("max_lines must be at least 1")
        if max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        self._max_lines = max_lines
        self._max_bytes = max_bytes
        self._items: list[CaptureItem] = []
        self._bytes = 0
        self.truncated = False

    @property
    def lines(self) -> int:
        """Number of lines currently held."""
        return len(self._items)

    @property
    def bytes(self) -> int:
        """Total UTF-8 byte size of the lines currently held."""
        return self._bytes

    @property
    def last_seq(self) -> int:
        """Highest sequence number stored, or 0 when empty."""
        return self._items[-1].seq if self._items else 0

    def append(self, direction: str, line: str, ms: int) -> bool:
        """Record one line; return ``True`` if stored, ``False`` if dropped.

        A line is dropped when a cap would be exceeded, or once ``truncated``
        has latched. ``direction`` must be :data:`RX` or :data:`TX`; ``ms`` is
        clamped to a non-negative value.
        """
        if direction not in (RX, TX):
            raise ValueError(f"direction must be {RX!r} or {TX!r}")
        if self.truncated:
            return False
        size = len(line.encode("utf-8"))
        if len(self._items) >= self._max_lines or self._bytes + size > self._max_bytes:
            self.truncated = True
            return False
        seq = self._items[-1].seq + 1 if self._items else 1
        self._items.append(CaptureItem(seq=seq, ms=max(0, ms), direction=direction, line=line))
        self._bytes += size
        return True

    def since(self, cursor: int, limit: int) -> tuple[list[CaptureItem], int, bool]:
        """Items with ``seq`` greater than ``cursor``, at most ``limit`` of them.

        Returns ``(items, next_cursor, done)``. ``next_cursor`` is the sequence
        number to pass on the next call — the last returned item's ``seq``, or
        ``cursor`` unchanged when nothing is returned. ``done`` is ``True`` when
        no stored item lies beyond ``next_cursor``; the buffer is drained up to
        now. Whether to keep polling is the caller's decision, taken from the
        capture's running state, not from ``done`` alone.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        cursor = max(0, cursor)
        # seq == index + 1 (contiguous from 1), so the first item with
        # seq > cursor is at index ``cursor``; no scan is needed.
        if cursor >= len(self._items):
            return [], self.last_seq, True
        window = self._items[cursor : cursor + limit]
        next_cursor = window[-1].seq
        return window, next_cursor, next_cursor >= self.last_seq

    def clear(self) -> None:
        """Drop every captured line and reset the counters and ``truncated``."""
        self._items.clear()
        self._bytes = 0
        self.truncated = False
