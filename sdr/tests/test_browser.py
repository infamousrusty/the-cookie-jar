"""The console in a real browser, in front of the real platform with simulated radios.

The browser is Chromium or Chrome, named by ``SDR_BROWSER`` or found by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil

import pytest
from bench import CONSOLE, PASSWORD, Machine, platform, run, until
from desk import Desk
from playwright.async_api import async_playwright, expect

from cookie_jar_sdr.api.console import Console
from cookie_jar_sdr.link.joining import from_text

BROWSER = os.environ.get("SDR_BROWSER") or next(
    filter(None, map(shutil.which, ("google-chrome", "chromium", "chrome"))), None
)
SIGNALS = [
    {"hz": 100_100_000, "dbfs": -40},
    {"hz": 100_400_000, "dbfs": -60},
    {"hz": 145_500_000, "dbfs": -50},
]
#: Levels are written with a real one.
MINUS = "\N{MINUS SIGN}"
SIZE = {"width": 1280, "height": 900}
# Other tests go on beside this one, each with a platform and a browser of its own.
expect.set_options(timeout=20_000)

#: How bright each column of the newest lines of the waterfall is, from the left.
COLUMNS = """() => {
  const canvas = document.querySelector(".live-waterfall");
  const line = new OffscreenCanvas(canvas.width, 1);
  const copy = line.getContext("2d", { willReadFrequently: true });
  copy.drawImage(canvas, 0, -2);
  const { data } = copy.getImageData(0, 0, canvas.width, 1);
  const bright = (x) => data[4 * x] + data[4 * x + 1] + data[4 * x + 2];
  return Array.from({ length: canvas.width }, (_, x) => bright(x));
}"""


@pytest.fixture(autouse=True)
def _browser():
    if BROWSER is None:
        # GitHub's runners have Chrome, and there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "no browser: not tested"
        pytest.skip("there is no browser; SDR_BROWSER can name one")


class Person:
    """Somebody in front of a browser."""

    def __init__(self, page, address):
        self.page, self.address = page, address
        #: What the browser complains about: a fault, or something that its rules stopped.
        self.complaints = []
        page.on("pageerror", lambda error: self.complaints.append(str(error)))
        page.on("console", self._console)

    def _console(self, message):
        # That a request was refused is said by the page itself.
        if message.type in ("error", "warning") and "Failed to load resource" not in message.text:
            self.complaints.append(message.text)

    def button(self, name, **more):
        return self.page.get_by_role("button", name=name, exact=True, **more)

    def field(self, name):
        return self.page.get_by_label(name, exact=True)

    def heading(self, name):
        return self.page.get_by_role("heading", name=name, exact=True)

    @property
    def alert(self):
        return self.page.get_by_role("alert")

    @property
    def news(self):
        """What a screen reader says of its own accord."""
        return self.page.locator("#view .sr-only[role=status]")

    @property
    def overlay(self):
        return self.page.locator(".live-overlay")

    def reading(self, name):
        return self.page.locator(".stat", has_text=name).locator(".stat-value")

    async def sign_in(self, name, password=PASSWORD):
        await self.field("Name").fill(name)
        await self.field("Password").fill(password)
        await self.button("Sign in").click()

    async def open(self, name, place=""):
        """Sign in, and go to a place."""
        await self.page.goto(self.address + "/" + place)
        await self.sign_in(name)
        await expect(self.page.locator("#line")).to_have_text("Connected")

    async def tuned_to(self, megahertz):
        await expect(self.field("Frequency (MHz)")).to_have_value(megahertz)

    async def spot(self, share, canvas=".live-spectrum"):
        """A place on the picture, from its left edge (0) to its right (1)."""
        await self.page.evaluate("scrollTo(0, 0)")
        box = await self.page.locator(canvas).bounding_box()
        return box["x"] + box["width"] * share, box["y"] + box["height"] / 2

    async def click(self, share, canvas=".live-spectrum"):
        await self.page.mouse.click(*await self.spot(share, canvas))

    async def signal(self):
        """Where the strongest signal is in the waterfall, from 0 to 1. The channel is
        elsewhere, or its edges would be brighter."""
        await self.page.wait_for_timeout(400)
        columns = await self.page.evaluate(COLUMNS)
        return columns.index(max(columns)) / len(columns)


@contextlib.asynccontextmanager
async def browser():
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch(executable_path=BROWSER)
        try:
            yield chromium
        finally:
            await chromium.close()


@contextlib.asynccontextmanager
async def console(board=None, **description):
    """A platform with one radio in service, and people in front of it. ``visit`` gives
    one more, and at the end nothing may have gone wrong in any of their browsers. The
    radio is a simulated one, or this ESP32 board."""
    visitors = []
    async with platform(console=Console(CONSOLE)) as p, _machine(p, board) as machine:
        admin = await p.administrator()
        if board is None:
            machine.plug(**{"signals": SIGNALS, "noise_dbfs": -70, **description})
        radio = (await until(lambda: _radios(p, admin)))[0]
        desk = Desk(p, admin, radio["device"]["device_id"])
        desk.machine = machine
        await desk.ask("devices.change", {"enabled": True})
        async with browser() as chromium:

            async def visit(**options):
                context = await chromium.new_context(**{"viewport": SIZE, **options})
                visitors.append(Person(await context.new_page(), p.address))
                return visitors[-1]

            yield p, desk, visit
            assert [one.complaints for one in visitors] == [[] for _ in visitors]


def _machine(p, board):
    machine = Machine(p.paths)
    if board is not None:
        board.beside(machine)
    return machine


async def _radios(p, cookie):
    return (await p.ask("devices.list", cookie=cookie)).data["radios"]


@contextlib.asynccontextmanager
async def started(**description):
    """The same, with the first person at the console of the radio, which runs."""
    async with console(**description) as (p, desk, visit):
        person = await visit()
        await person.open("alex", "#/console/" + desk.places["device_id"])
        await person.button("Start").click()
        await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
        yield p, desk, visit, person


async def configuration(desk):
    return (await desk.session())["configuration"]


def test_signing_in_and_out():
    async def check():
        async with console() as (p, desk, visit):
            person = await visit()
            await person.page.goto(p.address)
            await expect(person.field("Name")).to_be_focused()
            await person.sign_in("alex", "wrong")
            await expect(person.page.get_by_role("alert")).to_have_text(
                "The name or the password is wrong."
            )
            await person.sign_in("alex")
            await expect(person.heading("Receivers")).to_be_visible()
            await expect(person.page.locator("#line")).to_have_text("Connected")

            # Another tab, and a new load, need no password.
            second = await person.page.context.new_page()
            await second.goto(p.address)
            await expect(second.get_by_role("heading", name="Receivers")).to_be_visible()

            await person.page.get_by_role("link", name="My account").click()
            await person.field("Present password").fill(PASSWORD)
            await person.field("New password, 15 characters or more").fill(PASSWORD + "!")
            await person.field("New password again").fill(PASSWORD)
            await person.button("Change the password").click()
            alert = person.page.get_by_role("alert")
            await expect(alert).to_have_text("The two new passwords are not the same.")
            await person.field("New password again").fill(PASSWORD + "!")
            await person.button("Change the password").click()
            await expect(person.page.get_by_text("Changed. Your other")).to_be_visible()
            assert (await desk.look()).get("error")  # the other sign-ins have ended

            await person.button("Sign out").click()
            await expect(person.field("Name")).to_be_visible()
            # The other tab hears of it from the platform, and shows nothing any more.
            await expect(second.get_by_label("Name", exact=True)).to_be_visible()
            assert await person.page.locator(".nav-link").count() == 0

    run(check())


def test_a_browser_that_keeps_no_cookie_is_told_so():
    async def check():
        async with console() as (p, _desk, visit):
            person = await visit()

            async def without_cookie(route):
                answer = await route.fetch()
                await person.page.context.clear_cookies()
                headers = {k: v for k, v in answer.headers.items() if k != "set-cookie"}
                await route.fulfill(response=answer, headers=headers)

            await person.page.route("**/api/v1/login", without_cookie)
            await person.page.goto(p.address)
            await person.sign_in("alex")
            await expect(person.page.get_by_role("alert")).to_contain_text(
                "This browser did not keep the sign-in."
            )

    run(check())


@contextlib.asynccontextmanager
async def late(page, delay_s):
    """What the stream says comes later than the answer to a request that was made after it.
    What is still under way at the end is not sent any more."""
    is_over = False

    def connect(ours):
        theirs = ours.connect_to_server()

        def arrive(message):
            if not is_over:
                ours.send(message)

        loop = asyncio.get_running_loop()
        theirs.on_message(lambda message: loop.call_later(delay_s, arrive, message))

    await page.route_web_socket(re.compile("/stream$"), connect)
    try:
        yield
    finally:
        is_over = True


@pytest.mark.parametrize("delay_s", [0, 0.7])
def test_a_first_start_that_is_refused_is_made_with_what_the_radio_takes(delay_s):
    async def check():
        async with console() as (_, desk, visit), contextlib.AsyncExitStack() as more:
            person = await visit()
            if delay_s:
                await more.enter_async_context(late(person.page, delay_s))
            await person.open("alex", "#/console/" + desk.places["device_id"])
            frequency = person.field("Frequency (MHz)")
            await frequency.fill("2400")
            await frequency.press("Enter")
            await person.button("Start").click()
            # It says what it takes when it refuses, and is tuned as near as it gets.
            await expect(person.reading("Processor")).to_contain_text("of a core")
            assert (await configuration(desk))["centre_hz"] == 1_766_000_000
            await expect(person.page.get_by_role("alert")).to_have_text(
                "This radio does not receive 2400.000 MHz."
            )
            await expect(person.reading("Level in the channel")).to_have_text("\N{EM DASH}")
            await expect(person.page.locator("tbody tr").first).to_be_hidden()

    run(check())


def test_a_click_a_number_and_a_step_tune():
    async def check():
        async with started() as (_, desk, _visit, person):
            before = await configuration(desk)
            assert before["centre_hz"] == 100_000_000
            await expect(person.page.locator("tbody tr").first).to_contain_text("100.100 MHz")

            # Within the band only the channel moves. A click near a signal finds it.
            await person.click(0.5 + (100_100_000 - 100_000_000 + 9_000) / 2_048_000)
            await person.tuned_to("100.100")
            await expect(person.reading("Level in the channel")).to_contain_text(MINUS + "20.")
            assert await configuration(desk) == before
            await person.click(0.25)
            await person.tuned_to("99.4875")
            await expect(person.reading("Above the noise")).to_have_text(re.compile("^[01]"))

            # Beyond it the radio is tuned, a quarter of its band beside the channel.
            frequency = person.field("Frequency (MHz)")
            await frequency.fill("145500 kHz")
            await frequency.press("Enter")
            await person.tuned_to("145.500")

            async def moved():
                return (await configuration(desk))["centre_hz"] == 145_500_000 - 512_000

            await until(moved)
            await expect(person.reading("Level in the channel")).to_contain_text(MINUS + "30.")
            await person.button("One step up").click()
            await person.tuned_to("145.5125")
            await frequency.press("ArrowDown")
            await frequency.press("ArrowDown")
            await person.tuned_to("145.4875")
            await person.field("Step").select_option("100000")
            await person.button("One step up").click()
            await person.tuned_to("145.500")

            # Neither nonsense nor what the radio does not take changes anything.
            alert = person.page.get_by_role("alert")
            for text, answer in {
                "abc": "That is no frequency.",
                "9 GHz": "This radio does not receive 9000.000 MHz.",
            }.items():
                await frequency.fill(text)
                await frequency.press("Enter")
                await expect(alert).to_contain_text(answer)
                await frequency.press("Escape")
                await person.tuned_to("145.500")
            assert await moved()

    run(check())


def test_the_picture_shows_what_is_where():
    async def check():
        async with started() as (_, _desk, _visit, person):
            await person.click(0.1)
            assert abs(await person.signal() - (0.5 + 100 / 2048)) < 0.004
            # A wheel turned over the signal leaves it under the pointer.
            await person.page.mouse.move(*await person.spot(0.5 + 100 / 2048, ".live-waterfall"))
            await person.page.mouse.wheel(0, -480)
            await person.page.wait_for_timeout(1000)
            assert abs(await person.signal() - (0.5 + 100 / 2048)) < 0.01
            await expect(person.field("Points")).to_have_value("0")
            await person.button("Whole band").click()
            await person.click(0.75)
            await person.button("Zoom in").click()
            await person.page.wait_for_timeout(1000)
            # 512 kHz above the middle stays in its place, and everything is twice as far from it.
            assert abs(await person.signal() - (0.75 - 2 * 412 / 2048)) < 0.01
            # Dragged by a quarter to the right, lower frequencies come into view.
            x, y = await person.spot(0.5)
            await person.page.mouse.move(x, y)
            await person.page.mouse.down()
            quarter = (await person.spot(0.75))[0] - x
            await person.page.mouse.move(x + quarter, y, steps=4)
            await person.page.mouse.up()
            assert abs(await person.signal() - (1 - 2 * 412 / 2048)) < 0.01
            await person.button("Move to higher frequencies").click()
            assert abs(await person.signal() - (0.5 - 2 * 412 / 2048)) < 0.01
            # What was heard before moves along, also while nothing new comes.
            await person.button("Pause").click()
            await person.button("Whole band").click()
            assert abs(await person.signal() - (0.5 + 100 / 2048)) < 0.004

    run(check())


def test_whoever_types_faster_than_the_radio_tunes_moves_it_once():
    async def check():
        async with started() as (_, desk, _visit, person):
            asked, answer = [], asyncio.Event()

            async def slowly(route):
                asked.append(route.request.post_data_json)
                await answer.wait()
                await route.continue_()

            await person.page.route("**/configuration", slowly)
            for text in ("145.5", "145.6", "145.4"):
                await person.field("Frequency (MHz)").fill(text)
                await person.field("Frequency (MHz)").press("Enter")
                await person.tuned_to(text + "00")
            answer.set()

            async def moved():
                return (await configuration(desk))["centre_hz"] == 145_500_000 - 512_000

            await until(moved)
            await expect(person.reading("Above the noise")).to_have_text(re.compile("^[01]"))
            assert [one["centre_hz"] for one in asked] == [145_500_000 - 512_000]

    run(check())


def test_what_the_radio_refuses_is_not_shown_as_done():
    async def check():
        async with started() as (_, _desk, _visit, person):
            rate = person.field("Sample rate")
            before = await rate.input_value()
            refusal = {"code": "radio_failed", "detail": ""}
            await person.page.route(
                "**/configuration", lambda route: route.fulfill(status=503, json=refusal)
            )
            # Also in the field that somebody is in, where nothing else changes what they do.
            await rate.focus()
            await rate.select_option("1024000")
            await expect(person.page.get_by_role("alert")).not_to_be_empty()
            await expect(rate).to_have_value(before)

    run(check())


def test_the_channel_is_made_wider():
    async def check():
        async with started() as (_, _desk, _visit, person):
            width = person.field("Width (kHz)")
            mode = person.field("Mode")
            await mode.select_option("wfm")
            await expect(width).to_have_value("200")
            edge, y = await person.spot(0.5 + 100 / 2048)
            await person.page.mouse.move(edge, y)
            await expect(person.page.locator(".live-spectrum")).to_have_css("cursor", "ew-resize")
            await person.page.mouse.down()
            await person.page.mouse.move((await person.spot(0.5 + 200 / 2048))[0], y, steps=3)
            await person.page.mouse.up()
            assert abs(float(await width.input_value()) - 400) < 5
            await person.tuned_to("100.000")
            await expect(mode).to_have_value("wfm")
            # Both signals of -20 and -40 dBFS are in 900 kHz, and the sum is the stronger one.
            await width.fill("900")
            await width.press("Enter")
            await expect(person.reading("Level in the channel")).to_contain_text(MINUS + "20.")
            await width.fill("12.5")
            await width.press("Enter")
            # A sideband is moved at its far edge only: the near one is the frequency itself.
            await mode.focus()
            await mode.select_option("usb")
            await expect(width).to_have_value("2.8")
            await width.fill("100")
            await width.press("Enter")
            await person.page.mouse.move(*await person.spot(0.5))
            await expect(person.page.locator(".live-spectrum")).to_have_css("cursor", "crosshair")
            await person.page.mouse.move((await person.spot(0.5 + 100 / 2048))[0], y)
            await expect(person.page.locator(".live-spectrum")).to_have_css("cursor", "ew-resize")
            await person.page.mouse.down()
            await person.page.mouse.move((await person.spot(0.5 + 200 / 2048))[0], y, steps=3)
            await person.page.mouse.up()
            assert abs(float(await width.input_value()) - 200) < 5

    run(check())


def test_the_settings_of_the_radio_are_those_that_are_in_force():
    async def check():
        async with started() as (_, desk, _visit, person):
            automatic, gain = person.field("Automatic gain"), person.field("Gain")
            await expect(automatic).to_be_checked()
            await expect(gain).to_be_disabled()
            # Once back and forth: what is kept for the next time is what was chosen last.
            for _ in range(2):
                await automatic.uncheck()
                await expect(gain).to_be_enabled()
                await automatic.check()
                await expect(gain).to_be_disabled()
            await automatic.uncheck()
            await expect(gain).to_be_enabled()
            await gain.focus()
            for _ in range(2):
                await gain.press("ArrowLeft")

            async def gain_is():
                present = await configuration(desk)
                return None if present["automatic_gain"] else present["gain"]

            # From the middle of its five values to the lowest, and on by one.
            await until(lambda: _is(gain_is, 0.0))
            await gain.press("ArrowRight")
            await until(lambda: _is(gain_is, 10.0))
            await expect(gain).to_have_attribute("aria-valuetext", "10.0 dB")
            await person.field("Correction (ppm)").fill("-12.5")
            await person.field("Correction (ppm)").press("Enter")
            await person.field("Sample rate").select_option("1024000")

            async def all_of_it():
                present = await configuration(desk)
                found = (present["gain"], present["correction_ppm"], present["sample_rate_sps"])
                return found == (10.0, -12.5, 1_024_000)

            await until(all_of_it)
            # What another program of the same person changes is seen here.
            changed = await desk.change(gain=20.0, correction_ppm=0.0)
            assert changed.status == 200, changed.data
            await person.page.locator(".view-title").click()
            await expect(person.page.locator(".gain-value")).to_have_text("20.0 dB")
            await expect(person.field("Correction (ppm)")).to_have_value("0")
            await person.button("Stop").click()
            await expect(person.page.locator(".live-overlay")).to_have_text(
                "The radio is not at work."
            )
            await person.button("Start").click()
            await expect(person.button("Stop")).to_be_visible()
            # It begins as this person has left it.
            await until(lambda: _is(gain_is, 10.0))
            assert (await configuration(desk))["sample_rate_sps"] == 1_024_000

    run(check())


async def _is(what, value):
    return (await what()) == value


def test_only_what_a_radio_has_is_shown():
    async def check():
        async with console() as (p, _desk, visit):
            person = await visit()
            await person.page.goto(p.address)
            labels = """async (capabilities) => {
              const { radioControls } = await import("/assets/controls.js");
              const { rows } = radioControls(capabilities, () => {});
              return rows.map((row) => row.querySelector("label").textContent);
            }"""
            ways = [
                {"delivery": "spectrum", "spectrum_sizes": [128, 256], "experimental": False},
                {"delivery": "burst", "spectrum_sizes": [], "experimental": True},
            ]
            for way in ways:
                way["sample_rate"] = [{"low_sps": 1, "high_sps": 1, "reliable": True}]
            nothing = {"operations": [], "modes": ways[1:], "gain": None}
            assert await person.page.evaluate(labels, nothing) == []
            some = {"operations": ["set_frequency", "set_gain"], "modes": ways}
            some["gain"] = {"unit": "index", "values": [0, 1], "automatic": False}
            assert await person.page.evaluate(labels, some) == [
                *("Delivers", "Gain", "Correction (ppm)")
            ]

    run(check())


def test_squelch_markers_and_peaks_are_kept_in_the_browser():
    async def check():
        async with started() as (_, _desk, _visit, person):
            page = person.page
            await person.click(0.5 + 100 / 2048)
            await person.tuned_to("100.100")
            await person.field("Squelch").check()
            await expect(page.get_by_text("Open: the channel is above it.")).to_be_visible()
            await person.click(0.2)
            await expect(page.get_by_text("Closed: the channel is below it.")).to_be_visible()
            await person.field("Name of the marker").fill("<b>Beacon</b>")
            await person.button("Mark this frequency").click()
            marker = page.locator(".live-markers li")
            await expect(marker).to_contain_text("<b>Beacon</b>, 99.3875 MHz")
            await person.button("Peak hold").click()
            await expect(page.get_by_text("Highest since peak hold")).to_be_visible()
            await person.field("Waterfall shows").select_option("600")
            tuned = await person.field("Frequency (MHz)").input_value()

            await page.reload()
            await expect(person.button("Stop")).to_be_visible()  # it is still controlled here
            await person.tuned_to(tuned)
            await expect(marker).to_contain_text("<b>Beacon</b>")
            await expect(person.button("Peak hold")).to_have_attribute("aria-pressed", "true")
            await expect(person.field("Waterfall shows")).to_have_value("600")
            await expect(person.field("Squelch")).to_be_checked()
            await person.click(0.8)
            await marker.get_by_role("button", name="Tune").click()
            await person.tuned_to(tuned)
            await marker.get_by_role("button", name="Remove").click()
            await expect(marker).to_have_count(0)

    run(check())


def test_everything_is_done_with_the_keyboard_alone():
    async def check():
        async with console() as (p, desk, visit):
            person = await visit(reduced_motion="reduce")
            page, press = person.page, person.page.keyboard.press
            await page.goto(p.address)
            await expect(person.field("Name")).to_be_focused()
            await page.keyboard.type("alex")
            await press("Tab")
            await page.keyboard.type(PASSWORD)
            await press("Enter")
            await expect(page.get_by_role("link", name="Open the console")).to_be_visible()

            async def reach(target, most=40):
                """On from where the focus is, as somebody who has only this key."""
                for _ in range(most):
                    await press("Tab")
                    if await target.evaluate("(el) => el === document.activeElement"):
                        return
                raise AssertionError("Tab does not lead there")

            # On a page that was just loaded, the first key leads past the navigation.
            await page.reload()
            await expect(page.get_by_role("link", name="Open the console")).to_be_visible()
            skip = page.get_by_role("link", name="Skip to content")
            await reach(skip, 1)
            await press("Enter")
            await expect(page.locator("#view")).to_be_focused()
            await reach(page.get_by_role("link", name="Open the console"), 1)
            await press("Enter")
            await expect(person.button("Start")).to_be_visible()
            await expect(page.locator("#view")).to_be_focused()
            await reach(person.button("Start"), 1)
            await press("Enter")
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            # A button that goes away hands on the focus to the one in its place.
            await expect(person.button("Stop")).to_be_focused()
            await press("Enter")
            await expect(person.button("Start")).to_be_focused()
            await press("Enter")
            await expect(person.button("Stop")).to_be_focused()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            address = page.url
            await skip.focus()
            await press("Enter")
            await expect(page.locator("#view")).to_be_focused()
            assert page.url == address
            await expect(person.button("Stop")).to_be_visible()
            # Less movement, for whoever has asked for it.
            await expect(person.field("Pictures a second")).to_have_value("5")
            await reach(page.locator(".live-spectrum"))
            for key, megahertz in {
                "ArrowRight": "100.0125",
                "Shift+ArrowRight": "100.1375",
                "ArrowLeft": "100.125",
            }.items():
                await press(key)
                await person.tuned_to(megahertz)
            # Whoever does not see the picture hears what a key has done.
            await expect(person.news).to_have_text(re.compile("^100.125 MHz, .*dBFS$"))
            await press("+")
            await expect(person.news).to_have_text(re.compile("^Shown is 99[.].* to 100[.]"))
            await press("0")
            await press("]")
            await expect(person.field("Width (kHz)")).to_have_value("15.625")
            await expect(person.news).to_have_text("Channel 15.625 kHz wide")
            await press("[")
            await expect(person.field("Width (kHz)")).to_have_value("12.5")
            await press("m")
            await expect(page.locator(".live-markers li")).to_have_count(1)
            await press("p")
            await expect(person.button("Peak hold")).to_have_attribute("aria-pressed", "true")
            await press("Space")
            await expect(person.button("Pause")).to_have_attribute("aria-pressed", "true")
            await press("Space")
            before, centre = await person.signal(), (await configuration(desk))["centre_hz"]
            for key in ("+", "+", "PageUp"):
                await press(key)
            await press("0")
            assert abs(await person.signal() - before) < 0.004
            assert (await configuration(desk))["centre_hz"] == centre
            # A second marker, and then both go, one after the other.
            await press("ArrowRight")
            await press("m")
            markers = page.locator(".live-markers li")
            await expect(markers).to_have_count(2)
            await markers.first.get_by_role("button", name="Remove").focus()
            await press("Enter")
            await expect(markers).to_have_count(1)
            await expect(markers.get_by_role("button", name="Remove")).to_be_focused()
            await press("Enter")
            await expect(markers).to_have_count(0)
            await expect(person.field("Name of the marker")).to_be_focused()

    run(check())


def test_whoever_only_looks_changes_nothing_at_the_radio():
    async def check():
        async with started() as (p, desk, visit, person):
            await p.person(desk.cookie, "vera", "viewer")
            viewer = await visit()
            await viewer.open("vera", "#/console/" + desk.places["device_id"])
            await expect(viewer.reading("Level in the channel")).to_contain_text("dBFS")
            await expect(viewer.page.get_by_text("Used by alex since")).to_be_visible()
            await expect(viewer.field("Sample rate")).to_be_disabled()
            await expect(viewer.button("Radio to the middle")).to_be_disabled()
            for name in ("Start", "Stop", "Take over", "Control it here"):
                await expect(viewer.button(name)).to_have_count(0)
            # Within the band everybody has a channel of their own.
            await viewer.click(0.5 + 400 / 2048)
            await viewer.tuned_to("100.400")
            await person.tuned_to("100.000")
            await viewer.field("Frequency (MHz)").fill("145.5")
            await viewer.field("Frequency (MHz)").press("Enter")
            await expect(viewer.page.get_by_role("alert")).to_contain_text(
                "The radio does not hear that now, and somebody else controls it."
            )
            # Also when the radio is free there is nothing for them to press.
            await person.button("Stop").click()
            await expect(viewer.page.locator(".live-overlay")).to_have_text(
                "The radio is not at work."
            )
            await expect(viewer.button("Start")).to_have_count(0)
            await viewer.page.get_by_role("link", name="Hardware").click()
            await expect(viewer.heading("Machines")).to_be_visible()
            await expect(viewer.page.locator("td", has_text="This machine").first).to_be_visible()
            assert await viewer.page.locator("main").get_by_role("button").count() == 0

    run(check())


def test_a_radio_changes_hands():
    async def check():
        async with started() as (p, desk, visit, person):
            await p.person(desk.cookie, "olga", "operator")
            address = "#/console/" + desk.places["device_id"]
            other = await visit()
            await other.open("olga", address)
            await expect(other.page.get_by_text("Used by alex since")).to_be_visible()
            await expect(other.button("Take over")).to_have_count(0)
            await person.button("Stop").click()
            await expect(other.button("Start")).to_be_visible()
            await other.button("Start").click()
            await expect(other.reading("Processor")).to_contain_text("of a core")
            await expect(person.page.get_by_text("Used by olga since")).to_be_visible()

            # An administrator can take it, and not by one hasty click.
            await person.button("Take over").click()
            await expect(person.page.get_by_text("Used by olga since")).to_be_visible()
            await person.button("Take it from them").click()
            await expect(person.page.get_by_text("You control it")).to_be_visible()
            await expect(other.page.get_by_text("Used by alex since")).to_be_visible()
            await expect(other.field("Sample rate")).to_be_disabled()

            # A second page of the same person looks until it is told to do more.
            second = Person(await person.page.context.new_page(), p.address)
            await second.page.goto(p.address + "/" + address)
            await expect(second.page.get_by_text("You use it elsewhere since")).to_be_visible()
            await expect(second.field("Sample rate")).to_be_disabled()
            await second.button("Control it here").click()
            await expect(second.field("Sample rate")).to_be_enabled()
            await expect(person.page.get_by_text("You use it elsewhere since")).to_be_visible()
            await expect(person.field("Sample rate")).to_be_disabled()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")

            # A copy of a page begins with what that one has written down for itself.
            async with second.page.expect_popup() as opened:
                await second.page.evaluate("void open(location.href)")
            third = Person(await opened.value, p.address)
            await expect(third.page.get_by_text("You use it elsewhere since")).to_be_visible()
            await third.page.wait_for_timeout(2500)
            await expect(third.field("Sample rate")).to_be_disabled()
            await expect(second.page.get_by_text("You control it")).to_be_visible()
            assert third.complaints == second.complaints == []

    run(check())


def test_a_radio_goes_on_while_its_person_looks_at_another_page():
    async def check():
        async with started() as (_, desk, _visit, person):
            run = (await configuration(desk))["run"]
            until_when = (await desk.look())["lease"]["expires_at"]
            await person.page.get_by_role("link", name="Receivers").click()
            card = person.page.locator(".receiver")
            await expect(card).to_contain_text("You control it")

            async def renewed():
                return (await desk.look())["lease"]["expires_at"] != until_when

            await until(renewed, 15)
            await card.get_by_role("link", name="Open the console").click()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            assert (await configuration(desk))["run"] == run
            await expect(person.page.get_by_text("You control it")).to_be_visible()

            # It can be stopped there, too.
            await person.page.go_back()
            await card.get_by_role("button", name="Stop").click()
            await expect(card).to_contain_text("ready")
            await expect(card.get_by_role("button", name="Stop")).to_be_hidden()
            assert (await desk.look())["lease"] is None

            # And nobody has to wait for it after somebody has signed out.
            await card.get_by_role("link", name="Open the console").click()
            await person.button("Start").click()
            await expect(person.button("Stop")).to_be_visible()
            await person.page.get_by_role("link", name="My account").click()
            await person.button("Sign out").click()
            await expect(person.button("Sign in")).to_be_visible()
            seen = await desk.look()
            assert seen["lease"] is None
            await desk.until("closed")

    run(check())


def test_a_radio_is_held_while_only_the_stream_is_gone():
    async def check():
        async with console() as (_, desk, visit):
            person, lines = await visit(), []

            async def through_once(line):
                lines.append(line)
                if len(lines) == 1:
                    line.connect_to_server()
                else:
                    await line.close()

            await person.page.route_web_socket("**/stream", through_once)
            await person.open("alex", "#/console/" + desk.places["device_id"])
            await person.button("Start").click()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await lines[0].close()
            await expect(person.page.locator("#line")).to_have_text("Offline, trying again")
            before = (await desk.look())["lease"]["expires_at"]

            async def renewed():
                return (await desk.look())["lease"]["expires_at"] != before

            await until(renewed, 15)

    run(check())


def test_a_page_never_acts_for_somebody_else():
    """Another tab of the same browser signs somebody else in."""

    async def check():
        async with console() as (p, desk, visit):
            person = await visit()
            await person.open("alex", "#/account")
            await expect(person.page.get_by_text("alex, administrator")).to_be_visible()
            cookie = await p.person(desk.cookie, "olga", "operator")
            [old] = await person.page.context.cookies()
            await person.page.context.add_cookies([{**old, "value": cookie}])
            await person.page.evaluate("dispatchEvent(new Event('focus'))")
            await expect(person.page.get_by_text("olga, can use the radios")).to_be_visible()

    run(check())


def test_a_page_too_many_is_told_so():
    async def check():
        async with console() as (_, _desk, visit):
            person, ending = await visit(), []

            async def refuse(line):
                async def soon():
                    await asyncio.sleep(0.1)
                    line.send('{"type":"ended","code":"too_many","detail":"open pages"}')
                    # The stand-in for the platform would let the end overtake it.
                    await asyncio.sleep(0.1)
                    await line.close()

                ending.append(asyncio.create_task(soon()))

            await person.page.route_web_socket("**/stream", refuse)
            await person.page.goto(person.address)
            await person.sign_in("alex")
            await expect(person.page.locator("#line")).to_have_text(
                "Too many open pages. Close one"
            )

    run(check())


def test_the_picture_comes_back_after_a_break():
    async def check():
        async with started() as (p, desk, _visit, person):
            page = person.page
            line = page.locator("#line")
            # A phone has room for this line only when it is needed.
            await page.set_viewport_size({"width": 360, "height": 700})
            await expect(line).to_be_hidden()
            await p.controller.stop()
            await expect(line).to_have_text("Offline, trying again", timeout=10_000)
            await expect(line).to_be_visible()
            await page.set_viewport_size(SIZE)
            # Nothing on the page claims to be the present.
            await expect(person.overlay).to_contain_text("There is no connection to the platform.")
            await expect(page.locator(".pill").last).to_have_text("no news")
            await expect(person.reading("Level in the channel")).to_have_text("\N{EM DASH}")
            await expect(person.reading("Overload")).to_have_text("\N{EM DASH}")
            await expect(page.locator("tbody tr").first).to_be_hidden()
            await expect(person.field("Sample rate")).to_be_disabled()
            await expect(person.button("Stop")).to_have_count(0)
            await page.get_by_role("link", name="Receivers").click()
            await expect(page.locator(".receiver .pill").last).to_have_text("no news")
            await page.go_back()
            await p.restart_controller()
            await expect(line).to_have_text("Connected", timeout=15_000)
            await expect(person.button("Start")).to_be_visible(timeout=15_000)
            await person.button("Start").click()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            # Now that it is known what the radio takes, it is tuned beside the channel.
            centre = (await configuration(desk))["centre_hz"]
            assert centre == 99_488_000
            assert abs(await person.signal() - (0.5 + (100_100_000 - centre) / 2_048_000)) < 0.004

    run(check())


def test_a_radio_that_is_pulled_out_is_said_to_be_gone():
    async def check():
        async with console() as (p, desk, visit):
            person = await visit()
            await person.open("alex")
            card = person.page.locator(".receiver")
            await expect(card).to_contain_text("ready")
            await expect(card).to_contain_text("simulated")
            (p.paths.run / "radios" / "one.json").unlink()
            await expect(card).to_contain_text("not connected", timeout=10_000)
            await person.page.goto(p.address + "/#/console/" + desk.places["device_id"])
            await expect(person.page.locator(".pill:visible")).to_have_text(
                ["simulated", "not connected"]
            )
            await expect(person.button("Start")).to_have_count(0)

            # Somebody else forgets it while this page is open.
            await person.page.go_back()
            await desk.ask("devices.change", {"enabled": False})
            await person.page.go_forward()
            await expect(person.page.locator(".pill").last).to_contain_text("switched off")
            assert (await desk.ask("devices.remove")).status == 204
            await expect(person.overlay).to_have_text("This radio no longer exists.")
            await expect(person.page.locator(".pill").last).to_have_text("no longer there")

    run(check())


def test_an_administrator_looks_after_the_hardware(monkeypatch):
    async def check():
        async with platform(console=Console(CONSOLE)) as p, Machine(p.paths) as machine:
            admin = await p.administrator()
            machine.plug("one")
            await until(lambda: _radios(p, admin))
            async with browser() as chromium:
                context = await chromium.new_context(viewport=SIZE)
                person = Person(await context.new_page(), p.address)
                page = person.page
                await person.open("alex", "#/hardware")
                card = page.locator(".subcard").first
                await expect(card).to_contain_text("found, not in service")
                name = card.get_by_label("Name")
                await name.fill("Roof")
                await card.get_by_label("Antenna").fill("Discone")
                # What is typed and not saved stays, whatever arrives meanwhile.
                await page.wait_for_timeout(2500)
                await expect(name).to_have_value("Roof")
                # Not even a new start of the platform takes it away.
                await p.restart_controller()
                await expect(page.locator("#line")).to_have_text(
                    "Offline, trying again", timeout=10_000
                )
                await expect(page.locator("#line")).to_have_text("Connected", timeout=15_000)
                await page.wait_for_timeout(2500)
                await expect(name).to_have_value("Roof")
                await person.button("Save").click()
                await expect(card.get_by_role("heading", name="Roof")).to_be_visible()
                await person.button("Put into service").click()
                await expect(card).to_contain_text("ready")
                device = (await _radios(p, admin))[0]["device"]
                assert (device["name"], device["antenna"]) == ("Roof", "Discone")
                await person.button("Switch off").focus()
                await page.keyboard.press("Enter")
                await expect(person.button("Put into service")).to_be_focused()
                await expect(person.button("Forget")).to_have_count(0)
                machine.unplug("one")
                await expect(card).to_contain_text("switched off, not connected", timeout=10_000)

                # A machine elsewhere, and the password again for it.
                now = p.controller.desk.now
                monkeypatch.setattr(p.controller.desk, "now", lambda: now() + 360_000_000)
                await page.get_by_text("Add a machine").click()
                await person.field("Its name").fill("Shed")
                await person.field("Address of this platform").fill("https://sdr.example")
                await person.button("Make the text").click()
                dialog = page.get_by_role("dialog")
                await dialog.get_by_label("Password").fill("wrong")
                await dialog.get_by_role("button", name="Go on").click()
                await expect(dialog).to_contain_text("The name or the password is wrong.")
                await dialog.get_by_label("Password").fill(PASSWORD)
                await page.keyboard.press("Enter")
                text = person.field("Text for the new machine")
                await expect(text).to_have_value(re.compile("^cookie-jar-sdr[.].{40,}"))
                await expect(dialog).to_have_count(0)

                await person.button("Forget").click()
                await person.button("Forget this radio").click()
                await expect(page.get_by_text("No radio is known yet.")).to_be_visible()
                assert await _radios(p, admin) == []

                # The question for the password does not outlive the sign-in.
                monkeypatch.setattr(p.controller.desk, "now", lambda: now() + 720_000_000)
                await person.button("Make the text").click()
                await expect(dialog).to_be_visible()
                await page.evaluate("fetch('/api/v1/logout', { method: 'POST' })")
                await expect(person.button("Sign in")).to_be_visible(timeout=10_000)
                await expect(dialog).to_have_count(0)
                assert person.complaints == []

    run(check())


def test_a_machine_elsewhere_is_let_in_and_shut_out():
    async def check():
        async with console() as (p, desk, visit):
            person = await visit()
            await person.open("alex", "#/hardware")
            wish = {"name": "Shed", "url": "https://sdr.example"}
            made = await desk.ask("enrolments.create", wish)
            joined = await p.ask("nodes.join", {"code": from_text(made.data["text"]).code})
            assert joined.status == 200
            row = person.page.locator("tr", has_text="Shed")
            await expect(row).to_contain_text("asks to join", timeout=10_000)
            # What happens elsewhere is seen, wherever the focus is.
            await row.get_by_role("button", name="Let it in").focus()
            node = joined.data["node_id"]
            let_in = await p.ask(
                "nodes.change", {"admitted": True}, cookie=desk.cookie, places={"node_id": node}
            )
            assert let_in.status == 200, let_in.data
            await expect(row).to_contain_text("not connected", timeout=10_000)
            await expect(row).not_to_contain_text("asks to join")
            await expect(row.get_by_role("button", name="Let it in")).to_have_count(0)
            await row.get_by_role("button", name="Shut out").click()
            await expect(row).to_contain_text("not connected")
            await row.get_by_role("button", name="Shut it out for good").click()
            await expect(row).to_contain_text("shut out")
            await row.get_by_role("button", name="Forget").click()
            await row.get_by_role("button", name="Forget it with its radios").click()
            await expect(row).to_have_count(0)

    run(check())


def test_a_finger_tunes_moves_and_zooms():
    async def check():
        async with console() as (_, desk, visit):
            person = await visit(viewport={"width": 390, "height": 800}, has_touch=True)
            page = person.page
            await person.open("alex", "#/console/" + desk.places["device_id"])
            await person.button("Start").click()
            await expect(page.locator("tbody tr").first).to_contain_text("100.100 MHz")
            line = await page.context.new_cdp_session(page)
            _, y = await person.spot(0)

            async def touch(kind, *shares):
                points = [{"x": (await person.spot(share))[0], "y": y} for share in shares]
                points = [{**point, "id": number} for number, point in enumerate(points)]
                await line.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

            await page.touchscreen.tap(*await person.spot(0.5 + 110 / 2048))
            await person.tuned_to("100.100")
            await page.touchscreen.tap(*await person.spot(0.25))
            strongest = 100 / 2048
            # Two fingers that move apart, round the middle: everything is twice as wide.
            await touch("touchStart", 0.4, 0.6)
            for apart in (0.3, 0.35, 0.4):
                await touch("touchMove", 0.5 - apart / 2, 0.5 + apart / 2)
            await touch("touchEnd")
            assert abs(await person.signal() - (0.5 + 2 * strongest)) < 0.02
            await touch("touchStart", 0.4)
            for share in (0.45, 0.5, 0.6):
                await touch("touchMove", share)
            await touch("touchEnd")
            assert abs(await person.signal() - (0.7 + 2 * strongest)) < 0.02

    run(check())


PLACES = ["", "#/bookmarks", "#/bands", "#/hardware", "#/account", "#/console/{device_id}"]


@pytest.mark.parametrize("width", [320, 390, 768, 1024, 2560])
def test_every_page_fits_on_every_screen(width):
    async def check():
        async with console() as (p, desk, visit):
            # The longest name that a radio can have, and no place to break it.
            await desk.ask("devices.change", {"name": "W" * 64, "antenna": "M" * 64})
            long = {"name": "W" * 80, "frequency_hz": 100_400_000, "mode": "usb"}
            tags = [f"{n:02}" + "m" * 30 for n in range(16)]
            more = {"bandwidth_hz": 2800, "tags": tags, "note": "W" * 500}
            assert (await desk.ask("bookmarks.create", {**long, **more})).status == 200
            words = {"name": "W" * 80, "region": "W" * 80, "source": "W" * 300, "licence": "W" * 80}
            band = {"low_hz": 100_000_000, "high_hz": 100_200_000, "name": "W" * 80}
            plan = await desk.ask("band_plans.create", {**words, "entries": [band]})
            await desk.ask("settings.change", {"band_plan": plan.data["plan_id"]})
            person = await visit(viewport={"width": width, "height": 800}, has_touch=width < 1000)
            page = person.page

            async def fits(place):
                await page.wait_for_timeout(300)
                wide = await page.evaluate("document.documentElement.scrollWidth")
                assert wide <= width, (place, wide)

            await person.open("alex")
            for place in PLACES:
                await page.goto(p.address + "/" + place.format(**desk.places))
                await fits(place)
                for name in ("Edit", "Show its bands", "Add a band"):
                    if await person.button(name).count():
                        await person.button(name).first.click()
                        await fits((place, name))
                        await page.keyboard.press("Escape")
            await person.button("Start").click()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await person.field("Name of the marker").fill("M" * 40)
            await person.button("Mark this frequency").click()
            await expect(page.locator(".live-markers li")).to_have_count(2)
            await fits("while it works")
            menu = person.button("Menu")
            if await menu.is_visible():
                # Also to the page that is there already.
                await menu.click()
                await page.get_by_role("link", name="Receivers").click()
                await menu.click()
                await page.get_by_role("link", name="Receivers").click()
                await expect(menu).to_have_attribute("aria-expanded", "false")
                await menu.click()
                await page.get_by_role("link", name="My account").click()
                await expect(person.heading("My account")).to_be_visible()
                await expect(menu).to_have_attribute("aria-expanded", "false")

    run(check())


def test_the_page_keeps_up_with_what_it_is_sent():
    async def check():
        async with started() as (_, desk, _visit, person):
            before = (await desk.session())["configuration"]
            await person.page.evaluate("""() => {
              const canvas = document.querySelector(".live-spectrum");
              window.painted = 0;
              const paper = canvas.getContext("2d");
              const fill = paper.fillRect.bind(paper);
              paper.fillRect = (x, y, w, h) => {
                if (x === 0 && y === 0 && w > 300) window.painted += 1;
                fill(x, y, w, h);
              };
            }""")
            await asyncio.sleep(8)
            painted = await person.page.evaluate("window.painted")
            # 25 a second were asked for. A busy machine may paint fewer, but not half.
            assert painted > 8 * 12, painted
            session = await desk.session()
            assert session["configuration"] == before
            lost = await person.reading("Lost").text_content()
            found = re.fullmatch(r"No samples(?:, ([0-9,]+) pictures)?", lost)
            assert found, lost
            assert int((found[1] or "0").replace(",", "")) < 8 * 25

    run(check())


def test_what_goes_wrong_at_the_radio_is_said():
    async def check():
        loud = {"signals": [{"hz": 100_100_000, "dbfs": 3}], "fault": "lossy"}
        async with started(**loud) as (_, desk, _visit, person):
            page = person.page
            overload = "The radio is overloaded. Lower the gain."
            await expect(person.overlay).to_have_text(overload)
            await expect(person.news).to_have_text(overload)
            await expect(person.reading("Overload")).to_have_text("Yes, lower the gain")
            await expect(person.reading("Lost")).to_have_text(
                re.compile("^[1-9][0-9,]* samples"), timeout=10_000
            )
            assert (await desk.session())["state"] == "running"
            # Nobody can take these for levels of a real receiver.
            await expect(page.locator(".pill", has_text="simulated")).to_be_visible()
            await expect(page.get_by_text("Levels are not calibrated")).to_be_visible()
            await page.get_by_role("link", name="Receivers").click()
            await expect(page.locator(".receiver")).to_contain_text(overload)

    run(check())


def test_a_channel_as_wide_as_television_and_a_step_that_is_no_whole_number():
    async def check():
        signals = [{"hz": 100_404_000, "dbfs": -30}]
        async with started(signals=signals) as (_, desk, _visit, person):
            # A signal far from every step is hit where it is.
            await person.click(0.5 + 400 / 2048)
            await person.tuned_to("100.404")
            # The channels of the airband are a third of 25 kHz apart, and are all hit.
            await person.field("Frequency (MHz)").fill("100")
            await person.field("Frequency (MHz)").press("Enter")
            await person.field("Step").select_option(label="8.333 kHz")
            up = person.button("One step up")
            for megahertz in ("100.008333", "100.016667", "100.025"):
                await up.click()
                await person.tuned_to(megahertz)
            before = await configuration(desk)
            await person.field("Width (kHz)").fill("5000")
            await person.field("Width (kHz)").press("Enter")
            await expect(person.page.get_by_text("reaches beyond what the radio")).to_be_visible()
            await expect(person.reading("Level in the channel")).to_have_text("\N{EM DASH}")
            await up.click()
            assert await configuration(desk) == before
            await person.field("Frequency (MHz)").fill("200")
            await person.field("Frequency (MHz)").press("Enter")

            async def moved():
                return (await configuration(desk))["centre_hz"] == 200_000_000

            await until(moved)
            await expect(person.alert).to_be_empty()

    run(check())
