"""The scanner, its profiles and the signals that it has heard, in a real browser."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import re

import msgspec
import pytest
from bench import Searching, run, until
from playwright.async_api import expect
from test_browser import _browser, console  # noqa: F401  (the fixture)

from cookie_jar_sdr.contracts import IdKind, SignalEvent, new_id, now

ALWAYS = {"hz": 100_300_000, "dbfs": -30}
COMES_AND_GOES = {"hz": 100_600_000, "dbfs": -35, "on_s": 1.0, "every_s": 3}
BAND = {"low_hz": 100_000_000, "high_hz": 101_500_000}
#: Four tunings.
WIDE = {"low_hz": 100_000_000, "high_hz": 107_000_000}
PASSING = {"resume": "time", "resume_after_s": 0}
STAYING = {"resume": "person", "hold_limit_s": None}


class Desktop:
    """A platform that can scan, with somebody in front of its console."""

    def __init__(self, p, desk, visit):
        self.p, self.desk, self.visit = p, desk, visit

    async def ask(self, name, body=None, **options):
        answered = await self.p.ask(name, body, cookie=self.desk.cookie, **options)
        assert answered.status == 200, answered.data
        return answered.data

    async def profile(self, **fields):
        body = {"name": "Band", "mode": "activity", "ranges": [BAND], "timing": PASSING, **fields}
        return (await self.ask("scan_profiles.create", body))["profile_id"]

    async def scan(self, **fields):
        body = {"profile_id": await self.profile(**fields), "sample_rate_sps": 2_400_000}
        body["device_id"] = self.desk.places["device_id"]
        return (await self.ask("scan_jobs.start", body))["job_id"]

    async def profiles(self):
        return (await self.ask("scan_profiles.list"))["scan_profiles"]

    async def events(self, **query):
        return (await self.ask("events.list", query=query))["events"]

    async def jobs(self):
        return (await self.ask("scan_jobs.list"))["jobs"]


@contextlib.asynccontextmanager
async def scanning(**description):
    # With less noise than this a converter of eight bits makes lines of its own.
    signals = {"signals": [ALWAYS, COMES_AND_GOES], "noise_dbfs": -60}
    description = {**signals, **description}
    async with console(**description) as (p, desk, visit), Searching(p.paths):
        yield Desktop(p, desk, visit)


def _row(person, text):
    return person.page.locator("tbody tr", has_text=text)


def _card(person, title):
    return person.page.locator("section.card", has=person.heading(title))


def _fact(card, name):
    return card.locator("dt", has_text=re.compile(f"^{name}$")).locator("xpath=following::dd[1]")


async def _press(card, name):
    """As somebody does who has no mouse."""
    button = card.get_by_role("button", name=name, exact=True)
    await button.focus()
    await button.press("Enter")


def test_a_ready_made_profile_is_kept_and_scanned_with():
    async def check():
        async with scanning() as s:
            person = await s.visit()
            await person.open("alex", "#/scanner")
            ready = person.page.get_by_role("table", name="Ready-made")
            aircraft = ready.locator("tr", has_text="Aircraft")
            await expect(aircraft.get_by_role("link")).to_have_attribute("href", "#/decoders")
            use = ready.locator("tr", has_text="FM stations").get_by_role("button", name="Use")
            await use.click()
            sheet = person.page.get_by_role("dialog", name="New scan profile")
            await expect(person.field("Name")).to_have_value("FM stations")
            await expect(person.field("From (MHz)")).to_have_value("87.500")
            await person.page.keyboard.press("Escape")
            await expect(use).to_be_focused()
            assert await s.profiles() == []

            await use.click()
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            mine = person.page.get_by_role("table", name="Scan profiles")
            await expect(mine).to_contain_text("87.500 MHz to 108.000 MHz")
            await mine.get_by_role("button", name="Start").click()
            sheet = person.page.get_by_role("dialog", name="Scan: FM stations")
            await sheet.get_by_role("button", name="Start").click()
            card = _card(person, "FM stations")
            await expect(_fact(card, "Hears at once")).to_have_text("2.4 MHz")
            await expect(_fact(card, "Has heard")).to_contain_text("one place at a time")
            await person.page.evaluate("location.hash = '#/receivers'")
            hears = _fact(person.page.locator("section.card"), "Hears")
            await expect(hears).to_have_text(re.compile(r"^\d+\.\d+ MHz to \d+\.\d+ MHz$"))

    run(check())


def test_a_profile_is_made_and_scanned_with():
    async def check():
        async with scanning() as s:
            person = await s.visit()
            await person.open("alex", "#/scanner")
            await expect(
                person.page.get_by_text("Nothing is scanned at the moment.")
            ).to_be_visible()
            await expect(person.page.get_by_text("There are no scan profiles yet.")).to_be_visible()

            await person.button("New profile").click()
            sheet = person.page.get_by_role("dialog", name="New scan profile")
            await expect(person.field("Name")).to_be_focused()
            await person.field("Name").fill("Band")
            save = sheet.get_by_role("button", name="Save")
            await save.click()
            await expect(sheet.get_by_role("alert")).to_contain_text("Range 1: write its ends")
            await person.field("From (MHz)").fill("100")
            await person.field("To (MHz)").fill("101500 kHz")
            await expect(person.field("Step (kHz)")).to_be_hidden()
            await person.page.get_by_text("How long it stays with a signal").click()
            await person.field("The scan goes on").select_option("time")
            await person.field("How long (seconds)").fill("0")
            await save.click()
            await expect(sheet).to_be_hidden()
            await expect(_row(person, "Band")).to_contain_text("100.000 MHz to 101.500 MHz")
            await expect(_row(person, "Band")).to_contain_text("does not stay")
            [made] = await s.profiles()
            assert made["ranges"][0]["bandwidth_hz"] == 12_500
            assert made["timing"]["resume_after_s"] == 0

            await _press(_row(person, "Band"), "Start")
            sheet = person.page.get_by_role("dialog", name="Scan: Band")
            # Nobody has opened this radio yet, so nobody knows its rates.
            await expect(person.field("Sample rate (MS/s)")).to_have_value("2.4")
            await sheet.get_by_role("button", name="Start").click()
            await expect(sheet).to_be_hidden()
            await expect(_row(person, "Band").get_by_role("button", name="Start")).to_be_focused()
            card = _card(person, "Band")
            await expect(card.locator(".pill")).to_have_text("scans")
            await expect(_fact(card, "Now at")).to_have_text("100.750 MHz")
            await expect(_fact(card, "Has heard")).to_have_text("everything, without a break")
            await expect(_fact(card, "One round")).to_contain_text("1 place in 0.")
            await expect(_fact(card, "Signals")).not_to_have_text("0")
            await expect(card.get_by_role("button", name="Go on")).to_be_hidden()

            # A second one finds no radio.
            await _press(_row(person, "Band"), "Start")
            await expect(person.alert.first).to_contain_text("Every radio in service scans already")

            # A pause gives the radio back, and the page goes on where it was.
            await _press(card, "Pause")
            await expect(card.locator(".pill")).to_have_text("paused")
            await expect(card).to_contain_text("Somebody has paused it.")
            await expect(card.get_by_role("button", name="Resume")).to_be_focused()
            await _press(card, "Resume")
            await expect(card.locator(".pill")).to_have_text("scans")

            await _press(card, "Stop")
            await expect(card).to_have_count(0)
            await expect(person.page.get_by_role("group", name="Scan profiles")).to_be_focused()
            earlier = _card(person, "Earlier scans").locator("tbody tr")
            await expect(earlier).to_have_count(1)
            await expect(earlier).to_contain_text("Stopped by a person.")
            [job] = await s.jobs()
            assert job["state"] == "completed"

            # Now it is known what the radio takes, and what was used the last time.
            await _press(_row(person, "Band").first, "Start")
            rate = person.field("Sample rate")
            await expect(rate).to_have_value("2400000")
            await rate.select_option("1024000")
            await person.page.get_by_role("dialog").get_by_role("button", name="Start").click()
            await expect(_fact(card, "One round")).to_contain_text("2 places")
            await expect(_fact(card, "Has heard")).to_contain_text("The radio moves")
            await _press(card, "Stop")
            await expect(earlier).to_have_count(2)
            await _press(_row(person, "Band").first, "Start")
            await expect(rate).to_have_value("1024000")

    run(check())


def test_a_signal_is_skipped_and_locked_out():
    async def check():
        async with scanning(signals=[ALWAYS]) as s:
            job_id = await s.scan(timing=STAYING)
            person = await s.visit()
            await person.open("alex", "#/scanner")
            card = _card(person, "Band")
            await expect(card.locator(".pill")).to_have_text("stays with a signal")
            await expect(_fact(card, "Now at")).to_contain_text("100.3")
            await _press(card, "Go on")
            await expect(card.locator(".pill")).to_have_text("scans")
            # That button is gone, and whoever was at it is at the next one.
            await expect(card.get_by_role("button", name="Pause")).to_be_focused()
            await _press(card, "Stop")
            await expect(card).to_have_count(0)

            await _press(_row(person, "Band").first, "Start")
            await person.page.get_by_role("dialog").get_by_role("button", name="Start").click()
            await expect(card.locator(".pill")).to_have_text("stays with a signal")
            await _press(card, "Lock it out")
            await expect(card.get_by_role("status")).to_contain_text(
                "Not looked at any more in this"
            )
            await expect(card.locator(".pill")).to_have_text("scans")
            [profile] = await s.profiles()
            assert profile["lockouts"] == []
            await card.get_by_role("button", name="Put it into the profile too").click()
            await expect(card.get_by_role("status")).to_have_text("It is in the profile now.")
            [profile] = await s.profiles()
            [lockout] = profile["lockouts"]
            assert lockout["low_hz"] < ALWAYS["hz"] < lockout["high_hz"]
            assert lockout["high_hz"] - lockout["low_hz"] < 50_000
            event = next(e for e in await s.events() if e["job_id"] != job_id)
            assert lockout["high_hz"] - lockout["low_hz"] >= event["bandwidth_hz"]

            # A scan that somebody else ends meanwhile.
            await s.ask("scan_jobs.control", {"action": "pause"}, places=await _job(s))
            await expect(card.locator(".pill")).to_have_text("paused")

    run(check())


async def _job(s):
    [job] = [one for one in await s.jobs() if one["ended_at"] is None]
    return {"job_id": job["job_id"]}


def test_a_profile_with_everything_in_it():
    async def check():
        async with scanning() as s:
            for name, hertz in (
                ("Tower", 118_100_000),
                ("Ground", 121_900_000),
                ("Other", 7_000_000),
            ):
                mark = {"name": name, "frequency_hz": hertz, "bandwidth_hz": 8330, "mode": "am"}
                await s.ask("bookmarks.create", mark)
            person = await s.visit()
            await person.open("alex", "#/scanner")
            await person.button("New profile").click()
            sheet = person.page.get_by_role("dialog")
            save = sheet.get_by_role("button", name="Save")
            await person.field("Name").fill("Airband")
            # Only a range that is walked through has steps, also one that was added later.
            await _press(sheet, "Add a range")
            second = sheet.get_by_role("group", name="Range 2")
            await expect(second.get_by_label("From (MHz)")).to_be_focused()
            await expect(second.get_by_label("Step (kHz)")).to_be_hidden()
            await _press(second, "Remove")
            mode = person.field("What it goes through")
            await mode.select_option("range")
            await person.field("Step (kHz)").fill("25")
            await sheet.get_by_label("Mode").select_option("am")
            await expect(person.field("Width of a signal (kHz)")).to_have_value("9")
            await person.field("From (MHz)").fill("118")
            await person.field("To (MHz)").fill("137")
            # A second one is added, and has a step too. Then it is taken away.
            await _press(sheet, "Add a range")
            second = sheet.get_by_role("group", name="Range 2")
            await expect(second.get_by_label("From (MHz)")).to_be_focused()
            await expect(second.get_by_label("Step (kHz)")).to_be_visible()
            await _press(second, "Remove")
            await expect(second).to_have_count(0)
            await expect(person.field("From (MHz)")).to_be_focused()

            await sheet.get_by_text("Priority channels and lockouts").click()
            await _press(sheet, "Add a priority channel")
            await sheet.get_by_label("Bookmark", exact=True).select_option(
                label="Tower, 118.100 MHz"
            )
            await person.field("Never look at").fill("121.5\n118 to 118.05")
            await sheet.get_by_text("What counts as a signal").click()
            await person.field("A signal is").select_option("fixed")
            await expect(person.field("At least so far above the noise (dB)")).to_be_hidden()
            await save.click()
            await expect(sheet.get_by_role("alert")).to_contain_text("The fixed level must be")
            await person.field("At least this level (dBFS)").fill("-60")
            await save.click()
            await expect(sheet).to_be_hidden()
            [one] = await s.profiles()
            assert one["ranges"] == [
                {
                    "low_hz": 118_000_000,
                    "high_hz": 137_000_000,
                    "step_hz": 25_000,
                    "mode": "am",
                    "bandwidth_hz": 9000,
                }
            ]
            assert [p["every_s"] for p in one["priority"]] == [5]
            assert len(one["lockouts"]) == 2
            assert one["detection"]["fixed_dbfs"] == -60
            await expect(_row(person, "Airband")).to_contain_text(
                "in 761 channels, 1 priority channel"
            )

            # The same with bookmarks. Somebody else changes it at the same time.
            await _press(_row(person, "Airband"), "Edit")
            sheet = person.page.get_by_role("dialog", name="Edit the scan profile")
            await expect(person.field("Never look at")).to_have_value("121.500\n118.000 to 118.050")
            await mode.select_option("bookmarks")
            await person.field("Find a bookmark").fill("am 1")
            await sheet.get_by_role("button", name="Tick all that are found", exact=True).click()
            await person.field("Find a bookmark").fill("other")
            await expect(sheet.get_by_text("2 ticked.")).to_be_visible()
            await sheet.get_by_label("Other, 7.000 MHz").check()
            await person.field("Find a bookmark").fill("ground")
            await sheet.get_by_label("Ground, 121.900 MHz").uncheck()
            theirs = {key: one[key] for key in ("name", "mode", "ranges")}
            places = {"profile_id": one["profile_id"]}
            await s.ask("scan_profiles.change", {**theirs, "name": "Theirs"}, places=places)
            save = sheet.get_by_role("button", name="Save")
            await save.click()
            await expect(sheet.get_by_role("alert")).to_contain_text("Save again to put yours")
            await save.click()
            await expect(sheet).to_be_hidden()
            await expect(_row(person, "Airband")).to_contain_text("2 bookmarks, 1 priority channel")
            await expect(_row(person, "Airband").get_by_role("button", name="Edit")).to_be_focused()

            await _press(_row(person, "Airband"), "Copy")
            sheet = person.page.get_by_role("dialog", name="New scan profile")
            await expect(person.field("Name")).to_have_value("Airband (copy)")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            assert sorted(p["name"] for p in await s.profiles()) == ["Airband", "Airband (copy)"]
            copy = _row(person, "Airband (copy)")
            await copy.get_by_role("button", name="Remove").click()
            await copy.get_by_role("button", name="Remove it").click()
            await expect(copy).to_have_count(0)

    run(check())


def test_signals_are_listed_as_they_come():
    async def check():
        async with scanning() as s:
            person = await s.visit()
            await person.open("alex", "#/activity")
            await expect(person.page.get_by_text("Nothing was heard. A scan notes")).to_be_visible()
            job_id = await s.scan()
            rows = person.page.locator("tbody tr")
            always = _row(person, "100.300 MHz")
            await expect(always).to_have_count(1)
            await expect(always).to_contain_text("goes on, and began earlier")
            await expect(always).to_contain_text("(simulated)")
            await expect(always).to_contain_text("Band")
            begun = _row(person, "100.600 MHz")
            await expect(begun.nth(1)).to_be_visible()
            await until(lambda: _over(s, 2))
            await expect(begun.last).not_to_contain_text("goes on")

            # Whoever is at a button stays there while new signals come in above it.
            mark = always.get_by_role("button", name="Bookmark")
            await mark.focus()
            count = await rows.count()
            await expect(rows.nth(count)).to_be_visible()
            await expect(mark).to_be_focused()
            await mark.press("Enter")
            sheet = person.page.get_by_role("dialog", name="New bookmark")
            await expect(sheet.get_by_label("Frequency (MHz)")).to_have_value(
                re.compile(r"^100\.(3|29)")
            )
            await sheet.get_by_label("Name").fill("Always")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            [saved] = (await s.ask("bookmarks.list"))["bookmarks"]
            assert saved["note"].startswith("Heard on ")
            assert abs(saved["frequency_hz"] - ALWAYS["hz"]) < 500
            await expect(mark).to_be_focused()

            # Only some of them.
            await person.field("From (MHz)").fill("100.5")
            await person.field("From (MHz)").press("Tab")
            await expect(always).to_have_count(0)
            await expect(begun.first).to_be_visible()
            await person.field("To (MHz)").fill("much")
            await person.field("To (MHz)").press("Tab")
            await expect(person.alert.first).to_contain_text("That is no frequency.")
            await person.field("To (MHz)").fill("100.55")
            await person.field("To (MHz)").press("Tab")
            none = person.page.get_by_text("Nothing was heard. Ask for more above.")
            await expect(none).to_be_visible()
            # Those that come now are elsewhere.
            count = len(await s.events())
            await until(lambda: _more(s, count + 1))
            await asyncio.sleep(0.5)
            await expect(none).to_be_visible()
            await expect(rows).to_have_count(0)
            await person.field("From (MHz)").fill("")
            await person.field("From (MHz)").press("Tab")
            await expect(rows).to_have_count(1)
            await expect(person.alert.first).to_have_text("")

            # The signals of one scan have an address of their own.
            await person.page.evaluate("id => { location.hash = '#/activity/' + id; }", job_id)
            await expect(person.field("Scan")).to_have_value(job_id)
            await expect(always).to_have_count(1)
            await s.ask("scan_jobs.control", {"action": "stop"}, places={"job_id": job_id})
            await expect(always).to_contain_text("longer than")
            await expect(always).not_to_contain_text("goes on")

            # One of them, at the radio.
            await always.get_by_role("link", name="Tune").click()
            await expect(person.field("Frequency (MHz)")).to_have_value(re.compile(r"^100\.(3|29)"))

    run(check())


async def _more(s, count):
    return len(await s.events()) > count


async def _over(s, count):
    return len([e for e in await s.events() if e["ended_at"]]) >= count


def _events(s, job_id, count):
    began = now()
    for n in range(count):
        moment = began - dt.timedelta(seconds=count - n)
        yield SignalEvent(
            event_id=new_id(IdKind.EVENT),
            device_id=s.desk.places["device_id"],
            job_id=job_id,
            started_at=moment,
            last_heard_at=moment,
            ended_at=moment,
            heard_s=0,
            frequency_hz=100_000_000 + n,
            bandwidth_hz=1,
            peak_dbfs=-30,
            mean_dbfs=-30,
            noise_dbfs=-60,
        )


def test_many_signals_are_read_page_by_page():
    async def check():
        async with scanning(signals=[]) as s:
            job_id = await s.scan()
            for event in _events(s, job_id, 230):
                s.p.controller.signals.add(event)
            await until(lambda: _over(s, 100))
            await s.p.person(s.desk.cookie, "vera", "viewer")
            person = await s.visit()
            await person.open("vera", "#/activity")
            rows = person.page.locator("tbody tr")
            await expect(rows).to_have_count(100)
            older = person.button("Show older ones")
            await older.focus()
            await older.press("Enter")
            await expect(rows).to_have_count(200)
            await expect(older).to_be_focused()
            await older.press("Enter")
            await expect(rows).to_have_count(230)
            await expect(older).to_be_hidden()
            assert await person.page.evaluate("document.activeElement !== document.body")
            # A viewer looks, and changes nothing.
            await expect(person.button("Bookmark")).to_have_count(0)
            await person.page.get_by_role("link", name="Scanner").click()
            card = _card(person, "Band")
            await expect(card.locator(".pill")).to_have_text("scans")
            for name in ("Pause", "Stop", "Start", "Edit", "Remove", "New profile"):
                await expect(person.button(name)).to_have_count(0)
            await card.get_by_role("link", name="Its signals").click()
            await expect(person.field("Scan")).to_have_value(job_id)

    run(check())


class Held:
    """Answers that are under way for as long as the test wants, or the first of them."""

    def __init__(self, page, part, most=1_000):
        self.page, self.part, self.most = page, part, most
        self.asked, self.go = 0, asyncio.Event()

    async def __aenter__(self):
        await self.page.route(self.part, self._later)
        return self

    async def __aexit__(self, *_):
        self.go.set()
        await self.page.unroute_all(behavior="ignoreErrors")

    async def _later(self, route):
        # What the platform says is from now, and it arrives later.
        answer = await route.fetch()
        self.asked += 1
        if self.asked <= self.most:
            await self.go.wait()
        await route.fulfill(response=answer)


def test_what_comes_while_older_signals_are_read_is_not_lost():
    async def check():
        async with scanning(signals=[]) as s:
            job_id = await s.scan()
            known = list(_events(s, job_id, 230))
            tell = s.p.controller.signals.add
            for event in known:
                tell(event)
            await until(lambda: _over(s, 100))
            person = await s.visit()
            await person.open("alex", "#/scanner")
            rows = person.page.locator("tbody tr")
            older = person.button("Show older ones")

            def louder(event):
                tell(msgspec.structs.replace(event, peak_dbfs=-1))

            async with Held(person.page, re.compile("/events[?]")) as held:
                await person.page.evaluate("location.hash = '#/activity'")
                await until(lambda: held.asked == 1)
                # One that is not on the first page, one that is, and a new one.
                fresh = next(_events(s, job_id, 1))
                louder(known[0])
                louder(known[229])
                tell(fresh)
                await asyncio.sleep(1)
            await expect(rows).to_have_count(101)
            await expect(rows.nth(1)).to_contain_text("1.0 dBFS")
            async with Held(person.page, re.compile("/events[?]")) as held:
                await older.click()
                await until(lambda: held.asked == 1)
                louder(known[125])
                await asyncio.sleep(1)
            await expect(rows).to_have_count(201)
            await expect(rows.nth(1 + 229 - 125)).to_contain_text("1.0 dBFS")
            await older.click()
            await expect(rows).to_have_count(231)
            await expect(older).to_be_hidden()

    run(check())


def test_a_page_that_misses_signals_does_not_ask_for_them_all_the_time():
    async def check():
        async with scanning(signals=[]) as s:
            job_id = await s.scan()
            person = await s.visit()
            await person.open("alex", "#/activity")
            await expect(person.page.get_by_text("Nothing was heard.")).to_be_visible()
            asked = []
            person.page.on("request", lambda r: asked.append(r) if "/events?" in r.url else None)
            for _ in range(20):
                for event in _events(s, job_id, 250):
                    s.p.controller.signals.add(event)
                await asyncio.sleep(0.15)
            # The last one is there in the end.
            await until(lambda: _over(s, 100))
            newest = (await s.events())[0]["frequency_hz"]
            assert newest == 100_000_249
            rows = person.page.locator("tbody tr")
            await expect(rows.first).to_contain_text("100.000249 MHz")
            await asyncio.sleep(2)
            assert 1 <= len(asked) <= 8

    run(check())


def test_the_page_says_that_it_reads_only_as_long_as_it_does():
    async def check():
        async with scanning(signals=[]) as s:
            person = await s.visit()
            await person.open("alex", "#/activity")
            nothing = person.page.get_by_text("Nothing was heard.")
            await expect(nothing).to_be_visible()
            async with Held(person.page, re.compile("/events[?]"), most=1) as held:
                await person.field("Heard in").select_option(label="The last day")
                await until(lambda: held.asked == 1)
                # A second question is answered before the first.
                await person.field("Heard in").select_option(label="The last week")
                await expect(person.page.get_by_text("Reading…")).to_be_visible()
            await expect(nothing).to_be_visible()

            # No answer is not the same as an empty one.
            await person.page.route("**/events?*", lambda route: route.abort())
            await person.field("Heard in").select_option(label="The last hour")
            await expect(person.alert).to_have_text("The platform does not answer.")
            await expect(nothing).to_have_count(0)
            await expect(person.page.get_by_text("Reading…")).to_have_count(0)

    run(check())


def test_a_choice_of_scans_outlasts_the_list_that_comes_meanwhile():
    async def check():
        async with scanning(signals=[]) as s:
            job_id = await s.scan()
            person = await s.visit()
            await person.open("alex", "#/activity")
            choice = person.field("Scan")
            await expect(choice.locator("option")).to_have_count(2)
            async with Held(person.page, re.compile("/scan-jobs[?]")) as held:
                # A scan that the page does not know yet, so it asks for the list again.
                s.p.controller.signals.add(next(_events(s, new_id(IdKind.JOB), 1)))
                await until(lambda: held.asked == 1)
                await choice.select_option(job_id)
            await expect(choice.locator("option")).to_have_count(3)
            await expect(choice).to_have_value(job_id)

    run(check())


def test_signals_from_before_midnight_get_a_date():
    async def check():
        async with scanning(signals=[]) as s:
            job_id = await s.scan()
            s.p.controller.signals.add(next(_events(s, job_id, 1)))
            person = await s.visit()
            noon = now().replace(hour=12)
            await person.page.clock.install(time=noon)
            await person.open("alex", "#/activity")
            began = person.page.locator("tbody tr td").first
            moment = next(iter(await s.events()))["started_at"]
            here = await person.page.evaluate("text => new Date(text).toLocaleTimeString()", moment)
            await expect(began).to_have_text(re.compile(r"^\d[\d:]+( [AP]M)?$"))
            assert here
            # The page looks at the clock by itself, and not only when something is new.
            await person.page.context.set_offline(True)
            await person.page.clock.fast_forward("24:00:00")
            await expect(began).to_have_text(re.compile(r"^.*[A-Z][a-z]{2}.*, \d"))

    run(check())


def test_an_older_answer_does_not_undo_a_newer_one():
    async def check():
        async with scanning(signals=[]) as s:
            for name in ("First", "Second"):
                await s.profile(name=name)
            person = await s.visit()
            await person.open("alex", "#/scanner")

            async def remove(name):
                await _press(_row(person, name), "Remove")
                await _press(_row(person, name), "Remove it")

            await expect(_row(person, "First")).to_have_count(1)
            async with Held(person.page, re.compile("/scan-profiles$"), most=1) as held:
                await remove("First")
                await until(lambda: held.asked == 1)
                await remove("Second")
                await expect(person.page.get_by_text("There are no scan profiles")).to_be_visible()
            await asyncio.sleep(0.5)
            await expect(person.page.get_by_text("There are no scan profiles")).to_be_visible()

    run(check())


def test_a_signal_that_was_heard_can_be_gone_to_at_the_console():
    """Also while a scan has the radio elsewhere."""

    async def check():
        async with scanning() as s:
            await s.scan()
            person = await s.visit()
            device_id = s.desk.places["device_id"]
            await person.open("alex", "#/console/" + device_id + "/145500000")
            await expect(person.alert).to_contain_text("a scan uses it")
            await expect(person.field("Frequency (MHz)")).to_have_value("145.500")
            await person.button("Start").click()
            await expect(person.button("Stop")).to_be_visible()

            async def there():
                session = (await s.desk.look())["session"]
                return session and abs(session["configuration"]["centre_hz"] - 145_500_000) < 1e6

            await until(there)
            await expect(person.field("Frequency (MHz)")).to_have_value("145.500")

    run(check())


def test_a_person_comes_before_a_scan_at_the_console():
    async def check():
        async with scanning() as s:
            await s.scan(ranges=[WIDE])
            person = await s.visit()
            await person.open("alex", "#/console/" + s.desk.places["device_id"])
            await expect(person.page.locator(".live-head")).to_contain_text("Scan: Band")
            # It is only looked at, and a frequency elsewhere says why nothing moves.
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await person.field("Frequency (MHz)").fill("145.5")
            await person.field("Frequency (MHz)").press("Enter")
            await expect(person.alert).to_contain_text("a scan uses it")
            await person.button("Start").click()
            await expect(person.button("Stop")).to_be_visible()

            async def waits():
                [job] = await s.jobs()
                return job["reason"] == "taken_by_person"

            await until(waits)
            await person.page.get_by_role("link", name="Scanner").click()
            card = _card(person, "Band")
            await expect(card.locator(".pill")).to_have_text("waits")
            await expect(card).to_contain_text("A person has the radio.")

    run(check())


@pytest.mark.parametrize("width", [320, 390, 768, 1280, 1920])
def test_the_pages_fit_every_screen(width):
    async def check():
        async with scanning() as s:
            await s.scan(name="A profile with a name as long as somebody may well give it")
            await until(lambda: _over(s, 1))
            person = await s.visit(viewport={"width": width, "height": 800})
            await person.open("alex", "#/scanner")

            async def fits():
                over = await person.page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                )
                assert over <= 0, over

            await expect(person.page.locator(".receiver .pill")).to_have_text("scans")
            await fits()
            await person.button("New profile").click()
            for part in await person.page.locator("dialog details > summary").all():
                await part.click()
            await fits()
            sheet = person.page.get_by_role("dialog")
            assert await sheet.evaluate("el => el.scrollWidth <= el.clientWidth")
            await sheet.get_by_role("button", name="Cancel").click()
            await person.page.evaluate("location.hash = '#/activity'")
            await expect(person.page.locator("tbody tr").first).to_be_visible()
            await fits()

    run(check())
