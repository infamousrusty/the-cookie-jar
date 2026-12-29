"""Bookmarks, band plans, scan profiles and the file for them, through the real services."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import time

import msgspec
import pytest
from bench import platform, run

from cookie_jar_sdr.api import service
from cookie_jar_sdr.contracts import BandPlan, FrequencyBookmark, IdKind, ScanProfile, new_id
from cookie_jar_sdr.controller import catalogue
from cookie_jar_sdr.interface import catalogue as i
from cookie_jar_sdr.interface.operations import OPERATIONS, USUAL_BODY

BEACON = {
    "name": "Beacon",
    "frequency_hz": 144_430_000,
    "mode": "cw",
    "bandwidth_hz": 500,
    "squelch_dbfs": -90.5,
    "tags": ["beacon", "2m"],
    "note": "On all day",
}
STATION = {"name": "Station", "frequency_hz": 93_500_000, "mode": "wfm", "bandwidth_hz": 200_000}
BAND = {"low_hz": 87_500_000, "high_hz": 108_000_000, "name": "Broadcasting", "mode": "wfm"}
PLAN = {
    "name": "Mine",
    "region": "Nowhere",
    "source": "Made up for a test",
    "licence": "None",
    "entries": [BAND, {"low_hz": 108_000_000, "high_hz": 118_000_000, "name": "Beacons"}],
}
RANGE = {"low_hz": 118_000_000, "high_hz": 137_000_000, "step_hz": 25_000, "mode": "am"}
AIRBAND = {"name": "Airband", "mode": "range", "ranges": [RANGE]}


class Person:
    """Somebody at the interface."""

    def __init__(self, p, cookie):
        self.p, self.cookie = p, cookie

    async def __call__(self, name, body=None, record_id=None, **query):
        [place, *_] = [*OPERATIONS[name].places, ""]
        places = {place: record_id} if record_id else {}
        return await self.p.ask(name, body, cookie=self.cookie, places=places, query=query)

    async def well(self, name, body=None, record_id=None, **query):
        answered = await self(name, body, record_id, **query)
        assert answered.status in (200, 204), (name, answered.data)
        return answered.data

    async def everything(self):
        """What a file of this platform holds, as the console makes it."""
        plans = (await self.well("band_plans.list"))["plans"]
        return {
            "bookmarks": (await self.well("bookmarks.list"))["bookmarks"],
            "band_plans": [
                await self.well("band_plans.read", None, plan["plan_id"])
                for plan in plans
                if not plan["built_in"]
            ],
            "scan_profiles": (await self.well("scan_profiles.list"))["scan_profiles"],
        }


async def people(p):
    """An administrator, an operator and a viewer."""
    alex = await p.administrator()
    others = [
        await p.person(alex, name, role)
        for name, role in (("olga", "operator"), ("vera", "viewer"))
    ]
    return [Person(p, cookie) for cookie in (alex, *others)]


def of_a_person(record):
    """What a person has written of a record."""
    return {
        name: value
        for name, value in record.items()
        if name not in ("v", "bookmark_id", "plan_id", "profile_id", "created_at", "changed_at")
    }


@pytest.mark.parametrize(
    ("draft", "record"),
    [
        (i.BookmarkDraft, FrequencyBookmark),
        (i.PlanDraft, BandPlan),
        (i.ProfileDraft, ScanProfile),
    ],
)
def test_what_a_person_writes_is_the_record_without_what_the_platform_adds(draft, record):
    mine = {field.name: field for field in msgspec.structs.fields(draft)}
    whole = {field.name: field for field in msgspec.structs.fields(record)}
    added = set(whole) - set(mine)
    assert added in (
        {"v", key, "changed_at", *more}
        for key in ("bookmark_id", "plan_id", "profile_id")
        for more in ((), ("created_at",))
    )
    for name, field in mine.items():
        assert (field.type, field.default) == (whole[name].type, whole[name].default), name


def test_a_bookmark_is_saved_written_anew_and_forgotten():
    async def check():
        async with platform() as p:
            alex, olga, vera = await people(p)
            made = await olga.well("bookmarks.create", BEACON)
            assert of_a_person(made) == BEACON
            assert made["created_at"] == made["changed_at"]
            await olga.well("bookmarks.create", STATION)
            found = (await vera.well("bookmarks.list"))["bookmarks"]
            assert [one["name"] for one in found] == ["Station", "Beacon"]

            beacon = made["bookmark_id"]
            changed = await alex.well("bookmarks.change", {**STATION, "name": "Other"}, beacon)
            # All of it is written anew, so what is not said is gone.
            assert (changed["note"], changed["tags"], changed["squelch_dbfs"]) == ("", [], None)
            assert (changed["bookmark_id"], changed["created_at"]) == (beacon, made["created_at"])
            assert changed["changed_at"] > made["changed_at"]

            # Somebody who has seen the old one does not take the new one away unknowingly.
            late = await olga("bookmarks.change", BEACON, beacon, seen=made["changed_at"])
            assert (late.status, late.code) == (409, "changed_meanwhile")
            await olga.well("bookmarks.change", BEACON, beacon, seen=changed["changed_at"])
            await p.restart_controller()
            assert (await olga.well("bookmarks.list"))["bookmarks"][1]["note"] == "On all day"

            await olga.well("bookmarks.remove", None, beacon)
            assert (await olga("bookmarks.remove", None, beacon)).code == "not_found"
            assert (await olga("bookmarks.change", BEACON, beacon)).code == "not_found"
            for body in (BEACON, None):
                name = "bookmarks.create" if body else "bookmarks.remove"
                refused = await vera(name, body, None if body else beacon)
                assert refused.code == "not_allowed", name

            # The log says who has changed what, and not what they listen to.
            log = await p.log(alex.cookie)
            assert ("bookmarks.create", beacon) in {(e["action"], e["object_id"]) for e in log}
            assert "144430000" not in json.dumps(log)

    run(check())


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("bookmarks", {**BEACON, "tags": ["a", "a"]}),
        ("bookmarks", {**BEACON, "frequency_hz": -1}),
        ("bookmarks", {**BEACON, "note": "x" * 501}),
        ("bookmarks", {**BEACON, "name": "a\u202eb"}),
        ("bookmarks", {**BEACON, "bookmark_id": new_id(IdKind.BOOKMARK)}),
        ("band_plans", {**PLAN, "entries": [BAND, BAND]}),
        ("band_plans", {**PLAN, "entries": [{**BAND, "high_hz": BAND["low_hz"]}]}),
        ("band_plans", {**PLAN, "source": ""}),
        ("scan_profiles", {**AIRBAND, "ranges": []}),
        ("scan_profiles", {**AIRBAND, "mode": "activity"}),
        ("scan_profiles", {**AIRBAND, "mode": "bookmarks"}),
    ],
)
def test_what_breaks_a_rule_is_not_stored(name, body):
    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            assert (await alex(f"{name}.create", body)).code == "bad_record"
            entry = {key: value for key, value in body.items() if key != "bookmark_id"}
            if entry == body:
                assert (await alex("catalogue.import", {name: [body]})).code == "bad_record"
            assert not any((await alex.everything()).values())

    run(check())


def test_a_bookmark_that_a_scan_profile_needs_stays():
    async def check():
        async with platform() as p:
            _, olga, _ = await people(p)
            ids = [
                (await olga.well("bookmarks.create", {**BEACON, "name": str(n)}))["bookmark_id"]
                for n in range(3)
            ]
            body = {
                "name": "Both ways",
                "mode": "bookmarks",
                "bookmarks": ids[:1],
                "priority": [{"bookmark_id": ids[1], "every_s": 2}],
            }
            made = await olga.well("scan_profiles.create", body)
            assert made["bookmarks"] == ids[:1]
            for needed in ids[:2]:
                kept = await olga("bookmarks.remove", None, needed)
                assert (kept.status, kept.code) == (409, "still_used")
            await olga.well("bookmarks.remove", None, ids[2])

            # One that is not there cannot be needed.
            for wrong in (
                {"bookmarks": ids},
                {"priority": [{"bookmark_id": ids[2], "every_s": 2}]},
            ):
                refused = await olga("scan_profiles.create", {**body, **wrong})
                assert (refused.status, refused.code) == (404, "not_found")
                changed = await olga("scan_profiles.change", {**body, **wrong}, made["profile_id"])
                assert changed.code == "not_found"
            assert (await olga.well("scan_profiles.list"))["scan_profiles"] == [made]

            await olga.well("scan_profiles.change", {**body, "priority": []}, made["profile_id"])
            await olga.well("bookmarks.remove", None, ids[1])
            await olga.well("scan_profiles.remove", None, made["profile_id"])
            await olga.well("bookmarks.remove", None, ids[0])

    run(check())


def test_band_plans_are_an_administrators():
    async def check():
        async with platform() as p:
            alex, olga, vera = await people(p)
            made = await alex.well("band_plans.create", PLAN)
            plan_id = made["plan_id"]
            assert "created_at" not in made
            for person in (olga, vera):
                assert (await person("band_plans.create", PLAN)).code == "not_allowed"
                assert (await person("band_plans.change", PLAN, plan_id)).code == "not_allowed"
                assert (await person("band_plans.remove", None, plan_id)).code == "not_allowed"
                # Not by way of a file either, and then nothing of it is taken.
                file = {"band_plans": [PLAN], "bookmarks": [BEACON]}
                assert (await person("catalogue.import", file)).code == "not_allowed"
            assert await vera.well("band_plans.read", None, plan_id) == made
            assert (await vera.well("bookmarks.list"))["bookmarks"] == []

            listed = await vera.well("band_plans.list")
            [mine] = [plan for plan in listed["plans"] if not plan["built_in"]]
            assert (mine["name"], mine["bands"], "entries" in mine) == ("Mine", 2, False)

            await alex.well("settings.change", {"band_plan": plan_id})
            assert (await vera.well("band_plans.list"))["in_use"] == plan_id
            assert (await alex("band_plans.remove", None, plan_id)).code == "still_used"
            nobody = new_id(IdKind.PLAN)
            assert (await alex("settings.change", {"band_plan": nobody})).code == "not_found"
            assert (await alex("settings.change", {"band_plan": "bp_1"})).code == "bad_record"
            await alex.well("settings.change", {"band_plan": ""})
            assert (await vera.well("band_plans.list"))["in_use"] is None
            await alex.well("band_plans.remove", None, plan_id)
            assert (await vera("band_plans.read", None, plan_id)).code == "not_found"

    run(check())


def test_what_can_be_heard_is_changed_only_by_a_person_with_their_password(monkeypatch):
    """Neither with a stolen token nor at a page that somebody has left open."""

    async def check():
        async with platform() as p:
            alex, *_ = await people(p)
            plan_id = (await alex.well("band_plans.create", PLAN))["plan_id"]
            other_id = (await alex.well("band_plans.create", {**PLAN, "name": "B"}))["plan_id"]
            wish = {"name": "x", "role": "administrator", "days": 1}
            token = (await alex.well("tokens.create", wish))["secret"]
            await alex.well("settings.change", {"band_plan": plan_id})
            in_use = await alex.well("band_plans.read", None, plan_id)
            file = {"band_plans": [{**in_use, "region": "All"}], "replace": True}
            powerful = [
                ("settings.change", {"band_plan": other_id}, {}),
                ("band_plans.change", {**PLAN, "region": "All"}, {"plan_id": plan_id}),
                ("catalogue.import", file, {}),
            ]
            harmless = [
                ("settings.change", {"band_plan": plan_id}, {}),
                ("settings.change", {"idle_hours": 5}, {}),
                ("band_plans.change", {**PLAN, "name": "C"}, {"plan_id": other_id}),
                ("catalogue.import", {"band_plans": [{**PLAN, "name": "D"}]}, {}),
                ("catalogue.import", {**file, "replace": False}, {}),
            ]
            now = p.controller.desk.now
            for key, code in (({"token": token}, "not_allowed"), ({}, "password_needed")):
                for name, body, places in powerful:
                    asked = await p.ask(
                        name, body, places=places, **(key or {"cookie": alex.cookie})
                    )
                    if key:
                        assert (asked.status, asked.code) == (403, code), name
                for name, body, places in harmless:
                    done = await p.ask(
                        name, body, places=places, **(key or {"cookie": alex.cookie})
                    )
                    assert done.status == 200, (name, done.data)
                # Later the password was given too long ago.
                monkeypatch.setattr(p.controller.desk, "now", lambda: now() + 360_000_000)
            for name, body, places in powerful:
                asked = await p.ask(name, body, cookie=alex.cookie, places=places)
                assert (asked.status, asked.code) == (403, "password_needed"), name
            # To hear nothing any more needs no more than the role.
            assert (await p.ask("settings.change", {"band_plan": ""}, token=token)).status == 200

    run(check())


def test_a_plan_that_comes_with_the_platform_stays_as_it_is(monkeypatch):
    async def check():
        plan_id = new_id(IdKind.PLAN)
        more = {"v": 1, "plan_id": plan_id, "changed_at": "2026-12-27T00:00:00Z"}
        monkeypatch.setitem(
            catalogue.BUILT_IN, plan_id, msgspec.convert({**PLAN, **more}, BandPlan)
        )
        async with platform() as p:
            alex = Person(p, await p.administrator())
            [found] = [
                plan
                for plan in (await alex.well("band_plans.list"))["plans"]
                if plan["plan_id"] == plan_id
            ]
            assert found["built_in"] is True
            read = await alex.well("band_plans.read", None, plan_id)
            assert of_a_person(read)["name"] == "Mine"
            for name, body in (("band_plans.change", PLAN), ("band_plans.remove", None)):
                refused = await alex(name, body, plan_id)
                assert (refused.status, refused.code) == (409, "built_in")
            file = {"band_plans": [read], "replace": True}
            assert (await alex.well("catalogue.import", file))["band_plans"]["left"] == 1
            await alex.well("settings.change", {"band_plan": plan_id})
            assert (await alex.well("band_plans.list"))["in_use"] == plan_id
            copy = await alex.well("band_plans.create", {**of_a_person(read), "name": "Copy"})
            await alex.well("band_plans.change", PLAN, copy["plan_id"])

    run(check())


async def _filled(person):
    """One of everything, and one that needs another."""
    beacon = await person.well("bookmarks.create", BEACON)
    await person.well("bookmarks.create", STATION)
    await person.well("band_plans.create", PLAN)
    await person.well("scan_profiles.create", AIRBAND)
    body = {"name": "Beacons", "mode": "bookmarks", "bookmarks": [beacon["bookmark_id"]]}
    await person.well("scan_profiles.create", body)


def same(one, other):
    """Whether two files hold the same, whenever it was written."""

    def timeless(file):
        return {
            kind: [{**entry, "changed_at": None} for entry in entries]
            for kind, entries in file.items()
        }

    return timeless(one) == timeless(other)


def test_what_one_platform_gives_another_one_takes_as_it_is():
    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            await _filled(alex)
            file = await alex.everything()
            for replace in (False, True):
                again = await alex.well("catalogue.import", {**file, "replace": replace})
                assert [again[kind] for kind in file] == [
                    {"added": 0, "replaced": 0, "left": there} for there in (2, 1, 2)
                ]
                assert await alex.everything() == file
        async with platform() as p:
            alex = Person(p, await p.administrator())
            first = await alex.well("catalogue.import", file)
            assert [first[kind]["added"] for kind in file] == [2, 1, 2]
            # Ids as well, so what needs what is right there, too.
            assert same(await alex.everything(), file)
            await alex.well("bookmarks.change", STATION, file["bookmarks"][1]["bookmark_id"])
            await alex.well("catalogue.import", file)
            assert not same(await alex.everything(), file)
            taken = await alex.well("catalogue.import", {**file, "replace": True})
            assert taken["bookmarks"] == {"added": 0, "replaced": 1, "left": 1}
            assert same(await alex.everything(), file)

    run(check())


def test_a_file_that_somebody_has_written_by_hand():
    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            await _filled(alex)
            before = await alex.everything()
            louder = {**BEACON, "squelch_dbfs": -40.0}
            file = {
                "bookmarks": [louder, {**BEACON, "mode": "usb"}, {**STATION, "name": "New"}] * 2,
                "band_plans": [{**PLAN, "region": "Elsewhere"}],
                "scan_profiles": [{**AIRBAND, "repeat": False}],
            }
            # Without an id the same name, frequency and mode are the same bookmark.
            taken = await alex.well("catalogue.import", file)
            assert taken["bookmarks"] == {"added": 2, "replaced": 0, "left": 4}
            assert taken["band_plans"]["left"] == taken["scan_profiles"]["left"] == 1
            found = await alex.everything()
            assert found["band_plans"] == before["band_plans"]
            assert len(found["bookmarks"]) == 4

            taken = await alex.well("catalogue.import", {**file, "replace": True})
            assert taken["bookmarks"] == {"added": 0, "replaced": 1, "left": 5}
            now = {one["bookmark_id"]: one for one in (await alex.everything())["bookmarks"]}
            assert now[before["bookmarks"][1]["bookmark_id"]]["squelch_dbfs"] == -40.0
            assert (await alex.everything())["band_plans"][0]["region"] == "Elsewhere"

    run(check())


def test_a_bookmark_renamed_in_a_file_stays_beside_one_with_its_old_name():
    """Its row was copied, one of the two got another name and the other lost its id."""

    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            beacon = await alex.well("bookmarks.create", BEACON)
            old = {**BEACON, "name": "Beacon, old", "bookmark_id": beacon["bookmark_id"]}
            for rows in ([old, BEACON], [BEACON, old]):
                file = {"bookmarks": rows, "replace": True}
                await alex.well("catalogue.import", file)
                found = (await alex.everything())["bookmarks"]
                assert sorted(one["name"] for one in found) == ["Beacon", "Beacon, old"]
                assert found[0]["bookmark_id"] != found[1]["bookmark_id"]
            assert (await alex.well("catalogue.import", file))["bookmarks"]["left"] == 2

    run(check())


def test_what_was_taken_from_a_file_has_changed_now():
    """The file says when it was changed there. Whoever has the old one before them must
    not write over the new one because of that."""

    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            plan = await alex.well("band_plans.create", PLAN)
            seen = plan["changed_at"]
            file = {"band_plans": [{**plan, "entries": [BAND]}], "replace": True}
            await alex.well("catalogue.import", file)
            [now] = (await alex.everything())["band_plans"]
            assert now["changed_at"] > seen
            late = await alex("band_plans.change", PLAN, plan["plan_id"], seen=seen)
            assert (late.status, late.code) == (409, "changed_meanwhile")
            late = await alex("band_plans.remove", None, plan["plan_id"], seen=seen)
            assert late.code == "changed_meanwhile"
            # Also of one that was not there any more.
            await alex.well("band_plans.remove", None, plan["plan_id"], seen=now["changed_at"])
            await alex.well("catalogue.import", {"band_plans": [now]})
            assert (await alex.everything())["band_plans"][0]["changed_at"] > now["changed_at"]
            # A clock can have been wrong. What is made later than now is not believed.
            made = {**BEACON, "created_at": "2099-01-01T00:00:00Z"}
            await alex.well("catalogue.import", {"bookmarks": [made]})
            [one] = (await alex.everything())["bookmarks"]
            assert one["created_at"] == one["changed_at"] < "2099"

    run(check())


@pytest.mark.parametrize(
    ("file", "code", "detail"),
    [
        (
            {"scan_profiles": [{**AIRBAND, "mode": "bookmarks", "ranges": []}]},
            "bad_record",
            "$.scan_profiles[0]`",
        ),
        ({"bookmarks": [{**STATION, "v": 2}]}, "newer_schema", "$.bookmarks[1]`"),
        ({"bookmarks": [{**STATION, "colour": "red"}]}, "bad_record", "$.bookmarks[1]`"),
        (
            {"bookmarks": [{**STATION, "changed_at": "2026-12-27T00:00:00+01:00"}]},
            "bad_record",
            "$.bookmarks[1].changed_at`",
        ),
        (
            {"bookmarks": [{**STATION, "bookmark_id": new_id(IdKind.PLAN)}]},
            "bad_record",
            "$.bookmarks[1].bookmark_id`",
        ),
        ({"bookmarks": [{**STATION, "tags": ["a", "a"]}]}, "bad_record", "$.bookmarks[1]`"),
        (
            {"bookmarks": [{**BEACON, "note": "Not like the first"}]},
            "bad_record",
            "there twice - `$.bookmarks[1]`",
        ),
        (
            {
                "bookmarks": [
                    {**one, "bookmark_id": "b_" + "0" * 26} for one in (STATION, STATION, BEACON)
                ]
            },
            "bad_record",
            "there twice - `$.bookmarks[3]`",
        ),
        (
            {
                "scan_profiles": [
                    {"name": "x", "mode": "bookmarks", "bookmarks": [new_id(IdKind.BOOKMARK)]}
                ]
            },
            "not_found",
            "$.scan_profiles[0]`",
        ),
    ],
)
def test_a_file_is_taken_as_a_whole_or_not_at_all(file, code, detail):
    """And whoever has made it learns where it is wrong."""

    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            whole = {
                **file,
                "bookmarks": [BEACON, *file.get("bookmarks", [])],
                "band_plans": [PLAN],
            }
            refused = await alex("catalogue.import", whole)
            assert refused.code == code
            assert detail in refused.data["error"]["detail"]
            assert not any((await alex.everything()).values())

    run(check())


def test_there_is_room_for_so_many(monkeypatch):
    async def check():
        async with platform() as p:
            alex = Person(p, await p.administrator())
            for name, shelf in (
                ("BOOKMARKS", catalogue.BOOKMARKS),
                ("PLANS", catalogue.PLANS),
                ("PROFILES", catalogue.PROFILES),
            ):
                kind = {"BOOKMARKS": "bookmarks", "PLANS": "band_plans"}.get(name, "scan_profiles")
                body = {"bookmarks": BEACON, "band_plans": PLAN}.get(kind, AIRBAND)
                entries = [{**body, "name": str(n)} for n in range(shelf.most)]
                await alex.well("catalogue.import", {kind: entries})
                assert (await alex(f"{kind}.create", body)).code == "too_many"
                more = await alex("catalogue.import", {kind: [body]})
                assert (more.status, more.code) == (409, "too_many")
                # One of them can still be written anew, or be made to make room.
                other = {"bookmarks": {"note": "x"}, "band_plans": {"region": "x"}}
                other = other.get(kind, {"repeat": False})
                again = {kind: [{**one, **other} for one in entries[:5]], "replace": True}
                assert (await alex.well("catalogue.import", again))[kind]["replaced"] == 5
            assert len((await alex.everything())["bookmarks"]) == 2000

    run(check())


def test_a_long_body_is_read_for_somebody_who_may_send_it_only():
    async def check():
        async with platform() as p:
            alex, olga, vera = await people(p)
            largest = OPERATIONS["catalogue.import"].largest
            full = json.dumps({"bookmarks": [{**BEACON, "note": "x" * 500}] * 2000}).encode()
            assert USUAL_BODY < len(full) < largest
            headers = {"Origin": p.address, "Content-Type": "application/json"}
            mine = {**headers, "Cookie": f"__Host-sdr={alex.cookie}"}
            path = "/catalogue/import"
            taken = await p.raw("POST", path, data=io.BytesIO(full), headers=mine)
            assert taken.status == 200, taken.data
            more = io.BytesIO(full.ljust(largest + 1))
            too_long = await p.raw("POST", path, data=more, headers=mine)
            assert (too_long.status, too_long.code) == (413, "too_large")
            for many in (b'{"x":[' + b"{}," * 600_000 + b"{}]}", b"[" * 600_001):
                refused = await p.raw("POST", path, data=io.BytesIO(many), headers=mine)
                assert (refused.status, refused.code) == (413, "too_large")
            stranger = await p.raw("POST", path, data=io.BytesIO(full), headers=headers)
            assert (stranger.status, stranger.code) == (401, "not_signed_in")
            # A sign-in that is over is forgotten here as everywhere else.
            old = {**headers, "Cookie": f"__Host-sdr={alex.cookie[:-4]}AAAA"}
            stranger = await p.raw("POST", path, data=io.BytesIO(full), headers=old)
            assert (stranger.code, stranger.cookie) == ("not_signed_in", "")
            # Everything else has the usual limit still.
            note = json.dumps(BEACON).encode().ljust(USUAL_BODY + 1)
            assert (await p.raw("POST", "/bookmarks", data=note, headers=mine)).status == 413

            def as_(person):
                return {**headers, "Cookie": f"__Host-sdr={person.cookie}"}

            go_on = asyncio.Event()

            async def slowly():
                yield b"{"
                await go_on.wait()
                yield b"}"

            # Whoever may not send it is told before it has arrived, and it is written down.
            async with asyncio.timeout(5):
                viewer = await p.raw("POST", path, data=slowly(), headers=as_(vera))
            assert (viewer.status, viewer.code) == (403, "not_allowed")
            [line, *_] = (await alex.well("audit.list"))["events"]
            assert (line["action"], line["code"]) == ("catalogue.import", "not_allowed")
            assert line["actor"].startswith("u_")

            # Somebody who sends slowly, or many at once, keeps nobody else waiting.
            slow = [
                asyncio.create_task(p.raw("POST", path, data=slowly(), headers=as_(olga)))
                for _ in range(4)
            ]
            done, [waiting] = await asyncio.wait(slow, timeout=2)
            assert {one.result().code for one in done} == {"too_many_requests"}
            async with asyncio.timeout(5):
                await alex.well("catalogue.import", {"bookmarks": [STATION]})
            go_on.set()
            assert (await waiting).status == 200
            await olga.well("catalogue.import", {})

    run(check())


def test_one_long_body_is_checked_at_a_time(monkeypatch):
    """Each takes much memory while it is, and the container has a limit."""
    at_work, most, lock, check_it = 0, 0, threading.Lock(), service._checked

    def slowly(*given):
        nonlocal at_work, most
        if not given[0].takes_much:
            return check_it(*given)
        with lock:
            at_work += 1
            most = max(most, at_work)
        time.sleep(0.1)
        with lock:
            at_work -= 1
        return check_it(*given)

    monkeypatch.setattr(service, "_checked", slowly)

    async def check():
        async with platform() as p:
            alex = await p.administrator()
            names = [f"person{n}" for n in range(4)]
            people = [Person(p, await p.person(alex, name, "operator")) for name in names]
            await asyncio.gather(*(one.well("catalogue.import", {}) for one in people))
            # The rest of the platform goes on meanwhile.
            assert most == 1

    run(check())
