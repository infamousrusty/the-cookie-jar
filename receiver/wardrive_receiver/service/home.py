"""What Home Assistant is told of each sender and of new findings, for the bridge to publish.

Off unless the owner turns it on (``[events] home_assistant_details``). It goes to the broker,
and Home Assistant's recorder keeps it for its own retention, so it holds nothing that was
heard: no address, network name or position, and no sentence of a finding, which can have all
of them. There are the name that an administrator gave a sender, when data came, how many
devices of each group, and of a finding which rule it is and how it is rated.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ..database import InIndex

#: What a sender has heard is counted for so long, and a finding is news for so long after
#: its data came. An index that is made anew finds everything again.
RECENT = timedelta(hours=1)
#: Findings that wait for the bridge. The rest is counted.
MAX_PENDING = 200
TAKE_LIMIT = 50

#: How a sender is, in words that stay the same: automations compare them.
OFF = "switched off"
HEARING = "connected"
SILENT = "connected, hears nothing"
RECENTLY = "sent within the hour"
QUIET = "quiet"
WAITING = "nothing sent yet"
STATES = (HEARING, SILENT, RECENTLY, QUIET, WAITING, OFF)


@dataclass(frozen=True, slots=True)
class LiveNow:
    """What is known of a sender's live data that is not in the index yet."""

    is_connected: bool = False
    #: Seconds since something came, if it did since the start.
    last_age: float | None = None
    heard: Mapping[str, int] = field(default_factory=dict)


def sender(
    source: Mapping[str, Any], indexed: InIndex, live: LiveNow, now: datetime
) -> dict[str, Any]:
    """One sender as it is now. ``source`` has its id, its name, and whether it may send."""
    # The two overlap and nothing tells how far, so it is the greater and not the sum.
    heard = {
        group: max(indexed.heard.get(group, 0), live.heard.get(group, 0))
        for group in {*indexed.heard, *live.heard}
    }
    last = _moment(indexed.last_data)
    if live.last_age is not None:
        at = now - timedelta(seconds=live.last_age)
        last = at if last is None else max(last, at)
    if not source["enabled"]:
        state = OFF
    elif live.is_connected:
        state = HEARING if any(heard.values()) else SILENT
    elif last is None:
        state = WAITING
    else:
        state = RECENTLY if now - last <= RECENT else QUIET
    return {
        "source_id": source["source_id"],
        "name": source["name"],
        "is_own": source.get("is_own", False),
        "state": state,
        # To the minute: it would be another one with each question otherwise.
        "last_data": last.replace(second=0, microsecond=0).isoformat() if last else None,
        "open_findings": indexed.open_findings,
        "heard": heard,
    }


def _moment(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text).astimezone(UTC)
    except ValueError:
        return None


class FindingEvents:
    """New findings that wait for the bridge. In memory only. Safe to use from any thread."""

    def __init__(self) -> None:
        self._pending: deque[dict[str, Any]] = deque()
        self._omitted = 0
        self._lock = threading.Lock()

    def add(self, found: Iterable[Mapping[str, Any]], now: datetime) -> None:
        """Queue those of an upload that came lately (``WardriveDatabase.new_findings_sync``)."""
        for one in found:
            came = _moment(one["received_at"])
            if came is None or now - came > RECENT:
                continue
            with self._lock:
                if len(self._pending) >= MAX_PENDING:
                    self._omitted += 1
                else:
                    self._pending.append(dict(one))

    def take(self, limit: int = TAKE_LIMIT) -> dict[str, Any]:
        """Hand over and forget. What was taken is not offered again."""
        with self._lock:
            count = min(limit, len(self._pending))
            events = [self._pending.popleft() for _ in range(count)]
            omitted, self._omitted = self._omitted, 0
            return {"events": events, "omitted": omitted, "pending": len(self._pending)}
