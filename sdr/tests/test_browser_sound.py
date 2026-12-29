"""What a browser really plays: the console, from the station to the loudspeaker."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import math
import re

import numpy as np
import pytest
import test_browser
from bench import run, until
from playwright.async_api import expect
from sound import tone_in
from test_browser import _browser, console, started  # noqa: F401  (the fixture)
from test_browser_scanner import STAYING, scanning
from test_sound import FIRST, PLAN, SECOND, open_ears

from cookie_jar_sdr.api.console import Console
from cookie_jar_sdr.controller.notices import LISTENING

#: A radio, a page and a loudspeaker at once are much work, and none of it may be late. So no
#: two of these are run at the same time, if ``--dist loadgroup`` is said.
pytestmark = pytest.mark.xdist_group("sound")

ON_AIR = {
    "signals": [
        {"hz": 100_200_000, "dbfs": -40.0, "mode": "nfm", "tone_hz": 1_200.0},
        {"hz": 99_800_000, "dbfs": -40.0, "mode": "am", "tone_hz": 700.0},
    ],
    "noise_dbfs": -70,
}
#: Everything that goes to the loudspeaker is written down, too: in the thread of the sound
#: card, so that nothing of it is missed while the page has much to do. The loudspeaker begins
#: only when that is ready, or the beginning of the sound would be missed.
RECORD = """
const { connect } = AudioNode.prototype;
const { resume } = AudioContext.prototype;
const ready = new WeakMap();
AudioContext.prototype.resume = async function () {
  await ready.get(this);
  return resume.call(this);
};
window.heard = [];
AudioNode.prototype.connect = function (to, ...more) {
  if (to instanceof AudioDestinationNode && this instanceof GainNode) {
    const { context } = this;
    window.loudspeaker = context;
    context.suspend();
    ready.set(context, context.audioWorklet.addModule("/assets/tape.js").then(() => {
      const tape = new AudioWorkletNode(context, "tape");
      tape.port.onmessage = ({ data }) => window.heard.push(data);
      connect.call(connect.call(this, tape), to);
    }));
  }
  return connect.call(this, to, ...more);
};
"""
TAPE = """
registerProcessor("tape", class extends AudioWorkletProcessor {
  constructor() {
    super();
    // When the loudspeaker stops, what is still held here is lost: a hundredth of a second.
    this.held = new Float32Array(512);
    this.length = 0;
  }
  process([[samples]]) {
    this.held.set(samples ?? new Float32Array(128), this.length);
    this.length += 128;
    if (this.length === this.held.length) {
      this.port.postMessage(this.held);
      this.length = 0;
    }
    return true;
  }
});
"""
TAKE = """() => {
  const pieces = window.heard.splice(0);
  const all = new Float32Array(pieces.reduce((sum, one) => sum + one.length, 0));
  pieces.reduce((place, one) => (all.set(one, place), place + one.length), 0);
  const bytes = new Uint8Array(all.buffer);
  let text = "";
  for (let at = 0; at < bytes.length; at += 32768) {
    text += String.fromCharCode(...bytes.subarray(at, at + 32768));
  }
  return [btoa(text), window.loudspeaker?.sampleRate];
}"""


#: What has the focus, and whether the bar covers it.
COVERED = """() => {
  const el = document.activeElement;
  const bar = document.querySelector(".sound-bar");
  const all = [...document.querySelectorAll("*")].indexOf(el);
  const name = `${all} ${el.tagName} ${el.id} ${el.textContent.slice(0, 30)}`;
  const [low, high] = [el, bar].map((one) => one.getBoundingClientRect());
  const covered = !bar.contains(el) && low.bottom > high.top + 1;
  return [name, covered && [low.top, low.bottom, high.top, innerHeight, scrollY]];
}"""
RANGES = [
    {"low_hz": 99_500_000, "high_hz": 99_950_000, "mode": "am", "bandwidth_hz": 10_000},
    {"low_hz": 100_050_000, "high_hz": 100_500_000, "mode": "nfm"},
]


class WithTape(Console):
    """The console, and one file more."""

    def __init__(self, folders):
        super().__init__(folders)
        self._files["/assets/tape.js"] = (TAPE.encode(), "text/javascript", "tape")


@pytest.fixture(autouse=True)
def _tape(monkeypatch):
    monkeypatch.setattr(test_browser, "Console", WithTape)


class Listener:
    """A person who hears."""

    def __init__(self, person):
        self.person, self.page = person, person.page
        self.bar = self.page.get_by_role("region", name="Sound")
        self.state = self.bar.locator(".sound-state")
        #: What is said to somebody who does not see it.
        self.news = self.bar.get_by_role("status")
        self.level = self.bar.locator(".sound-level")
        self.mute = self.bar.get_by_role("button", name="Mute")
        self.listen = person.button("Listen")

    async def hears(self, seconds=1.0, *, anew=True):
        """What comes out from now on, and at what rate."""
        if anew:
            await self.page.evaluate(TAKE)
        await asyncio.sleep(seconds)
        text, rate = await self.page.evaluate(TAKE)
        return np.frombuffer(base64.b64decode(text), "<f4"), rate

    async def hears_tone(self, hertz, *, above=25):
        # As long as it takes: a machine that is busy with something else loses samples.
        async with asyncio.timeout(30):
            while True:
                sound, rate = await self.hears()
                if steady(sound, rate, hertz) > above:
                    return np.sqrt(2 * np.mean(sound**2))

    async def loudspeaker(self, state):
        """Wait until it is like this. What there was has a moment to fade away."""
        await until(lambda: self.page.evaluate(f"window.loudspeaker.state === '{state}'"))

    async def is_silent(self):
        async with asyncio.timeout(10):
            while np.abs((await self.hears(0.5))[0]).max(initial=0) > 1e-4:
                pass


@contextlib.asynccontextmanager
async def listening(*, ears=True, **description):
    """Somebody at the console of a radio that works, tuned to the first station."""
    async with started(**{**ON_AIR, **description}) as (p, desk, visit, person):
        if ears:
            await open_ears(p, desk.cookie)
        await person.page.add_init_script(RECORD)
        await person.page.reload()
        await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
        await person.field("Sample rate").select_option("1024000")
        await tune(person, "100.2", "nfm")
        yield p, desk, visit, Listener(person)


def steady(sound, rate, hertz):
    """How clear this tone is in the worst quarter of a second. It is played a trace faster
    or slower, so its frequency is looked for: from one sixteenth to the next, because in a
    longer time it can turn by more than half a wave, which looks like the other way."""
    length = int(rate / 16)
    turned = np.exp(-2j * np.pi * hertz / rate * np.arange(4 * length))
    found = []
    for place in range(0, len(sound) - 4 * length, 2 * length):
        piece = sound[place : place + 4 * length]
        if not piece.any():
            return -math.inf
        parts = (piece * turned).reshape(4, length).mean(axis=1)
        beside = np.angle(np.vdot(parts[:-1], parts[1:])) / 2 / np.pi / length * rate
        if abs(beside) > 0.006 * hertz + 1:
            # Another tone, or one that begins or ends here.
            return -math.inf
        found.append(tone_in(piece, rate, hertz + beside)[1])
    return min(found)


async def tune(person, megahertz, mode):
    await person.field("Mode").select_option(mode)
    await person.field("Frequency (MHz)").fill(megahertz)
    await person.field("Frequency (MHz)").press("Enter")


def test_a_station_is_heard_without_a_break_on_every_page():
    async def check():
        async with listening() as (_, desk, _visit, one):
            await expect(one.bar).to_be_hidden()
            await expect(one.listen).to_have_attribute("aria-pressed", "false")
            await one.listen.click()
            await expect(one.listen).to_have_attribute("aria-pressed", "true")
            await expect(one.state).to_have_text("You hear it.")
            radio = one.bar.get_by_role("link")
            await expect(radio).to_contain_text("100.200 MHz, Narrow FM, ")
            await one.hears_tone(1_200)
            sound, rate = await one.hears(4)
            assert len(sound) > 3 * rate
            assert steady(sound, rate, 1_200) > 25

            # Another page changes nothing.
            await one.page.get_by_role("link", name="Bookmarks").click()
            await expect(one.person.heading("Bookmarks")).to_be_visible()
            assert steady(*await one.hears(2), 1_200) > 25
            await expect(one.bar).not_to_contain_text("interruption")
            await expect(one.level).to_contain_text("dBFS")
            await radio.click()
            await expect(one.listen).to_have_attribute("aria-pressed", "true")
            assert steady(*await one.hears(), 1_200) > 25

            await one.bar.get_by_role("button", name="Stop listening").click()
            await expect(one.bar).to_be_hidden()
            await expect(one.page.get_by_role("main")).to_be_focused()
            await expect(one.listen).to_have_attribute("aria-pressed", "false")
            await one.loudspeaker("suspended")
            assert (await desk.look())["status"]["session_id"]

    run(check())


def test_the_sound_follows_the_channel():
    async def check():
        async with listening() as (_, desk, _visit, one):
            await one.page.locator(".live-spectrum").focus()
            await one.page.keyboard.press("l")
            await one.hears_tone(1_200)
            await tune(one.person, "99.8", "am")
            await expect(one.bar.get_by_role("link")).to_contain_text("99.800 MHz, AM, ")
            await one.hears_tone(700)

            # A squelch above it.
            await one.page.get_by_role("checkbox", name="Squelch").check()
            await one.person.field("Opens at (dBFS)").fill("-10")
            await one.person.field("Opens at (dBFS)").press("Enter")
            await expect(one.state).to_have_text("Silent: the channel is below its squelch.")
            await one.is_silent()
            await one.page.get_by_role("checkbox", name="Squelch").uncheck()
            await one.hears_tone(700)

            # The radio goes elsewhere, and comes back.
            await desk.change(centre_hz=104_500_000)
            await expect(one.state).to_have_text("The radio is tuned to another place.")
            await one.is_silent()
            await desk.change(centre_hz=100_000_000)
            await expect(one.state).to_have_text("You hear it.")
            await one.hears_tone(700)

            await tune(one.person, "99.8", "wfm")
            await one.person.field("Width (kHz)").fill("5000")
            await one.person.field("Width (kHz)").press("Enter")
            await expect(one.state).to_have_text(re.compile("^(The channel is too wide|Silent)"))
            await one.person.button("Stop").click()
            await tune(one.person, "100.2", "nfm")
            await expect(one.state).to_have_text("The radio is not at work.")
            await one.person.button("Start").click()
            await one.hears_tone(1_200)

    run(check())


def test_the_volume_and_the_mute_are_those_of_this_browser():
    async def check():
        async with listening() as (_, _desk, _visit, one):
            await one.listen.click()
            before = await one.hears_tone(1_200)
            volume = one.bar.get_by_role("slider", name="Volume")
            await expect(volume).to_have_value("60")
            await volume.fill("30")
            await asyncio.sleep(0.3)
            assert await one.hears_tone(1_200) == pytest.approx(before / 4, rel=0.05)
            await one.mute.click()
            await expect(one.mute).to_have_attribute("aria-pressed", "true")
            await expect(one.state).to_have_text("Muted.")
            await one.is_silent()
            await volume.fill("100")
            await one.is_silent()
            await one.mute.click()
            assert await one.hears_tone(1_200) == pytest.approx(before / 0.36, rel=0.05)
            await one.page.reload()
            await one.listen.click()
            await expect(volume).to_have_value("100")
            await one.hears_tone(1_200)

    run(check())


def test_nothing_is_heard_before_the_notice_is_accepted():
    async def check():
        async with listening(ears=False) as (p, desk, visit, one):
            await one.listen.click()
            await expect(one.state).to_contain_text("An administrator has to accept the notice")
            await one.bar.get_by_role("button", name="Read the notice").click()
            sheet = one.page.get_by_role("dialog", name=LISTENING.title)
            for paragraph in LISTENING.text:
                await expect(sheet.get_by_text(paragraph)).to_be_visible()
            await sheet.get_by_role("button", name="Cancel").click()
            help_button = one.bar.get_by_role("button", name="Read the notice")
            await expect(help_button).to_be_focused()
            assert not p.controller.streams._rule.accepted
            await help_button.press("Enter")
            await sheet.get_by_role("button", name="I accept this for the platform").click()
            await expect(sheet).to_be_hidden()
            # There is no plan yet that says what is meant for everyone.
            await expect(one.state).to_contain_text("does not say that this is meant for everyone")
            await expect(help_button).to_be_hidden()
            plan = (await p.ask("band_plans.create", PLAN, cookie=desk.cookie)).data
            await p.ask("settings.change", {"band_plan": plan["plan_id"]}, cookie=desk.cookie)
            # It is asked for again by itself.
            await one.hears_tone(1_200)
            await expect(one.state).to_have_text("You hear it.")
            # What the plan calls private stays silent, and what follows does not.
            await tune(one.person, "101.5", "nfm")
            await expect(one.state).to_contain_text("does not say that this is meant for everyone")
            await one.is_silent()
            await tune(one.person, "100.2", "nfm")
            await one.hears_tone(1_200)

            # An operator can only be told. Somebody who may only look has no such button.
            await one.page.get_by_role("link", name="Band plans").click()
            card = one.page.locator("section.card", has=one.person.heading("Notices"))
            await expect(card).to_contain_text("Listening to radio: accepted by alex, ")
            await card.get_by_role("button", name="Take it back").click()
            await card.get_by_role("button", name="Take it back and end it").click()
            # There is another one, about decoders.
            card = card.locator("[data-notice]", has_text=LISTENING.title)
            await expect(card).to_contain_text("nobody has accepted this, so it is off")
            await expect(card.get_by_role("button", name="Read and accept")).to_be_focused()
            await expect(one.state).to_contain_text("An administrator has to accept the notice")
            await one.is_silent()

            await p.person(desk.cookie, "lee", "operator")
            await p.person(desk.cookie, "kim", "viewer")
            for name in ("lee", "kim"):
                other = await visit()
                await other.open(name, "#/console/" + desk.places["device_id"])
                await expect(other.heading("Squelch")).to_be_visible()
                if name == "kim":
                    await expect(other.button("Listen")).to_have_count(0)
                    continue
                await other.button("Listen").click()
                news = other.page.get_by_role("region", name="Sound").get_by_role("status")
                await expect(news).to_contain_text("It is under Band plans.")
                await expect(other.button("Read the notice")).to_be_hidden()
                await other.page.get_by_role("link", name="Band plans").click()
                await expect(other.heading("Band plans")).to_be_visible()
                await expect(other.heading("Notices")).to_have_count(0)

            await card.get_by_role("button", name="Read and accept").click()
            await sheet.get_by_role("button", name="I accept this for the platform").click()
            await expect(card).to_contain_text("accepted by alex")
            await card.get_by_text("What it says").click()
            await expect(card.get_by_text(LISTENING.text[0])).to_be_visible()

    run(check())


def test_a_break_of_the_line_and_of_the_loudspeaker():
    async def check():
        async with listening() as (p, _desk, _visit, one):
            await one.listen.click()
            await one.hears_tone(1_200)
            for stream in list(p.controller.streams._pages):
                stream.finish("unavailable")
            await expect(one.person.page.locator("#line")).to_have_text("Connected")
            await one.hears_tone(1_200)
            # Or more, on a machine that has too much to do.
            await expect(one.level).to_have_text(re.compile(r"dBFS, \d+ interruptions?$"))

            # A telephone call, or a browser that lets a page make no sound by itself.
            await one.page.evaluate("window.loudspeaker.suspend()")
            helps = one.bar.get_by_role("button", name="Let it sound")
            await expect(helps).to_be_visible()
            await expect(one.state).to_have_text("This browser holds the sound back.")
            await expect(one.news).to_have_text("This browser holds the sound back.")
            await expect(one.level).to_be_empty()
            # Meanwhile the platform sends no sound that nobody hears.
            await asyncio.sleep(2.5)
            await helps.press("Enter")
            await expect(one.state).to_have_text("You hear it.")
            await expect(one.mute).to_be_focused()
            await one.hears_tone(1_200)
            await expect(one.level).to_have_text(re.compile(r"dBFS, \d+ interruptions?$"))
            await expect(one.news).to_have_text("You hear it.")

            await one.page.get_by_role("link", name="My account").click()
            await one.person.button("Sign out").click()
            await expect(one.person.field("Name")).to_be_visible()
            await expect(one.bar).to_have_count(0)
            await one.loudspeaker("closed")

    run(check())


def test_somebody_listens_along_with_a_scan():
    """To whatever it stays with, and to nothing in between."""

    async def check():
        # The first one is a little stronger, so the scan stays with it first.
        first, second = ON_AIR["signals"]
        signals = [first, second | {"dbfs": -43.0}]
        async with scanning(signals=signals, noise_dbfs=-70) as s:
            await open_ears(s.p, s.desk.cookie)
            job_id = await s.scan(ranges=RANGES, timing=STAYING)
            person = await s.visit()
            await person.page.add_init_script(RECORD)
            await person.open("alex", "#/scanner")
            one = Listener(person)
            await expect(one.listen).to_have_attribute("aria-pressed", "false")
            await one.listen.click()
            await one.hears_tone(1_200)
            await expect(one.state).to_have_text("You hear it.")
            what = one.bar.get_by_role("link")
            await expect(what).to_have_text(re.compile(r"^Scan, 100\.\d{3,4} MHz, Narrow FM, "))

            await person.button("Go on").click()
            await one.hears_tone(700)
            await expect(what).to_have_text(re.compile(r"^Scan, 99\.\d{3,4} MHz, AM, "))
            await person.page.get_by_role("link", name="Bookmarks").click()
            assert steady(*await one.hears(), 700) > 25
            await what.click()
            await expect(one.listen).to_have_attribute("aria-pressed", "true")

            await person.button("Go on").click()
            await expect(one.state).to_have_text("Waits for a signal.")
            await expect(one.bar).not_to_contain_text("interruption")
            await one.is_silent()
            await expect(one.listen).to_have_attribute("aria-pressed", "true")
            # The scan is over, and so is the sound. The bar goes away with what had the focus.
            await one.mute.focus()
            await s.ask("scan_jobs.control", {"action": "stop"}, places={"job_id": job_id})
            await expect(one.bar).to_be_hidden()
            await expect(person.page.get_by_role("main")).to_be_focused()

            # Somebody who may only look does not hear a scan either.
            await s.p.person(s.desk.cookie, "kim", "viewer")
            await s.scan(ranges=RANGES, timing=STAYING)
            other = await s.visit()
            await other.open("kim", "#/scanner")
            await expect(other.page.get_by_text("stays with a signal")).to_be_visible()
            await expect(other.button("Listen")).to_have_count(0)

    run(check())


def test_a_radio_that_is_gone_is_not_heard():
    """Whatever page is open, the bar says so: nothing else there speaks of the sound."""

    async def check():
        async with listening() as (_, desk, _visit, one):
            await one.listen.click()
            await one.hears_tone(1_200)
            await one.page.get_by_role("link", name="Bookmarks").click()
            await expect(one.state).to_have_text("You hear it.")
            await desk.machine.stop_relay()
            offline = "The machine with this radio is not connected."
            await expect(one.state).to_have_text(offline)
            await expect(one.level).to_be_empty()
            await expect(one.news).to_have_text(offline)
            desk.machine.start_relay()
            await one.hears_tone(1_200)
            await expect(one.news).to_have_text("You hear it.")
            desk.machine.unplug()
            await expect(one.state).to_have_text("The radio is gone. Check its plug.")
            await expect(one.level).to_be_empty()

    run(check())


def test_the_sound_begins_and_ends_without_a_crack():
    async def check():
        async with listening() as (p, _desk, _visit, one):

            async def cracks(work):
                """How far the sound departs from a straight line, from one value to the next."""
                await one.page.evaluate(TAKE)
                await work()
                sound, quietest = np.zeros(0, "<f4"), 1.0
                async with asyncio.timeout(10):
                    # Until there is a beginning, or an end, in it.
                    while quietest > 1e-4 or np.abs(sound).max(initial=0) < 0.05:
                        more, rate = await one.hears(0.6, anew=False)
                        sound = np.concatenate((sound, more))
                        whole = sound[: len(sound) // 100 * 100].reshape(-1, 100)
                        quietest = np.abs(whole).max(axis=1).min(initial=1)
                bend = np.abs(np.diff(sound, 2)).max()
                return bend / (np.abs(sound).max() * (2 * math.pi * 1_200 / rate) ** 2)

            # A tone alone bends by as much as this.
            assert await cracks(one.listen.click) < 2
            await one.hears_tone(1_200)

            async def cut():
                for stream in list(p.controller.streams._pages):
                    stream.finish("unavailable")
                await one.page.get_by_text("Offline, trying again").wait_for()

            assert await cracks(cut) < 2
            await one.hears_tone(1_200)
            assert await cracks(one.bar.get_by_role("button", name="Stop listening").click) < 2

    run(check())


def test_a_question_does_not_outlive_what_it_was_asked_for():
    """Neither the sign-in, or somebody would accept it in the name of another one, nor the
    scan that somebody wanted to hear."""

    async def check():
        async with scanning(**ON_AIR) as s:
            person = await s.visit()
            await person.open("alex", "#/scanner")
            one = Listener(person)
            job_id = await s.scan(ranges=RANGES, timing=STAYING)
            await one.listen.click()
            helps = one.bar.get_by_role("button", name="Read the notice")
            sheet = person.page.get_by_role("dialog", name=LISTENING.title)
            await expect(helps).to_be_visible()
            await helps.dblclick()
            await expect(sheet).to_have_count(1)

            other = await person.page.context.new_page()
            await other.goto(s.p.address + "/#/account")
            await other.get_by_role("button", name="Sign out").click()
            await expect(person.field("Name")).to_be_focused()
            await expect(sheet).to_have_count(0)
            await other.close()

            await person.sign_in("alex")
            await one.listen.click()
            await helps.click()
            await s.ask("scan_jobs.control", {"action": "stop"}, places={"job_id": job_id})
            await expect(one.bar).to_be_hidden()
            assert not s.p.controller.streams._rule.accepted
            await sheet.get_by_role("button", name="I accept this for the platform").click()
            await expect(sheet).to_have_count(0)
            await until(lambda: s.p.controller.streams._rule.accepted)

    run(check())


def test_the_bar_covers_nothing_that_has_the_focus():
    async def check():
        async with listening() as (_, _desk, _visit, one):
            await one.listen.click()
            await one.hears_tone(1_200)
            for width, height in ((320, 640), (1280, 500)):
                await one.page.set_viewport_size({"width": width, "height": height})
                await one.page.evaluate("document.activeElement.blur(); scrollTo(0, 0)")
                seen = set()
                for _ in range(60):
                    await one.page.keyboard.press("Tab")
                    name, below = await one.page.evaluate(COVERED)
                    if name in seen:
                        break
                    seen.add(name)
                    if below:  # a notice above it may just have moved it
                        await one.page.keyboard.press("Shift+Tab")
                        await one.page.keyboard.press("Tab")
                        _, below = await one.page.evaluate(COVERED)
                    assert not below, (width, name, below)
                assert len(seen) > 30

    run(check())


def test_two_channels_of_one_radio_for_two_people():
    async def check():
        async with listening() as (p, desk, visit, one):
            await one.listen.click()
            await p.person(desk.cookie, "lee", "operator")
            person = await visit()
            await person.page.add_init_script(RECORD)
            await person.open("lee", "#/console/" + desk.places["device_id"])
            await tune(person, "99.8", "am")
            other = Listener(person)
            await other.listen.click()
            await other.hears_tone(700)
            await one.hears_tone(1_200)

    run(check())


#: There is no tape in the thread of the sound card without a secure connection, so this
#: writes down which pieces are played when: they have to follow each other to the value.
PLAY = """async () => {
  const { Player } = await import("/assets/audio.js");
  const player = new Player();
  const start = AudioBufferSourceNode.prototype.start;
  window.pieces = [];
  AudioBufferSourceNode.prototype.start = function (at) {
    window.pieces.push([at, this.buffer.length, this.buffer.sampleRate]);
    start.call(this, at);
  };
  await new Promise((pressed) => addEventListener("click", pressed, { once: true }));
  player.start();
  window.loudspeaker = player.context;
  setInterval(() => player.play(new Float32Array(720), 12000), 60);
  return [isSecureContext, typeof player.context.audioWorklet];
}"""


def test_a_page_without_a_secure_connection_plays_as_well():
    async def check():
        async with console() as (p, _desk, visit):
            person = await visit()
            page = person.page

            async def elsewhere(route):
                # The platform answers only under addresses of its own machine.
                path = route.request.url.removeprefix("http://radio.test")
                await route.fulfill(response=await route.fetch(url=p.address + path))

            await page.route("http://radio.test/**", elsewhere)
            await page.goto("http://radio.test/")
            plays = asyncio.create_task(page.evaluate(PLAY))
            await asyncio.sleep(0.5)
            await page.mouse.click(5, 5)
            assert await plays == [False, "undefined"]
            await until(lambda: page.evaluate("window.loudspeaker?.state === 'running'"))
            await asyncio.sleep(1)
            pieces = await page.evaluate("window.pieces")
            assert len(pieces) > 10
            ends = [round(at * rate) + length for at, length, rate in pieces]
            assert [round(at * rate) for at, _, rate in pieces[1:]] == ends[:-1]
            # That this header needs one is said by the browser, and nothing else.
            [complaint] = person.complaints
            assert "Cross-Origin-Opener-Policy header has been ignored" in complaint
            person.complaints.clear()

    run(check())


def test_the_stations_are_those_of_the_other_tests():
    assert (FIRST.frequency_hz, SECOND.frequency_hz) == tuple(s["hz"] for s in ON_AIR["signals"])
