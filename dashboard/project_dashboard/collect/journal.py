"""How each source went: the part of the snapshot that says what can be relied on."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from ..model import Source, SourceStatus
from .http import Reply, SourceError

EXPLAIN = {
    "unauthorised": "The credential was refused",
    "forbidden": "This credential has no access to it",
    "not_found": "Not found, or this credential may not know that it exists",
    "rate_limited": "The rate limit was reached and nothing is cached",
    "unavailable": "No usable answer, and nothing is cached",
}


class Journal:
    def __init__(self) -> None:
        self._sources: dict[str, Source] = {}

    def add(self, source: Source) -> None:
        self._sources[source.id] = source

    def all(self) -> list[Source]:
        return sorted(self._sources.values(), key=lambda s: s.id)

    def status(self, source_id: str) -> SourceStatus:
        source = self._sources.get(source_id)
        return source.status if source else "unavailable"

    def ok(self, source_id: str) -> bool:
        return self.status(source_id) in {"ok", "partial"}

    def partly(self, source_id: str, why: str) -> None:
        source = self._sources[source_id]
        source.status = "partial"
        source.detail = f"{source.detail} {why}".strip()

    async def read(
        self,
        source_id: str,
        name: str,
        asking: Awaitable[Reply],
        url: str = "",
        kind: type = list,
    ) -> Any | None:
        """Await one question and record the outcome. None when there is no answer."""
        source = Source(source_id, name, "GitHub REST API", url=url)
        self.add(source)
        try:
            reply = await asking
        except SourceError as error:
            source.status = "unavailable"
            source.detail = f"{EXPLAIN[error.kind]} ({error.detail})."
            return None
        rows: Any = reply.data if kind is list else []
        if not isinstance(reply.data, kind) or not all(isinstance(row, dict) for row in rows):
            source.status, source.detail = "unavailable", "The answer has an unknown form."
            return None
        source.retrieved_at, source.freshness = reply.retrieved_at, reply.freshness
        if reply.freshness == "cached":
            source.status = "partial"
            source.detail = "The source could not be reached. This is its last answer."
        return reply.data
