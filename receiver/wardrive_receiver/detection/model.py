"""The words of the detection modules: a rule, and what one of them found in an upload."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol


class Verdict(StrEnum):
    """What a finding is taken for. Nothing here says that something *is* malicious."""

    NORMAL = "normal"
    UNKNOWN = "unknown"
    INFORMATIONAL = "informational"
    SUSPICIOUS = "suspicious"
    ANOMALOUS = "anomalous"
    POTENTIALLY_MALICIOUS = "potentially_malicious"
    POLICY_VIOLATION = "policy_violation"


class Grade(StrEnum):
    """For how bad something would be, and for what it could lead to."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


GRADES = tuple(Grade)


class Quality(StrEnum):
    """What the evidence consists of, the weakest first."""

    #: Another program says so, and not from what.
    REPORT = "report"
    #: A list of what a radio found. Such a list leaves out what the radio did not look at.
    SCAN = "scan"
    #: Frames that a radio took down one by one.
    FRAMES = "frames"


@dataclass(frozen=True, slots=True)
class Rule:
    """One thing that a module looks for, and everything that is true of all its findings."""

    id: str
    title: str
    verdict: Verdict
    severity: Grade
    impact: Grade
    #: How sure a finding is before anything speaks for it or against it.
    sure: float
    quality: Quality
    #: What else it could be.
    could_be: tuple[str, ...]
    #: What nobody can say from this evidence.
    missing: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Reason:
    """Something that makes a finding surer, or with a number below zero less sure."""

    text: str
    effect: float


@dataclass(frozen=True, slots=True)
class Found:
    """What a rule found in one upload."""

    rule: Rule
    technology: str
    #: What it is about. The same thing in another upload has the same one.
    subject: str
    #: In one sentence, with the numbers.
    said: str
    first: str
    last: str
    times: int
    reasons: tuple[Reason, ...] = ()
    facts: Mapping[str, Any] = field(default_factory=dict)
    #: Some of the observations that it is made from, by their numbers in the index.
    observations: tuple[int, ...] = ()

    @property
    def sure(self) -> float:
        """Never certain: only a person can say that."""
        total = self.rule.sure + sum(reason.effect for reason in self.reasons)
        return round(max(0.05, min(0.95, total)), 2)


MAX_OBSERVATIONS = 20
MAX_TEXT = 120


@dataclass(frozen=True, slots=True)
class Upload:
    """What is looked at, and who sent it."""

    id: str
    source_id: str
    source_name: str
    received_at: str


class View:
    """One upload in the index, and what is there beside it. For reading only."""

    def __init__(self, db: sqlite3.Connection, upload: Upload) -> None:
        self.db = db
        self.upload = upload

    def rows(self, query: str, *args: Any) -> Iterator[sqlite3.Row]:
        """``query`` is a constant of a module, and what was heard is in ``args`` only."""
        yield from self.db.execute(query, args)  # nosemgrep


class Module(Protocol):
    """Looks for a few things on one kind of radio, and knows nothing of the other modules."""

    name: str
    title: str
    #: The technologies of the index that it reads.
    radios: tuple[str, ...]
    #: What a sensor has to be able to do for it.
    needs: str
    rules: tuple[Rule, ...]

    def look(self, view: View) -> Iterable[Found]: ...


def seconds(moment: str | None) -> float | None:
    """A time of the index, as a number."""
    try:
        return datetime.fromisoformat(str(moment)).timestamp()
    except ValueError:
        return None


def shown(text: Any) -> str:
    """A name that somebody sent, fit to stand in a sentence."""
    name = "".join(c if c.isprintable() else "\ufffd" for c in str(text or ""))
    return name if len(name) <= MAX_TEXT else name[: MAX_TEXT - 1] + "…"


def busiest(times: Iterable[tuple[float, Any]], window: float) -> tuple[list[Any], float]:
    """The most that came within so many seconds, and when that began."""
    ordered = sorted(times, key=lambda one: one[0])
    begin, best = 0, (0, 0)
    for end in range(len(ordered)):
        while ordered[end][0] - ordered[begin][0] > window:
            begin += 1
        if end + 1 - begin > best[1] - best[0]:
            best = (begin, end + 1)
    those = ordered[best[0] : best[1]]
    return [what for _, what in those], those[0][0] if those else 0.0
