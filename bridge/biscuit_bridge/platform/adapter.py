"""Adapter protocol (contract v1, provisional until PR-05).

An adapter is a **pure** translator between one firmware's serial/BLE dialect
and the platform contracts: no I/O, no clock reads (time arrives in
:class:`DecodeContext`), and no logging of line content. Transports move
bytes; adapters give them meaning.

The protocol is marked provisional in PR-01 and frozen once two adapters
exist (after PR-05). Methods are additive with defaults thereafter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar, Protocol, runtime_checkable

from .envelope import Envelope


@dataclass(frozen=True, slots=True)
class FirmwareInfo:
    """Identity read back from a device before any capability is offered."""

    adapter: str
    firmware: str | None = None
    version: str | None = None
    board: str | None = None


@dataclass(frozen=True, slots=True)
class DecodeContext:
    """Everything an adapter needs to decode a line, supplied by the session.

    Keeping the clock here (rather than letting the adapter read it) makes
    ``decode`` deterministic and testable from a transcript corpus.
    """

    rx_ts: str
    device_id: str
    adapter: str
    transport: str
    firmware: str | None = None


@runtime_checkable
class Adapter(Protocol):
    """Translate one firmware family to and from the platform contracts."""

    name: ClassVar[str]

    def identify_request(self) -> bytes | None:
        """Bytes to write to learn the firmware identity, or ``None``.

        Must be read-only on the device (never a scan or an attack).
        """
        ...

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        """Parse an identity response into :class:`FirmwareInfo`, or ``None``."""
        ...

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        """Capability ids this firmware version is documented to support."""
        ...

    def probe_request(self) -> bytes | None:
        """Optional read-only probe to confirm declared capabilities."""
        ...

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        """Capability ids confirmed present from a probe response."""
        ...

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        """Encode a command for ``capability``.

        Raises :class:`~biscuit_bridge.platform.errors.CommandError` with
        ``not_offered`` (or a validation code) for anything not offered.
        """
        ...

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        """Decode one received line into zero or more envelopes."""
        ...
