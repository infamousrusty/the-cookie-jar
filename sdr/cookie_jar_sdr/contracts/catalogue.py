"""Saved frequencies and band plans (contract v1)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from msgspec import Meta

from . import ids
from .base import PLAIN, Contract, Dbfs, Hertz, Label, Name, Part, Text, UtcTime, Width, whole

BookmarkId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.BOOKMARK))]
PlanId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.PLAN))]
Tag = Annotated[str, Meta(pattern=whole(r"[a-z0-9][a-z0-9 _-]{0,31}"))]


class ReceiveMode(StrEnum):
    """How a channel is made audible. Digital modes are decoders, not modes."""

    AM = "am"
    NFM = "nfm"
    WFM = "wfm"
    USB = "usb"
    LSB = "lsb"
    CW = "cw"

    def band(self, frequency_hz: int, width_hz: int) -> tuple[int, int]:
        """What a channel takes of the spectrum, from ... to, in hertz. A sideband lies on
        one side of its frequency, everything else around it. That can begin below zero,
        where there is nothing to receive."""
        low_hz = frequency_hz - width_hz // 2
        if self is ReceiveMode.USB:
            low_hz = frequency_hz
        elif self is ReceiveMode.LSB:
            low_hz = frequency_hz - width_hz
        return low_hz, low_hz + width_hz


class Reception(StrEnum):
    """What is known about whether a member of the public may listen.

    The values describe the note in a band plan. They are not legal advice, and
    ``unsettled`` is the start value.
    """

    #: Meant for general reception, such as broadcasting.
    GENERAL = "general"
    UNSETTLED = "unsettled"
    #: Meant for named receivers only. The console offers no audio here.
    PRIVATE = "private"


class FrequencyBookmark(Contract, frozen=True, kw_only=True):
    """A frequency to come back to, with the settings to hear it."""

    bookmark_id: BookmarkId
    name: Name
    frequency_hz: Hertz
    mode: ReceiveMode
    bandwidth_hz: Width
    squelch_dbfs: Dbfs | None = None
    tags: Annotated[tuple[Tag, ...], Meta(max_length=16)] = ()
    note: Text = ""
    created_at: UtcTime
    changed_at: UtcTime

    def __post_init__(self) -> None:
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("a tag is given twice")


class BandEntry(Part, frozen=True, kw_only=True):
    """One band: from ``low_hz`` up to, not including, ``high_hz``."""

    low_hz: Hertz
    high_hz: Hertz
    name: Name
    service: Label = ""
    mode: ReceiveMode | None = None
    bandwidth_hz: Width | None = None
    reception: Reception = Reception.UNSETTLED

    def __post_init__(self) -> None:
        if self.high_hz <= self.low_hz:
            raise ValueError("a band must end after it begins")


class BandPlan(Contract, frozen=True, kw_only=True):
    """Who uses which band, for one region, with the source it was taken from."""

    plan_id: PlanId
    name: Name
    region: Name
    #: Where the entries come from, and under what terms they may be passed on.
    source: Annotated[str, Meta(min_length=1, max_length=300, pattern=PLAIN)]
    licence: Name
    entries: Annotated[tuple[BandEntry, ...], Meta(max_length=2000)]
    changed_at: UtcTime

    def __post_init__(self) -> None:
        for before, after in zip(self.entries, self.entries[1:], strict=False):
            if after.low_hz < before.high_hz:
                raise ValueError("bands must be in order and must not overlap")
