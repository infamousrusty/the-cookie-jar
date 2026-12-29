"""Find out which firmware is at the other end of a port (ADR-0070).

The operator allows the app a port; what is plugged in there they should not have to
know. So each firmware's own question is asked in turn, until one is answered as only
that firmware answers it. The questions are the adapters' ``identify_request``: they read
and start nothing. No other byte is written.

What a board says by itself comes first: many restart when their port is opened, and
print who they are. Then the text consoles, over one opening of the port, and last the
radios that speak in frames, each over an opening of its own.

An answer is taken from no more than one adapter. When two claim the same board, neither
is right for certain, and it counts as unknown.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..transports.base import FrameTransport, Transport
from ..transports.link import cause
from .adapter import Adapter, FirmwareInfo, FrameAdapter, Translator

log = logging.getLogger("biscuit_bridge.platform.finder")

BANNER_S = 2.0  # a board that restarts says who it is within about this time
ANSWER_S = 2.0
WRITE_TIMEOUT_S = 5.0
_LOOK_S = 0.05
# Of what a board says, the last so many lines are read: a busy one prints 200 a second.
_KEPT = 400


class Outcome(StrEnum):
    FOUND = "found"
    # It sent something, and no adapter knows it.
    UNKNOWN = "unknown"
    # Nothing came at all: no power, another speed, or a cable without data lines.
    SILENT = "silent"
    # It could not be opened: something else has it, or it is gone.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class Finding:
    outcome: Outcome
    info: FirmwareInfo | None = None
    # What this version is documented to do. A session confirms it before it is offered.
    capabilities: frozenset[str] = field(default_factory=frozenset)
    # Why it could not be opened, one of ``transports.link.CAUSES`` or empty.
    why: str = ""


@dataclass(frozen=True, slots=True)
class FrameQuestion:
    """A firmware that speaks in frames, and how to open the port for it."""

    adapter: FrameAdapter
    transport: Callable[[], FrameTransport]


async def find(
    transport: Callable[[], Transport],
    adapters: Sequence[Adapter],
    frames: Sequence[FrameQuestion] = (),
    *,
    banner: float = BANNER_S,
    answer: float = ANSWER_S,
) -> Finding:
    """Ask who is there. ``transport`` opens the port for lines of text.

    Takes at most ``banner`` and then ``answer`` seconds for each different question.
    The port is closed again when this returns.
    """
    spoke = False
    opened = False
    why = ""
    questions = list(dict.fromkeys(filter(None, (a.identify_request() for a in adapters))))
    talks: list[tuple[Callable[[], Any], Sequence[Translator[Any]], list[bytes], float]] = [
        (transport, adapters, questions, banner)
    ]
    for question in frames:
        if (request := question.adapter.identify_request()) is not None:
            talks.append((question.transport, [question.adapter], [request], 0.0))
    for open_, who, ask, first in talks:
        try:
            talk = _Talk(open_(), who)
            finding = await talk.run(ask, first, answer)
        except Exception as exc:
            # A port that is gone in between, or that refuses this one way of opening it.
            log.debug("a port could not be asked (%s)", type(exc).__name__)
            why = why or cause(exc)
            continue
        opened = True
        spoke = spoke or talk.spoke
        if finding is not None:
            return finding
    if not opened:
        return Finding(Outcome.UNAVAILABLE, why=why)
    return Finding(Outcome.UNKNOWN if spoke else Outcome.SILENT)


class _Talk:
    """One opening of the port."""

    def __init__(
        self, transport: Transport | FrameTransport, adapters: Sequence[Translator[Any]]
    ) -> None:
        self._transport = transport
        self._adapters = adapters
        self._heard: deque[str | bytes] = deque(maxlen=_KEPT)
        self._news = False
        self.spoke = False

    async def run(self, questions: list[bytes], first: float, answer: float) -> Finding | None:
        await self._transport.open()
        listening = asyncio.create_task(self._listen())
        try:
            if (finding := await self._look(first)) is not None:
                return finding
            for question in questions:
                await self._write(question)
                if (finding := await self._look(answer)) is not None:
                    return finding
            return None
        finally:
            listening.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await listening
            await self._transport.close()

    async def _write(self, data: bytes) -> None:
        if isinstance(self._transport, FrameTransport):
            await self._transport.write_frame(data, WRITE_TIMEOUT_S)
        else:
            await self._transport.write_line(data, WRITE_TIMEOUT_S)

    async def _listen(self) -> None:
        received: AsyncIterator[str] | AsyncIterator[bytes]
        if isinstance(self._transport, FrameTransport):
            received = self._transport.frames()
        else:
            received = self._transport.lines()
        async for one in received:
            self._heard.append(one)
            self._news = True
            # A port that gives a stray byte as it opens has not said anything yet.
            self.spoke = self.spoke or bool(one.strip())

    async def _look(self, seconds: float) -> Finding | None:
        loop = asyncio.get_running_loop()
        until = loop.time() + seconds
        while True:
            if self._news:
                self._news = False
                if (finding := self._recognised()) is not None:
                    return finding
            if loop.time() >= until:
                return None
            await asyncio.sleep(_LOOK_S)

    def _recognised(self) -> Finding | None:
        said = tuple(self._heard)
        known: dict[str, tuple[FirmwareInfo, frozenset[str]]] = {}
        for adapter in self._adapters:
            try:
                if (info := adapter.parse_identity(said)) is not None:
                    known[adapter.name] = (info, adapter.declared_capabilities(info))
            except Exception as exc:
                # Whatever a board sends, the others can still be recognised.
                log.debug("%s could not read an answer (%s)", adapter.name, type(exc).__name__)
        if len(known) != 1:
            return None
        ((info, capabilities),) = known.values()
        return Finding(Outcome.FOUND, info, capabilities)


def text_adapters(managed: Mapping[str, Callable[[], Adapter]]) -> list[Adapter]:
    """A fresh instance of each: some remember where they are."""
    return [make() for make in managed.values()]
