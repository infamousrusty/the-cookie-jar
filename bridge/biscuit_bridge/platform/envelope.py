"""Event envelope contract v1.

Envelopes are the in-process event objects adapters, sessions and the
dispatcher pass to bus sinks. They are serialised only for the live batch and
for tests; they are **not** published as-is over MQTT (ADR-P07).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args

from . import ids
from .errors import CommandError

ENVELOPE_VERSION = 1

EventType = Literal[
    "observation",
    "telemetry",
    "status",
    "command_ack",
    "error",
    "position",
]
EVENT_TYPES: frozenset[str] = frozenset(get_args(EventType))


@dataclass(frozen=True, slots=True)
class Envelope:
    """A validated event envelope (contract v1).

    ``ts`` is the bridge receive time (UTC, ISO-8601 with millisecond
    precision). ``event_id`` is a ULID, monotonic per process. ``payload`` is
    chosen by ``type`` and validated by its producer, not here.
    """

    event_id: str
    type: EventType
    ts: str
    device_id: str
    adapter: str
    transport: str
    correlation_id: str | None = None
    payload: Mapping[str, Any] | None = None
    v: int = ENVELOPE_VERSION

    def __post_init__(self) -> None:
        if self.v != ENVELOPE_VERSION:
            raise CommandError("newer_schema", f"envelope v={self.v}")
        if not ids.is_ulid(self.event_id):
            raise CommandError("bad_envelope", "event_id is not a ULID")
        if self.type not in EVENT_TYPES:
            raise CommandError("bad_envelope", f"unknown type {self.type!r}")
        if not ids.is_device_id(self.device_id):
            raise CommandError("bad_envelope", "device_id is malformed")
        if not self.adapter or not self.adapter.isascii():
            raise CommandError("bad_envelope", "adapter is empty or non-ascii")
        if not self.transport or not self.transport.isascii():
            raise CommandError("bad_envelope", "transport is empty or non-ascii")
        if self.correlation_id is not None and not isinstance(self.correlation_id, str):
            raise CommandError("bad_envelope", "correlation_id must be a string or null")
        if self.payload is not None and not isinstance(self.payload, Mapping):
            raise CommandError("bad_envelope", "payload must be an object or null")

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the wire form (stable key order)."""
        return {
            "v": self.v,
            "event_id": self.event_id,
            "type": self.type,
            "ts": self.ts,
            "device_id": self.device_id,
            "adapter": self.adapter,
            "transport": self.transport,
            "correlation_id": self.correlation_id,
            "payload": dict(self.payload) if self.payload is not None else {},
        }
