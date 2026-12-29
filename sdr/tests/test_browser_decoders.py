"""The page of the decoders, in a real browser, with programs that stand in for the real ones."""

from __future__ import annotations

import contextlib
import os
import re

import pytest
from bench import run
from decoding import program
from playwright.async_api import expect
from test_browser import _browser, console  # noqa: F401  (the fixture)
from test_browser_scanner import _card, _fact, _row
from test_decoders import HEARS, Decoding


@contextlib.asynccontextmanager
async def decoders(tmp_path, monkeypatch, *, accepted=True):
    folder = tmp_path / "bin"
    folder.mkdir()
    program(folder, "rtl_433", HEARS)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    async with console() as (p, desk, visit):
        await desk.machine.stop_relay()
        desk.machine.decoders = ("rtl433",)
        desk.machine.start_relay()
        desk.machine.start_decoder("rtl433")
        d = Decoding(p, desk.machine, desk)
        if accepted:
            await d.accept()
        yield d, visit


def test_a_decoder_from_the_notice_to_the_thermometer(tmp_path, monkeypatch):
    async def check():
        async with decoders(tmp_path, monkeypatch, accepted=False) as (d, visit):
            person = await visit()
            page = person.page
            await person.open("alex", "#/decoders")
            await expect(page.get_by_text("Nothing is decoded before")).to_be_visible()
            await expect(person.button("New decoder")).to_be_hidden()
            # What each kind keeps can be read before anybody accepts anything.
            await page.get_by_text("Weather and garden sensors").click()
            await expect(page.get_by_text("Sensor, under a code that means")).to_be_visible()
            await expect(page.get_by_text("Messages to and from aircraft (locked)")).to_be_visible()

            await person.button("Read and accept").click()
            sheet = page.get_by_role("dialog", name="Decoding data")
            await expect(sheet).to_contain_text("Nothing encrypted is decoded.")
            await sheet.get_by_role("button", name="I accept this for the platform").click()
            await expect(sheet).to_be_hidden()
            await expect(person.button("New decoder")).to_be_focused()
            await expect(page.get_by_text("There are no decoders yet. Make one")).to_be_visible()

            await person.button("New decoder").click()
            sheet = page.get_by_role("dialog", name="New decoder")
            await expect(person.field("Decode").locator("option")).to_have_text(
                [
                    "Weather and garden sensors",
                    "Aircraft",
                    "Ships",
                    "Amateur radio beacons",
                    "LoRa activity",
                ]
            )
            await expect(person.field("Name")).to_have_value("Weather and garden sensors")
            await person.field("Decode").select_option("ais")
            await expect(person.field("Name")).to_have_value("Ships")
            await expect(person.field("Place").locator("option")).to_have_count(1)
            await person.field("Decode").select_option("rtl433")
            await person.field("Name").fill("Garden")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            await expect(person.button("New decoder")).to_be_focused()

            card = _card(person, "Garden")
            await expect(card.locator(".pill").last).to_have_text("works", timeout=15_000)
            await expect(_fact(card, "Place")).to_have_text("433.92 MHz, Europe")
            await expect(_fact(card, "Has understood")).to_have_text(re.compile("^[1-9]"))
            sensor = _row(person, "Thermo")
            await expect(sensor).to_contain_text(re.compile("Thermo · [0-9a-f]{4}"))
            await expect(sensor).to_contain_text("20.5 °C")
            await expect(sensor).to_contain_text("Garden (simulated)")
            await expect(page.locator("tbody tr")).to_have_count(2)
            assert "0a1b2c" not in await page.content()
            await person.field("Show").select_option("device")
            await expect(page.locator("tbody tr")).to_have_count(1)
            await expect(_row(person, "Tyre")).to_be_visible()

            # The same again is not possible, and the page says why.
            await person.button("New decoder").click()
            await page.get_by_role("dialog").get_by_role("button", name="Save").click()
            await expect(page.get_by_role("dialog").get_by_role("alert")).to_contain_text(
                "Another decoder does this with this radio already."
            )
            await page.keyboard.press("Escape")

            await card.get_by_role("button", name="Edit").click()
            await person.field("Name").fill("Front garden")
            await person.field("Automatic gain").uncheck()
            await page.get_by_role("dialog").get_by_role("button", name="Save").click()
            card = _card(person, "Front garden")
            await expect(card.get_by_role("button", name="Edit")).to_be_focused()
            [one] = (await d.ask("decoders.list")).data["decoders"]
            assert (one["name"], one["automatic_gain"]) == ("Front garden", False)
            assert one["gain"] > 0

            off = card.get_by_role("button", name="Switch off")
            await off.click()
            await expect(card.locator(".pill").last).to_have_text("off")
            await expect(card.get_by_role("button", name="Switch on")).to_be_focused()
            # What it heard is still there for whoever comes later.
            await page.reload()
            await expect(_row(person, "Thermo")).to_be_visible()
            card = _card(person, "Front garden")
            await card.get_by_role("button", name="Switch on").click()
            await expect(card.get_by_role("button", name="Switch off")).to_be_visible()
            # Without the notice it can be switched off, and not on again.
            await d.ask("notices.withdraw", places={"notice": "decoding"})
            await page.reload()
            await expect(card).to_contain_text("Nobody has accepted the notice about decoding")
            await expect(card.get_by_role("button", name="Edit")).to_be_hidden()
            await card.get_by_role("button", name="Switch off").click()
            await expect(card.locator(".pill").last).to_have_text("off")
            await expect(card.get_by_role("button", name="Switch on")).to_be_hidden()
            await card.get_by_role("button", name="Remove").click()
            await card.get_by_role("button", name="Remove it").click()
            await expect(page.get_by_text("There are no decoders yet.")).to_be_visible()
            await expect(page.get_by_text("Nothing was understood yet.")).to_be_visible()

    run(check())


def test_a_viewer_sees_it_and_changes_nothing(tmp_path, monkeypatch):
    async def check():
        async with decoders(tmp_path, monkeypatch) as (d, visit):
            await d.p.person(d.desk.cookie, "kim", "viewer")
            ours = await d.begin()
            person = await visit()
            await person.open("kim", "#/decoders")
            card = _card(person, "Garden")
            await expect(card.locator(".pill").last).to_have_text("works", timeout=15_000)
            await expect(_row(person, "Thermo")).to_be_visible()
            for name in ("New decoder", "Switch off", "Edit", "Remove"):
                await expect(person.button(name)).to_have_count(0)
            # Somebody takes the radio, and the page says so without being asked.
            await d.desk.open(centre_hz=100_000_000)
            await expect(card.locator(".pill").last).to_have_text("waits")
            await expect(card).to_contain_text("A person has the radio")
            # Without the notice nothing is decoded, for whatever reason it was before.
            await d.ask("notices.withdraw", places={"notice": "decoding"})
            await d.until(ours, "paused", "notice_needed")
            await expect(card).to_contain_text("Nobody has accepted the notice about decoding")

    run(check())


@pytest.mark.parametrize("width", [360, 768, 1280])
def test_it_fits_on_every_screen(tmp_path, monkeypatch, width):
    async def check():
        async with decoders(tmp_path, monkeypatch) as (d, visit):
            await d.begin(
                name="A name that is as long as somebody may want it to be here " + "x" * 20
            )
            person = await visit(viewport={"width": width, "height": 800})
            await person.open("alex", "#/decoders")
            await expect(_row(person, "Thermo")).to_be_visible(timeout=15_000)
            for one in await person.page.locator("details > summary").all():
                await one.click()
            wide = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            assert await person.page.evaluate(wide) <= 0
            if shots := os.environ.get("SDR_TEST_SHOTS"):
                await person.page.screenshot(path=f"{shots}/decoders-{width}.png", full_page=True)

    run(check())


def test_only_what_is_near_a_place(tmp_path, monkeypatch):
    async def check():
        async with decoders(tmp_path, monkeypatch) as (d, visit):
            ships = {"kind": "ais", "name": "Ships", "frequency_hz": 162_000_000}
            ours = await d.begin(**ships, enabled=False)
            person = await visit()
            page = person.page
            await person.open("alex", "#/decoders")
            card = _card(person, "Ships")
            await card.get_by_role("button", name="Edit").click()
            sheet = page.get_by_role("dialog", name="Edit the decoder")
            await expect(person.field("Latitude (°)")).to_have_value("")
            await person.field("Latitude (°)").fill("51.5")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_contain_text("An area needs a latitude")
            await person.field("Longitude (°)").fill("-0.12")
            await person.field("Distance (km)").fill("50")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            await expect(_fact(card, "Area")).to_have_text("50 km round 51.5000° N, 0.1200° W")
            await expect(_fact(card, "Outside the area")).to_have_text("0")
            await card.get_by_role("button", name="Edit").click()
            await expect(person.field("Distance (km)")).to_have_value("50")
            for name in ("Latitude (°)", "Longitude (°)", "Distance (km)"):
                await person.field(name).fill("")
            await sheet.get_by_role("button", name="Save").click()
            await expect(_fact(card, "Area")).to_have_text("—")
            await expect(_fact(card, "Outside the area")).to_have_text("—")
            assert (await d.look(ours))["area"] is None
            # A thermometer does not say where it is.
            await person.button("New decoder").click()
            await expect(person.field("Decode")).to_have_value("rtl433")
            await expect(person.field("Latitude (°)")).to_be_hidden()
            await person.field("Decode").select_option("adsb")
            await expect(person.field("Latitude (°)")).to_be_visible()

    run(check())
