"""Bookmarks, band plans and their files in a real browser."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re

from bench import run
from playwright.async_api import expect
from test_browser import MINUS, _browser, console, started  # noqa: F401  (the fixture)

STATION = {"name": "Station", "frequency_hz": 100_100_000, "mode": "wfm", "bandwidth_hz": 200_000}
BEACON = {
    "name": "Beacon",
    "frequency_hz": 145_500_000,
    "mode": "usb",
    "bandwidth_hz": 2_800,
    "squelch_dbfs": -61,
    "tags": ["2m"],
    "note": "On all day",
}
PLAN = {
    "name": "Mine",
    "region": "Here",
    "source": "Made up for a test",
    "licence": "None",
    "entries": [
        {
            "low_hz": 87_500_000,
            "high_hz": 100_000_000,
            "name": "Broadcasting",
            "service": "Broadcast",
            "mode": "wfm",
            "bandwidth_hz": 200_000,
            "reception": "general",
        },
        {"low_hz": 100_000_000, "high_hz": 146_000_000, "name": "Everybody else"},
    ],
}


async def _give(desk, name, body):
    answered = await desk.ask(name, body)
    assert answered.status == 200, answered.data
    return answered.data


async def _all(desk, name="bookmarks"):
    return (await desk.ask(f"{name}.list")).data[name if name != "band_plans" else "plans"]


def _row(person, text):
    return person.page.locator("tbody tr", has_text=text)


def test_a_bookmark_is_made_edited_found_and_removed():
    async def check():
        async with console() as (_, desk, visit):
            person = await visit()
            await person.open("alex", "#/bookmarks")
            await expect(person.page.get_by_text("There are no bookmarks yet.")).to_be_visible()

            await person.button("New bookmark").click()
            sheet = person.page.get_by_role("dialog", name="New bookmark")
            await expect(person.field("Name")).to_be_focused()
            await person.field("Name").fill("Beacon")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_contain_text("That is no frequency.")
            await person.field("Frequency (MHz)").fill("145500 kHz")
            await person.field("Mode").select_option("cw")
            await expect(person.field("Width (kHz)")).to_have_value("0.5")
            await person.field("Squelch (dBFS), or nothing").fill(MINUS + "61")
            await person.field("Tags, with commas between them").fill("2m, Café")
            await person.field("Name").press("Enter")
            await expect(sheet.get_by_role("alert")).to_contain_text("“café” cannot be a tag")
            await person.field("Tags, with commas between them").fill("2M, Beacon, 2m")
            await person.field("Name").press("Enter")
            await expect(sheet).to_be_hidden()
            [made] = await _all(desk)
            wanted = {
                "name": "Beacon",
                "frequency_hz": 145_500_000,
                "mode": "cw",
                "bandwidth_hz": 500,
                "squelch_dbfs": -61.0,
                "tags": ["2m", "beacon"],
                "note": "",
            }
            assert {key: made[key] for key in wanted} == wanted

            await _give(desk, "bookmarks.create", STATION)
            await person.page.reload()
            await expect(_row(person, "Station")).to_contain_text("Broadcast FM, 200 kHz")
            find = person.field("Find")
            await find.fill("2m morse")
            await expect(_row(person, "Station")).to_have_count(0)
            await expect(_row(person, "Beacon")).to_have_count(1)
            await find.fill("nothing like it")
            await expect(person.page.get_by_text("No bookmark has all")).to_be_visible()
            await find.fill("")

            # Somebody else is quicker. What was typed stays, and can be saved over it.
            await _row(person, "Beacon").get_by_role("button", name="Edit").click()
            await person.field("Note").fill("Mine")
            desk.places["bookmark_id"] = made["bookmark_id"]
            await _give(desk, "bookmarks.change", {**BEACON, "note": "Theirs"})
            sheet = person.page.get_by_role("dialog", name="Edit the bookmark")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_contain_text("Save again to put yours")
            await expect(_row(person, "Theirs")).to_have_count(1)
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            await expect(_row(person, "Mine")).to_have_count(1)
            await expect(_row(person, "Beacon").get_by_role("button", name="Edit")).to_be_focused()

            # What somebody else has just changed is not removed unseen.
            await _give(desk, "bookmarks.change", {**BEACON, "note": "Theirs again"})
            await _row(person, "Mine").get_by_role("button", name="Remove").click()
            await person.button("Remove it").click()
            await expect(person.alert.first).to_contain_text("changed")
            await expect(_row(person, "Theirs again")).to_have_count(1)
            remove = _row(person, "Beacon").get_by_role("button", name="Remove")
            await remove.click()
            await _row(person, "Beacon").get_by_role("button", name="Remove it").click()
            await expect(_row(person, "Beacon")).to_have_count(0)
            assert [one["name"] for one in await _all(desk)] == ["Station"]

    run(check())


def test_a_dialog_ends_with_its_page_and_tells_what_nobody_knows():
    async def check():
        async with console() as (_, desk, visit):
            person = await visit()
            await person.open("alex", "#/bookmarks")
            sheet = person.page.get_by_role("dialog")
            # Safari does not give a button the focus when it is clicked.
            await person.button("New bookmark").evaluate("button => button.click()")
            await sheet.get_by_role("button", name="Cancel").click()
            await expect(sheet).to_have_count(0)
            await expect(person.button("New bookmark")).to_be_focused()

            # The answer is lost on its way.
            async def lost(route):
                if route.request.method == "POST":
                    await route.fetch()
                    await route.abort()
                else:
                    await route.continue_()

            await person.page.route("**/api/v1/bookmarks", lost)
            await person.button("New bookmark").click()
            await person.field("Name").fill("Beacon")
            await person.field("Frequency (MHz)").fill("145.5")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_contain_text("It may be saved all the same")
            assert len(await _all(desk)) == 1
            person.complaints.clear()

            await person.page.evaluate("location.hash = '#/bands'")
            await expect(person.heading("Band plans")).to_be_visible()
            await expect(sheet).to_have_count(0)

    run(check())


def test_many_bookmarks_are_shown_page_by_page():
    async def check():
        async with console() as (p, desk, visit):
            many = [{**STATION, "name": f"Station {n:03}", "frequency_hz": n} for n in range(120)]
            await _give(desk, "catalogue.import", {"bookmarks": many})
            await p.person(desk.cookie, "vera", "viewer")
            person = await visit()
            await person.open("vera", "#/bookmarks")
            rows = person.page.locator("tbody tr")
            await expect(rows).to_have_count(50)
            following = person.button("Next")
            await following.focus()
            await following.press("Enter")
            await expect(rows.first).to_contain_text("Station 050")
            await expect(person.button("Next")).to_be_focused()
            await person.button("Next").press("Enter")
            await expect(rows).to_have_count(20)
            await expect(
                person.page.get_by_role("group", name="Bookmarks", exact=True)
            ).to_be_focused()
            await person.field("Find").fill("station 11")
            await expect(rows).to_have_count(11)
            # A viewer reads and saves them, and changes nothing.
            for name in ("New bookmark", "Edit", "Remove", "Take it"):
                await expect(person.button(name)).to_have_count(0)
            await expect(person.page.locator("input[type=file]")).to_have_count(0)
            await expect(person.button("Save everything")).to_be_visible()

    run(check())


def test_a_bookmark_is_received_as_it_was_saved():
    async def check():
        async with started() as (_, desk, _visit, person):
            for body in (STATION, BEACON):
                await _give(desk, "bookmarks.create", body)
            await person.page.get_by_role("link", name="Bookmarks").click()
            await _row(person, "Beacon").get_by_role("link", name="Tune").click()
            await person.tuned_to("145.500")
            await expect(person.field("Mode")).to_have_value("usb")
            await expect(person.field("Width (kHz)")).to_have_value("2.8")
            await expect(person.field("Squelch")).to_be_checked()
            await expect(person.field("Opens at (dBFS)")).to_have_value("-61")
            # The radio, which this page has, goes along.
            await _centre(person, desk, lambda hz: abs(hz - 145_500_000) < 1_000_000)
            await expect(person.reading("Level in the channel")).to_contain_text(MINUS + "3")
            # Once is enough: a page that is loaded again does not go there again.
            await expect(person.page).not_to_have_url("**/b_*")

            # From the list beside the picture.
            card = person.page.locator("section", has=person.heading("Bookmarks"))
            await card.get_by_label("Find").fill("200 broadcast")
            await expect(card.locator("li")).to_have_count(0)
            await card.get_by_label("Find").fill("station")
            await card.locator("li button").click()
            await person.tuned_to("100.100")
            await expect(person.field("Mode")).to_have_value("wfm")
            await expect(person.field("Squelch")).not_to_be_checked()
            await expect(person.field("Opens at (dBFS)")).to_be_disabled()

            # From its name on the spectrum.
            await person.field("Mode").select_option("cw")
            await person.field("Frequency (MHz)").fill("100.2")
            await person.field("Frequency (MHz)").press("Enter")
            await person.tuned_to("100.200")
            centre = (await desk.session())["configuration"]["centre_hz"]
            x, _ = await person.spot(0.5 + (100_100_000 - centre) / 2_048_000)
            y = (await person.page.locator(".live-spectrum").bounding_box())["y"] + 27
            await person.page.mouse.move(x + 8, y)
            await expect(person.page.locator(".live-spectrum")).to_have_css("cursor", "pointer")
            await person.page.mouse.click(x + 8, y)
            await person.tuned_to("100.100")
            await expect(person.field("Mode")).to_have_value("wfm")

            # A width that is narrower than the console can show, from somebody's own program.
            narrow = {**STATION, "name": "Narrow", "bandwidth_hz": 10}
            made = await _give(desk, "bookmarks.create", narrow)
            await person.page.evaluate("id => { location.hash += '/' + id; }", made["bookmark_id"])
            await expect(person.field("Width (kHz)")).to_have_value("0.05")
            await person.page.reload()
            await expect(person.field("Width (kHz)")).to_have_value("0.05")
            await expect(person.field("Mode")).to_have_value("wfm")

            # And one that is no longer there says so.
            await person.page.evaluate("location.hash += '/b_0123456789ABCDEFGHJKMNPQRS'")
            await expect(person.alert).to_have_text("This bookmark no longer exists.")

    run(check())


def test_a_bookmark_waits_until_it_is_clear_what_the_radio_does():
    """With a slow line the bookmark is there before the state of the radio, and only that
    says whether the radio has to go along."""

    async def check():
        async with started() as (_, desk, _visit, person):
            made = await _give(desk, "bookmarks.create", BEACON)
            now = asyncio.Event()

            async def slow(socket):
                server = socket.connect_to_server()
                held = []

                async def later():
                    await now.wait()
                    for message in held:
                        socket.send(message)
                    held.clear()

                waiting = asyncio.create_task(later())

                def on(message):
                    if waiting.done():
                        socket.send(message)
                    else:
                        held.append(message)

                server.on_message(on)
                socket.on_message(server.send)

            await person.page.route_web_socket("**/api/v1/stream", slow)
            address = f"#/console/{desk.places['device_id']}/{made['bookmark_id']}"
            await person.page.evaluate("place => { location.hash = place; }", address)
            await person.page.reload()
            await expect(person.page.get_by_text("Beacon, 145.500 MHz")).to_be_visible()
            await person.tuned_to("100.000")
            now.set()
            await person.tuned_to("145.500")
            await _centre(person, desk, lambda hz: abs(hz - 145_500_000) < 1_000_000)

    run(check())


async def _centre(person, desk, right):
    """Wait until the radio is tuned to where it should be."""
    for _ in range(50):
        centre = (await desk.session())["configuration"]["centre_hz"]
        if right(centre):
            return centre
        await person.page.wait_for_timeout(100)
    raise AssertionError(centre)


def test_a_sideband_is_heard_on_its_side():
    async def check():
        async with started() as (_, desk, _visit, person):
            level = person.reading("Level in the channel")

            async def channel(megahertz, mode, width):
                await person.field("Mode").select_option(mode)
                await person.field("Width (kHz)").fill(width)
                await person.field("Width (kHz)").press("Enter")
                await person.field("Frequency (MHz)").fill(megahertz)
                await person.field("Frequency (MHz)").press("Enter")

            # There is a carrier at 100.1 MHz.
            await channel("100.08", "usb", "30")
            await expect(level).to_contain_text(re.compile(MINUS + r"[12]\d\."))
            await channel("100.08", "lsb", "30")
            await expect(level).to_contain_text(re.compile(MINUS + r"[6-9]\d\."))

            # The radio goes along when it does not hear all of that side. It hears 920 kHz
            # to each side.
            before = (await desk.session())["configuration"]["centre_hz"]
            await channel(f"{(before + 880_000) / 1e6:.3f}", "lsb", "200")
            await person.page.wait_for_timeout(500)
            assert (await desk.session())["configuration"]["centre_hz"] == before
            await channel(f"{(before + 800_000) / 1e6:.3f}", "usb", "200")
            await _centre(person, desk, lambda hz: hz != before)

    run(check())


def test_a_frequency_can_be_typed_before_the_radio_has_said_what_it_takes():
    """That takes some moments when it is started for the first time."""

    async def check():
        async with console() as (_, desk, visit):
            person = await visit()

            def silent(socket):
                def on(message):
                    if isinstance(message, str) and "radio" in (told := json.loads(message)):
                        told["radio"]["capabilities"] = None
                        message = json.dumps(told)
                    socket.send(message)

                server = socket.connect_to_server()
                server.on_message(on)
                socket.on_message(server.send)

            await person.page.route_web_socket("**/api/v1/stream", silent)
            await person.open("alex", "#/console/" + desk.places["device_id"])
            await person.button("Start").click()
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await person.field("Frequency (MHz)").fill("145.5")
            await person.field("Frequency (MHz)").press("Enter")
            await _centre(person, desk, lambda hz: hz == 145_500_000)
            await person.field("Frequency (MHz)").fill("5000")
            await person.field("Frequency (MHz)").press("Enter")
            await expect(person.alert).to_contain_text("outside of what this radio")

    run(check())


def test_the_channel_is_saved_as_a_bookmark():
    async def check():
        async with started() as (p, desk, visit, person):
            await person.field("Frequency (MHz)").fill("100.4")
            await person.field("Frequency (MHz)").press("Enter")
            await person.field("Mode").select_option("am")
            card = person.page.locator("section", has=person.heading("Bookmarks"))
            await card.get_by_role("button", name="Save this channel").click()
            await expect(person.alert).to_have_text("A bookmark needs a name.")
            await expect(card.get_by_label("Name of the bookmark")).to_be_focused()
            await card.get_by_label("Name of the bookmark").fill("Tower")
            await card.get_by_label("Name of the bookmark").press("Enter")
            await expect(card.locator("li")).to_contain_text("Tower, 100.400 MHz")
            await expect(person.alert).to_have_text("")
            [made] = await _all(desk)
            assert (made["mode"], made["bandwidth_hz"], made["squelch_dbfs"]) == ("am", 9000, None)

            await p.person(desk.cookie, "vera", "viewer")
            viewer = await visit()
            await viewer.open("vera", "#/console/" + desk.places["device_id"])
            await viewer.page.get_by_role("button", name="Tune", exact=True).last.click()
            await viewer.tuned_to("100.400")
            await expect(viewer.button("Save this channel")).to_have_count(0)

    run(check())


def _bands(person, plan):
    """The table with the bands of this plan."""
    return person.page.get_by_role("table", name=f"Bands of {plan}", exact=True)


def test_the_plan_of_the_platform_can_be_used_and_copied():
    async def check():
        async with console() as (_, desk, visit):
            person = await visit()
            await person.open("alex", "#/bands")
            theirs = _row(person, "United Kingdom")
            await expect(theirs.get_by_role("button", name="Remove")).to_have_count(0)
            await expect(person.field("Plan in use")).to_have_value("")
            await theirs.get_by_role("button", name="Show its bands").click()
            await expect(person.heading("United Kingdom")).to_be_focused()
            await expect(person.page.get_by_text("To change it, copy it.")).to_be_visible()
            await expect(person.button("Edit")).to_have_count(0)
            await expect(_bands(person, "United Kingdom").locator("tbody tr")).to_have_count(50)
            await person.field("Plan in use").select_option(label="United Kingdom")
            await expect(theirs.get_by_text("in use")).to_be_visible()

            await theirs.get_by_role("button", name="Copy").click()
            await expect(person.heading("United Kingdom, copy")).to_be_visible()
            await expect(person.button("Edit")).to_have_count(50)
            assert len(await _all(desk, "band_plans")) == 2

    run(check())


def test_the_band_plan_in_use_is_seen_at_the_radio():
    async def check():
        async with console() as (_, desk, visit):
            person = await visit()
            await person.open("alex", "#/bands")
            await person.button("New plan").click()
            sheet = person.page.get_by_role("dialog")
            await person.field("Name").fill("Mine")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_have_text("“Where it holds” is missing.")
            await person.field("Where it holds").fill("Here")
            await person.field("Where it comes from").fill("Me")
            await person.field("Terms for passing it on").fill("None")
            await sheet.get_by_role("button", name="Save").click()
            await expect(person.page.get_by_text("This plan has no bands yet.")).to_be_visible()

            async def band(low, high, name, mode=""):
                await person.button("Add a band").click()
                await person.field("From (MHz)").fill(low)
                await person.field("Up to (MHz)").fill(high)
                await sheet.get_by_label("Name", exact=True).fill(name)
                await person.field("Mode").select_option(mode)
                await sheet.get_by_role("button", name="Save").click()

            await band("100", "146", "Everybody else")
            await expect(sheet).to_be_hidden()
            await expect(person.button("Add a band")).to_be_focused()
            await band("87.5", "101", "Broadcasting", "wfm")
            await expect(sheet.get_by_role("alert")).to_have_text(
                "It overlaps with “Everybody else”, 100.000 MHz to 146.000 MHz."
            )
            await person.field("Up to (MHz)").fill("100")
            await person.field("Meant").select_option("general")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            bands = _bands(person, "Mine").locator("tbody tr")
            await expect(bands.first).to_contain_text("Broadcast FM, 200 kHz")
            await expect(bands.nth(1)).to_contain_text("not settled who may listen")

            await person.field("Plan in use").select_option(label="Mine")
            await expect(_row(person, "Me").get_by_text("in use")).to_be_visible()
            await _row(person, "Me").get_by_role("button", name="Remove").first.click()
            await person.button("Remove it").click()
            alert = person.page.get_by_role("alert").filter(has_text="Something else needs this")
            await expect(alert).to_be_visible()

            await person.page.evaluate(
                "id => { location.hash = '#/console/' + id; }", desk.places["device_id"]
            )
            await person.button("Start").click()
            line = person.page.locator(".tuner-band")
            await expect(line).to_contain_text("Everybody else, 100.000 MHz to 146.000 MHz")
            await expect(person.button("Use its mode")).to_have_count(0)
            await person.field("Frequency (MHz)").fill("99.9")
            await person.field("Frequency (MHz)").press("Enter")
            await expect(line).to_contain_text(
                "Broadcasting, 87.500 MHz to 100.000 MHz; for everybody"
            )
            await person.button("Use its mode").click()
            await expect(person.field("Mode")).to_have_value("wfm")
            await expect(person.field("Width (kHz)")).to_have_value("200")
            await person.field("Frequency (MHz)").fill("150")
            await person.field("Frequency (MHz)").press("Enter")
            await expect(line).to_be_hidden()

    run(check())


def test_two_administrators_at_one_plan():
    async def check():
        async with console() as (p, desk, visit):
            made = await _give(desk, "band_plans.create", PLAN)
            desk.places["plan_id"] = made["plan_id"]
            person = await visit()
            await person.open("alex", "#/bands")
            mine = _row(person, "Mine")
            await mine.get_by_role("button", name="Show its bands").click()
            await expect(person.heading("Mine")).to_be_focused()
            theirs = [*PLAN["entries"], {"low_hz": 5 * 10**8, "high_hz": 6 * 10**8, "name": "New"}]
            bands = _bands(person, "Mine").locator("tbody tr")
            await expect(bands).to_have_count(2)
            await bands.first.get_by_role("button", name="Edit").click()
            await _give(desk, "band_plans.change", {**PLAN, "entries": theirs})
            sheet = person.page.get_by_role("dialog")
            await person.field("Name").fill("Radio")
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet.get_by_role("alert")).to_contain_text(
                "Save again to put your change"
            )
            await sheet.get_by_role("button", name="Save").click()
            await expect(sheet).to_be_hidden()
            # Both changes are there.
            entries = (await desk.ask("band_plans.read")).data["entries"]
            assert [one["name"] for one in entries] == ["Radio", "Everybody else", "New"]
            await bands.nth(1).get_by_role("button", name="Remove").click()
            await person.button("Remove it").click()
            await expect(bands).to_have_count(2)

            await mine.get_by_role("button", name="Copy").click()
            await expect(person.heading("Mine, copy")).to_be_visible()
            names = [plan["name"] for plan in await _all(desk, "band_plans")]
            assert names == ["Mine", "Mine, copy", "United Kingdom"]

            # Everybody else looks at them.
            await p.person(desk.cookie, "olga", "operator")
            other = await visit()
            await other.open("olga", "#/bands")
            await other.button("Show its bands").last.click()
            await expect(_bands(other, "United Kingdom")).to_be_visible()
            for name in ("New plan", "Copy", "Remove", "Edit", "Add a band"):
                await expect(other.button(name)).to_have_count(0)
            await expect(other.field("Plan in use")).to_have_count(0)

    run(check())


def test_everything_is_saved_and_taken_again():
    async def check():
        async with console() as (p, desk, visit):
            for body in (STATION, {**BEACON, "name": "=1+1"}):
                await _give(desk, "bookmarks.create", body)
            await _give(desk, "band_plans.create", PLAN)
            person = await visit()
            await person.open("alex", "#/bookmarks")

            async def saved(name):
                async with person.page.expect_download() as waiting:
                    await person.button(name).click()
                download = await waiting.value
                with open(await download.path(), "rb") as file:
                    return download.suggested_filename, file.read()

            name, whole = await saved("Save everything")
            assert name.endswith(".json")
            file = json.loads(whole)
            assert file["bookmarks"] == await _all(desk)
            assert file["band_plans"][0]["entries"][0]["name"] == "Broadcasting"
            name, table = await saved("Save the bookmarks as a table")
            assert name.endswith(".csv")
            rows = list(csv.DictReader(io.StringIO(table.decode("utf-8-sig"))))
            assert [row["name"] for row in rows] == ["Station", "'=1+1"]

            async def take(name, raw):
                await person.page.locator("input[type=file]").set_input_files(
                    {"name": name, "mimeType": "text/plain", "buffer": raw}
                )

            status = person.page.locator("section", has=person.heading("Files")).get_by_role(
                "status"
            )
            # From another platform: nothing of it is there any more.
            desk.places["bookmark_id"] = file["bookmarks"][0]["bookmark_id"]
            await desk.ask("bookmarks.remove")
            await take("all.json", whole)
            await expect(
                person.page.get_by_text("In this file: 2 bookmarks, 1 band plan.")
            ).to_be_visible()
            await person.button("Take it").click()
            await expect(status).to_have_text(
                "Added: 1 bookmark. Left as they were: 1 bookmark, 1 band plan."
            )
            now, before = (
                [{**one, "changed_at": None} for one in some]
                for some in (await _all(desk), file["bookmarks"])
            )
            assert now == before
            await expect(_row(person, "Station")).to_have_count(1)
            await expect(person.page.get_by_label("Take from a file")).to_be_focused()

            changed = table.decode().replace("Station", "Other").encode()
            over = person.field("Put what is in the file in the place of what is here")
            await take("table.csv", changed)
            await over.check()
            # Each file is asked about anew, also one that was not taken.
            await take("again.csv", changed)
            await expect(over).not_to_be_checked()
            await over.check()
            await person.button("Take it").click()
            await expect(status).to_have_text(
                "Replaced: 1 bookmark. Left as they were: 1 bookmark."
            )
            assert [one["name"] for one in await _all(desk)] == ["Other", "=1+1"]
            await take("table.csv", table)
            await expect(over).not_to_be_checked()

            # What is wrong is said, and where.
            await take("table.csv", b"name,frequency_hz,mode\nx,1,fm")
            await expect(person.alert.last).to_contain_text("Row 2 has no mode")
            await expect(person.button("Take it")).to_have_count(0)
            await take(
                "all.json",
                json.dumps({"bookmarks": [STATION, {**BEACON, "frequency_hz": -1}]}).encode(),
            )
            await person.button("Take it").click()
            await expect(person.alert.last).to_contain_text("bookmark number 2")
            await take("table.csv", "name,frequency_hz,mode\nCafé,1,am".encode("cp1252"))
            await expect(person.alert.last).to_contain_text("not written in UTF-8")
            await expect(person.button("Take it")).to_have_count(0)
            newer = {"bookmarks": [{**STATION, "v": 2}]}
            await take("all.json", json.dumps(newer).encode())
            await person.button("Take it").click()
            await expect(person.alert.last).to_contain_text("comes from a newer version")
            await expect(person.alert.last).to_contain_text("bookmark number 1")
            await take("all.json", b"{" + b" " * 8 * 1024 * 1024)
            await expect(person.alert.last).to_contain_text("larger than the platform takes")

            # The plans of a file are for administrators.
            await p.person(desk.cookie, "olga", "operator")
            other = await visit()
            await other.open("olga", "#/bookmarks")
            await other.page.locator("input[type=file]").set_input_files(
                {"name": "all.json", "mimeType": "application/json", "buffer": whole}
            )
            await expect(other.page.get_by_text("They are left out.")).to_be_visible()
            await other.button("Take it").click()
            await expect(other.page.get_by_text("Left as they were: 2 bookmarks.")).to_be_visible()

    run(check())
