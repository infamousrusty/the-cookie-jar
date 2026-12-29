"""From the radio to the page: spectra, states, and who may see them."""

from __future__ import annotations

import asyncio
import contextlib
import time

import aiohttp
import pytest
from bench import (
    PASSWORD,
    Certificates,
    FakeNode,
    Front,
    Machine,
    PlayedSocket,
    platform,
    run,
    until,
)
from desk import RATE, Desk, one_radio
from page import Page, page
from test_media import frame as bare_frame

from cookie_jar_sdr.api.guard import COOKIE
from cookie_jar_sdr.contracts import (
    ContractError,
    DeviceState,
    Flag,
    IdKind,
    SessionState,
    SpectrumView,
    new_id,
)
from cookie_jar_sdr.contracts.streaming import Peaks
from cookie_jar_sdr.controller import feeds, streams
from cookie_jar_sdr.interface import OPERATIONS, stream
from cookie_jar_sdr.link import Caller, media
from cookie_jar_sdr.link.calls import ADDRESS_HEADER, SECRET_HEADER, STREAM_PATH
from cookie_jar_sdr.link.joining import NodeKey
from cookie_jar_sdr.link.media import MEDIA_PATH, Strongest, Took, Unwatch, Watch
from cookie_jar_sdr.link.nodes import KEY_HEADER, read, write
from cookie_jar_sdr.link.ways import API, Local, Unreachable
from cookie_jar_sdr.store import StoreError, accounts

SIGNAL = {"signals": [{"hz": 100_200_000, "dbfs": -30.0}]}


def level(frame, hertz):
    """The highest level within one point of this frequency."""
    points, stamp = len(frame.levels), frame.stamp
    place = round((hertz - stamp.frequency_hz) * points / frame.span_hz + points / 2)
    return frame.floor_dbfs + frame.step_db * max(frame.levels[place - 1 : place + 2])


def strongest(frame):
    """The frequency of the highest point."""
    points = len(frame.levels)
    place = max(range(points), key=frame.levels.__getitem__)
    return frame.stamp.frequency_hz + (place - points / 2) * frame.span_hz / points


def looked(hub):
    """Whether it is known here who may still look, and at what."""
    return hub._known == hub._changes and not hub._look_soon


@contextlib.asynccontextmanager
async def watched(**description):
    """One radio, one administrator, and their page."""
    async with (
        one_radio(**{**SIGNAL, **description}) as (p, machine, desk),
        page(p, desk.cookie) as one,
    ):
        yield p, machine, desk, one


# --- what is seen ---


def test_a_signal_is_seen_where_it_is_and_as_strong_as_it_is():
    async def check():
        async with watched() as (_, _, desk, one):
            await one.watch(desk.places["device_id"], peaks=3)
            # The radio has a gain of 10 dB, and says so.
            session = await desk.open(gain=10.0)
            frame = await one.frame()
            assert (frame.stamp.run, frame.stamp.revision) == (session["configuration"]["run"], 1)
            assert (len(frame.levels), frame.span_hz) == (4096, RATE)
            assert frame.stamp.flags & Flag.SIMULATED
            assert frame.stamp.flags & Flag.UNCALIBRATED
            assert abs(strongest(frame) - 100_200_000) <= RATE / 4096
            assert level(frame, 100_200_000) == pytest.approx(-20, abs=1.1)
            peaks = (await one.told(stream.StrongestSignals)).found
            assert peaks.peaks[0].frequency_hz == pytest.approx(100_200_000, abs=RATE / 4096)
            assert peaks.peaks[0].level_dbfs == pytest.approx(-20, abs=0.5)
            status = (await one.told(stream.RadioStatus, lambda m: m.status.level_dbfs)).status
            assert status.level_dbfs == pytest.approx(-20, abs=1)
            assert 0 < status.load < 1
            assert (status.skipped_frames, status.locked) == (0, True)

    run(check())


def test_the_spectrum_follows_the_radio_through_everything():
    async def check():
        async with watched() as (_, machine, desk, one):
            await one.watch(desk.places["device_id"], size=1024)
            first = (await desk.open())["configuration"]["run"]
            await one.frame()
            tuned = await desk.change(centre_hz=100_100_000)
            fresh = await one.frame(wanted=lambda f: f.stamp.revision == tuned.data["revision"])
            assert fresh.stamp.frequency_hz == 100_100_000
            assert abs(strongest(fresh) - 100_200_000) <= RATE / 1024
            # Not a single line mixes the two.
            for frame in one.frames[1]:
                assert abs(strongest(frame) - 100_200_000) <= RATE / 1024
            # The gaps in the count are the frames that this page has missed, and nobody
            # else counts them.
            numbers = [frame.stamp.sequence for frame in one.frames[1]]
            assert numbers == sorted(set(numbers))

            machine.unplug()
            await desk.until("recovering", "radio_lost")
            machine.plug(**SIGNAL)
            back = await one.frame(wanted=lambda f: f.stamp.run != first)
            assert back.stamp.revision == 1

            await desk.ask("session.close")
            await asyncio.sleep(0.3)
            seen = len(one.frames[1])
            await asyncio.sleep(0.3)
            assert len(one.frames[1]) == seen
            await desk.open(centre_hz=100_000_000)
            assert (await one.frame()).stamp.frequency_hz == 100_000_000
            await one.say(stream.Unwatch(subscription=1))
            await asyncio.sleep(0.3)
            seen = len(one.frames[1])
            await asyncio.sleep(0.3)
            assert len(one.frames[1]) == seen

    run(check())


def test_two_views_of_one_radio_and_two_people_with_the_same_one():
    async def check():
        async with watched() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            viewer = await p.person(desk.cookie, "lee", "viewer")
            async with page(p, viewer) as other:
                await one.watch(device_id, 1, size=1024)
                await one.watch(device_id, 2, size=256, window="hann", frames_per_s=10)
                await other.watch(device_id, 9, size=1024)
                await desk.open()
                sizes = {n: len((await one.frame(n)).levels) for n in (1, 2)}
                assert sizes == {1: 1024, 2: 256}
                theirs = await other.frame(9)
                assert len(theirs.levels) == 1024
                # What two of them want alike is worked out and sent once.
                assert len(p.controller.feeds._feeds) == 2
                same = {frame.stamp.time_us: frame.levels for frame in one.frames[1]}
                shared = [f for f in other.frames[9] if f.stamp.time_us in same]
                assert shared
                assert all(frame.levels == same[frame.stamp.time_us] for frame in shared)
                # With a number that is taken the view is another one from then on.
                await one.watch(device_id, 2, size=512)
                await one.frame(2, lambda f: len(f.levels) == 512)
                assert len(p.controller.feeds._feeds) == 2
            await until(lambda: len(p.controller.streams._pages) == 1)
            await one.say(stream.Unwatch(subscription=1))
            await until(lambda: len(p.controller.feeds._feeds) == 1)

    run(check())


def test_a_page_that_is_slow_delays_nobody_and_misses_only_frames():
    async def check():
        async with watched() as (p, _, desk, slow):
            device_id = desk.places["device_id"]
            async with page(p, desk.cookie) as quick:
                slow.draws = False
                for one in (slow, quick):
                    await one.watch(device_id, size=1024, frames_per_s=20)
                await desk.open()
                await until(lambda: len(quick.frames.get(1, ())) >= 40)
                # Half a second of frames, and then no more of them.
                assert len(slow.frames[1]) == 10
                began = time.monotonic()
                await desk.change(centre_hz=100_050_000)
                await quick.frame(wanted=lambda f: f.stamp.frequency_hz == 100_050_000)
                assert time.monotonic() - began < 1
                # Everything else still arrives.
                await slow.told(
                    stream.RadioStatus,
                    lambda m: (
                        m.status.configuration and m.status.configuration.centre_hz == 100_050_000
                    ),
                )
                last = slow.frames[1][-1].stamp.sequence
                slow.draws = True
                await slow.say(stream.Drawn(subscription=1, sequence=last))
                fresh = await slow.frame()
                # It goes on with the present, not with what was missed.
                assert fresh.stamp.sequence > last + 20
                assert time.time() - fresh.stamp.time_us / 1e6 < 1.5
                assert (await desk.look())["status"]["skipped_frames"] == 0

    run(check())


# --- how the radios are ---


def test_a_page_knows_every_radio_without_asking():
    async def check():
        async with watched() as (_, machine, desk, one):
            first = (await one.told(stream.RadioNow)).radio
            assert (first.device.state, first.capabilities) == (DeviceState.READY, None)
            await desk.open()
            running = await one.told(stream.RadioNow, lambda m: m.radio.capabilities)
            assert running.radio.device.state is DeviceState.IN_USE
            lease = await one.told(stream.RadioStatus, lambda m: m.lease and m.status.session_id)
            assert lease.lease.holder_name == "alex"
            await desk.ask("devices.change", {"name": "Attic"})
            await one.told(stream.RadioNow, lambda m: m.radio.device.name == "Attic")

            before = len(one.got(stream.RadioNow))
            quiet = [m.status for m in one.got(stream.RadioStatus)]
            await asyncio.sleep(2.5)
            statuses = [m.status for m in one.got(stream.RadioStatus)][len(quiet) :]
            # An open radio says something once a second, and the whole of it is told
            # only when more than its state has changed.
            assert 1 <= len(statuses) <= 6
            assert len(one.got(stream.RadioNow)) == before

            await desk.ask("session.close")
            await desk.ask("lease.give")
            machine.unplug()
            await one.told(stream.RadioNow, lambda m: m.radio.device.state is DeviceState.LOST)
            assert (await desk.ask("devices.remove")).status == 204
            gone = await one.told(stream.RadioRemoved)
            assert gone.device_id == desk.places["device_id"]

    run(check())


def test_a_radio_that_says_nothing_any_more_does_not_look_as_if_it_ran():
    async def check():
        async with watched() as (p, _, desk, one):
            await desk.open()
            await one.told(stream.RadioStatus, lambda m: m.status.level_dbfs is not None)
            known = p.controller.registry
            known._reported, reported = (lambda *_: asyncio.sleep(0)), known._reported
            known.radio(desk.places["device_id"]).silent_since -= 4
            silent = await one.told(
                stream.RadioNow, lambda m: m.radio.session and m.radio.session.error
            )
            assert silent.radio.session.state is SessionState.RECOVERING
            assert silent.radio.session.error == "no_answer"
            status = silent.radio.status
            assert (status.level_dbfs, status.load, status.locked) == (None, None, None)
            assert (status.overload, status.error) == (False, "no_answer")
            told = len(one.got(stream.RadioNow))
            known._reported = reported
            await until(
                lambda: (
                    one.got(stream.RadioNow)[told:]
                    and one.got(stream.RadioNow)[-1].radio.session.state is SessionState.RUNNING
                )
            )
            await until(lambda: one.got(stream.RadioStatus)[-1].status.level_dbfs is not None)

    run(check())


def test_a_page_knows_when_it_knows_every_radio():
    """What else it remembers from before a break is gone."""

    async def check():
        async with platform() as p, page(p, await p.administrator()) as one:
            # Also where there is none, and again and again, or the line looks dead.
            await until(lambda: len(one.got(stream.AllTold)) == 2)
            assert len(one.messages) == 2
        async with watched() as (_, _, _, one):
            await one.told(stream.AllTold)
            assert [type(m) for m in one.messages[:2]] == [stream.RadioNow, stream.AllTold]

    run(check())


def test_a_page_that_hears_nothing_knows_that_it_is_cut_off():
    """So a radio of which there is nothing new is told of all the same."""

    async def check():
        async with watched() as (_, _, _, one):
            await one.told(stream.RadioNow)
            await asyncio.sleep(streams._REPEAT_S * 2 + 1)
            assert 2 <= len(one.got(stream.RadioStatus)) <= 3

    run(check())


def test_only_an_administrator_sees_the_place_of_a_radio():
    async def check():
        async with one_radio() as (p, _, desk):
            made = await p.ask(
                "users.create",
                {"name": "lee", "password": PASSWORD, "role": "viewer"},
                cookie=desk.cookie,
            )
            token = await p.ask(
                "tokens.create",
                {"name": "wall", "role": "viewer", "days": 1},
                cookie=desk.cookie,
            )
            assert token.status == 200, token.data
            lee = await p.sign_in("lee")
            async with (
                page(p, desk.cookie) as boss,
                page(p, lee) as viewer,
                page(p, token=token.data["secret"]) as wall,
            ):
                assert "one" in (await boss.told(stream.RadioNow)).radio.device.locator
                for other in (viewer, wall):
                    assert (await other.told(stream.RadioNow)).radio.device.locator == ""
                # With another role the page sees something else at once.
                place = {"user_id": made.data["user_id"]}
                changed = await p.ask(
                    "users.change", {"role": "administrator"}, cookie=desk.cookie, places=place
                )
                assert changed.status == 200, changed.data
                # The change ends all sign-ins of that person.
                assert await viewer.ended() == "not_signed_in"

    run(check())


def test_a_program_sees_less_when_its_owner_may_less():
    """The sign-ins of a person end with a change of their role. Their tokens stay, and
    never allow more than the person themself."""

    async def check():
        async with one_radio() as (p, _, desk):
            boss = await p.person(desk.cookie, "kim", "administrator")
            wish = {"name": "wall", "role": "administrator", "days": 1}
            token = (await p.ask("tokens.create", wish, cookie=boss)).data
            async with page(p, token=token["secret"]) as wall:
                assert (await wall.told(stream.RadioNow)).radio.device.locator
                place = {"user_id": token["token"]["owner"]}
                changed = await p.ask(
                    "users.change", {"role": "viewer"}, cookie=desk.cookie, places=place
                )
                assert changed.status == 200, changed.data
                await wall.told(stream.RadioNow, lambda m: not m.radio.device.locator)
                assert not wall.socket.closed

    run(check())


# --- who may look ---


async def refused(p, **headers):
    """The answer to somebody who does not get a stream."""
    with pytest.raises(aiohttp.WSServerHandshakeError) as answer:
        await p.http.ws_connect(p.address + API + "/stream", headers=headers)
    return answer.value.status


def test_nobody_else_gets_a_stream():
    async def check():
        async with platform() as p:
            cookie = await p.administrator()
            ours = f"{COOKIE}={cookie}"
            assert await refused(p) == 403
            assert await refused(p, Origin=p.address) == 401
            assert await refused(p, Origin=p.address, Cookie=f"{COOKIE}=cjs_{'A' * 43}") == 401
            assert await refused(p, Authorization=f"Bearer cjt_{'A' * 43}") == 401
            assert await refused(p, Authorization="Basic abc") == 401
            # The browser sends the cookie along for a page of any other site.
            assert await refused(p, Origin="https://elsewhere.example", Cookie=ours) == 403
            assert await refused(p, Cookie=ours) == 403
            cross = {"Sec-Fetch-Site": "cross-site", "Origin": p.address}
            assert await refused(p, Cookie=ours, **cross) == 403
            plain = await p.raw("GET", "/stream", headers={"Cookie": ours, "Origin": p.address})
            assert (plain.status, plain.code) == (400, "bad_record")
            assert p.controller.streams._pages == set()

    run(check())


def test_only_the_api_brings_pages_to_the_controller(monkeypatch):
    async def check():
        async with platform() as p:
            cookie = await p.administrator()
            headers = {SECRET_HEADER: cookie, ADDRESS_HEADER: "192.0.2.7"}
            async with Local(p.paths.controller_socket) as way:
                socket = await way.connect(headers, path=STREAM_PATH)
                await socket.close()
                monkeypatch.setattr("cookie_jar_sdr.controller.service.connects_as", lambda _: 4242)
                with pytest.raises(Unreachable, match="403"):
                    await way.connect(headers, path=STREAM_PATH)

    run(check())


@pytest.mark.parametrize("way", ["sign_out", "password", "disabled", "removed", "token"])
def test_a_stream_ends_with_the_right_to_look(way):
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            made = await p.ask(
                "users.create",
                {"name": "lee", "password": PASSWORD, "role": "viewer"},
                cookie=admin,
            )
            place = {"user_id": made.data["user_id"]}
            key = {"cookie": await p.sign_in("lee")}
            if way == "token":
                made = await p.ask(
                    "tokens.create", {"name": "x", "role": "viewer", "days": 1}, cookie=admin
                )
                key = {"token": made.data["secret"]}
            async with page(p, admin) as stays, page(p, **key) as one:
                hub = p.controller.streams
                # A new page is a reason to look as well, and not the one meant here.
                await until(lambda: len(hub._pages) == 2 and looked(hub))
                began = time.monotonic()
                if way == "sign_out":
                    done = await p.ask("account.sign_out", **key)
                elif way == "password":
                    # Another sign-in of the same person. Theirs with the change stays.
                    second = await p.sign_in("lee")
                    change = {"current": PASSWORD, "new": PASSWORD + "!"}
                    done = await p.ask("account.password", change, cookie=second)
                elif way == "disabled":
                    done = await p.ask(
                        "users.change", {"disabled": True}, cookie=admin, places=place
                    )
                elif way == "removed":
                    done = await p.ask("users.remove", cookie=admin, places=place)
                else:
                    token = {"token_id": made.data["token"]["token_id"]}
                    done = await p.ask("tokens.remove", cookie=admin, places=token)
                assert done.status in (200, 204), done.data
                assert await one.ended() == "not_signed_in"
                assert time.monotonic() - began < 2
                await asyncio.sleep(0.3)
                assert not stays.socket.closed

    run(check())


def test_a_page_that_draws_nothing_is_no_use_of_a_sign_in(monkeypatch):
    """A forgotten page behind another one must not keep a sign-in alive for weeks."""
    monkeypatch.setattr(streams, "_LOOK_AGAIN_S", 0.05)
    touched = []
    touch = accounts.touch_sign_in
    monkeypatch.setattr(
        accounts, "touch_sign_in", lambda *args: (touched.append(args), touch(*args))
    )
    monkeypatch.setattr("cookie_jar_sdr.controller.access._TOUCH_US", 1)

    async def check():
        async with watched() as (_, _, desk, one):
            one.draws = False
            await one.watch(desk.places["device_id"], size=256)
            await desk.open()
            await one.frame()
            await asyncio.sleep(0.6)
            touched.clear()
            await asyncio.sleep(0.6)
            assert touched == []
            sequence = one.frames[1][-1].stamp.sequence
            await one.say(stream.Drawn(subscription=1, sequence=sequence))
            await until(lambda: touched)
            # Once drawn is once used.
            await asyncio.sleep(0.6)
            touched.clear()
            await asyncio.sleep(0.6)
            assert touched == []

    run(check())


def test_whoever_stays_needs_the_right_to_it_and_not_only_a_sign_in():
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            viewer = await p.person(admin, "kim", "viewer")
            staying = [(admin, False), (viewer, False), (None, False)]
            found = await p.controller.desk.who_remains(OPERATIONS["users.list"], staying)
            assert found[0].user.name == "alex"
            assert [refusal.code for refusal in found[1:]] == ["not_allowed", "not_signed_in"]

    run(check())


def test_if_nobody_can_say_who_may_look_nobody_does_for_long(monkeypatch, caplog):
    async def check():
        async with watched() as (p, _, _, one):
            hub = p.controller.streams
            await until(lambda: hub._pages and looked(hub))

            async def fails(*_):
                raise StoreError("the disk is gone")

            monkeypatch.setattr(p.controller.desk, "who_remains", fails)
            hub.rights_changed()
            await asyncio.sleep(0.6)
            assert not one.socket.closed
            monkeypatch.setattr(streams, "_BLIND_S", 1.0)
            assert await one.ended() == "unavailable"

    run(check())
    assert "the disk is gone" in caplog.text


def test_a_database_that_hangs_stops_no_news_and_lets_nobody_look_for_ever(monkeypatch):
    monkeypatch.setattr(streams, "_BLIND_S", 3.0)

    async def check():
        async with watched() as (p, _, desk, one):
            hub = p.controller.streams
            await until(lambda: hub._pages and looked(hub))
            asked = []

            async def hangs(*_):
                asked.append(1)
                await asyncio.sleep(60)

            monkeypatch.setattr(p.controller.desk, "who_remains", hangs)
            hub.rights_changed()
            await until(lambda: asked)
            p.controller.registry.radio(desk.places["device_id"]).failed = "radio_busy"
            await one.told(stream.RadioNow, lambda m: m.radio.device.state is DeviceState.FAILED)
            assert await one.ended() == "unavailable"
            assert len(asked) == 1, "nobody asks again before there is an answer"

    run(check())


def test_a_fault_of_our_own_ends_no_page(monkeypatch, caplog):
    async def check():
        async with watched() as (p, _, desk, one):
            hub = p.controller.streams
            await until(lambda: hub._pages and looked(hub))
            broken = [True, True]

            def fails(*_):
                raise ZeroDivisionError

            tell, ask = hub._tell, p.controller.desk.who_remains
            monkeypatch.setattr(hub, "_tell", lambda *a: fails() if broken[0] else tell(*a))
            monkeypatch.setattr(
                p.controller.desk, "who_remains", lambda *a: fails() if broken[1] else ask(*a)
            )
            hub.rights_changed()
            await until(lambda: "could not be told" in caplog.text)
            await until(lambda: "could not be read" in caplog.text)
            broken[:] = False, False
            await desk.ask("devices.change", {"name": "Attic"})
            await one.told(stream.RadioNow, lambda m: m.radio.device.name == "Attic")

    run(check())


@pytest.mark.parametrize("name", ["settings.change", "tokens.remove"])
def test_what_can_take_a_right_is_looked_at_at_once(name):
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            async with page(p, admin):
                hub = p.controller.streams
                await until(lambda: hub._pages and looked(hub))
                before = hub._looked_at
                if name == "settings.change":
                    done = await p.ask(name, {"idle_hours": 1}, cookie=admin)
                else:
                    made = await p.ask(
                        "tokens.create", {"name": "x", "role": "viewer", "days": 1}, cookie=admin
                    )
                    place = {"token_id": made.data["token"]["token_id"]}
                    done = await p.ask(name, cookie=admin, places=place)
                assert done.status in (200, 204), done.data
                await until(lambda: hub._looked_at > before, patience_s=2)

    run(check())


def test_a_right_that_ends_before_the_page_is_let_in_ends_the_page():
    """Between the check of the key and the first news something may have changed."""

    async def check():
        async with platform() as p:
            cookie = await p.administrator()
            async with page(p, cookie):
                hub = p.controller.streams
                await until(lambda: hub._pages and looked(hub))
                (principal,) = {page.principal for page in hub._pages}
            await until(lambda: not hub._pages and looked(hub))
            socket = PlayedSocket()
            caller = Caller(secret="cjs_" + "A" * 43, address="127.0.0.1")
            late = streams.PageStream(socket, principal, caller, time.monotonic)
            async with asyncio.timeout(3):
                await hub.serve_page(late)
            assert read(socket.sent[-1], stream.TO_PAGE).code == "not_signed_in"

    run(check())


# --- limits ---


def test_what_cannot_be_watched_is_refused_and_the_rest_goes_on(monkeypatch):
    monkeypatch.setattr(streams, "MOST_WATCHES", 3)
    monkeypatch.setattr(feeds, "MOST_VIEWS", 2)

    async def check():
        async with watched() as (p, _, desk, one):
            device_id = desk.places["device_id"]

            async def says(number):
                message = await one.told(stream.WatchRefused, lambda m: m.subscription == number)
                return message.code, message.detail

            await one.watch(new_id(IdKind.DEVICE), 7)
            assert await says(7) == ("not_found", "")
            for number, size in enumerate((256, 512, 1024)):
                await one.watch(device_id, number, size=size)
            assert await says(2) == ("too_many", "different views")
            await one.watch(device_id, 3, size=256)
            await one.watch(device_id, 4, size=512)
            assert await says(4) == ("too_many", "watches of one page")
            await desk.open()
            for number in (0, 1, 3):
                await one.frame(number)
            assert set(one.frames) == {0, 1, 3}

            await desk.ask("session.close")
            await desk.ask("lease.give")
            p.controller.registry.device_removed(device_id)
            assert await says(3) == ("not_found", "")
            await until(lambda: p.controller.feeds._feeds == {})

    run(check())


def test_nobody_takes_every_view_of_a_radio(monkeypatch):
    monkeypatch.setattr(feeds, "MOST_VIEWS", 6)
    monkeypatch.setattr(feeds, "MOST_OF_ONE_RADIO", 5)
    monkeypatch.setattr(feeds, "MOST_FEEDS", 6)

    async def check():
        async with watched() as (p, _, desk, boss):
            device_id = desk.places["device_id"]
            lee, kim = [await p.person(desk.cookie, name, "viewer") for name in ("lee", "kim")]

            async def refusal(one, number):
                refused = await one.told(
                    stream.WatchRefused, lambda m: m.subscription == number, patience_s=3
                )
                return refused.code, refused.detail

            async with page(p, lee) as first, page(p, lee) as second, page(p, kim) as other:
                for number in range(4):
                    await first.watch(device_id, number, averaging_s=1 + number)
                await until(lambda: len(p.controller.feeds._feeds) == 4)
                await second.watch(device_id, 0, averaging_s=5)
                await second.watch(device_id, 1, averaging_s=6)
                assert await refusal(second, 1) == ("too_many", "different views")
                # The same one on another page is no other one.
                await second.watch(device_id, 2, averaging_s=1)
                await other.watch(device_id, 0)
                await until(lambda: len(p.controller.feeds._feeds) == 6)
                # It is full. Whoever has nothing yet still gets something, but no more.
                await boss.watch(device_id, 1, averaging_s=20)
                await until(lambda: len(p.controller.feeds._feeds) == 7)
                await boss.watch(device_id, 2, averaging_s=21)
                assert await refusal(boss, 2) == ("too_many", "different views")
                # What there is already costs nothing more.
                await boss.watch(device_id, 3, averaging_s=1)
                await desk.open()
                await boss.frame(3)
                assert set(boss.frames) == {1, 3}

    run(check())


def test_a_person_gets_only_so_many_points_from_a_radio():
    """The largest view that there is goes, and not a second one like it."""

    async def check():
        async with watched() as (_, _, desk, one):
            device_id = desk.places["device_id"]
            await one.watch(device_id, 1, size=65_536, frames_per_s=50)
            await one.watch(device_id, 2, size=8192, frames_per_s=50)
            await one.watch(device_id, 3, size=65_536, frames_per_s=10)
            refused = await one.told(stream.WatchRefused)
            assert (refused.subscription, refused.detail) == (3, "points in a second")
            await desk.open()
            await one.frame(1)
            await one.frame(2)
            assert len(one.got(stream.WatchRefused)) == 1

    run(check())


def test_a_person_has_only_so_many_pages(monkeypatch):
    monkeypatch.setattr(streams, "MOST_OF_ONE_PERSON", 2)
    monkeypatch.setattr(streams, "MOST_PAGES", 3)

    async def check():
        async with platform() as p:
            admin = await p.administrator()
            others = [await p.person(admin, name, "viewer") for name in ("kim", "lee")]
            async with page(p, admin), page(p, admin):
                async with page(p, admin) as third:
                    assert await third.ended() == "too_many"
                async with page(p, others[0]):
                    await until(lambda: len(p.controller.streams._pages) == 3)
                    async with page(p, others[1]) as fourth:
                        assert await fourth.ended() == "too_many"
                await until(lambda: len(p.controller.streams._pages) == 2)
                async with page(p, others[1]):
                    await until(lambda: len(p.controller.streams._pages) == 3)

    run(check())


@pytest.mark.parametrize(
    "text",
    [
        "nonsense",
        '{"type": "watch"}',
        '{"type": "unwatch", "subscription": 1, "more": 1}',
        '{"type": "unwatch", "subscription": 70000}',
        " " * 5_000,
        b"\x00",
    ],
)
def test_a_page_that_says_nonsense_is_ended(text):
    async def check():
        async with platform() as p, page(p, await p.administrator()) as one:
            await until(lambda: p.controller.streams._pages)
            if isinstance(text, bytes):
                await one.socket.send_bytes(text)
            else:
                await one.socket.send_str(text)
            async with asyncio.timeout(5):
                await one._reader
            await until(lambda: not p.controller.streams._pages)

    run(check())


# --- machines ---


class FakeMedia:
    """The second connection of a node, played by the test."""

    def __init__(self, path, key=None):
        self._way = Local(path)
        self._headers = {} if key is None else {KEY_HEADER: key}
        self.heard = []

    async def __aenter__(self):
        await self._way.__aenter__()
        self.socket = await self._way.connect(self._headers, path=MEDIA_PATH)
        self._reader = asyncio.create_task(self._read())
        return self

    async def _read(self):
        async for message in self.socket:
            self.heard.append(read(message.data, media.MEDIA_DOWN))

    async def __aexit__(self, *_):
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)
        await self.socket.close()
        await self._way.__aexit__()

    def got(self, kind):
        return [message for message in self.heard if isinstance(message, kind)]


async def _device(p, admin, node, place="1-1"):
    """A radio of this played node."""
    from test_nodes import ready, stick

    from cookie_jar_sdr.link.nodes import Hello, Inventory

    node.say(Hello(software="t", machine="t"), Inventory(radios=(stick(place),)))
    return (await ready(p, admin))[0]


def test_the_controller_asks_a_node_for_what_is_wanted_and_confirms_it():
    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            device_id = await _device(p, admin, node)
            async with page(p, admin) as one:
                await one.watch(device_id, 5, size=256, peaks=1)
                await until(lambda: p.controller.feeds._feeds)
                async with FakeMedia(p.paths.node_socket) as spectra:
                    (wanted,) = await until(lambda: spectra.got(Watch))
                    view = SpectrumView(size=256, peaks=1)
                    assert (wanted.device_id, wanted.view) == (device_id, view)
                    for sequence in (4_294_967_294, 4_294_967_295, 2):
                        await spectra.socket.send_bytes(bare_frame(wanted.number, sequence))
                        await one.frame(5)
                    assert [m.sequence for m in spectra.got(Took)] == [4_294_967_294, 2**32 - 1, 2]
                    # 0 and 1 were too much for the line of the node.
                    assert [f.stamp.sequence for f in one.frames[5]] == [0, 1, 4]
                    assert p.controller.registry.radio(device_id).skipped_frames == 2
                    peaks = Peaks(noise_dbfs=-80.0)
                    await spectra.socket.send_str(
                        write(Strongest(number=wanted.number, found=peaks))
                    )
                    said = await one.told(stream.StrongestSignals)
                    assert (said.subscription, said.found) == (5, peaks)
                    # However many come at once, the page is told and goes on. And nobody
                    # is told of signals who has not asked for them.
                    await one.watch(device_id, 7, size=1024)
                    (_, plain) = await until(
                        lambda: len(spectra.got(Watch)) == 2 and spectra.got(Watch)
                    )
                    for number in (*[wanted.number] * 400, plain.number):
                        await spectra.socket.send_str(write(Strongest(number=number, found=peaks)))
                    await spectra.socket.send_bytes(bare_frame(plain.number))
                    await one.frame(7)
                    assert not one.socket.closed
                    assert {m.subscription for m in one.got(stream.StrongestSignals)} == {5}
                    await one.say(stream.Unwatch(subscription=7))
                    await until(lambda: spectra.got(Unwatch))
                    spectra.heard.clear()
                    # A frame for nobody is no mistake: it was on its way already.
                    await spectra.socket.send_bytes(bare_frame(wanted.number + 1))
                    await one.watch(device_id, 6, size=512)
                    (second,) = await until(lambda: spectra.got(Watch))
                    await one.say(stream.Unwatch(subscription=6))
                    (gone,) = await until(lambda: spectra.got(Unwatch))
                    assert gone.number == second.number != wanted.number
                # The next connection hears it again, and counts from its own beginning.
                async with FakeMedia(p.paths.node_socket) as spectra:
                    (again,) = await until(lambda: spectra.got(Watch))
                    assert again == wanted
                    await spectra.socket.send_bytes(bare_frame(wanted.number, 0))
                    await one.frame(5)
                    assert one.frames[5][-1].stamp.sequence == 5
                    assert p.controller.registry.radio(device_id).skipped_frames == 2
                    # A newer connection takes the place of the one before.
                    async with FakeMedia(p.paths.node_socket) as newer:
                        await until(lambda: newer.got(Watch))
                        await until(lambda: spectra._reader.done())

    run(check())


@pytest.mark.parametrize("wrong", [b"nonsense", '{"type": "peaks"}'])
def test_a_node_that_sends_nonsense_is_cut_off(wrong, caplog):
    async def check():
        async with platform() as p, FakeMedia(p.paths.node_socket) as spectra:
            await until(lambda: p.controller.feeds._links)
            if isinstance(wrong, bytes):
                await spectra.socket.send_bytes(wrong)
            else:
                await spectra.socket.send_str(wrong)
            await until(lambda: spectra._reader.done())
            assert p.controller.feeds._links == {}

    run(check())
    assert "are cut off" in caplog.text


def test_a_node_shows_nothing_of_the_radios_of_another_and_is_shut_out_at_once():
    from test_nodes import shed

    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            device_id = await _device(p, admin, node)
            node_id, key = await shed(p, admin)
            async with Local(p.paths.controller_socket) as way:
                with pytest.raises(ContractError) as answer:
                    await way.connect({KEY_HEADER: "cjn_x"}, path=MEDIA_PATH)
                assert answer.value.code == "not_signed_in"
            async with (
                page(p, admin) as one,
                FakeMedia(p.paths.node_socket) as own,
                FakeMedia(p.paths.controller_socket, key) as other,
            ):
                await one.watch(device_id, 5)
                (wanted,) = await until(lambda: own.got(Watch))
                await other.socket.send_bytes(bare_frame(wanted.number, 7))
                await other.socket.send_str(
                    write(Strongest(number=wanted.number, found=Peaks(noise_dbfs=-1.0)))
                )
                await own.socket.send_bytes(bare_frame(wanted.number, 1))
                await until(lambda: one.frames.get(5))
                assert (len(one.frames[5]), other.heard) == (1, [])
                assert one.got(stream.StrongestSignals) == []

                place = {"node_id": node_id}
                await p.ask("nodes.change", {"admitted": False}, cookie=admin, places=place)
                await until(lambda: other._reader.done())
                assert set(p.controller.feeds._links) == {p.controller.registry.local_id}
            # And with a key that was still good when the connection was asked for.
            late = PlayedSocket()
            late.hear(b"nonsense")
            async with asyncio.timeout(2):
                await p.controller.feeds.serve_node(node_id, late)
            assert p.controller.feeds._links == {}
            assert late.incoming.qsize() == 2, "it was not even listened to"

    run(check())


def test_a_node_sends_no_more_than_it_was_asked_for():
    """What it was asked for costs the others nothing, and everything else does not get far."""

    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            device_id = await _device(p, admin, node)
            async with page(p, admin) as one, FakeMedia(p.paths.node_socket) as spectra:
                await one.watch(device_id, 5, size=256, frames_per_s=2)
                (wanted,) = await until(lambda: spectra.got(Watch))
                (link,) = p.controller.feeds._links.values()
                began = time.monotonic()
                for sequence in range(60):
                    await spectra.socket.send_bytes(bare_frame(wanted.number, sequence))
                await until(lambda: len(spectra.got(Took)) >= 1)
                await asyncio.sleep(0.2)
                assert time.monotonic() - began < 1
                # Twice as many as in a second, and a few. They cost nothing, the rest does.
                most = 2 * 2 + feeds._A_FEW
                feed = p.controller.feeds._feeds[wanted.number]
                assert feed.last == most - 1
                assert link._throttle._heard == 60 - most
                await asyncio.sleep(1.0)
                await spectra.socket.send_bytes(bare_frame(wanted.number, 60))
                await until(lambda: feed.last == 60)

    run(check())


def test_whoever_sends_too_much_is_slowed_down(monkeypatch):
    monkeypatch.setattr(feeds, "_FROM_A_NODE", 20)
    monkeypatch.setattr(streams, "_FROM_A_PAGE", 60)

    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            device_id = await _device(p, admin, node)
            async with page(p, admin) as one, FakeMedia(p.paths.node_socket) as spectra:
                (link,) = await until(lambda: list(p.controller.feeds._links.values()))
                began = time.monotonic()
                # Nobody has asked for these. One of 8 KiB counts as three.
                large = bare_frame(9) + b""
                for _ in range(41):
                    await spectra.socket.send_bytes(large)
                await one.watch(device_id, 5, size=256)
                (wanted,) = await until(lambda: spectra.got(Watch))
                await spectra.socket.send_bytes(bare_frame(wanted.number, 1))
                await one.frame(5)
                assert 0.9 < time.monotonic() - began < 4
                # Three new views are as much as sixty words of another kind.
                await asyncio.sleep(1.1)
                began = time.monotonic()
                for number in range(4):
                    await one.watch(device_id, number, size=512 << number)
                await until(lambda: len(p.controller.feeds._feeds) == 5)
                assert 0.5 < time.monotonic() - began < 3
                # And so are sixty words.
                await asyncio.sleep(1.1)
                began = time.monotonic()
                for sequence in range(70):
                    await one.say(stream.Drawn(subscription=99, sequence=sequence))
                await one.watch(device_id, 0, size=256)
                await until(lambda: len(p.controller.feeds._feeds) == 4)
                assert 0.5 < time.monotonic() - began < 3
                assert link is next(iter(p.controller.feeds._links.values()))

    run(check())


def test_a_node_hears_only_what_counts_in_the_end():
    """So a page that changes its mind all the time never cuts off a slow node."""

    async def check():
        async with watched() as (p, _, desk, _):
            hub, nodes = p.controller.streams, p.controller.feeds
            device_id = desk.places["device_id"]
            socket = PlayedSocket()
            socket.reads.clear()
            node_id = p.controller.registry.local_id
            work = asyncio.create_task(nodes.serve_node(node_id, socket))
            await until(lambda: nodes._links[node_id]._socket is socket)
            (principal,) = {page.principal for page in hub._pages}
            mine = streams.PageStream(PlayedSocket(), principal, None, time.monotonic)
            hub._follow(mine, stream.Watch(subscription=0, device_id=device_id))
            await asyncio.sleep(0.05)  # this one is on its way
            for number in range(1, 2_000):
                view = SpectrumView(size=256, averaging_s=number / 100)
                hub._follow(mine, stream.Watch(subscription=1, device_id=device_id, view=view))
            nodes.unfollow(mine, 0)
            assert not nodes._links[node_id].over
            assert len(nodes._links[node_id]._notes) == 2
            socket.reads.set()
            await until(lambda: len(socket.sent) == 3)
            said = [read(text, media.MEDIA_DOWN) for text in socket.sent]
            assert [type(message) for message in said] == [Watch, Watch, Unwatch]
            assert said[1].view.averaging_s == 19.99
            assert said[2].number == said[0].number
            # A list of signals that nobody waits for any more stays here.
            found = Strongest(number=said[1].number, found=Peaks(noise_dbfs=-90.0, peaks=()))
            nodes._feeds[said[1].number].wanted = SpectrumView(size=256, peaks=1)
            nodes._strongest(nodes._links[node_id], found)
            assert list(mine._notes) == [1]
            # Many frames are confirmed by the last of them.
            socket.reads.clear()
            for sequence in range(30):
                nodes._frame(nodes._links[node_id], bare_frame(said[1].number, sequence))
            socket.reads.set()
            await until(lambda: len(socket.sent) == 4)
            assert read(socket.sent[3], media.MEDIA_DOWN).sequence == 29
            # Nothing is confirmed of what nobody wants any more.
            socket.reads.clear()
            for sequence in range(30, 34):
                nodes._frame(nodes._links[node_id], bare_frame(said[1].number, sequence))
            nodes.unfollow(mine, 1)
            assert not mine._notes
            socket.reads.set()
            await until(lambda: len(socket.sent) == 5)
            assert read(socket.sent[4], media.MEDIA_DOWN) == Unwatch(number=said[1].number)
            assert not nodes._links[node_id]._notes
            nodes._links[node_id].end()
            await work

    run(check())


def test_the_spectra_come_back_after_every_restart():
    async def check():
        async with watched() as (p, machine, desk, one):
            device_id = desk.places["device_id"]
            await one.watch(device_id, size=256)
            await desk.open()
            await one.frame()
            await machine.stop_relay()
            await asyncio.sleep(0.2)
            seen = len(one.frames[1])
            await asyncio.sleep(0.2)
            assert len(one.frames[1]) == seen
            machine.start_relay()
            await one.frame()
            numbers = [frame.stamp.sequence for frame in one.frames[1]]
            assert numbers == sorted(set(numbers))
            # A new controller knows nothing of the pages. They come and say it again.
            await p.restart_controller()
            assert await one.ended() == "unavailable"
            async with page(p, desk.cookie) as again:
                await again.watch(device_id, size=256)
                assert (await again.told(stream.RadioNow)).radio.device.device_id == device_id
                await until(lambda: p.controller.registry.local_id in p.controller.registry._links)
                await desk.open()
                await again.frame()

    run(check())


def test_the_api_ends_its_streams_before_it_stops():
    async def check():
        async with watched() as (p, _, desk, one):
            await one.watch(desk.places["device_id"], size=256)
            await desk.open()
            await one.frame()
            began = time.monotonic()
            await p._runner.cleanup()
            assert time.monotonic() - began < 2
            assert await one.ended() == "unavailable"

    run(check())


def test_the_spectra_of_a_machine_elsewhere(tmp_path):
    from test_nodes import another_machine, shed

    async def check():
        ours = Certificates(tmp_path / "certificates")
        async with platform(ours.authority) as p, Front(p.address, ours) as front:
            admin = await p.administrator()
            node_id, secret = await shed(p, admin)
            key = NodeKey(
                url=front.url,
                authority=ours.authority.read_text("utf-8"),
                node_id=node_id,
                key=secret,
            )
            # A short name: the path of a socket has 107 characters at the most.
            (tmp_path / "s").mkdir()
            with another_machine(tmp_path / "s") as paths:
                async with Machine(paths, key) as machine, page(p, admin) as one:
                    machine.plug(**SIGNAL)
                    seen = await one.told(stream.RadioNow)
                    desk = Desk(p, admin, seen.radio.device.device_id)
                    await desk.ask("devices.change", {"enabled": True})
                    await one.watch(desk.places["device_id"], size=1024, frames_per_s=20)
                    await desk.open()
                    frame = await one.frame()
                    assert abs(strongest(frame) - 100_200_000) <= RATE / 1024

                    # A long way costs time, and no frames.
                    front.delay_s = 0.1
                    await asyncio.sleep(0.5)
                    before = len(one.frames[1])
                    await asyncio.sleep(2.0)
                    assert len(one.frames[1]) - before >= 35
                    front.delay_s = 0.0

                    await front.cut()
                    await one.frame()
                    place = {"node_id": node_id}
                    await p.ask("nodes.change", {"admitted": False}, cookie=admin, places=place)
                    await until(lambda: not p.controller.feeds._links)
                    await asyncio.sleep(0.2)
                    before = len(one.frames[1])
                    await asyncio.sleep(1.0)
                    assert len(one.frames[1]) == before

    run(check())


def test_a_page_is_told_as_much_as_it_reads():
    """And hears later what it was too slow for."""

    async def check():
        async with watched() as (p, _, desk, _):
            hub = p.controller.streams
            principal = next(iter(hub._pages)).principal
            socket = PlayedSocket()
            socket.reads.clear()
            one = streams.PageStream(socket, principal, desk.cookie, time.monotonic)
            work = asyncio.create_task(hub.serve_page(one))
            await until(lambda: one in hub._pages)
            for _ in range(streams._ENOUGH * 2):
                one.told.clear()
                hub._tell(one, {}, ())
            assert one.waiting <= streams._ENOUGH
            assert not one.over
            socket.reads.set()
            await until(lambda: one.waiting == 0)
            one.end()
            await work

    run(check())


def test_a_played_page_reads_like_a_real_one():
    """Every message to a page is one that it knows, with no field that it does not."""
    assert Page.__doc__
    assert set(stream.TO_PAGE) == {
        *("radio", "status", "removed", "all_told"),
        *("scan", "signals", "peaks", "refused", "silent", "ended"),
        *("decoder", "decoder_removed", "results", "recording"),
    }
