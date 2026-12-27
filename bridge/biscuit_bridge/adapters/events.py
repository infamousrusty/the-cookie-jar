"""Envelopes and observations as every adapter makes them (pure)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..platform import ids
from ..platform.adapter import DecodeContext
from ..platform.envelope import Envelope, EventType
from ..platform.errors import CommandError
from ..platform.observation import Kind, LiveObservation


def event(ctx: DecodeContext, kind: EventType, payload: Mapping[str, Any]) -> Envelope:
    return Envelope(
        event_id=ids.new_ulid(),
        type=kind,
        ts=ctx.rx_ts,
        device_id=ctx.device_id,
        adapter=ctx.adapter,
        transport=ctx.transport,
        payload=payload,
    )


def observation(ctx: DecodeContext, kind: Kind, identifier: str, **fields: Any) -> list[Envelope]:
    """One observation, or nothing when a value is outside what the contract allows.

    What a radio heard is anybody's text. A value that does not fit is dropped with
    its record and never raised: it is not a fault of the device or of the link.
    """
    try:
        seen = LiveObservation(
            kind=kind,
            rx_ts=ctx.rx_ts,
            device_id=ctx.device_id,
            adapter=ctx.adapter,
            id=identifier,
            id_mode="raw",
            firmware=ctx.firmware,
            **fields,
        )
    except CommandError:
        return []
    return [event(ctx, "observation", seen.to_dict())]
