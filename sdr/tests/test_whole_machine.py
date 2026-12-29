"""Radios behind the real libraries, from the socket to the console.

``test_radios.py`` does the same with simulated radios and looks at every case. Here is
what differs with libraries in C.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest
from bench import Machine, platform, run, until
from desk import SETTINGS, Desk
from sticks import Sockets

DRIVERS = ("rtlsdr", "soapy")


class Sticks(Machine):
    """A machine with USB sockets."""

    def __init__(self, paths, **environment):
        super().__init__(paths)
        self.sockets = Sockets(paths.run / "usb")
        self.environment = {
            **self.sockets.environment,
            "SDR_DRIVERS": ",".join(DRIVERS),
            **environment,
        }


@contextlib.asynccontextmanager
async def machine(*places, **environment):
    """The platform, its machine, and somebody at each of the radios in these sockets."""
    async with platform() as p:
        sticks = Sticks(p.paths, **environment)
        for number, place in enumerate(places):
            sticks.sockets.plug(place, serial=f"{number:08}")
        async with sticks:
            admin = await p.administrator()

            async def found():
                """All of them, and by every driver: each one finds them by itself."""
                radios = (await p.ask("devices.list", cookie=admin)).data["radios"]
                complete = [r for r in radios if len(r["device"]["drivers"]) == len(DRIVERS)]
                return radios if len(complete) == len(places) else None

            radios = {r["device"]["locator"].split("@")[1]: r for r in await until(found)}
            desks = []
            for place in places:
                desk = Desk(p, admin, radios[place]["device"]["device_id"])
                assert (await desk.ask("devices.change", {"enabled": True})).status == 200
                desks.append(desk)
            yield p, sticks, desks


async def drivers(p, cookie):
    """What the console shows about each driver, with the one machine that there is."""
    listed = (await p.ask("drivers.list", cookie=cookie)).data["drivers"]
    return {d["name"]: (d["nodes"][0].get("problem"), d["nodes"][0]["detail"]) for d in listed}


@pytest.mark.parametrize("driver", DRIVERS)
def test_a_stick_is_found_once_opened_tuned_pulled_out_and_put_back(driver):
    async def check():
        async with machine("1-1.4") as (p, sticks, (desk,)):
            radio = (await desk.look())["device"]
            assert radio["model"] == "Nooelec NESDR SMArt v4"
            assert (radio["driver"], radio["drivers"]) == ("rtlsdr", list(DRIVERS))
            assert (await desk.ask("devices.change", {"driver": driver})).status == 200
            assert await drivers(p, desk.cookie) == dict.fromkeys(DRIVERS, (None, ""))

            session = await desk.open(gain=20.7, sample_rate_sps=2_400_000)
            assert (session["state"], session["configuration"]["gain"]) == ("running", 20.7)
            tuned = await desk.change(centre_hz=433_920_000)
            assert (tuned.status, tuned.data["centre_hz"]) == (200, 433_920_000)

            async def heard():
                return (await desk.session())["samples"] > 2_400_000

            await until(heard)
            radio = await desk.look()
            # Only librtlsdr lets us see whether the tuner holds.
            locked = True if driver == "rtlsdr" else None
            assert (radio["status"].get("locked"), radio["capabilities"]["chip"]) == (
                locked,
                "RTL2832U with R820T" if driver == "rtlsdr" else "R820T",
            )
            assert radio["session"]["missing_samples"] == 0

            sticks.sockets.pull("1-1.4")
            await desk.until("recovering", "radio_lost")
            back = time.monotonic()
            sticks.sockets.plug("1-1.4", serial="00000000")
            session = await desk.until("running")
            assert time.monotonic() - back < 10
            assert session["configuration"]["centre_hz"] == 433_920_000
            assert (await desk.look())["device"]["driver"] == driver

    run(check())


@pytest.mark.parametrize(
    ("fault", "code"),
    # The library hangs on a thread of its own, so nothing is missing but the samples.
    [("crash", "radio_failed"), ("hang", "radio_lost"), ("errors", "radio_lost")],
)
def test_what_goes_wrong_in_a_library_takes_one_radio_along(fault, code):
    async def check():
        async with machine("1-1", "1-2", "1-3") as (p, sticks, desks):
            assert (await desks[2].ask("devices.change", {"driver": "soapy"})).status == 200
            ids = [(await desk.open())["session_id"] for desk in desks]
            sticks.sockets.fault("1-1", fault)
            await desks[0].until("recovering", code)
            sticks.sockets.fault("1-1", "")
            await desks[0].until("running")
            for desk, session_id in zip(desks[1:], ids[1:], strict=True):
                session = await desk.session()
                assert (session["session_id"], session["state"]) == (session_id, "running")
                assert (session["dropped_samples"], session["missing_samples"]) == (0, 0)
            assert await drivers(p, desks[0].cookie) == dict.fromkeys(DRIVERS, (None, ""))

    run(check())


def test_sticks_that_are_opened_at_the_same_time_do_not_disturb_each_other():
    """SoapySDR opens each of them for a moment to find the one that is meant."""

    async def check():
        async with machine("1-1", "1-2", "1-3") as (_, _, desks):
            for desk in desks[:2]:
                assert (await desk.ask("devices.change", {"driver": "soapy"})).status == 200
            for _ in range(4):
                sessions = await asyncio.gather(*(desk.open() for desk in desks))
                assert [session["state"] for session in sessions] == ["running"] * 3
                for desk in desks:
                    assert (await desk.ask("session.close")).status == 204

    run(check())


def test_a_driver_without_its_library_is_no_secret(tmp_path):
    """The radio is there and the other driver opens it. What is missing where is for
    administrators."""

    async def check():
        async with machine("1-1") as (p, sticks, (desk,)):
            await sticks.stop_agent()
            library = tmp_path / "librtlsdr.so.0"
            library.symlink_to(f"{sticks.environment['SDR_NATIVE_DIR']}/librtlsdr.so.0")
            sticks.environment["SDR_NATIVE_DIR"] = str(tmp_path)
            await sticks.start_agent()

            async def told():
                return (await drivers(p, desk.cookie)).get("soapy", (None, ""))[0]

            assert await until(told) == "driver_missing"
            assert (
                "libSoapySDR.so.0.9 cannot be loaded" in (await drivers(p, desk.cookie))["soapy"][1]
            )
            viewer = await p.person(desk.cookie, "vera", "viewer")
            assert await drivers(p, viewer) == {
                "rtlsdr": (None, ""),
                "soapy": ("driver_missing", ""),
            }
            assert (await desk.look())["device"]["drivers"] == ["rtlsdr"]
            await desk.open()

    run(check())


def test_a_stick_that_cannot_be_opened_says_why():
    async def check():
        async with machine("1-1") as (_, sticks, (desk,)):
            assert (await desk.take()).status == 200
            for word, code in (("no_permission", "no_permission"), ("deaf", "radio_failed")):
                sticks.sockets.fault("1-1", word)
                assert (await desk.ask("session.open", SETTINGS)).code == code
                assert (await desk.look())["status"]["error"] == code
            sticks.sockets.hold("1-1", "dvb_usb_rtl28xxu")
            assert (await desk.ask("session.open", SETTINGS)).code == "held_by_system"
            radio = await desk.look()
            assert (radio["device"]["state"], radio["status"]["error"]) == (
                "failed",
                "held_by_system",
            )
            sticks.sockets.fault("1-1", "")
            assert (await desk.ask("session.open", SETTINGS)).status == 200

    run(check())
