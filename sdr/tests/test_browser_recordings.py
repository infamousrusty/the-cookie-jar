"""Recordings in a real browser: made at the console and by a scan, played, fetched, deleted."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import re
import wave

import numpy as np
import pytest
from bench import run, until
from playwright.async_api import expect
from sound import tone_in
from test_browser import _browser, started  # noqa: F401  (the fixture)
from test_browser_app import home, menu
from test_browser_scanner import STAYING, _row, scanning
from test_browser_sound import ON_AIR, RANGES, tune
from test_recordings import Recorder, accept, asked, heard
from test_sound import FIRST, PLAN, open_ears

from cookie_jar_sdr.controller.notices import LISTENING, RECORDING

#: How the browser's own player is.
PLAYER = """() => {
  const { currentTime, duration, paused, error } = document.querySelector("audio");
  return [currentTime, duration, paused, error?.message ?? null];
}"""


@contextlib.asynccontextmanager
async def at_the_console(*, accepted=True):
    """Somebody at a radio that works, tuned to the first station."""
    async with started(**ON_AIR) as (p, desk, visit, person):
        await open_ears(p, desk.cookie)
        if accepted:
            await accept(p, desk.cookie)
        await tune(person, "100.2", "nfm")
        yield p, desk, visit, person


async def begin(person, *, longest=None, what=None, at="100.200 MHz"):
    await person.button("Record").click()
    sheet = person.page.get_by_role("dialog", name=f"Record {at}")
    if what:
        await person.field("What").select_option(what)
    if longest:
        await person.field("For at most").select_option(longest)
    await sheet.get_by_role("button", name="Start").click()
    return sheet


def test_from_the_notice_to_the_file():
    async def check():
        async with at_the_console(accepted=False) as (p, desk, visit, person):
            page = person.page
            sheet = await begin(person)
            await expect(sheet.get_by_role("alert")).to_contain_text("It is under Recordings.")
            await sheet.get_by_role("button", name="Cancel").click()

            await page.get_by_role("link", name="Recordings").click()
            await expect(page.get_by_text("There are no recordings. Make one on")).to_be_visible()
            await person.button("Read and accept").click()
            sheet = page.get_by_role("dialog", name=RECORDING.title)
            await expect(sheet).to_contain_text("a recording keeps what people have said")
            await sheet.get_by_role("button", name="I accept this for the platform").click()
            await expect(page.get_by_text("Nothing is recorded before")).to_be_hidden()
            await page.go_back()

            sheet = await begin(person)
            await expect(sheet).to_be_hidden()
            stop = person.button("Stop recording")
            await expect(stop).to_have_attribute("aria-pressed", "true")
            await expect(
                page.get_by_text(re.compile("^Records this channel: [2-9]"))
            ).to_be_visible()
            # Another channel is not recorded, and the page says that this one still is.
            await tune(person, "99.8", "am")
            await expect(person.button("Record")).to_have_attribute("aria-pressed", "false")
            await expect(page.get_by_text("recorded elsewhere in its band")).to_contain_text(
                "100.200"
            )
            await tune(person, "100.2", "nfm")
            await stop.click()
            await expect(person.button("Record")).to_be_visible()

            await page.get_by_role("link", name="Recordings").click()
            row = _row(person, "100.200 MHz, Narrow FM")
            await expect(row).to_contain_text("complete")
            await expect(row).to_contain_text("alex")
            await expect(page.get_by_text("are used.")).to_contain_text("of 1.95 GiB")
            async with page.expect_download() as coming:
                await row.get_by_role("link", name="Download").click()
            download = await coming.value
            assert re.fullmatch(r"[\w.-]+\.wav", download.suggested_filename)
            sound, rate = heard(_read(await download.path()))
            assert tone_in(sound[rate // 2 :], rate, 1_200)[1] > 25

            await row.get_by_role("button", name="Play").click()
            await expect(
                page.get_by_role("heading", name=re.compile("^100.200 MHz"))
            ).to_be_visible()
            await until(lambda: _plays(page))
            # From the middle: the browser asks for that part.
            await page.evaluate("document.querySelector('audio').currentTime = 2")
            await until(lambda: _plays(page, 2.1))

            other = await visit()
            await p.person(desk.cookie, "olga", "operator")
            await other.open("olga", "#/recordings")
            theirs = _row(other, "100.200 MHz, Narrow FM")
            await expect(theirs.get_by_role("button", name="Play")).to_be_visible()
            await expect(theirs.get_by_role("button", name="Delete")).to_have_count(0)

            await row.get_by_role("button", name="Delete").click()
            await row.get_by_role("button", name="Delete it for good").click()
            await expect(page.get_by_text("There are no recordings.")).to_be_visible()
            # Everybody who looks sees that it is gone.
            await expect(other.page.get_by_text("There are no recordings.")).to_be_visible()
            assert not [*p.paths.recordings.iterdir()]

    run(check())


def _read(path):
    return path.read_bytes()


async def _plays(page, beyond=0.3):
    at, length, paused, error = await page.evaluate(PLAYER)
    assert error is None
    return (length > 2 and not paused and at > beyond) or (length and at == length)


def test_samples_go_into_an_archive_that_is_not_played():
    async def check():
        async with at_the_console() as (_p, _desk, _visit, person):
            await begin(person, what="iq", longest="60")
            await person.page.get_by_role("link", name="Recordings").click()
            row = _row(person, "100.200 MHz, samples of 12.5 kHz")
            await expect(row).to_contain_text("records")
            await expect(row.get_by_role("link", name="Download")).to_have_count(0)
            await row.get_by_role("button", name="Stop").click()
            await expect(row).to_contain_text("complete")
            await expect(row.get_by_role("button", name="Play")).to_have_count(0)
            async with person.page.expect_download() as coming:
                await row.get_by_role("link", name="Download").click()
            assert (await coming.value).suggested_filename.endswith(".sigmf")

    run(check())


def test_a_scan_records_what_it_stays_with_and_activity_leads_there():
    async def check():
        async with scanning(**ON_AIR) as s:
            await open_ears(s.p, s.desk.cookie)
            await accept(s.p, s.desk.cookie)
            await s.profile(ranges=RANGES[1:], timing=STAYING)
            person = await s.visit()
            page = person.page
            await person.open("alex", "#/scanner")
            await _row(person, "Band").get_by_role("button", name="Start").click()
            await person.field("Record the sound of the signals that it stays with").check()
            await page.get_by_role("dialog").get_by_role("button", name="Start").click()
            await expect(
                page.get_by_text("recorded where the band is for everyone")
            ).to_be_visible()

            async def grown():
                there = (await s.ask("recordings.list"))["recordings"]
                return there and there[0]["length_s"] > 1

            await until(grown)
            await person.button("Stop").click()
            await expect(page.get_by_text("Stopped by a person.")).to_be_visible()
            await page.get_by_role("link", name="Its signals").first.click()
            await page.get_by_role("link", name="Recording", exact=True).first.click()
            row = _row(person, "Narrow FM")
            await expect(row).to_contain_text("complete")
            await expect(row).to_contain_text("Band")
            await expect(page.get_by_role("link", name="Show all recordings")).to_be_visible()

    run(check())


def test_what_others_do_leaves_a_line_alone():
    async def check():
        async with at_the_console() as (_, _, _, person):
            page = person.page
            await begin(person)
            await asyncio.sleep(1)
            await person.button("Stop recording").click()
            await expect(person.button("Record")).to_be_visible()
            await tune(person, "99.8", "am")
            sheet = await begin(person, at="99.800 MHz")
            await expect(sheet).to_be_hidden()
            await page.get_by_role("link", name="Recordings").click()
            row = _row(person, "100.200 MHz, Narrow FM")
            going = _row(person, "99.800 MHz, AM")
            length = await going.get_by_role("cell").nth(3).inner_text()
            delete = row.get_by_role("button", name="Delete")
            await delete.click()
            # The other one grows meanwhile, and the question stays.
            await expect(going.get_by_role("cell").nth(3)).not_to_have_text(length)
            sure = row.get_by_role("button", name="Delete it for good")
            await expect(sure).to_be_visible()
            # A press elsewhere takes it back, and is not lost because the lines become narrower.
            await going.get_by_role("button", name="Stop").click(delay=100)
            await expect(sure).to_have_count(0)
            await expect(going).to_contain_text("complete")
            await delete.click()
            await sure.click()
            await expect(row).to_have_count(0)
            await expect(going).to_be_visible()

    run(check())


def test_older_ones_stay_when_a_new_one_ends(monkeypatch):
    async def check():
        async with at_the_console() as (p, desk, _, person):
            page = person.page
            recorder = Recorder(p, desk)
            for _ in range(3):
                one = await recorder.begin(asked(FIRST, longest_s=1))
                await recorder.until(one, "complete")

            async def two_at_once(route):
                await route.continue_(url=route.request.url.replace("limit=100", "limit=2"))

            await page.route("**/recordings?limit=100*", two_at_once)
            await page.get_by_role("link", name="Recordings").click()
            lines = page.get_by_role("group", name="Recordings").locator("tbody tr")
            await expect(lines).to_have_count(2)
            await person.button("Show older ones").click()
            await expect(lines).to_have_count(3)
            used = await page.get_by_text("are used.").inner_text()
            one = await recorder.begin(asked(FIRST, longest_s=1))
            await recorder.until(one, "complete")
            await expect(lines).to_have_count(4)
            await expect(lines.first).to_contain_text("complete")
            await expect(page.get_by_text("are used.")).not_to_have_text(used)
            await expect(person.button("Show older ones")).to_be_hidden()

    run(check())


def test_the_limits_and_a_file_that_is_gone():
    async def check():
        async with at_the_console() as (p, desk, visit, person):
            page = person.page
            await page.get_by_role("link", name="Recordings").click()
            await person.button("Change the limits").click()
            days = person.field("Keep them for (days)")
            await expect(days).to_have_value("7")
            await days.fill("400")
            sheet = page.get_by_role("dialog", name="Limits of recordings")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_contain_text("a number from 1 to 365")
            await days.fill("3")
            await person.field("Room for all of them (MB)").fill("500")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            await expect(person.button("Change the limits")).to_be_focused()
            await expect(page.get_by_text("of 500.0 MiB are used.")).to_be_visible()

            viewer = await visit()
            await p.person(desk.cookie, "vera", "viewer")
            await viewer.open("vera", "#/recordings")
            await expect(viewer.page.get_by_text("There are no recordings.")).to_be_visible()
            await expect(viewer.button("Change the limits")).to_have_count(0)
            assert p.controller.recordings.room()[1] == 500 * 1024**2

    run(check())


@pytest.mark.parametrize("width", [320, 768, 1280])
def test_it_fits_on_every_screen(width):
    async def check():
        async with at_the_console() as (p, desk, visit, _):
            for body in (asked(FIRST, longest_s=1), asked(FIRST, longest_s=60)):
                body = {"device_id": desk.places["device_id"], **body}
                assert (await p.ask("recordings.start", body, cookie=desk.cookie)).status == 200
            person = await visit(viewport={"width": width, "height": 800})
            await person.open("alex", "#/recordings")
            await expect(_row(person, "complete")).to_be_visible()
            await _row(person, "complete").get_by_role("button", name="Play").click()
            wide = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            assert await person.page.evaluate(wide) <= 0
            if shots := os.environ.get("SDR_TEST_SHOTS"):
                await person.page.screenshot(path=f"{shots}/recordings-{width}.png", full_page=True)

    run(check())


def test_in_the_app_a_recording_comes_through_home_assistant():
    async def check():
        async with home(**ON_AIR) as (house, visit):
            person = await visit()
            page = person.page
            await page.goto(house.address + "#/radio/receivers")
            ask = _asking(page)
            await ask("POST", "/me/confirmation")
            for notice in (LISTENING, RECORDING):
                await ask("PUT", f"/notices/{notice.name}", {"version": notice.version})
            plan = await ask("POST", "/band-plans", PLAN)
            await ask("PATCH", "/settings", {"band_plan": plan["plan_id"]})
            await page.get_by_role("link", name="Open the console").click()
            await person.button("Start").click()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await tune(person, "100.2", "nfm")
            await begin(person)
            await expect(
                page.get_by_text(re.compile("^Records this channel: [2-9]"))
            ).to_be_visible()
            await person.button("Stop recording").click()
            await menu(person, "Recordings").click()
            row = _row(person, "100.200 MHz, Narrow FM")
            await expect(row).to_contain_text("complete")
            await expect(row).to_contain_text("alex-smith")
            async with page.expect_download() as coming:
                await row.get_by_role("link", name="Download").click()
            data = _read(await (await coming.value).path())
            with wave.open(io.BytesIO(data)) as file:
                assert file.getnframes() * 2 == len(data) - 44
                assert np.frombuffer(file.readframes(4_800), "<i2").any()
            await row.get_by_role("button", name="Play").click()
            await until(lambda: _plays(page))

    run(check())


def _asking(page):
    """The page's own way to the platform."""

    async def ask(method, path, body=None):
        return await page.evaluate(
            "([m, p, b]) => import(new URL('assets/radio/server.js', document.baseURI).href)"
            ".then(({ ask }) => ask(m, p, b ?? undefined))",
            [method, path, body],
        )

    return ask
