"""The radio as a part of the app of Home Assistant, in a real browser.

The interface of the app is the real one (``bridge/biscuit_bridge/webui_app``), and so is the
platform beside it, with the Unix socket between them that the app's container has. What is
played is Home Assistant: the headers by which the Supervisor says who somebody is, and what
it does when the app changes its own options and asks to be started again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from aiohttp import web
from bench import CONSOLE, Certificates, Machine, platform, run, until
from multidict import CIMultiDict
from playwright.async_api import expect
from test_browser import SIGNALS, SIZE, Person, _browser, browser  # noqa: F401  (the fixture)
from test_gate import Gate
from test_nodes import another_machine, sdrctl_join

from biscuit_bridge.radio_sticks import ENABLED_OPTION, MACHINES_OPTION, STICK_OPTION, Sticks
from biscuit_bridge.supervisor import Access
from biscuit_bridge.webui import build_app
from biscuit_bridge.webui_app.radio import Radio
from cookie_jar_sdr.controller.notices import LISTENING
from cookie_jar_sdr.link.joining import NodeKey

ADMINISTRATORS = "system-admin"
#: Who sits in front of a browser, by the cookie ``who`` of the test.
PEOPLE = {
    "alex": ("4f1c0a5e8b7d4c2f9a3e6b1d0c8f7a52", "Alex Smith", ADMINISTRATORS),
    "sam": ("9e2b7c4d1a6f4b3e8c5d0a7f2b9e6c13", "Sam", ADMINISTRATORS),
    "kim": ("1a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6", "Kim", "system-users"),
}
SOCKET = "1-1.4"
OTHER_OPTIONS = {"log_level": "info", "mqtt_password": "!secret mqtt"}


class Runner:
    """The bridge, of which these tests want nothing."""

    def state_snapshot(self) -> dict[str, Any]:
        return {"node_id": "node-01", "name": "Cookie Jar", "transport": "ble", "counts": {}}


@web.middleware
async def as_home_assistant(request: web.Request, handler: Any) -> web.StreamResponse:
    """What the Supervisor does with a request before the app gets it: it throws away what
    a browser says about the user, and says it itself."""
    headers = CIMultiDict(
        (name, value)
        for name, value in request.headers.items()
        if not name.lower().startswith("x-remote-user-")
    )
    user_id, name, groups = PEOPLE[request.cookies.get("who", "alex")]
    headers["X-Remote-User-Id"] = user_id
    headers["X-Remote-User-Name"] = name.lower().replace(" ", "")
    headers["X-Remote-User-Display-Name"] = name
    headers["X-Remote-User-Groups"] = groups
    return await handler(request.clone(headers=headers))


class Home:
    """The app in its container, started as the Supervisor starts it: from its options."""

    def __init__(self, p: Any, options: dict[str, Any]) -> None:
        self.p = p
        self.options = options
        self.ports: dict[str, int | None] = {"8444/tcp": None}
        self.restarts = 0
        self.usb = p.paths.run / "usb"
        self.usb.mkdir()
        self.radio: Radio | None = None
        self._runner: web.AppRunner | None = None
        self._port = 0

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self._port}/app/"

    def plug(self, socket: str = SOCKET, serial: str = "00000001") -> str:
        """A stick in a USB socket, as Linux shows it. Gives the path of its folder."""
        folder = self.usb / socket
        folder.mkdir()
        words = {
            "idVendor": "0bda",
            "idProduct": "2838",
            "manufacturer": "Realtek",
            "product": "RTL2838UHIDIR",
            "serial": serial,
            "busnum": "1",
            "devnum": "7",
        }
        for name, word in words.items():
            (folder / name).write_text(word + "\n", "utf-8")
        return str(folder.resolve())

    def supervisor(
        self, _access: Access, method: str, path: str, _timeout: float, body: Any = None, **_: Any
    ) -> tuple[int, bytes]:
        if (method, path) == ("GET", "/addons/self/info"):
            about = {"options": self.options, "network": self.ports}
            return 200, json.dumps({"data": about}).encode()
        if (method, path) == ("POST", "/addons/self/options"):
            self.options = body["options"]
            self.ports = body.get("network", self.ports)
            return 200, b"{}"
        if (method, path) == ("POST", "/addons/self/restart"):
            self.restarts += 1
            return 200, b"{}"
        return 404, b"{}"

    async def start(self) -> None:
        sticks = Sticks(
            Access(),
            self.options.get(STICK_OPTION, ""),
            self.p.paths.run / "stick",
            folder=self.usb,
            root=str(self.usb.resolve()),
            exchange=self.supervisor,
            answers=lambda _: False,
        )
        self.sticks = sticks
        await asyncio.to_thread(sticks.begin)
        on = self.options.get(ENABLED_OPTION, False)
        self.radio = Radio(
            str(self.p.paths.api_socket) if on else "",
            str(CONSOLE[0]),
            sticks,
            machines=self.options.get(MACHINES_OPTION, False),
        )
        app = build_app(Runner(), radio=self.radio)
        app.middlewares.insert(0, as_home_assistant)
        self._runner = web.AppRunner(app, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self._port).start()
        self._port = self._runner.addresses[0][1]

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            await asyncio.to_thread(self.sticks.end)

    async def start_again(self) -> None:
        await self.stop()
        await self.start()


@contextlib.asynccontextmanager
async def home(*, on: bool = True, authority: Path | None = None, **description: Any):
    """The app with a stick, and the platform beside it. ``visit`` gives somebody in front
    of a browser, and at the end nothing may have gone wrong in any of them."""
    visitors = []
    async with platform(authority, in_house=True) as p, Machine(p.paths) as machine:
        machine.plug(**{"signals": SIGNALS, "noise_dbfs": -70, **description})
        house = Home(p, dict(OTHER_OPTIONS))
        stick = house.plug()
        house.options |= {ENABLED_OPTION: True, STICK_OPTION: stick} if on else {}
        house.machine = machine
        await house.start()
        try:
            async with browser() as chromium:

                async def visit(who: str = "alex", **options: Any) -> Person:
                    context = await chromium.new_context(**{"viewport": SIZE, **options})
                    await context.add_cookies([{"name": "who", "value": who, "url": house.address}])
                    visitors.append(Person(await context.new_page(), house.address))
                    return visitors[-1]

                yield house, visit
                assert [one.complaints for one in visitors] == [[] for _ in visitors]
        finally:
            await house.stop()


def menu(person: Person, name: str):
    return person.page.locator("#nav").get_by_role("link", name=name, exact=True)


def test_a_stick_is_chosen_in_the_app_and_the_radio_is_there_after_the_restart():
    async def check():
        async with home(on=False) as (house, visit):
            person = await visit()
            await person.page.goto(house.address + "#/system/changes")
            await expect(menu(person, "Set up")).to_be_visible()
            await expect(menu(person, "Receivers")).to_have_count(0)
            # The address of a page of the radio leads here while it is off.
            await person.page.goto(house.address + "#/radio/scanner")
            await expect(person.page.get_by_text("The radio is off")).to_be_visible()
            await menu(person, "Set up").click()
            row = person.page.locator(".biscuit-row", has_text="Realtek RTL2838UHIDIR")
            await expect(row).to_contain_text("serial 00000001, USB socket 1-1.4")

            await row.get_by_role("button", name="Use this stick").click()
            assert house.options == OTHER_OPTIONS, "one press is a question"
            await row.get_by_role("button", name="Press again: the app starts again").click()
            await expect(person.page.get_by_text("The app is starting again")).to_be_visible()
            await until(lambda: house.restarts)
            # Whoever cannot see the page hears it.
            said = person.page.locator("[role=status]", has_text="The app is starting again")
            await expect(said).to_be_focused()
            # The other options are as somebody wrote them, a reference to a secret too.
            stick = str((house.usb / SOCKET).resolve())
            assert house.options == {**OTHER_OPTIONS, ENABLED_OPTION: True, STICK_OPTION: stick}

            await house.start_again()
            await expect(person.page.get_by_text("The radio is on.")).to_be_visible(timeout=15000)
            await expect(row.get_by_text("in use")).to_be_visible()
            await person.page.get_by_role("link", name="Open the radio").click()
            await expect(person.heading("Receivers")).to_be_visible()
            # Whoever chose the stick has put it into service by that.
            await expect(person.page.get_by_role("link", name="Open the console")).to_be_visible()

            await menu(person, "Set up").click()
            await person.button("Switch the radio off").click()
            await person.button("Press again: the app starts again").click()
            await until(lambda: house.restarts == 2)
            assert house.options == {**OTHER_OPTIONS, ENABLED_OPTION: False}
            await house.start_again()
            await expect(person.page.get_by_text("The radio is off")).to_be_visible(timeout=15000)
            await expect(menu(person, "Receivers")).to_have_count(0)

    run(check())


def test_another_machine_is_let_in_from_the_app(tmp_path):
    """From a closed port to a radio at another place, by hand and with the real gate."""

    async def check():
        ours = Certificates(tmp_path / "certificates")
        async with home(authority=ours.alone[0]) as (house, visit):
            person = await visit()
            await person.page.goto(house.address + "#/radio/hardware")
            await expect(person.page.get_by_text("once there is a port for it")).to_be_visible()
            await expect(person.page.get_by_text("Add a machine")).to_have_count(0)
            await person.page.get_by_role("link", name="Open one under Set up").click()

            async with Gate(house.p.paths.run, ours.alone) as gate:
                port = person.page.get_by_label("Port", exact=True)
                await expect(port).to_have_value("8444")
                await port.fill(str(gate.port))
                await person.button("Open the port").click()
                await person.button("Press again: the app starts again").click()
                await until(lambda: house.restarts == 1)
                assert house.ports == {"8444/tcp": gate.port}
                await house.start_again()
                said = person.page.get_by_text(f"Port {gate.port} is open for them.")
                await expect(said).to_be_visible(timeout=15000)

                await person.page.get_by_role("link", name="Add a machine").click()
                await person.page.locator("summary", has_text="Add a machine").click()
                address = person.page.get_by_label("Address of this platform")
                await expect(address).to_have_value(gate.url)
                await person.page.get_by_label("Its name").fill("Shed")
                await person.button("Make the text").click()
                await person.button("Go on").click()
                text = person.page.get_by_label("Text for the new machine")
                await expect(text).to_be_visible()
                file = tmp_path / "node.json"
                assert (await sdrctl_join(file, await text.input_value()))[0] == 0

                row = person.page.get_by_role("row", name="Shed")
                await expect(row).to_contain_text("asks to join", timeout=10000)
                with another_machine(tmp_path) as paths:
                    async with Machine(paths, NodeKey.load(file)) as shed:
                        shed.plug(name="far")
                        await row.get_by_role("button", name="Let it in").click()
                        shown = person.page.locator("tr", has=person.button("Shut out"))
                        await expect(shown).to_contain_text("Shedconnected", timeout=10000)
                        await expect(person.page.locator(".subcard")).to_have_count(2)

            await menu(person, "Set up").click()
            await person.button("Close the port").click()
            await person.button("Press again: the app starts again").click()
            await until(lambda: house.restarts == 2)
            assert house.ports == {"8444/tcp": None}
            await house.start_again()
            closed = person.page.get_by_text("That port is closed now.")
            await expect(closed).to_be_visible(timeout=15000)

    run(check())


def test_the_menu_follows_the_radio_from_whatever_page_is_open():
    async def check():
        async with home(on=False) as (house, visit):
            person = await visit()
            await person.page.goto(house.address + "#/radio/setup")
            row = person.page.locator(".biscuit-row", has_text="Realtek RTL2838UHIDIR")
            await row.get_by_role("button", name="Use this stick").click()
            await row.get_by_role("button", name="Press again: the app starts again").click()
            await until(lambda: house.restarts)
            await menu(person, "Overview").click()
            await expect(person.heading("Overview")).to_be_visible()
            await house.start_again()
            await expect(menu(person, "Receivers")).to_be_visible(timeout=15000)

    run(check())


def test_a_stick_that_comes_back_has_to_be_taken_again():
    async def check():
        async with home() as (house, visit):
            person = await visit()
            await person.page.goto(house.address + "#/radio/setup")
            await expect(person.page.get_by_text("The radio is on.")).to_be_visible()
            shutil.rmtree(house.usb / SOCKET)
            waits = person.page.get_by_text("waits for its stick in USB socket 1-1.4")
            await expect(waits).to_be_visible(timeout=15000)
            # It stays away for so long that the app lets go of it.
            now = [0.0]
            house.sticks._clock = lambda: now[0]
            for now[0] in (0.0, 61.0):
                await asyncio.to_thread(house.sticks.look)
            assert STICK_OPTION not in house.options

            house.plug()
            back = person.page.get_by_text("its stick is in USB socket 1-1.4 again")
            await expect(back).to_be_visible(timeout=15000)
            row = person.page.locator(".biscuit-row", has_text="Realtek RTL2838UHIDIR")
            await row.get_by_role("button", name="Use this stick").click()
            await row.get_by_role("button", name="Press again: the app starts again").click()
            await until(lambda: house.restarts)
            await house.start_again()
            await expect(person.page.get_by_text("The radio is on.")).to_be_visible(timeout=15000)

    run(check())


def test_the_bar_of_the_sound_covers_nothing_of_the_menu():
    async def check():
        async with home() as (house, visit):
            person = await visit(viewport={"width": 1280, "height": 600})
            await person.page.goto(house.address + "#/radio/receivers")
            await expect(person.heading("Receivers")).to_be_visible()
            # The bar as it is while somebody listens.
            await person.page.locator(".sound-bar").evaluate("(bar) => { bar.hidden = false; }")
            nav = person.page.locator("#nav")
            await nav.evaluate("(menu) => { menu.scrollTop = menu.scrollHeight; }")
            last = await nav.get_by_role("link").last.bounding_box()
            bar = await person.page.locator(".sound-bar").bounding_box()
            assert last["y"] + last["height"] <= bar["y"]
            assert bar["y"] + bar["height"] <= 600

    run(check())


def test_the_pages_of_the_radio_are_pages_of_the_app():
    async def check():
        async with home() as (house, visit):
            person = await visit()
            # A page of the radio can be the first one that is opened.
            await person.page.goto(house.address + "#/radio/receivers")
            await expect(person.heading("Receivers")).to_be_visible()
            assert await person.page.title() == "The Cookie Jar — Receivers"
            await expect(menu(person, "Receivers")).to_have_attribute("aria-current", "page")
            await expect(menu(person, "Overview")).to_be_visible()

            await person.page.get_by_role("link", name="Open the console").click()
            await person.button("Start").click()
            # The picture comes over the connection that needs a ticket.
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await expect(menu(person, "Receivers")).to_have_attribute("aria-current", "page")
            assert "#/radio/console/d_" in person.page.url

            for name in ("Scanner", "Activity", "Bookmarks", "Band plans", "Hardware"):
                await menu(person, name).click()
                await expect(person.heading(name)).to_be_visible()
                await expect(menu(person, name)).to_have_attribute("aria-current", "page")
                await expect(person.page.locator("#view")).to_be_focused()
            # Nobody can let a machine in from here.
            await expect(person.button("Add a machine")).to_have_count(0)

            # The radio goes on while the app shows something else, and can be stopped after.
            await menu(person, "What's new").click()
            await expect(person.heading("What's new")).to_be_visible()
            await menu(person, "Receivers").click()
            state = person.page.locator(".receiver .pill").last
            await expect(state).to_have_text("in use")
            await person.page.get_by_role("button", name=re.compile("^Stop ")).click()
            await expect(state).to_have_text("ready")

    run(check())


def test_everybody_is_who_home_assistant_says_and_nobody_else():
    async def check():
        async with home() as (house, visit):
            alex, sam = await visit(), await visit("sam")
            for person in (alex, sam):
                await person.page.goto(house.address + "#/radio/receivers")
                await person.page.get_by_role("link", name="Open the console").click()
            await alex.button("Start").click()
            await expect(alex.reading("Level in the channel")).to_contain_text("dBFS")
            await expect(sam.page.get_by_text("alex-smith")).to_be_visible()
            await expect(sam.button("Start")).to_have_count(0)

            # Somebody who is no administrator of Home Assistant gets nothing of it.
            kim = await visit("kim")
            await kim.page.goto(house.address + "#/radio/receivers")
            refused = "The radio is for administrators of Home Assistant."
            await expect(kim.page.get_by_text(refused)).to_be_visible()
            await menu(kim, "Set up").click()
            await expect(kim.page.get_by_text("Only Home Assistant administrators")).to_be_visible()

    run(check())


def test_what_holds_for_everybody_is_asked_for_once_more():
    async def check():
        async with home() as (house, visit):
            person = await visit()
            await person.page.goto(house.address + "#/radio/bands")
            card = person.page.locator("section.card", has=person.heading("Notices"))
            # One for each notice, and this is the first of them.
            await card.get_by_role("button", name="Read and accept").first.click()
            sheet = person.page.get_by_role("dialog", name=LISTENING.title)
            await sheet.get_by_role("button", name="I accept this for the platform").click()
            sure = person.page.get_by_role("dialog", name="Please confirm")
            await expect(sure).to_contain_text("does not ask again")
            assert not house.p.controller.streams._rule.accepted
            await sure.get_by_role("button", name="Go on").click()
            await expect(card).to_contain_text("accepted by alex-smith")

    run(check())


def test_a_break_of_the_connection_is_said_on_the_page_and_ends_by_itself():
    async def check():
        async with home() as (house, visit):
            person = await visit()
            await person.page.goto(house.address + "#/radio/receivers")
            await expect(person.heading("Receivers")).to_be_visible()
            lost = person.page.get_by_text("The radio is not answering. Trying again.")
            await expect(lost).to_be_hidden()
            await person.page.route("**/api/radio/ticket", lambda route: route.abort())
            await house.radio.shut(None)
            await expect(lost).to_be_visible()
            # On another page of the radio it is said as well.
            await menu(person, "Bookmarks").click()
            await expect(lost).to_be_visible()
            await person.page.unroute("**/api/radio/ticket")
            await expect(lost).to_be_hidden(timeout=15000)

    run(check())
