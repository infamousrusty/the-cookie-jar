"""Who sent an IEEE 802.15.4 frame, from its header (pure).

Zigbee, Thread and Matter-over-Thread all use these frames. :func:`sender` reads the
MAC header up to the addresses and stops there. What follows, the payload included, is
not looked at and is in nothing that this module returns.

Covers the frame versions of 2003, 2006 and 2015 (IEEE Std 802.15.4-2020, 7.2 and
table 7-2). Every frame type but beacon, data, acknowledgement and command has another
header and gives ``None``, as does everything that is cut short or reserved.
"""

from __future__ import annotations

from dataclasses import dataclass

from .platform.details.ieee802154 import FRAME_TYPES, FrameType, Scope

# aMaxPhyPacketSize, with the two bytes of the checksum.
MAX_FRAME_BYTES = 127
CHECKSUM_BYTES = 2

_NONE, _RESERVED, _SHORT, _EXTENDED = range(4)
_ADDRESS_BYTES = {_NONE: 0, _SHORT: 2, _EXTENDED: 8}
_V2015 = 2
_BROADCAST_PAN = 0xFFFF
# 0xFFFF is everybody, 0xFFFE a device that has no short address yet.
_FIRST_SPECIAL_SHORT = 0xFFFE
_NOBODY = (bytes(8), b"\xff" * 8)


@dataclass(frozen=True, slots=True)
class Sender:
    """The device that sent a frame, as far as the frame says."""

    id: str  # "00:12:4B:00:01:02:03:04", or "1A62/0001": network and short address
    scope: Scope
    pan_id: str | None
    frame_type: FrameType
    secured: bool


class _Short(Exception):
    """The frame ends inside its header."""


class _Reader:
    __slots__ = ("_at", "_frame")

    def __init__(self, frame: bytes) -> None:
        self._frame = frame
        self._at = 0

    def take(self, count: int) -> bytes:
        """The next ``count`` bytes, most significant first."""
        taken = self._frame[self._at : self._at + count]
        if len(taken) < count:
            raise _Short
        self._at += count
        return taken[::-1]

    def number(self, count: int) -> int:
        return int.from_bytes(self.take(count))


def _pans(version: int, compressed: bool, to: int, by: int) -> tuple[bool, bool]:
    """Whether the frame has the network of the receiver, and that of the sender."""
    if version < _V2015:
        return to != _NONE, by != _NONE and not compressed
    if to == _NONE:
        return (compressed, False) if by == _NONE else (False, not compressed)
    if by == _NONE or (to == _EXTENDED and by == _EXTENDED):
        return not compressed, False
    return True, not compressed


def sender(frame: bytes) -> Sender | None:
    """Who sent ``frame`` (without its checksum); ``None`` when it does not say."""
    try:
        return _sender(_Reader(frame))
    except _Short:
        return None


def _sender(read: _Reader) -> Sender | None:
    control = read.number(2)
    kind, version = control & 0x7, control >> 12 & 0x3
    to, by = control >> 10 & 0x3, control >> 14 & 0x3
    if kind >= len(FRAME_TYPES) or version > _V2015 or _RESERVED in (to, by):
        return None
    compressed = bool(control & 0x40)
    if version < _V2015 or not control & 0x100:
        read.take(1)  # the sequence number, which only the version of 2015 may leave out
    has_to, has_by = _pans(version, compressed, to, by)
    pan = read.number(2) if has_to else None
    read.take(_ADDRESS_BYTES[to])
    if has_by:
        pan = read.number(2)
    if by == _NONE:
        return None
    raw = read.take(_ADDRESS_BYTES[by])
    pan_id = f"{pan:04X}" if pan is not None and pan != _BROADCAST_PAN else None
    scope: Scope
    if by == _EXTENDED:
        if raw in _NOBODY:
            return None
        one, scope = raw.hex(":").upper(), "global"
    else:
        if pan_id is None or int.from_bytes(raw) >= _FIRST_SPECIAL_SHORT:
            return None
        one, scope = f"{pan_id}/{raw.hex().upper()}", "network"
    return Sender(
        id=one,
        scope=scope,
        pan_id=pan_id,
        frame_type=FRAME_TYPES[kind],  # type: ignore[arg-type]
        secured=bool(control & 0x8),
    )
