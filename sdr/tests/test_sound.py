"""Sound from the radio to the page: who hears what, and what has to be accepted first."""

from __future__ import annotations

import asyncio
import contextlib
import time

import msgspec
import numpy as np
import pytest
from bench import FakeNode, PlayedSocket, platform, run, until
from desk import one_radio
from page import page
from sound import channel, tone_in
from test_media import frame as bare_frame
from test_nodes import ready, stick
from test_stream import FakeMedia, _device, looked

from cookie_jar_sdr.contracts import (
    BandPlan,
    ContractError,
    IdKind,
    Reception,
    SpectrumView,
    decode_frame,
    new_id,
    now,
)
from cookie_jar_sdr.contracts import ReceiveMode as M
from cookie_jar_sdr.contracts.frames import AudioFrame, Flag, numbered
from cookie_jar_sdr.contracts.streaming import AudioChannel
from cookie_jar_sdr.controller import feeds, notices, streams
from cookie_jar_sdr.controller.notices import LISTENING, Rule
from cookie_jar_sdr.interface import stream
from cookie_jar_sdr.link.media import (
    KEPT_FOR_A_PAGE,
    MEDIA_DOWN,
    Listen,
    Silent,
    Unwatch,
    Watch,
)
from cookie_jar_sdr.link.nodes import Hello, Inventory, read, write
from cookie_jar_sdr.store import StoreError

MHZ = 1_000_000
#: Two stations that send a tone each.
FIRST = channel(M.NFM, 100_200_000)
SECOND = channel(M.AM, 99_800_000)
ON_AIR = {
    "signals": [
        {"hz": 100_200_000, "dbfs": -30.0, "mode": "nfm", "tone_hz": 1_200.0},
        {"hz": 99_800_000, "dbfs": -30.0, "mode": "am", "tone_hz": 700.0},
    ]
}
PLAN = {
    "name": "For tests",
    "region": "Nowhere",
    "source": "Made up",
    "licence": "None",
    "entries": [
        {"low_hz": 90 * MHZ, "high_hz": 100 * MHZ, "name": "One", "reception": "general"},
        {"low_hz": 100 * MHZ, "high_hz": 101 * MHZ, "name": "Two", "reception": "general"},
        {"low_hz": 101 * MHZ, "high_hz": 102 * MHZ, "name": "Theirs", "reception": "private"},
        {"low_hz": 102 * MHZ, "high_hz": 103 * MHZ, "name": "Nobody knows"},
        {"low_hz": 104 * MHZ, "high_hz": 105 * MHZ, "name": "Four", "reception": "general"},
    ],
}
AUDIO = AudioFrame(
    stamp=decode_frame(bare_frame()).stamp,
    rate_sps=48_000,
    level_dbfs=-10.0,
    channels=1,
    samples=b"\0\0",
).encode()


def a_plan():
    return msgspec.convert({**PLAN, "plan_id": new_id(IdKind.PLAN), "changed_at": now()}, BandPlan)


async def open_ears(p, admin, *, accept=True, plan=PLAN):
    """What an administrator does before anybody can listen. The plan."""
    if accept:
        body = {"version": LISTENING.version}
        places = {"notice": LISTENING.name}
        accepted = await p.ask("notices.accept", body, cookie=admin, places=places)
        assert accepted.status == 200, accepted.data
    made = (await p.ask("band_plans.create", plan, cookie=admin)).data
    used = await p.ask("settings.change", {"band_plan": made["plan_id"]}, cookie=admin)
    assert used.status == 200, used.data
    # The pages are told of the rule within a moment.
    await until(lambda: p.controller.streams._rule.plan is not None)
    await until(lambda: p.controller.streams._rule.accepted is accept)
    return made


@contextlib.asynccontextmanager
async def on_air(**ears):
    """One radio with two stations, an administrator, and their page."""
    async with (
        one_radio(**ON_AIR) as (p, machine, desk),
        page(p, desk.cookie) as one,
    ):
        await open_ears(p, desk.cookie, **ears)
        yield p, machine, desk, one


async def sound(one, number=1, frames=8):
    """What this page hears from now on, and at what rate."""
    seen = len(one.frames.get(number, ()))
    # The filters have to be full first.
    await until(lambda: len(one.frames.get(number, ())) >= seen + frames + 4)
    some = one.frames[number][-frames:]
    return np.concatenate([np.frombuffer(f.samples, "<i2") for f in some]) / 32_767, some[
        0
    ].rate_sps


async def refusal(one, number=1):
    refused = await one.told(stream.WatchRefused, lambda m: m.subscription == number)
    one.messages.remove(refused)
    return refused.code, refused.detail


# --- what is heard ---


def test_two_people_hear_two_channels_of_one_radio():
    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            lee = await p.person(desk.cookie, "lee", "operator")
            async with page(p, lee) as other:
                await one.listen(device_id, FIRST, 5)
                await other.listen(device_id, SECOND, 5)
                await other.watch(device_id, 6, size=256)
                session = await desk.open(gain=10.0)
                assert tone_in(*await sound(one, 5), 1_200)[1] > 25
                assert tone_in(*await sound(other, 5), 700)[1] > 25
                await other.frame(6)
                frame = one.frames[5][-1]
                assert frame.stamp.frequency_hz == FIRST.frequency_hz
                assert frame.stamp.run == session["configuration"]["run"]
                assert frame.stamp.flags & Flag.SIMULATED
                assert frame.level_dbfs == pytest.approx(-20, abs=0.5)
                for heard in (one, other):
                    assert heard.got(stream.Silent) == [
                        stream.Silent(subscription=5, code=None, detail="")
                    ]
                # Every frame has come, and in its order.
                numbers = [f.stamp.sequence for f in one.frames[5]]
                assert numbers == list(range(len(numbers)))
            # The log says who listened to which radio, and not to what.
            log = [e for e in await p.log(desk.cookie) if e["action"] == "stream.listen"]
            assert len({e["actor"] for e in log}) == 2
            assert [e["object_id"] for e in log] == [device_id] * 2
            assert "100200000" not in str(log)
            assert "nfm" not in str(log)

    run(check())


def test_a_listener_is_told_why_there_is_no_sound():
    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            await desk.open(centre_hz=104_500_000)
            await one.listen(device_id, FIRST)
            silent = await one.told(stream.Silent)
            assert (silent.code, silent.detail) == ("out_of_range", "frequency_hz")
            lee = await p.person(desk.cookie, "lee", "operator")
            async with page(p, lee) as late:
                # Whoever comes later wants to know it as well.
                await late.listen(device_id, FIRST, 2)
                assert (await late.told(stream.Silent)).code == "out_of_range"
                await desk.change(centre_hz=100_000_000)
                assert tone_in(*await sound(late, 2), 1_200)[1] > 25
                assert late.got(stream.Silent)[-1].code is None
            assert one.got(stream.Silent)[-1].code is None

    run(check())


def test_a_channel_is_changed_without_a_break():
    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            await desk.open()
            await one.listen(device_id, FIRST)
            await sound(one)
            (number,) = p.controller.feeds._feeds
            await one.listen(device_id, SECOND)
            await one.frame(wanted=lambda f: f.stamp.frequency_hz == SECOND.frequency_hz)
            assert tone_in(*await sound(one), 700)[1] > 25
            assert list(p.controller.feeds._feeds) == [number]
            numbers = [f.stamp.sequence for f in one.frames[1]]
            assert numbers == list(range(len(numbers)))
            # What two hear alike is worked out once, and is not changed under one of them.
            async with page(p, desk.cookie) as other:
                await other.listen(device_id, SECOND, 9)
                await sound(other, 9)
                assert len(p.controller.feeds._feeds) == 1
                await other.listen(device_id, FIRST, 9)
                assert tone_in(*await sound(other, 9), 1_200)[1] > 25
                assert tone_in(*await sound(one), 700)[1] > 25
                assert len(p.controller.feeds._feeds) == 2
                # And whoever comes to what another one hears already joins them.
                await other.listen(device_id, SECOND, 9)
                await until(lambda: len(p.controller.feeds._feeds) == 1)
            log = [e for e in await p.log(desk.cookie) if e["action"] == "stream.listen"]
            assert len(log) == 2, "one line for each page"

    run(check())


def test_a_page_that_is_slow_misses_the_oldest_sound():
    async def check():
        async with on_air() as (_, _, desk, one):
            one.draws = False
            await one.listen(desk.places["device_id"], FIRST)
            await desk.open()
            await until(lambda: one.frames.get(1))
            await asyncio.sleep(2.5)
            before = list(one.frames[1])
            assert len(before) < 2.5 * 17
            last = before[-1].stamp.sequence
            assert [f.stamp.sequence for f in before] == list(range(last + 1))
            one.draws = True
            await one.say(stream.Drawn(subscription=1, sequence=last))
            fresh = await one.frame(patience_s=2)
            # What waited goes on at once, and what was before that is gone.
            assert fresh.stamp.sequence > last + 1
            await sound(one)
            numbers = [f.stamp.sequence for f in one.frames[1]][len(before) :]
            assert numbers == list(range(numbers[0], numbers[-1] + 1))
            assert len(before) + KEPT_FOR_A_PAGE + numbers[0] >= last

    run(check())


# --- who may hear what ---


def test_nothing_is_heard_before_an_administrator_has_accepted_the_notice():
    async def check():
        async with one_radio(**ON_AIR) as (p, _, desk):
            await open_ears(p, desk.cookie, accept=False)
            await desk.open()
            async with page(p, desk.cookie) as one:
                await one.listen(desk.places["device_id"], FIRST)
                assert await refusal(one) == ("notice_needed", "listening")
                assert p.controller.feeds._feeds == {}
                assert all(e["action"] != "stream.listen" for e in await p.log(desk.cookie))

    run(check())


@pytest.mark.parametrize(
    ("hertz", "width", "allowed"),
    [
        (100_200_000, 12_500, True),
        # Two bands side by side are one, and what is between two others is not.
        (100 * MHZ, 200_000, True),
        (90 * MHZ + 6_250, 12_500, True),
        (90 * MHZ + 6_249, 12_500, False),
        (101 * MHZ - 6_250, 12_500, True),
        (101 * MHZ - 6_249, 12_500, False),
        (101_500_000, 12_500, False),
        (102_500_000, 12_500, False),
        (103_500_000, 12_500, False),
        (104_500_000, 12_500, True),
        (105 * MHZ, 12_500, False),
        (102_500_000, 200_000, False),
        (89 * MHZ, 12_500, False),
        (106 * MHZ, 12_500, False),
        # There is nothing below zero, so nobody has said for whom it is.
        (6_249, 12_500, False),
        (0, 12_500, False),
    ],
)
def test_only_what_is_meant_for_everybody_is_heard(hertz, width, allowed):
    plan = a_plan()
    wanted = AudioChannel(frequency_hz=hertz, mode=M.NFM, bandwidth_hz=width)
    rule = Rule(accepted=True, plan=plan)
    for refused in (Rule(), Rule(plan=plan), Rule(accepted=True)):
        with pytest.raises(ContractError):
            refused.check(*wanted.band)
    if allowed:
        rule.check(*wanted.band)
    else:
        with pytest.raises(ContractError) as told:
            rule.check(*wanted.band)
        assert told.value.code == ("out_of_range" if hertz < 6_250 else "not_for_everyone")


@pytest.mark.parametrize("mode", list(M))
def test_near_zero_all_of_the_channel_counts(mode):
    everything = {"low_hz": 0, "high_hz": 30 * MHZ, "name": "All", "reception": "general"}
    plan = msgspec.structs.replace(
        a_plan(), entries=(msgspec.convert(everything, type(a_plan().entries[0])),)
    )
    wanted = AudioChannel(frequency_hz=0, mode=mode, bandwidth_hz=8_000)
    if mode is M.USB:
        Rule(accepted=True, plan=plan).check(*wanted.band)
    else:
        with pytest.raises(ContractError, match="frequency_hz"):
            Rule(accepted=True, plan=plan).check(*wanted.band)
    # And without a plan there is nothing at all.
    with pytest.raises(ContractError):
        Rule(accepted=True).check(*wanted.band)


@pytest.mark.parametrize(
    ("hertz", "ppm", "allowed"),
    [
        (100_500_000, 1_000.0, True),
        # It is then heard 100 kHz above and below.
        (100_950_000, -1_000.0, False),
        (100_850_000, -1_000.0, True),
        (100_950_000, 1_000.0, True),
        (90_080_000, 1_000.0, False),
        (90_100_000, 1_000.0, True),
        # What an honest crystal is off by takes only the last channel at an edge.
        (101 * MHZ - 6_250, -50.0, False),
        (101 * MHZ - 6_250 - 5_200, -50.0, True),
        # A good one takes nothing.
        (101 * MHZ - 6_250, -5.0, True),
        (90 * MHZ + 6_250, 5.0, True),
    ],
)
def test_a_correction_moves_nothing_into_what_can_be_heard(hertz, ppm, allowed):
    rule = Rule(accepted=True, plan=a_plan())
    wanted = AudioChannel(frequency_hz=hertz, mode=M.NFM, bandwidth_hz=12_500)
    rule.check(*wanted.band)
    rule.check(*wanted.band, {0.0})
    if allowed:
        rule.check(*wanted.band, {0.0, ppm})
    else:
        with pytest.raises(ContractError) as told:
            rule.check(*wanted.band, {0.0, ppm})
        assert (told.value.code, told.value.detail) == ("not_for_everyone", "correction_ppm")


def test_a_sideband_counts_where_it_is():
    """The place that is chosen is that of the carrier, at one end of the channel."""
    rule = Rule(accepted=True, plan=a_plan())
    edge = {"frequency_hz": 101 * MHZ, "bandwidth_hz": 3_000}
    rule.check(*AudioChannel(mode=M.LSB, **edge).band)
    with pytest.raises(ContractError):
        rule.check(*AudioChannel(mode=M.USB, **edge).band)
    with pytest.raises(ContractError):
        rule.check(*AudioChannel(mode=M.CW, **edge).band)


def test_who_may_only_look_hears_nothing():
    async def check():
        async with on_air() as (p, _, desk, _):
            await desk.open()
            viewer = await p.person(desk.cookie, "kim", "viewer")
            async with page(p, viewer) as one:
                await one.listen(desk.places["device_id"], FIRST)
                assert await refusal(one) == ("not_allowed", "needs the role operator")
                # What they may do goes on.
                await one.watch(desk.places["device_id"], 2)
                await one.frame(2)
                assert 1 not in one.frames

    run(check())


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("notice", "notice_needed"),
        ("other plan", "not_for_everyone"),
        ("no plan", "not_for_everyone"),
        ("role", "not_allowed"),
    ],
)
def test_the_sound_ends_with_the_right_to_it(change, code):
    async def check():
        async with on_air() as (p, _, desk, _):
            device_id = desk.places["device_id"]
            await desk.open()
            lee = await p.person(desk.cookie, "lee", "administrator")
            wish = {"name": "x", "role": "operator", "days": 1}
            made = await p.ask("tokens.create", wish, cookie=lee)
            # A sign-in ends with the role. A program goes on with what its owner still may.
            async with page(p, token=made.data["secret"]) as one:
                await one.listen(device_id, FIRST)
                await one.watch(device_id, 2)
                await sound(one)

                async def ask(name, body=None, **places):
                    answered = await p.ask(name, body, cookie=desk.cookie, places=places)
                    assert answered.status in (200, 204), answered.data
                    return answered.data

                if change == "notice":
                    await ask("notices.withdraw", notice="listening")
                elif change == "no plan":
                    await ask("settings.change", {"band_plan": ""})
                elif change == "other plan":
                    (plan,) = [
                        one
                        for one in (await ask("band_plans.list"))["plans"]
                        if one["name"] == PLAN["name"]
                    ]
                    entries = [{**PLAN["entries"][1], "reception": "private"}]
                    await ask(
                        "band_plans.change", {**PLAN, "entries": entries}, plan_id=plan["plan_id"]
                    )
                else:
                    users = (await ask("users.list"))["users"]
                    (user_id,) = [u["user_id"] for u in users if u["name"] == "lee"]
                    await ask("users.change", {"role": "viewer"}, user_id=user_id)
                assert (await refusal(one))[0] == code
                heard = len(one.frames[1])
                # What they may still see goes on.
                await one.frame(2)
                await asyncio.sleep(0.2)
                assert len(one.frames[1]) - heard <= 1
                await one.listen(device_id, FIRST)
                assert (await refusal(one))[0] == code

    run(check())


def test_a_wrong_correction_opens_no_other_band():
    """Whoever sets the radio names the correction, and could hear their neighbour with it."""
    private = {"hz": 101_050_000, "dbfs": -30.0, "mode": "nfm", "tone_hz": 1_200.0}
    near = channel(M.NFM, 100_949_100)

    async def check():
        async with (
            one_radio(signals=[private]) as (p, _, desk),
            page(p, desk.cookie) as one,
        ):
            await open_ears(p, desk.cookie)
            device_id = desk.places["device_id"]
            await one.listen(device_id, near)
            await desk.open(centre_hz=100_900_000)
            await sound(one)
            # The sound ends before the radio is set, and not with the next look at it.
            await desk.change(correction_ppm=-1_000.0)
            assert await refusal(one) == ("not_for_everyone", "correction_ppm")
            assert p.controller.feeds._feeds == {}
            assert max(frame.level_dbfs for frame in one.frames[1]) < -50
            await one.listen(device_id, near)
            assert (await refusal(one))[1] == "correction_ppm"
            await desk.change(correction_ppm=0.0)
            await until(lambda: p.controller.registry.radio(device_id).corrections_ppm == {0.0})
            await one.listen(device_id, near)
            await sound(one)
            assert one.got(stream.WatchRefused) == []

    run(check())


def test_a_correction_counts_from_the_order_on_and_until_the_radio_says_it_is_gone():
    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            device_id = await _device(p, admin, node)
            radio = p.controller.registry.radio(device_id)
            told = []
            p.controller.registry.corrected = lambda i: told.append((i, radio.corrections_ppm))
            assert radio.corrections_ppm == frozenset()
            await p.ask("lease.take", {}, cookie=admin, places={"device_id": device_id})
            wish = {"centre_hz": 100 * MHZ, "sample_rate_sps": 2_400_000, "correction_ppm": 3.0}
            opening = asyncio.create_task(
                p.ask("session.open", wish, cookie=admin, places={"device_id": device_id})
            )
            await until(lambda: told)
            assert told == [(device_id, {3.0})]
            opening.cancel()
            await asyncio.gather(opening, return_exceptions=True)

    run(check())


def test_a_channel_that_is_not_for_everybody_ends_the_one_before():
    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            await desk.open()
            await one.listen(device_id, FIRST)
            await sound(one)
            await one.listen(device_id, channel(M.NFM, 101_500_000))
            assert await refusal(one) == ("not_for_everyone", "")
            assert p.controller.feeds._feeds == {}
            await one.listen(new_id(IdKind.DEVICE), FIRST)
            assert (await refusal(one))[0] == "not_found"

    run(check())


def test_nobody_begins_to_listen_when_that_cannot_be_written_down(monkeypatch):
    async def check():
        async with on_air() as (p, _, desk, one):

            async def fails(*_):
                raise ContractError("unavailable", "the database")

            monkeypatch.setattr(p.controller.desk, "write_down", fails)
            await one.listen(desk.places["device_id"], FIRST)
            assert (await refusal(one))[0] == "unavailable"
            assert p.controller.feeds._feeds == {}

    run(check())


@pytest.mark.parametrize("fault", ["fails", "hangs"])
def test_a_right_that_ended_and_cannot_be_read_ends_all_sound(monkeypatch, fault):
    """Pictures can wait a minute for the database. What may be private cannot."""

    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            await desk.open()
            await one.listen(device_id, FIRST)
            await one.watch(device_id, 2)
            await sound(one)

            async def broken(*_):
                if fault == "hangs":
                    await asyncio.sleep(60)
                raise StoreError("the disk is gone")

            monkeypatch.setattr(p.controller.streams._desk, "who_remains", broken)
            began = time.monotonic()
            await p.ask("notices.withdraw", cookie=desk.cookie, places={"notice": "listening"})
            assert (await refusal(one))[0] == "unavailable"
            assert time.monotonic() - began < 3
            await one.frame(2)
            if fault == "fails":
                await one.listen(device_id, SECOND, 3)
                assert (await refusal(one, 3))[0] == "unavailable"
            assert all(not feed.is_sound for feed in p.controller.feeds._feeds.values())

    run(check())


def test_whoever_was_shut_out_a_moment_ago_does_not_begin_to_listen(monkeypatch):
    """And the log does not say that they did."""
    monkeypatch.setattr(streams, "_TICK_S", 0.5)

    async def check():
        async with on_air() as (p, _, desk, _):
            lee = await p.person(desk.cookie, "lee", "operator")
            async with page(p, lee) as one:
                await one.told(stream.AllTold)
                await until(lambda: looked(p.controller.streams))
                await p.ask("account.sign_out", cookie=lee)
                await one.listen(desk.places["device_id"], FIRST)
                assert await one.ended() == "not_signed_in"
            assert all(e["action"] != "stream.listen" for e in await p.log(desk.cookie))

    run(check())


def test_the_log_has_a_line_for_each_time_that_somebody_begins(monkeypatch):
    async def check():
        async with on_air() as (p, _, desk, one):
            device_id, notice = desk.places["device_id"], {"notice": LISTENING.name}
            await desk.open()

            async def lines():
                return [e["action"] for e in await p.log(desk.cookie)].count("stream.listen")

            async def again():
                await one.listen(device_id, FIRST)
                await sound(one)
                await one.say(stream.Unwatch(subscription=1))
                await until(lambda: not p.controller.feeds._feeds)

            await again()
            await again()
            assert await lines() == 1, "a short pause is no new beginning"
            await one.listen(device_id, FIRST)
            await sound(one)
            await p.ask("notices.withdraw", cookie=desk.cookie, places=notice)
            await refusal(one)
            accepted = {"version": LISTENING.version}
            await p.ask("notices.accept", accepted, cookie=desk.cookie, places=notice)
            await again()
            assert await lines() == 2
            monkeypatch.setattr(streams, "_A_PAUSE_S", 0.6)
            # Whoever listens all the time does not begin again when they turn the knob.
            await one.listen(device_id, FIRST)
            await sound(one, frames=20)
            await one.listen(device_id, SECOND)
            await sound(one)
            assert await lines() == 2
            await one.say(stream.Unwatch(subscription=1))
            await asyncio.sleep(1)
            await again()
            assert await lines() == 3

    run(check())


def test_whoever_accepts_the_notice_can_listen_at_once(monkeypatch):
    """Not only when the platform looks at the rights of all the next time."""

    async def check():
        async with one_radio(**ON_AIR) as (p, _, desk), page(p, desk.cookie) as one:
            monkeypatch.setattr(streams, "_TICK_S", 60)
            await asyncio.sleep(0.3)
            made = (await p.ask("band_plans.create", PLAN, cookie=desk.cookie)).data
            await p.ask("settings.change", {"band_plan": made["plan_id"]}, cookie=desk.cookie)
            body, places = {"version": LISTENING.version}, {"notice": LISTENING.name}
            await p.ask("notices.accept", body, cookie=desk.cookie, places=places)
            await one.listen(desk.places["device_id"], FIRST)
            await until(lambda: p.controller.feeds._feeds or one.got(stream.WatchRefused))
            assert one.got(stream.WatchRefused) == []

    run(check())


def test_what_was_read_first_is_not_taken_for_the_newest(monkeypatch):
    """The platform looks at the rights of all just when somebody accepts the notice."""

    async def check():
        async with one_radio(**ON_AIR) as (p, _, desk), page(p, desk.cookie) as one:
            monkeypatch.setattr(streams, "_TICK_S", 60)
            await asyncio.sleep(0.3)
            hub, on = p.controller.streams, asyncio.Event()
            who_remains = p.controller.desk.who_remains
            waits = [on]

            async def slowly(*args):
                found = await who_remains(*args)
                if waits:
                    await waits.pop().wait()
                return found

            monkeypatch.setattr(p.controller.desk, "who_remains", slowly)
            early = asyncio.create_task(hub._look_again())
            await asyncio.sleep(0.1)
            made = (await p.ask("band_plans.create", PLAN, cookie=desk.cookie)).data
            await p.ask("settings.change", {"band_plan": made["plan_id"]}, cookie=desk.cookie)
            body, places = {"version": LISTENING.version}, {"notice": LISTENING.name}
            await p.ask("notices.accept", body, cookie=desk.cookie, places=places)
            await one.listen(desk.places["device_id"], FIRST)
            await asyncio.sleep(0.1)
            assert one.got(stream.WatchRefused) == []
            on.set()
            await until(lambda: p.controller.feeds._feeds or one.got(stream.WatchRefused))
            await early
            assert one.got(stream.WatchRefused) == []
            hub._rule.check(*FIRST.band)

    run(check())


def test_what_changes_while_it_is_written_down_counts(monkeypatch):
    async def check():
        async with on_air() as (p, _, desk, one):

            async def takes_a_while(*_):
                p.controller.streams._rule = Rule()

            monkeypatch.setattr(p.controller.desk, "write_down", takes_a_while)
            await one.listen(desk.places["device_id"], FIRST)
            assert (await refusal(one))[0] == "notice_needed"
            assert p.controller.feeds._feeds == {}

    run(check())


def test_a_page_has_so_many_watches_whatever_they_are(monkeypatch):
    monkeypatch.setattr(streams, "MOST_WATCHES", 2)

    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            await one.watch(device_id, 1)
            await one.listen(device_id, FIRST, 2)
            await one.listen(device_id, SECOND, 3)
            assert await refusal(one, 3) == ("too_many", "watches of one page")
            # In the place of another one there is always room.
            await one.listen(device_id, SECOND, 2)
            await one.listen(device_id, FIRST, 1)
            await until(
                lambda: [f.wanted for f in p.controller.feeds._feeds.values()] == [SECOND, FIRST]
            )
            assert one.got(stream.WatchRefused) == []

    run(check())


def test_what_is_seen_and_what_is_heard_are_counted_apart(monkeypatch):
    monkeypatch.setattr(feeds, "MOST_CHANNELS_OF_ONE", 2)

    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            for number, size in enumerate((256, 512, 1024)):
                await one.watch(device_id, number, size=size)
            await one.listen(device_id, FIRST, 3)
            await one.listen(device_id, SECOND, 4)
            await until(lambda: len(p.controller.feeds._feeds) == 5)

    run(check())


def test_another_radio_in_the_place_of_one_is_heard():
    """Under the same number, and with the same channel."""

    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            await open_ears(p, admin)
            node.say(
                Hello(software="t", machine="t"),
                Inventory(radios=(stick("1-1", "1"), stick("1-2", "2"))),
            )
            first, other = await ready(p, admin, count=2)
            async with page(p, admin) as one:
                await one.listen(first, FIRST)
                await until(lambda: p.controller.feeds._feeds)
                await one.listen(other, SECOND)
                await until(
                    lambda: (
                        [(f.device_id, f.wanted) for f in p.controller.feeds._feeds.values()]
                        == [(other, SECOND)]
                    )
                )

    run(check())


def test_nobody_takes_every_channel(monkeypatch):
    monkeypatch.setattr(feeds, "MOST_CHANNELS", 3)
    monkeypatch.setattr(feeds, "MOST_CHANNELS_OF_ONE", 2)

    async def check():
        async with on_air() as (p, _, desk, one):
            device_id = desk.places["device_id"]
            lee = await p.person(desk.cookie, "lee", "operator")

            def other(number):
                return channel(M.NFM, 100_300_000 + number * 12_500)

            async with page(p, lee) as second:
                for number in (1, 2, 3):
                    await one.listen(device_id, other(number), number)
                assert await refusal(one, 3) == ("too_many", "channels")
                # Views are counted for themselves.
                await one.watch(device_id, 4)
                await second.listen(device_id, other(5), 1)
                await second.listen(device_id, other(6), 2)
                assert await refusal(second, 2) == ("too_many", "channels")
                await second.listen(device_id, other(1), 3)

                def shared():
                    return sorted(len(f.followers) for f in p.controller.feeds._feeds.values())

                await until(lambda: shared() == [1, 1, 1, 2])

    run(check())


# --- the node ---


@pytest.mark.parametrize("then", ["leaves", "is refused"])
def test_a_node_hears_that_nobody_listens_any_more_whatever_is_on_the_way(then):
    """It must not go on working for a channel that was changed and given up at once."""

    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            await open_ears(p, admin)
            device_id = await _device(p, admin, node)
            async with page(p, admin) as one, FakeMedia(p.paths.node_socket) as media:
                for turn in range(5):
                    await one.listen(device_id, FIRST)
                    await until(lambda n=turn: len({m.number for m in media.got(Listen)}) > n)
                    await one.listen(device_id, SECOND)
                    if then == "leaves":
                        await one.say(stream.Unwatch(subscription=1))
                    else:
                        await one.listen(device_id, channel(M.NFM, 101_500_000))
                    await until(lambda: not p.controller.feeds._feeds)
                asked = {message.number for message in media.got(Listen)}
                await until(lambda: {message.number for message in media.got(Unwatch)} == asked)
                (link,) = p.controller.feeds._links.values()
                assert link._asked == {}

    run(check())


def test_what_a_node_has_not_heard_of_it_need_not_hear_of():
    async def check():
        socket = PlayedSocket()
        link = feeds.MediaLink("n", socket, lambda *_: None, time.monotonic)
        one, other = (feeds.Feed(number, new_id(IdKind.DEVICE), FIRST) for number in (1, 2))
        link.ask(one)
        one.wanted = SECOND
        link.ask(one)
        link.forget(one)
        link.ask(other)
        writer = asyncio.create_task(link.write_until_over())
        await until(lambda: socket.sent)
        # From here on it knows of it, however often that is changed before it leaves.
        other.wanted = SECOND
        link.ask(other)
        other.wanted = FIRST
        link.ask(other)
        link.forget(other)
        await until(lambda: len(socket.sent) == 2)
        sent = [read(text, MEDIA_DOWN) for text in socket.sent]
        assert [(type(m), m.number) for m in sent] == [(Listen, 2), (Unwatch, 2)]
        link.end()
        await writer

    run(check())


def test_the_controller_asks_a_node_for_the_sound_and_says_what_it_said():
    async def check():
        async with platform() as p, FakeNode(p.paths.node_socket) as node:
            admin = await p.administrator()
            await open_ears(p, admin)
            device_id = await _device(p, admin, node)
            async with page(p, admin) as one:
                await one.listen(device_id, FIRST, 5)
                await until(lambda: p.controller.feeds._feeds)
                async with FakeMedia(p.paths.node_socket) as media:
                    (wanted,) = await until(lambda: media.got(Listen))
                    assert (wanted.device_id, wanted.channel) == (device_id, FIRST)
                    await media.socket.send_bytes(numbered(AUDIO, wanted.number, 0))
                    frame = await one.frame(5)
                    assert frame.samples == decode_frame(AUDIO).samples
                    silent = Silent(number=wanted.number, code="out_of_range", detail="x")
                    await media.socket.send_str(write(silent))
                    told = await one.told(stream.Silent)
                    assert (told.subscription, told.code, told.detail) == (5, "out_of_range", "x")
                    # Another channel goes to the node under the same number.
                    await one.listen(device_id, SECOND, 5)
                    (_, changed) = await until(
                        lambda: len(media.got(Listen)) == 2 and media.got(Listen)
                    )
                    assert (changed.number, changed.channel) == (wanted.number, SECOND)
                    assert not media.got(Unwatch)
                    # What was asked for as a picture under that number is something new.
                    await one.watch(device_id, 5, size=256)
                    (gone,) = await until(lambda: media.got(Unwatch))
                    assert gone.number == wanted.number
                    (view,) = await until(lambda: media.got(Watch))
                    assert view.number != wanted.number
                    # A silence about a picture says nothing.
                    count = len(one.got(stream.Silent))
                    await media.socket.send_str(write(Silent(number=view.number)))
                    await media.socket.send_bytes(bare_frame(view.number))
                    await one.frame(5, lambda f: hasattr(f, "levels"))
                    assert len(one.got(stream.Silent)) == count
                    # And a picture in the place of a sound is a mistake.
                    await one.listen(device_id, FIRST, 6)
                    last = await until(lambda: len(media.got(Listen)) == 3 and media.got(Listen)[2])
                    await media.socket.send_bytes(bare_frame(last.number))
                    await until(lambda: media._reader.done())
                # The next connection hears of what is wanted now.
                async with FakeMedia(p.paths.node_socket) as media:
                    (again,) = await until(lambda: media.got(Listen))
                    assert again == last

    run(check())


# --- the notice ---


def test_a_notice_is_read_accepted_and_taken_back():
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            lee = await p.person(admin, "lee", "operator")

            async def ask(name, body=None, cookie=admin, notice="listening"):
                return await p.ask(name, body, cookie=cookie, places={"notice": notice})

            notice, *_ = (await ask("notices.list")).data["notices"]
            assert (notice["name"], notice["version"]) == ("listening", LISTENING.version)
            assert "accepted" not in notice or notice["accepted"] is None
            assert "Wireless Telegraphy Act 2006" in " ".join(notice["text"])
            assert (await ask("notices.withdraw")).code == "not_found"
            right = {"version": notice["version"]}
            assert (await ask("notices.accept", right, cookie=lee)).code == "not_allowed"
            assert (await ask("notices.accept", right, notice="others")).code == "not_found"
            other = await ask("notices.accept", {"version": notice["version"] + 1})
            assert other.code == "changed_meanwhile"
            done = (await ask("notices.accept", right)).data
            assert done["accepted"]["user_name"] == "alex"
            notice, *_ = (await ask("notices.list")).data["notices"]
            assert notice == done
            assert (await ask("notices.withdraw")).status == 204
            notice, *_ = (await ask("notices.list")).data["notices"]
            assert notice.get("accepted") is None
            log = [(e["action"], e["object_id"], e["outcome"]) for e in await p.log(admin)]
            version = LISTENING.version
            assert ("notices.accept", f"listening,{version}", "done") in log
            assert ("notices.withdraw", f"listening,{version}", "done") in log

    run(check())


def test_a_notice_that_says_something_new_has_to_be_accepted_again(monkeypatch):
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            await open_ears(p, admin)
            older = {"version": LISTENING.version}
            newer = msgspec.structs.replace(LISTENING, version=LISTENING.version + 1)
            monkeypatch.setattr(notices, "LISTENING", newer)
            monkeypatch.setattr(notices, "NOTICES", {newer.name: newer})
            await p.restart_controller()
            assert p.controller.streams._rule.plan is not None
            assert not p.controller.streams._rule.accepted
            (notice,) = (await p.ask("notices.list", cookie=admin)).data["notices"]
            assert notice.get("accepted") is None
            # A page that was opened before that shows the text from then.
            places = {"notice": LISTENING.name}
            late = await p.ask("notices.accept", older, cookie=admin, places=places)
            assert late.code == "changed_meanwhile"

    run(check())


def test_what_was_accepted_holds_after_a_new_start():
    async def check():
        async with platform() as p:
            admin = await p.administrator()
            await open_ears(p, admin)
            await p.restart_controller()
            assert p.controller.streams._rule.accepted
            assert p.controller.streams._rule.plan.entries[0].reception is Reception.GENERAL

    run(check())


def test_a_view_is_no_sound():
    """The two have limits of their own."""
    feed = feeds.Feed(1, "x", SpectrumView(size=1024, frames_per_s=10))
    assert (feed.is_sound, feed.points, feed.frames_per_s) == (False, 10_240, 10)
    feed = feeds.Feed(1, "x", FIRST)
    assert (feed.is_sound, feed.points, feed.frames_per_s) == (True, 0, 17)
