"""Times, in the one form the snapshot uses: UTC, to the second, with a Z."""

from __future__ import annotations

from datetime import UTC, datetime


def now() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text: str) -> datetime | None:
    """A time from a source, or None when it is empty or not one."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def days_since(text: str, moment: datetime) -> int | None:
    then = parse(text)
    return None if then is None else max(0, (moment - then).days)
