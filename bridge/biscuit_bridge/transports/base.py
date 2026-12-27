"""Transport protocol (contract v1, provisional until PR-05; ADR-0026).

A transport owns one link to one device. It opens and closes the link, writes
one framed command line at a time, yields received lines as an async iterator
(bounded framing is the transport's responsibility, e.g. ``stream.LineAssembler``
for serial), and reports its link health. It performs no decoding and keeps no
device state beyond the link itself.

The protocol is implemented by :class:`~biscuit_bridge.transports.serial.SerialTransport`
(workplan PR-05); methods are additive with defaults from here on. It
intentionally mirrors the shape of the existing BLE path so the Biscuit path
can later become a ``ble`` transport of the same shape with identical
behaviour (that migration of ``runner.py`` is a later slice; the shipped BLE
path is untouched for now).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class TransportHealth:
    """Link-level health, distinct from the session's decode health.

    ``open`` is whether the link is currently usable; ``detail`` is a short,
    non-sensitive reason when it is not (never a device address or payload).
    ``links`` counts how often the link was made: when it grows, the device was
    away in between, and whatever it was doing it may no longer do.
    """

    open: bool
    detail: str = ""
    links: int = 0


@runtime_checkable
class Transport(Protocol):
    """Move framed lines to and from one device over one link."""

    name: str

    async def open(self) -> None:
        """Open the link. Idempotent; raises on an unusable link."""
        ...

    async def close(self) -> None:
        """Close the link and release its resources. Idempotent."""
        ...

    async def write_line(self, data: bytes, timeout: float) -> None:
        """Write one already-encoded command line, bounded by ``timeout`` seconds."""
        ...

    def lines(self) -> AsyncIterator[str]:
        """Yield received lines as they arrive, one framed line at a time."""
        ...

    def health(self) -> TransportHealth:
        """The current link health."""
        ...


@runtime_checkable
class FrameTransport(Protocol):
    """Move whole binary frames, for firmwares that do not speak in lines (ADR-0070).

    What marks the beginning and the length of a frame on the link is the
    transport's business: ``data`` is what is inside, in both directions.
    """

    name: str

    async def open(self) -> None:
        """Open the link. Idempotent; raises on an unusable link."""
        ...

    async def close(self) -> None:
        """Close the link and release its resources. Idempotent."""
        ...

    async def write_frame(self, data: bytes, timeout: float) -> None:
        """Write one frame, bounded by ``timeout`` seconds."""
        ...

    def frames(self) -> AsyncIterator[bytes]:
        """Yield received frames as they arrive, whole ones only."""
        ...

    def health(self) -> TransportHealth:
        """The current link health."""
        ...
