"""Transport protocol tests (ADR-0026, DEV-00).

The protocol is provisional until the serial transport implements it (PR-05);
these pin its runtime-checkable shape and the TransportHealth value.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from biscuit_bridge.transports.base import Transport, TransportHealth


class _ConformingTransport:
    name = "ok"

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    async def write_line(self, data: bytes, timeout: float) -> None: ...

    async def lines(self) -> AsyncIterator[str]:
        if False:  # pragma: no cover - empty async generator
            yield ""

    def health(self) -> TransportHealth:
        return TransportHealth(open=True)


class _MissingMethods:
    name = "bad"

    async def open(self) -> None: ...


def test_conforming_object_is_a_transport() -> None:
    assert isinstance(_ConformingTransport(), Transport)


def test_incomplete_object_is_not_a_transport() -> None:
    assert not isinstance(_MissingMethods(), Transport)


def test_transport_health_defaults() -> None:
    healthy = TransportHealth(open=True)
    assert healthy.open is True
    assert healthy.detail == ""
    down = TransportHealth(open=False, detail="link closed")
    assert down.detail == "link closed"


def test_transport_health_is_frozen() -> None:
    import dataclasses

    health = TransportHealth(open=True)
    try:
        health.open = False  # type: ignore[misc]
    except dataclasses.FrozenInstanceError:
        return
    raise AssertionError("TransportHealth should be frozen")
