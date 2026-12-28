"""ESP32 boards in the whole platform: what a person sees of them, and the scanner."""

from __future__ import annotations

import contextlib

import pytest
from bench import Machine, Searching, platform, run, until
from desk import Desk
from espboard import SIGNAL_DBFS, SIGNAL_HZ, Board
from page import page
from playwright.async_api import expect
from test_browser import _browser, console  # noqa: F401  (the fixture)
from test_scans import Scanning
from test_stream import level, strongest

from cookie_jar_sdr.contracts import Flag
from cookie_jar_sdr.interface import stream

FAST = 80_000_000


@contextlib.asynccontextmanager
async def one_board(*way, **faults):
    """A platform with one board in service, and its administrator."""
    board = Board(*way, **faults)
    try:
        async with platform() as p:
            machine = Machine(p.paths)
            board.beside(machine)
            async with machine:
                admin = await p.administrator()

                async def found():
                    return (await p.ask("devices.list", cookie=admin)).data["radios"]

                (radio,) = await until(found)
                desk = Desk(p, admin, radio["device"]["device_id"])
                assert (await desk.ask("devices.change", {"enabled": True})).status == 200
                yield p, machine, desk, board
    finally:
        board.pull()


def test_a_board_says_what_it_is_once_it_was_open():
    async def check():
        async with one_board("ESP32-C6") as (_, _, desk, _):
            before = await desk.look()
            assert (before["device"]["chip"], before["capabilities"]) == ("", None)
            assert before["device"]["model"] == "ESP32 board with ESP-SDR"
            await desk.take()
            # The usual settings are none for it, and its answer says which ones are.
            no = await desk.ask(
                "session.open", {"centre_hz": 100_000_000, "sample_rate_sps": 2_048_000}
            )
            assert no.code == "not_offered"
            device = (await desk.look())["device"]
            assert device["chip"] == "ESP32-C6"
            assert device["firmware"] == "ESP-SDR b1e65189a900 2026-10-17"
            assert {mode["delivery"] for mode in (await desk.look())["capabilities"]["modes"]} == {
                "burst",
                "spectrum",
            }

    run(check())


@pytest.mark.parametrize(
    ("way", "settings"),
    [
        (("ESP32", False), {"delivery": "burst"}),
        (("ESP32-C6",), {"delivery": "burst"}),
        (("ESP32-C6",), {"delivery": "spectrum", "spectrum_size": 256}),
        (("ESP32-C6", False), {"delivery": "spectrum", "spectrum_size": 1024}),
        (("ESP32-S3",), {"delivery": "stream", "sample_rate_sps": 250_000}),
    ],
)
def test_the_spectrum_of_a_board_is_seen_and_says_how_little_was_heard(way, settings):
    async def check():
        async with one_board(*way) as (p, _, desk, _), page(p, desk.cookie) as one:
            await one.watch(desk.places["device_id"], size=1024, peaks=3)
            asked = {"centre_hz": 2_442_000_000, "sample_rate_sps": FAST, "gain": 40.0, **settings}
            session = await desk.open(**asked)
            frame = await one.frame()
            points = settings.get("spectrum_size", 1024)
            assert (len(frame.levels), frame.span_hz) == (points, asked["sample_rate_sps"])
            if settings["delivery"] == "stream":
                # So narrow a band does not reach to the signal.
                assert max(frame.levels) * frame.step_db + frame.floor_dbfs < -40
            else:
                assert abs(strongest(frame) - SIGNAL_HZ) <= FAST / points
                assert level(frame, SIGNAL_HZ) == pytest.approx(SIGNAL_DBFS, abs=1.5)
                more = await one.frame()
                assert more.stamp.flags & Flag.UNCALIBRATED
                assert not more.stamp.flags & Flag.SIMULATED
            # Tuned to another place, it shows the signal elsewhere.
            assert session["configuration"]["delivery"] == settings["delivery"]
            tuned = await desk.change(centre_hz=2_450_000_000)
            fresh = await one.frame(wanted=lambda f: f.stamp.revision == tuned.data["revision"])
            assert fresh.stamp.frequency_hz == 2_450_000_000
            if settings["delivery"] != "stream":
                assert abs(strongest(fresh) - SIGNAL_HZ) <= FAST / points
            assert (await desk.session())["error"] is None

    run(check())


def test_a_board_that_is_pulled_out_is_told_of():
    async def check():
        async with one_board("ESP32-C6") as (_, _, desk, board):
            await desk.open(
                centre_hz=2_442_000_000, sample_rate_sps=FAST, delivery="burst", gain=40.0
            )
            board.pull()
            await desk.until("recovering", "radio_lost")

    run(check())


@pytest.mark.parametrize(
    ("way", "settings"),
    [
        (("ESP32-C3", False), {"delivery": "burst"}),
        (("ESP32-S3",), {"delivery": "spectrum", "spectrum_size": 1024}),
    ],
)
def test_the_scanner_finds_what_a_board_hears_and_claims_no_more(way, settings):
    async def check():
        async with one_board(*way) as (p, machine, desk, _), Searching(p.paths) as scanner:
            s = Scanning(p, machine, desk, scanner)
            band = {"low_hz": 2_400_000_000, "high_hz": 2_480_000_000, "bandwidth_hz": 1_000_000}
            profile = await s.profile(ranges=[band])
            radio = {"sample_rate_sps": FAST, "gain": 40.0, **settings}
            # Without a word about that it means a stream of samples.
            assert (await desk.ask("lease.take", {})).status == 200
            assert (await desk.open(centre_hz=2_442_000_000, **radio))["state"] == "running"
            await desk.ask("session.close")
            await desk.ask("lease.give")
            refused = await s.start(profile, sample_rate_sps=FAST, gain=40.0)
            assert refused.code in ("not_offered", "out_of_range")
            started = await s.start(profile, **radio)
            assert started.status == 200, started.data
            job_id = started.data["job_id"]

            async def one():
                return await s.signals(job_id=job_id)

            (event,) = await until(one, 20)
            assert event["frequency_hz"] == pytest.approx(SIGNAL_HZ, abs=200_000)
            assert event["cut_start"]
            job = await s.rounds(job_id)
            assert len(await s.signals(job_id=job_id)) == 1
            # It hears far less than all there is.
            assert 0 < job["heard_share"] < 0.5
            assert (await s.act(job_id, "stop")).status == 200

    run(check())


@pytest.mark.parametrize(
    ("way", "settings"),
    [
        (("ESP32-C2", False), {"delivery": "burst"}),
        (("ESP32-C5",), {"delivery": "burst"}),
        (("ESP32-C6",), {"delivery": "spectrum", "spectrum_size": 256}),
    ],
)
def test_where_nothing_is_on_the_air_the_scanner_finds_nothing(way, settings):
    """The filters of these are much narrower than their fastest rate, so that the noise ends
    within the spectrum. That is no signal."""

    async def check():
        async with one_board(*way, signals=[]) as (p, machine, desk, _), Searching(p.paths) as sc:
            s = Scanning(p, machine, desk, sc)
            band = {"low_hz": 2_400_000_000, "high_hz": 2_480_000_000, "bandwidth_hz": 1_000_000}
            profile = await s.profile(ranges=[band])
            started = await s.start(profile, sample_rate_sps=FAST, gain=40.0, **settings)
            assert started.status == 200, started.data
            await s.rounds(started.data["job_id"], 3)
            assert await s.signals(job_id=started.data["job_id"]) == []

    run(check())


def test_how_loud_it_is_at_a_board_is_seen_without_a_spectrum():
    async def check():
        async with one_board("ESP32-C6") as (p, _, desk, _), page(p, desk.cookie) as one:
            await desk.open(
                centre_hz=2_442_000_000, sample_rate_sps=FAST, delivery="burst", gain=40.0
            )
            await one.told(stream.RadioStatus, lambda m: m.status.level_dbfs)
            status = (await one.told(stream.RadioStatus)).status
            assert status.level_dbfs == pytest.approx(SIGNAL_DBFS, abs=1)

    run(check())


def test_a_person_starts_a_board_and_scans_with_it():
    async def check():
        async with console(board=board) as (p, desk, visit), Searching(p.paths):
            person = await visit()
            await person.open("alex", "#/console/" + desk.places["device_id"])
            await person.button("Start").click()
            # Nobody has chosen a frequency, and it hears nothing at the usual one.
            await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
            await person.tuned_to("2300.000")
            seen = (await desk.session())["configuration"]
            assert (seen["centre_hz"], seen["delivery"]) == (2_300_000_000, "spectrum")
            ways = person.field("Delivers")
            await expect(ways.locator("option:checked")).to_have_text(
                "Finished spectra, 2048 points"
            )
            await ways.select_option(label="Samples in bursts")
            await until(lambda: board.bursts)
            frequency = person.field("Frequency (MHz)")
            await frequency.fill("2442.3")
            await frequency.press("Enter")
            level = person.reading("Level in the channel")
            await expect(level).to_contain_text("\N{MINUS SIGN}2")
            await person.button("Stop").click()

            body = {
                "name": "Wi-Fi",
                "mode": "activity",
                "ranges": [
                    {
                        "low_hz": 2_400_000_000,
                        "high_hz": 2_480_000_000,
                        "bandwidth_hz": 1_000_000,
                    }
                ],
                "timing": {"resume": "time", "resume_after_s": 0},
            }
            made = await p.ask("scan_profiles.create", body, cookie=desk.cookie)
            assert made.status == 200
            await person.page.get_by_role("link", name="Scanner").click()
            await person.button("Start").click()
            sheet = person.page.get_by_role("dialog", name="Scan: Wi-Fi")
            await expect(person.field("Sample rate")).to_have_value("80000000")
            await sheet.get_by_role("button", name="Start").click()
            await expect(sheet).to_be_hidden()
            assert board.runs > 1
            await person.page.get_by_role("link", name="Activity").click()
            await expect(person.page.locator("tbody tr").first).to_contain_text("2442.")

    board = Board("ESP32-S3")
    try:
        run(check())
    finally:
        board.pull()
