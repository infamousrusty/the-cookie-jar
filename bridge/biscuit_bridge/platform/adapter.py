"""Adapter protocol (contract v1, provisional until PR-05).

An adapter is a **pure** translator between one firmware's serial/BLE dialect
and the platform contracts: no I/O, no clock reads (time arrives in
:class:`DecodeContext`), and no logging of line content. Transports move
bytes; adapters give them meaning.

The protocol is marked provisional in PR-01 and frozen once two adapters
exist (after PR-05). Methods are additive with defaults thereafter. What only
some firmwares need is a protocol of its own beside it (:class:`StoppableAdapter`,
:class:`SteppedAdapter`): an adapter that lacks it keeps to the contract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar, Protocol, TypeVar, runtime_checkable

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


Received_contra = TypeVar("Received_contra", str, bytes, contravariant=True)


class Translator(Protocol[Received_contra]):
    """Translate one firmware family to and from the platform contracts.

    ``Received_contra`` is what the device sends one of at a time: a line of text or
    a binary frame.
    """

    name: ClassVar[str]

    def identify_request(self) -> bytes | None:
        """Bytes to write to learn the firmware identity, or ``None``.

        Must be read-only on the device (never a scan or an attack).
        """
        ...

    def parse_identity(self, received: Sequence[Received_contra], /) -> FirmwareInfo | None:
        """Parse an identity response into :class:`FirmwareInfo`, or ``None``."""
        ...

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        """Capability ids this firmware version is documented to support."""
        ...

    def probe_request(self) -> bytes | None:
        """Optional read-only probe to confirm declared capabilities."""
        ...

    def verified_capabilities(
        self, fw: FirmwareInfo, probe: Sequence[Received_contra], /
    ) -> frozenset[str]:
        """Capability ids confirmed present from a probe response."""
        ...

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        """Encode a command for ``capability``.

        Raises :class:`~biscuit_bridge.platform.errors.CommandError` with
        ``not_offered`` (or a validation code) for anything not offered.
        """
        ...

    def decode(self, received: Received_contra, /, ctx: DecodeContext) -> Sequence[Envelope]:
        """Decode one received line or frame into zero or more envelopes."""
        ...


@runtime_checkable
class Adapter(Translator[str], Protocol):
    """For a firmware that speaks in lines of text, over a ``Transport``."""


@runtime_checkable
class FrameAdapter(Translator[bytes], Protocol):
    """For a firmware that speaks in binary frames, over a ``FrameTransport``."""


@runtime_checkable
class StoppableAdapter(Protocol):
    """An adapter whose firmware can be told to end what it is doing."""

    def encode_stop(self) -> bytes:
        """What ends a running scan; empty when nothing of ours is running."""
        ...


@dataclass(frozen=True, slots=True)
class Step:
    """What an adapter wants done: lines to write, in order, and events to publish."""

    writes: Sequence[bytes] = ()
    events: Sequence[Envelope] = ()


@runtime_checkable
class SteppedAdapter(Protocol):
    """An adapter whose commands take more than one line to the device.

    Some firmwares need a conversation: ask for a scan, ask whether it is done,
    then ask for each result. Others hear one channel at a time and have to be
    moved along. Such an adapter remembers where it is, so one instance belongs
    to one session. It still has no clock and does no I/O: the session asks it
    several times a second whether there is something to do, and says what time
    it is.
    """

    def due(self, now: float, ctx: DecodeContext) -> Step:
        """What to do now. ``now`` is monotonic, in seconds."""
        ...

    def reset(self) -> None:
        """The device was away. Whatever it was doing for us, it no longer does."""
        ...
