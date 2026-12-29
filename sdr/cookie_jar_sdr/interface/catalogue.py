"""Requests and answers about bookmarks, band plans and scan profiles."""

from __future__ import annotations

from typing import Annotated, Literal

from msgspec import Meta

from ..contracts import FrequencyBookmark, IdKind, Part, ScanProfile
from ..contracts.base import PLAIN, VERSION, Count, Dbfs, Hertz, Name, Text, UtcTime, Width, whole
from ..contracts.catalogue import BandEntry, BookmarkId, PlanId, ReceiveMode, Tag
from ..contracts.ids import BODY
from ..contracts.scanning import (
    Detection,
    Lockout,
    PriorityChannel,
    ProfileId,
    ScanMode,
    ScanRange,
    Timing,
)

#: A plan, or nothing for none.
PlanInUse = Annotated[str, Meta(pattern=whole(f"|{IdKind.PLAN.value}{BODY}"))]


class BookmarkDraft(Part, frozen=True, kw_only=True):
    """A bookmark as a person writes it. The rest of the record is the platform's."""

    name: Name
    frequency_hz: Hertz
    mode: ReceiveMode
    bandwidth_hz: Width
    squelch_dbfs: Dbfs | None = None
    tags: Annotated[tuple[Tag, ...], Meta(max_length=16)] = ()
    note: Text = ""


class PlanDraft(Part, frozen=True, kw_only=True):
    """A band plan as a person writes it."""

    name: Name
    region: Name
    source: Annotated[str, Meta(min_length=1, max_length=300, pattern=PLAIN)]
    licence: Name
    entries: Annotated[tuple[BandEntry, ...], Meta(max_length=2000)]


class ProfileDraft(Part, frozen=True, kw_only=True):
    """A scan profile as a person writes it."""

    name: Name
    mode: ScanMode
    ranges: Annotated[tuple[ScanRange, ...], Meta(max_length=64)] = ()
    bookmarks: Annotated[tuple[BookmarkId, ...], Meta(max_length=1000)] = ()
    priority: Annotated[tuple[PriorityChannel, ...], Meta(max_length=16)] = ()
    lockouts: Annotated[tuple[Lockout, ...], Meta(max_length=500)] = ()
    detection: Detection = Detection()
    timing: Timing = Timing()
    repeat: bool = True


class BookmarkList(Part, frozen=True, kw_only=True):
    """All bookmarks, by frequency."""

    bookmarks: tuple[FrequencyBookmark, ...]


class PlanSummary(Part, frozen=True, kw_only=True):
    """A band plan without its bands."""

    plan_id: PlanId
    name: Name
    region: Name
    source: str
    licence: Name
    bands: Count
    #: It comes with the platform and cannot be changed. A copy can.
    built_in: bool
    changed_at: UtcTime


class PlanList(Part, frozen=True, kw_only=True):
    """All band plans, by name."""

    plans: tuple[PlanSummary, ...]
    #: The one that the console shows below the spectrum, if there is one.
    in_use: PlanId | None = None


class ProfileList(Part, frozen=True, kw_only=True):
    """All scan profiles, by name."""

    scan_profiles: tuple[ScanProfile, ...]


class Unchanged(Part, frozen=True, kw_only=True):
    """What the client has seen of a record that it writes anew or removes."""

    #: ``changed_at`` as it was read. If the record is another one by now, it stays.
    seen: UtcTime | None = None


class BookmarkInFile(BookmarkDraft, frozen=True, kw_only=True):
    """A bookmark of a file: written by hand, or a whole record from another platform."""

    v: Literal[1] = VERSION
    bookmark_id: BookmarkId | None = None
    created_at: UtcTime | None = None
    changed_at: UtcTime | None = None


class PlanInFile(PlanDraft, frozen=True, kw_only=True):
    """A band plan of a file."""

    v: Literal[1] = VERSION
    plan_id: PlanId | None = None
    changed_at: UtcTime | None = None


class ProfileInFile(ProfileDraft, frozen=True, kw_only=True):
    """A scan profile of a file."""

    v: Literal[1] = VERSION
    profile_id: ProfileId | None = None
    created_at: UtcTime | None = None
    changed_at: UtcTime | None = None


class ImportRequest(Part, frozen=True, kw_only=True):
    """What to take from a file: all of it or nothing.

    An entry with the id of one that is there is that one. An entry without an id is the
    one that has the same name, frequency and mode, or for the others the same name, unless
    the file names that one by its id. When something was changed is not taken from a file.
    """

    bookmarks: Annotated[tuple[BookmarkInFile, ...], Meta(max_length=2000)] = ()
    band_plans: Annotated[tuple[PlanInFile, ...], Meta(max_length=16)] = ()
    scan_profiles: Annotated[tuple[ProfileInFile, ...], Meta(max_length=100)] = ()
    #: Whether what is there is replaced by what is in the file. Otherwise it stays.
    replace: bool = False


class Taken(Part, frozen=True, kw_only=True):
    """What became of the entries of one kind."""

    added: Count = 0
    replaced: Count = 0
    left: Count = 0


class Imported(Part, frozen=True, kw_only=True):
    """What was taken from a file."""

    bookmarks: Taken = Taken()
    band_plans: Taken = Taken()
    scan_profiles: Taken = Taken()
