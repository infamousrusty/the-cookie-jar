"""In-process event bus (ADR-0026; no-raw-MQTT invariant ADR-0022).

Sessions publish :class:`~biscuit_bridge.platform.envelope.Envelope` objects to
the bus; each sink (the MQTT projection, the live sink, the UI snapshot) holds
its own **bounded** queue. A slow or stalled sink cannot apply back-pressure to
a device stream or to the other sinks: once its queue is full, the oldest
events are dropped and counted, so one faulty consumer degrades only itself.

The bus is process-local; envelopes are never published to MQTT as-is.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .envelope import Envelope

DEFAULT_MAXSIZE = 1000


@dataclass(slots=True)
class Subscription:
    """One sink's bounded queue and its drop counter."""

    name: str
    queue: asyncio.Queue[Envelope]
    dropped: int = 0

    async def get(self) -> Envelope:
        """Await the next envelope for this sink."""
        return await self.queue.get()


class EventBus:
    """Fan-out of envelopes to independent bounded sinks."""

    __slots__ = ("_maxsize", "_subs")

    def __init__(self, maxsize: int = DEFAULT_MAXSIZE) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._maxsize = maxsize
        self._subs: dict[str, Subscription] = {}

    def subscribe(self, name: str, maxsize: int | None = None) -> Subscription:
        """Register a named sink. Re-subscribing a name replaces its queue."""
        sub = Subscription(
            name=name,
            queue=asyncio.Queue(maxsize=maxsize or self._maxsize),
        )
        self._subs[name] = sub
        return sub

    def unsubscribe(self, name: str) -> None:
        self._subs.pop(name, None)

    def publish(self, event: Envelope) -> None:
        """Deliver an envelope to every sink, dropping the oldest on overflow.

        Non-blocking and safe to call from the event loop: a full sink never
        stalls the publisher or the other sinks.
        """
        for sub in self._subs.values():
            if sub.queue.full():
                try:
                    sub.queue.get_nowait()  # drop the oldest
                    sub.dropped += 1
                except asyncio.QueueEmpty:  # pragma: no cover - race with a consumer
                    pass
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - race with a consumer
                sub.dropped += 1

    def drops(self) -> dict[str, int]:
        """Dropped-event counts per sink, for diagnostics and the overview."""
        return {name: sub.dropped for name, sub in self._subs.items()}

    @property
    def sinks(self) -> tuple[str, ...]:
        return tuple(self._subs)
