"""Bookmarks, band plans and scan profiles, and the file that all of them fit into."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Final, NamedTuple

import msgspec

from ..contracts import (
    BandPlan,
    Contract,
    ContractError,
    FrequencyBookmark,
    IdKind,
    ScanProfile,
    as_data,
    from_mapping,
    new_id,
)
from ..interface import Role
from ..interface.catalogue import (
    BookmarkList,
    Imported,
    PlanList,
    PlanSummary,
    ProfileList,
    Taken,
)
from ..plans import BUILT_IN
from ..store import catalogue as store
from ..store.times import as_time
from .desk import Desk, Handler, Reply, Request, Work


class Shelf[C: Contract](NamedTuple):
    """What is different between the three kinds."""

    kind: type[C]
    #: The field with the id, also in the path.
    key: str
    ids: IdKind
    most: int
    #: The parts of an entry by which it is found if it has no id.
    alike: tuple[str, ...]
    #: The ids of the records that a record needs.
    uses: Callable[[Any], Iterable[str]] = lambda _: ()

    @property
    def plural(self) -> str:
        """What a file and the interface call them."""
        return {IdKind.BOOKMARK: "bookmarks", IdKind.PLAN: "band_plans"}.get(
            self.ids, "scan_profiles"
        )

    def id_of(self, record: Any) -> str | None:
        found: str | None = getattr(record, self.key)
        return found

    def likeness(self, record: Any) -> tuple[Any, ...]:
        return tuple(getattr(record, name) for name in self.alike)


def _bookmarks_of(profile: ScanProfile) -> set[str]:
    return {*profile.bookmarks, *(channel.bookmark_id for channel in profile.priority)}


BOOKMARKS: Final = Shelf(
    FrequencyBookmark,
    "bookmark_id",
    IdKind.BOOKMARK,
    most=2000,
    alike=("name", "frequency_hz", "mode"),
)
PLANS: Final = Shelf(BandPlan, "plan_id", IdKind.PLAN, most=16, alike=("name",))
PROFILES: Final = Shelf(
    ScanProfile, "profile_id", IdKind.PROFILE, most=100, alike=("name",), uses=_bookmarks_of
)


def _whole[C: Contract](
    shelf: Shelf[C], on: Work, body: msgspec.Struct, before: C | None = None
) -> C:
    """The record that this body becomes, or that ``before`` becomes with it.

    It has changed now, whatever a file says: by this time others notice that it is not
    what they have seen.
    """
    now = msgspec.to_builtins(as_time(on.now_us))
    given = {name: value for name, value in as_data(body).items() if value is not None}
    data = {"v": 1, shelf.key: new_id(shelf.ids), **given, "changed_at": now}
    if "created_at" in shelf.kind.__struct_fields__:
        # Times are written so that the earlier one is the lesser text.
        data["created_at"] = min(given.get("created_at", now), now)
    if before is not None:
        same = as_data(before)
        data.update({name: same[name] for name in (shelf.key, "created_at") if name in same})
    # The rules between fields are those of the record, and are checked here.
    return from_mapping(shelf.kind, data)


def _put(shelf: Shelf[Any], on: Work, record: Any) -> None:
    if shelf.id_of(record) == on.settings.band_plan:
        # The plan in use says what can be heard.
        on.need_proof()
    if not store.put(on.connection, shelf.id_of(record) or "", record, shelf.uses(record)):
        raise ContractError("not_found", "a bookmark that the scan profile needs")


def _refuse_too_many(shelf: Shelf[Any], on: Work) -> None:
    if store.count(on.connection, shelf.kind) > shelf.most:
        raise ContractError("too_many", f"{shelf.most} is the most")


def _known[C: Contract](shelf: Shelf[C], on: Work) -> C:
    """The record that the path names, if it still is what the client has seen of it."""
    record_id = on.object_id = on.request.places[shelf.key]
    if record_id in BUILT_IN:
        raise ContractError("built_in")
    found = store.by_id(on.connection, shelf.kind, record_id)
    if found is None:
        raise ContractError("not_found")
    if on.request.query.seen not in (None, getattr(found, "changed_at", None)):
        raise ContractError("changed_meanwhile")
    return found


def _create(shelf: Shelf[Any]) -> Handler:
    def create(on: Work) -> Any:
        record = _whole(shelf, on, on.request.body)
        on.object_id = shelf.id_of(record) or ""
        _put(shelf, on, record)
        _refuse_too_many(shelf, on)
        return record

    return _acting(create)


def _change(shelf: Shelf[Any]) -> Handler:
    def change(on: Work) -> Any:
        before = _known(shelf, on)
        record = _whole(shelf, on, on.request.body, before)
        _put(shelf, on, record)
        return record

    return _acting(change)


def _remove(shelf: Shelf[Any]) -> Handler:
    def remove(on: Work) -> None:
        record_id = shelf.id_of(_known(shelf, on)) or ""
        if store.used(on.connection, record_id) or on.settings.band_plan == record_id:
            raise ContractError("still_used")
        store.remove(on.connection, record_id)

    return _acting(remove)


def _acting(work: Callable[[Work], Any]) -> Handler:
    async def handle(desk: Desk, request: Request) -> Reply:
        return Reply(await desk.act(request, work))

    return handle


def _looking(work: Callable[[Work], msgspec.Struct]) -> Handler:
    async def handle(desk: Desk, request: Request) -> Reply:
        return Reply(await desk.look(request, work))

    return handle


def is_plan(connection: sqlite3.Connection, plan_id: str) -> bool:
    """Whether there is a band plan with this id."""
    return plan_id in BUILT_IN or store.by_id(connection, BandPlan, plan_id) is not None


def _bookmarks(on: Work) -> BookmarkList:
    found = store.rows(on.connection, FrequencyBookmark)
    return BookmarkList(bookmarks=tuple(sorted(found, key=lambda b: (b.frequency_hz, b.name))))


def _profiles(on: Work) -> ProfileList:
    found = store.rows(on.connection, ScanProfile)
    return ProfileList(scan_profiles=tuple(sorted(found, key=lambda p: (p.name, p.profile_id))))


def _plans(on: Work) -> PlanList:
    plans = [*BUILT_IN.values(), *store.rows(on.connection, BandPlan)]
    plans.sort(key=lambda plan: (plan.name, plan.plan_id))
    return PlanList(
        plans=tuple(_summary(plan) for plan in plans), in_use=on.settings.band_plan or None
    )


def _summary(plan: BandPlan) -> PlanSummary:
    return PlanSummary(
        plan_id=plan.plan_id,
        name=plan.name,
        region=plan.region,
        source=plan.source,
        licence=plan.licence,
        bands=len(plan.entries),
        built_in=plan.plan_id in BUILT_IN,
        changed_at=plan.changed_at,
    )


def _plan(on: Work) -> BandPlan:
    plan_id = on.request.places["plan_id"]
    found = BUILT_IN.get(plan_id) or store.by_id(on.connection, BandPlan, plan_id)
    if found is None:
        raise ContractError("not_found")
    return found


def _import(on: Work) -> Imported:
    file = on.request.body
    if file.band_plans and not on.person.role.includes(Role.ADMINISTRATOR):
        # Which bands may be listened to depends on the plan.
        raise ContractError("not_allowed", "band plans need the role administrator")
    # The bookmarks first, because the scan profiles need them.
    return Imported(
        bookmarks=_take(BOOKMARKS, on, file.bookmarks, file.replace),
        band_plans=_take(PLANS, on, file.band_plans, file.replace),
        scan_profiles=_take(PROFILES, on, file.scan_profiles, file.replace),
    )


def _take(shelf: Shelf[Any], on: Work, entries: tuple[Any, ...], replace: bool) -> Taken:
    there = {shelf.id_of(record): record for record in store.rows(on.connection, shelf.kind)}
    taken = Counter[str]()
    for index, (record_id, entry) in enumerate(_meant(shelf, entries, there)):
        before = there.get(record_id)
        if entry is None or record_id in BUILT_IN or (before is not None and not replace):
            taken["left"] += 1
            continue
        try:
            record = _whole(shelf, on, entry, before)
            if before is not None and _same(record, before):
                taken["left"] += 1
                continue
            _put(shelf, on, record)
        except ContractError as exc:
            raise ContractError(exc.code, f"{exc.detail} - in {_nth(shelf, index)}") from None
        taken["added" if before is None else "replaced"] += 1
    _refuse_too_many(shelf, on)
    return Taken(**taken)


def _meant(
    shelf: Shelf[Any], entries: tuple[Any, ...], there: dict[str | None, Any]
) -> Iterator[tuple[str | None, Any]]:
    """Which record each entry of a file is about: ``None`` for a new one. An entry that
    is in the file already comes without itself."""
    named = {shelf.id_of(entry) for entry in entries}
    # What the file names by its id is that record only, whatever it was called before.
    alike = {
        shelf.likeness(record): record_id
        for record_id, record in there.items()
        if record_id not in named
    }
    first = dict[Any, Any]()
    for index, entry in enumerate(entries):
        record_id, likeness = shelf.id_of(entry), shelf.likeness(entry)
        # Written by hand, the same line can be there twice. If the two differ in the
        # rest, nobody but the writer knows which is right.
        same = first.setdefault(record_id or likeness, entry)
        if same != entry:
            raise ContractError("bad_record", f"there twice - {_nth(shelf, index)}")
        yield record_id or alike.get(likeness), entry if same is entry else None


def _nth(shelf: Shelf[Any], index: int) -> str:
    return f"`$.{shelf.plural}[{index}]`"


def _same(one: Any, other: Any) -> bool:
    """Whether two records differ in nothing but the time of the last change."""
    return bool(msgspec.structs.replace(one, changed_at=other.changed_at) == other)


HANDLERS: Final[dict[str, Handler]] = {
    "bookmarks.list": _looking(_bookmarks),
    "bookmarks.create": _create(BOOKMARKS),
    "bookmarks.change": _change(BOOKMARKS),
    "bookmarks.remove": _remove(BOOKMARKS),
    "scan_profiles.list": _looking(_profiles),
    "scan_profiles.create": _create(PROFILES),
    "scan_profiles.change": _change(PROFILES),
    "scan_profiles.remove": _remove(PROFILES),
    "band_plans.list": _looking(_plans),
    "band_plans.read": _looking(_plan),
    "band_plans.create": _create(PLANS),
    "band_plans.change": _change(PLANS),
    "band_plans.remove": _remove(PLANS),
    "catalogue.import": _acting(_import),
}
