"""Radios from the plug to the console: the real services and simulated radios."""

from __future__ import annotations

import asyncio
import time

import msgspec
import pytest
from bench import Machine, full_disk, platform, run, until
from desk import RATE, SETTINGS, Desk, one_radio

from cookie_jar_sdr.agent import radio as agent_radio
from cookie_jar_sdr.contracts import (
    ContractError,
    IdKind,
    LeasePurpose,
    ReceiverConfiguration,
    ReceiverSession,
    SessionState,
    new_id,
)
from cookie_jar_sdr.controller import registry as registry_module
from cookie_jar_sdr.link.nodes import LEASE_S, Action
from cookie_jar_sdr.store import devices


def test_the_sockets_of_the_samples_go_with_their_radios():
    """Also those that an agent before this one could not remove, because it was killed."""

    async def check():
        async with one_radio() as (p, machine, desk):
            folder = p.paths.agent_socket("agent").parent
            session = await desk.open()
            run = session["configuration"]["run"]
            assert [path.name for path in folder.glob("samples-*")] == [f"samples-{run}.sock"]
            assert (await desk.ask("session.close")).status == 204
            await until(lambda: not list(folder.glob("samples-*")))
            await machine.stop_agent()
            (folder / "samples-1.sock").touch()
            await machine.start_agent()
            assert not list(folder.glob("samples-*"))

    run(check())


def test_a_new_session_counts_its_own_frames():
    async def check():
        async with one_radio() as (p, _, desk):
            await desk.open()
            known = p.controller.registry.radio(desk.places["device_id"])
            known.skipped_frames = 3
            assert (await desk.look())["status"]["skipped_frames"] == 3
            assert (await desk.ask("session.close")).status == 204
            await desk.open()
            assert (await desk.look())["status"]["skipped_frames"] == 0

    run(check())


def test_a_radio_is_found_reserved_opened_tuned_and_closed():
    async def check():
        async with platform() as p, Machine(p.paths) as machine:
            admin = await p.administrator()
            machine.plug()

            async def found():
                return (await p.ask("devices.list", cookie=admin)).data["radios"]

            radio = (await until(found))[0]
            assert (radio["device"]["state"], radio["capabilities"]) == ("found", None)
            assert radio["device"]["simulated"] is True
            desk = Desk(p, admin, radio["device"]["device_id"])
            # Nobody uses a radio that no administrator has put into service.
            assert (await desk.take()).code == "not_enabled"
            changed = await desk.ask("devices.change", {"enabled": True, "name": "Attic"})
            assert (changed.data["device"]["state"], changed.data["device"]["name"]) == (
                "ready",
                "Attic",
            )
            assert (await desk.ask("session.open", SETTINGS)).code == "no_lease"

            session = await desk.open()
            assert (session["state"], session["error"]) == ("running", None)
            first = session["configuration"]
            assert (first["centre_hz"], first["revision"]) == (100_000_000, 1)
            radio = await desk.look()
            assert radio["device"]["state"] == "in_use"
            assert radio["capabilities"]["simulated"] is True
            assert radio["lease"]["holder_name"] == "alex"

            tuned = await desk.change(centre_hz=433_920_000, gain=30.0)
            assert tuned.status == 200, tuned.data
            assert (tuned.data["centre_hz"], tuned.data["gain"], tuned.data["revision"]) == (
                433_920_000,
                30.0,
                2,
            )
            assert tuned.data["run"] == first["run"]
            # Somebody who has seen the settings from before does not overwrite these.
            old = {"run": first["run"], "revision": 1, "centre_hz": 200_000_000}
            assert (await desk.ask("session.configure", old)).code == "changed_meanwhile"

            began = time.monotonic()
            before = await until(lambda: _samples(desk, 1))
            status = (await desk.look())["status"]
            assert (status["locked"], status["overload"]) == (True, False)
            await asyncio.sleep(1.2)
            after = await until(lambda: _samples(desk, before + 1))
            assert after - before <= (time.monotonic() - began + 1.1) * RATE

            assert (await desk.ask("session.close")).status == 204
            radio = await desk.look()
            assert (radio["device"]["state"], radio["session"]["state"]) == ("ready", "closed")
            assert radio["status"]["configuration"] is None
            assert (await desk.ask("session.close")).code == "not_running"
            # It is still reserved, until it is given back.
            assert radio["lease"] is not None
            assert (await desk.ask("lease.give")).status == 204
            assert (await desk.look())["lease"] is None

            stored = (await p.ask("sessions.list", cookie=admin)).data["sessions"]
            assert [s["session_id"] for s in stored] == [session["session_id"]]
            assert stored[0]["samples"] >= after
            assert (stored[0]["state"], stored[0]["error"]) == ("closed", None)
            assert (stored[0]["dropped_samples"], stored[0]["missing_samples"]) == (0, 0)
            done = [e["action"] for e in await p.log(admin) if e["outcome"] == "done"]
            assert done[:5] == [
                "lease.give",
                "session.close",
                "session.open",
                "lease.take",
                "devices.change",
            ]

    run(check())


async def _samples(desk, least):
    samples = (await desk.session())["samples"]
    return samples if samples >= least else None


@pytest.mark.parametrize(
    ("settings", "code"),
    [
        ({"centre_hz": 2_400_000_000}, "out_of_range"),
        ({"sample_rate_sps": 9_000_000}, "out_of_range"),
        ({"gain": 12.0}, "out_of_range"),
        ({"delivery": "spectrum", "spectrum_size": 1024}, "not_offered"),
    ],
)
def test_settings_that_the_radio_does_not_offer_change_nothing(settings, code):
    async def check():
        async with one_radio() as (_, _, desk):
            await desk.take()
            assert (await desk.look())["capabilities"] is None
            # The first time only the radio itself knows, after that the controller too.
            for _ in range(2):
                refused = await desk.ask("session.open", {**SETTINGS, **settings})
                assert refused.code == code, refused.data

                async def known():
                    return (await desk.look())["capabilities"]

                assert (await until(known, 1.0))["gain"]["unit"] == "db"
                radio = await desk.look()
                assert radio["device"]["state"] == "ready"
                await desk.open()
                assert (await desk.change(**settings)).code == code
                session = await desk.session()
                assert (session["state"], session["configuration"]["revision"]) == ("running", 1)
                await desk.ask("session.close")

    run(check())


def test_two_people_want_one_radio():
    async def check():
        async with one_radio() as (p, _, boss):
            kim = boss.of(await p.person(boss.cookie, "kim", "operator"))
            lee = boss.of(await p.person(boss.cookie, "lee", "viewer"))
            session = await kim.open()

            refused = await boss.take()
            assert refused.code == "in_use"
            assert "kim" in refused.data["error"]["detail"]
            for name, body in (
                ("session.open", SETTINGS),
                ("session.close", None),
                ("lease.give", None),
            ):
                assert (await boss.ask(name, body)).code == "no_lease", name
            assert (await boss.change(centre_hz=88_000_000)).code == "no_lease"
            # A viewer sees what goes on, but not which stick it is or where.
            assert (await lee.take()).code == "not_allowed"
            seen = await lee.look()
            assert (seen["session"]["state"], seen["device"]["locator"]) == ("running", "")
            assert (await boss.look())["device"]["locator"] != ""

            # Only an administrator can take it away, and the radio plays on.
            lease = (await kim.take()).data
            taken = (await boss.take(take_over=True)).data
            assert (await kim.take(take_over=True)).code == "not_allowed"
            assert (taken["holder_name"], taken["fence"] > lease["fence"]) == ("alex", True)
            assert (await kim.change(centre_hz=88_000_000)).code == "no_lease"
            assert (await kim.ask("session.close")).code == "no_lease"
            now = await boss.session()
            assert now["session_id"] == session["session_id"]
            assert now["configuration"] == session["configuration"]
            assert (await boss.change(centre_hz=88_000_000)).status == 200
            # Who took it from whom stands in the log.
            assert [
                (event["action"], event["actor"], event["outcome"], event["object_id"])
                for event in await p.log(boss.cookie)
                if event["action"].startswith("lease") and event["outcome"] == "done"
            ] == [
                ("lease.take_over", taken["holder_id"], "done", taken["device_id"]),
                ("lease.take", lease["holder_id"], "done", taken["device_id"]),
            ]

    run(check())


def test_two_pages_of_one_person_can_tell_who_has_the_radio():
    """The number of the reservation is what they differ in."""

    async def check():
        async with one_radio() as (p, _, boss):
            kim = boss.of(await p.person(boss.cookie, "kim", "operator"))
            await kim.open()
            first = (await kim.look())["lease"]
            # Whoever says which one goes on with that one.
            again = (await kim.take(renew=first["lease_id"])).data
            assert again["lease_id"] == first["lease_id"]
            assert again["expires_at"] >= first["expires_at"]
            # A program that only repeats itself does so, too.
            assert (await kim.take()).data["lease_id"] == first["lease_id"]
            # The other page takes it, and the radio goes on.
            second = (await kim.take(take_over=True)).data
            assert second["lease_id"] != first["lease_id"]
            assert second["fence"] > first["fence"]
            assert (await kim.session())["state"] == "running"
            assert (await kim.take(renew=first["lease_id"])).code == "no_lease"
            assert (await kim.change(centre_hz=88_000_000)).status == 200
            assert (await boss.take(renew=second["lease_id"])).code == "no_lease"
            assert (await kim.take(renew=second["lease_id"], take_over=True)).code == "bad_record"
            # What has ended is not renewed, so a page that was asleep reserves nothing.
            assert (await kim.ask("lease.give")).status == 204
            assert (await kim.take(renew=second["lease_id"])).code == "no_lease"
            assert (await kim.look())["lease"] is None
            # Where nobody has it there is nothing to take over, and it is simply taken.
            assert (await kim.take(take_over=True)).status == 200
            taken = [e["action"] for e in await p.log(boss.cookie) if "lease.take" in e["action"]]
            assert taken == ["lease.take"] * 3

    run(check())


def test_a_radio_that_changes_hands_meanwhile_is_taken_from_nobody():
    """Only an administrator takes a radio from somebody else, however short the moment."""

    async def check():
        async with one_radio() as (p, _, boss):
            kim = boss.of(await p.person(boss.cookie, "kim", "operator"))
            carry_out = p.controller.desk.carry_out

            async def slowly(request, note, work):
                if request.body.take_over:
                    assert (await boss.take()).status == 200
                return await carry_out(request, note, work)

            p.controller.desk.carry_out = slowly
            assert (await kim.take(take_over=True)).code == "not_allowed"
            assert (await kim.look())["lease"]["holder_name"] == "alex"

    run(check())


def test_a_takeover_that_cannot_be_written_down_does_not_happen():
    async def check():
        async with one_radio() as (p, _, boss):
            kim = boss.of(await p.person(boss.cookie, "kim", "operator"))
            session = await kim.open()
            with full_disk():
                assert (await boss.take(take_over=True)).code == "unavailable"
            now = await kim.look()
            assert now["lease"]["holder_name"] == "kim"
            assert (now["session"]["session_id"], now["session"]["state"]) == (
                session["session_id"],
                "running",
            )
            assert (await kim.change(centre_hz=88_000_000)).status == 200

    run(check())


def test_a_person_does_not_wait_until_the_scanner_has_opened_the_radio():
    async def check():
        async with one_radio(fault="slow") as (p, machine, desk):
            registry, device_id = p.controller.registry, desk.places["device_id"]
            job = new_id(IdKind.JOB)
            registry.take(device_id, LeasePurpose.SCAN, job, "Aircraft")
            wanted = ReceiverConfiguration(
                device_id=device_id,
                run=0,
                revision=0,
                centre_hz=120_000_000,
                sample_rate_sps=1_000_000,
            )

            def opens():
                radio = machine.agent._radios.get(device_id)
                return radio is not None and radio._opening

            scanner = asyncio.create_task(registry.open(device_id, job, wanted))
            await until(opens)
            machine.plug()
            began = time.monotonic()
            session = await desk.open()
            assert time.monotonic() - began < 4.0
            assert session["configuration"]["centre_hz"] == SETTINGS["centre_hz"]
            with pytest.raises(ContractError) as lost:
                await scanner
            assert lost.value.code == "no_lease"
            # The same for whoever gives it back while it opens.
            assert (await desk.ask("lease.give")).status == 204
            machine.plug(fault="slow")
            await asyncio.sleep(1.2)
            opening = asyncio.create_task(desk.open())
            await until(opens)
            began = time.monotonic()
            assert (await desk.ask("lease.give")).status == 204
            with pytest.raises(AssertionError, match="no_lease"):
                await opening
            await until(lambda: machine.agent._radios[device_id].idle)
            assert time.monotonic() - began < 4.0

    run(check())


def test_a_failure_is_forgotten_when_something_was_done_about_it():
    async def check():
        async with one_radio(fault="busy") as (p, machine, desk):

            async def fails():
                assert (await desk.ask("session.open", SETTINGS)).code == "radio_busy"
                assert (await desk.look())["device"]["state"] == "failed"

            await desk.take()
            await fails()
            log = (await p.log(desk.cookie))[:2]
            assert [(e["action"], e["outcome"], e["code"]) for e in log] == [
                ("session.open", "failed", "radio_busy"),
                ("session.open", "done", None),
            ]
            # Out of the socket and into it again.
            machine.unplug()
            await until(lambda: _state(desk, "lost"))
            assert (await desk.look())["status"]["error"] is None
            machine.plug(fault="busy")
            await until(lambda: _state(desk, "ready"))
            await fails()
            # Out of service and into it again.
            for enabled in (False, True):
                await desk.ask("devices.change", {"enabled": enabled})
            assert (await desk.look())["device"]["state"] == "ready"

    run(check())


def test_settings_for_a_radio_that_is_away_change_nothing():
    """It goes on waiting for the radio, with the settings that it had."""

    async def check():
        async with one_radio() as (_, machine, desk):
            session = await desk.open()
            machine.unplug()
            await desk.until("recovering", "radio_lost")
            other = {**SETTINGS, "centre_hz": 88_000_000}
            assert (await desk.ask("session.open", other)).code == "radio_lost"
            machine.plug()
            back = await desk.until("running")
            assert back["session_id"] == session["session_id"]
            assert back["configuration"]["centre_hz"] == SETTINGS["centre_hz"]

    run(check())


def test_a_radio_that_was_given_back_while_dsp_was_away():
    async def check():
        async with one_radio() as (_, machine, desk):
            await desk.open()
            radio = machine.agent._radios[desk.places["device_id"]]
            await machine.stop_relay()
            assert (await desk.ask("lease.give")).status == 204
            assert radio.working is not None
            machine.start_relay()
            began = time.monotonic()
            await until(lambda: radio.idle)
            assert time.monotonic() - began < 5.0

    run(check())


def test_a_radio_that_was_forgotten_while_it_ran_is_opened_once():
    """The controller finds it again under another id. The agent must not have the same
    stick open twice."""

    async def check():
        async with one_radio() as (p, machine, desk):
            await desk.open()
            old = desk.places["device_id"]
            await machine.stop_relay()
            await until(lambda: _state(desk, "lost"))
            assert (await desk.ask("devices.remove")).status == 204
            machine.start_relay()

            async def found():
                return (await p.ask("devices.list", cookie=desk.cookie)).data["radios"]

            new = Desk(p, desk.cookie, (await until(found))[0]["device"]["device_id"])
            assert new.places["device_id"] != old
            await new.ask("devices.change", {"enabled": True})
            await new.open()
            radios = machine.agent._radios
            assert [i for i, r in radios.items() if r.working] == [new.places["device_id"]]

    run(check())


def test_a_long_list_of_sessions_arrives_whole():
    async def check():
        async with one_radio() as (p, _, desk):
            first = await desk.open()
            whole = msgspec.convert(first, ReceiverSession)

            def many(connection):
                for _ in range(600):
                    one = msgspec.structs.replace(
                        whole,
                        session_id=new_id(IdKind.SESSION),
                        state=SessionState.FAILED,
                        ended_at=whole.started_at,
                    )
                    devices.save_session(connection, one)

            await p.controller.registry._database.run(many)
            page = await p.ask("sessions.list", cookie=desk.cookie, query={"limit": 500})
            assert (page.status, len(page.data["sessions"])) == (200, 500)
            rest = {"limit": 500, "before": page.data["next"]}
            page = await p.ask("sessions.list", cookie=desk.cookie, query=rest)
            assert len(page.data["sessions"]) == 101

    run(check())


def test_a_command_from_before_a_takeover_does_nothing():
    """It is compared by the agent, at the moment when it would be carried out."""

    async def check():
        async with one_radio() as (p, _, desk):
            registry = p.controller.registry
            session = await desk.open()
            lease = registry.leases.of(desk.places["device_id"])
            wanted = registry.radio(lease.device_id).session.configuration
            registry.take(
                lease.device_id, LeasePurpose.MANUAL, new_id(IdKind.USER), "kim", take_over=True
            )
            link = registry._links[registry.local_id]
            for action, settings in (
                (Action.CONFIGURE, wanted),
                (Action.OPEN, wanted),
                (Action.CLOSE, None),
            ):
                done = await link.order(lease, action, settings)
                assert done.problem is not None, action
                assert done.problem.code == "no_lease", action
            assert (await desk.session())["session_id"] == session["session_id"]
            await desk.until("running")

    run(check())


def test_a_recording_and_a_scan_take_turns_by_purpose():
    """A person takes the radio from the scanner within a second."""

    async def check():
        async with one_radio() as (p, _, desk):
            registry, device_id = p.controller.registry, desk.places["device_id"]
            scanner = (device_id, LeasePurpose.SCAN, new_id(IdKind.JOB), "Aircraft")
            registry.take(*scanner)
            wanted = registry.radio(device_id)
            assert wanted.open_session is None
            began = time.monotonic()
            await desk.open()
            assert (await desk.change(centre_hz=121_500_000)).status == 200
            assert time.monotonic() - began < 1.0
            with pytest.raises(Exception, match="alex"):
                registry.take(*scanner)

    run(check())


def test_a_radio_that_nobody_wants_any_more_is_closed():
    async def check():
        async with one_radio() as (p, machine, desk):
            await desk.open()
            registry = p.controller.registry
            registry.leases._clock = lambda: time.monotonic() + LEASE_S
            session = await desk.until("closed", "not_renewed", 3.0)
            assert session["ended_at"] is not None
            registry.leases._clock = time.monotonic
            assert (await desk.look())["lease"] is None
            # The agent has closed it as well, or this would find it running.
            await until(lambda: machine.agent._radios[desk.places["device_id"]].idle)
            await desk.open()

    run(check())


def test_the_agent_closes_a_radio_when_the_controller_is_gone():
    async def check():
        async with one_radio() as (p, machine, desk):
            await desk.open()
            radio = machine.agent._radios[desk.places["device_id"]]
            await p.controller.stop()
            await asyncio.sleep(0.3)
            assert radio.working is not None  # the lease still holds
            clock = asyncio.get_running_loop().time
            radio._outside = radio._outside._replace(clock=lambda: clock() + LEASE_S)
            await until(lambda: radio.idle, 3.0)

    run(check())


@pytest.mark.parametrize("fault", ["crash", "hang"])
def test_a_library_that_crashes_or_hangs_takes_nothing_else_along(fault, monkeypatch):
    monkeypatch.setattr(agent_radio, "_SILENT_S", 1.5)

    async def check():
        async with one_radio() as (_, machine, desk):
            machine.plug("two", fault=fault)

            async def second():
                found = (await desk.p.ask("devices.list", cookie=desk.cookie)).data["radios"]
                return found[1] if len(found) == 2 else None

            other = Desk(desk.p, desk.cookie, (await until(second))["device"]["device_id"])
            await other.ask("devices.change", {"enabled": True})
            session = await desk.open()
            await other.open()
            why = "radio_failed" if fault == "crash" else "no_answer"
            await other.until("recovering", why)
            # It works again as soon as the fault is gone, with the same settings.
            machine.plug("two")
            after = await other.until("running")
            assert after["reconnects"] >= 1
            assert after["configuration"]["centre_hz"] == SETTINGS["centre_hz"]
            untouched = await desk.session()
            assert untouched["session_id"] == session["session_id"]
            assert (untouched["state"], untouched["reconnects"]) == ("running", 0)

    run(check())


def test_a_radio_that_is_pulled_out_comes_back_by_itself():
    async def check():
        async with one_radio() as (_, machine, desk):
            session = await desk.open()
            before = await until(lambda: _samples(desk, 1))
            machine.unplug()
            lost = await desk.until("recovering", "radio_lost")
            assert lost["ended_at"] is None
            assert (await desk.change(centre_hz=88_000_000)).code == "radio_lost"
            await until(lambda: _state(desk, "lost"))
            machine.plug()
            began = time.monotonic()
            back = await desk.until("running")
            assert time.monotonic() - began < 10
            assert (back["session_id"], back["reconnects"]) == (session["session_id"], 1)
            assert back["samples"] >= before
            assert back["configuration"]["run"] != session["configuration"]["run"]

    run(check())


async def _state(desk, state):
    return (await desk.look())["device"]["state"] == state


def test_what_can_go_wrong_when_it_is_opened(monkeypatch):
    monkeypatch.setattr(agent_radio, "_OPEN_S", 1.5)

    async def check():
        async with one_radio(fault="busy") as (_, machine, desk):
            await desk.take()
            for fault, code in (("busy", "radio_busy"), ("slow", "no_answer")):
                machine.plug(fault=fault)
                refused = await desk.ask("session.open", SETTINGS)
                assert refused.code == code
                radio = await desk.look()
                assert radio["session"]["state"] == "failed"
                assert radio["session"]["error"] == code
            assert radio["lease"] is not None
            machine.plug(fault="busy")
            await desk.ask("session.open", SETTINGS)
            radio = await desk.look()
            assert (radio["device"]["state"], radio["status"]["error"]) == ("failed", "radio_busy")
            machine.plug()
            await desk.open()
            assert (await desk.look())["device"]["state"] == "in_use"

    run(check())


def test_a_tuner_that_refuses_goes_back_to_what_it_had():
    async def check():
        async with one_radio(fault="stubborn") as (_, _, desk):
            await desk.open()
            refused = await desk.change(centre_hz=88_000_000)
            assert refused.code == "radio_failed"
            # Even the old frequency was refused then, so it is opened anew.
            await desk.until("recovering", "radio_failed")
            session = await desk.until("running")
            assert session["configuration"]["centre_hz"] == SETTINGS["centre_hz"]

    run(check())


def test_samples_that_never_came_are_noticed():
    async def check():
        async with one_radio(fault="lossy") as (_, _, desk):
            await desk.open()

            async def missing():
                return (await desk.session())["missing_samples"]

            lost = await until(missing)
            samples = (await desk.session())["samples"]
            assert 0.02 < lost / (samples + lost) < 0.25

    run(check())


def test_a_silent_radio_is_a_lost_one():
    async def check():
        async with one_radio(fault="silent") as (_, _, desk):
            await desk.open()
            await desk.until("recovering", "radio_lost")

    run(check())


def test_the_agent_starts_again():
    async def check():
        async with one_radio() as (_, machine, desk):
            session = await desk.open()
            await machine.stop_agent()
            lost = await desk.until("recovering", "radio_lost")
            assert lost["session_id"] == session["session_id"]
            assert (await _state(desk, "lost")) is True
            await machine.start_agent()
            # It does not open radios by itself: nobody may be there any more.
            await desk.until("failed", "interrupted")
            await until(lambda: _state(desk, "ready"))
            assert (await desk.look())["lease"] is not None
            again = await desk.ask("session.open", SETTINGS)
            assert again.data["session_id"] != session["session_id"]

    run(check())


def test_dsp_starts_again_and_the_radio_plays_on():
    async def check():
        async with one_radio() as (_, machine, desk):
            session = await desk.open()
            await machine.stop_relay()
            await desk.until("recovering", "node_offline")
            assert (await desk.change(centre_hz=88_000_000)).code == "radio_lost"
            # Whoever has it keeps it in the meantime.
            assert (await desk.take()).status == 200
            machine.start_relay()
            back = await desk.until("running")
            assert (back["session_id"], back["reconnects"]) == (session["session_id"], 0)
            assert back["configuration"] == session["configuration"]
            assert (await desk.change(centre_hz=88_000_000)).status == 200

    run(check())


def test_the_controller_starts_again():
    async def check():
        async with one_radio() as (p, machine, desk):
            session = await desk.open()
            before = (await desk.look())["lease"]
            await p.restart_controller()
            stored = (await p.ask("sessions.list", cookie=desk.cookie)).data["sessions"]
            assert (stored[0]["session_id"], stored[0]["state"], stored[0]["error"]) == (
                session["session_id"],
                "failed",
                "interrupted",
            )
            await until(lambda: _state(desk, "ready"))
            assert (await desk.look())["capabilities"] is not None
            # What runs on without anybody who asked for it is closed.
            await until(lambda: machine.agent._radios[desk.places["device_id"]].working is None)
            again = await desk.open()
            assert again["session_id"] != session["session_id"]
            assert (await desk.look())["lease"]["term"] > before["term"]

    run(check())


@pytest.mark.parametrize("behind", [1, 4])
def test_a_database_from_the_past_does_not_lock_the_radios(behind):
    """After a restore the number of the start is lower than what the agents know, or
    by chance the same."""

    async def check():
        async with one_radio() as (p, _, desk):
            for _ in range(3):
                await p.restart_controller()
            await until(lambda: _state(desk, "ready"))
            known = (await desk.take()).data["term"]
            assert known == 4
            await p.controller.registry._database.run(
                lambda c: c.execute("UPDATE counters SET value = value - ?", (behind,))
            )
            await p.restart_controller()
            assert p.controller.registry._term == 5 - behind
            await until(lambda: _state(desk, "ready"))
            await desk.open()
            assert (await desk.look())["lease"]["term"] == known + 1

    run(check())


def test_a_full_disk_does_not_end_what_runs():
    async def check():
        async with one_radio() as (_, machine, desk):
            session = await desk.open()
            with full_disk():
                assert (await desk.ask("session.close")).code == "unavailable"
                await machine.stop_relay()
                machine.start_relay()
                await desk.until("recovering", "node_offline")
                await desk.until("running")
                assert (await desk.change(centre_hz=88_000_000)).status == 200
            assert (await desk.session())["session_id"] == session["session_id"]
            assert (await desk.ask("session.close")).status == 204
            stored = (await desk.p.ask("sessions.list", cookie=desk.cookie)).data["sessions"]
            assert (stored[0]["state"], stored[0]["configuration"]["centre_hz"]) == (
                "closed",
                88_000_000,
            )

    run(check())


def test_a_session_that_could_not_be_stored_is_stored_later(monkeypatch):
    monkeypatch.setattr(registry_module, "_AGAIN_S", 0.2)

    async def check():
        async with one_radio() as (p, _, desk):
            await desk.open()
            registry = p.controller.registry

            async def stored():
                page = (await p.ask("sessions.list", cookie=desk.cookie)).data["sessions"]
                return page[0]["state"]

            assert await stored() == "running"
            with full_disk():
                registry.leases._clock = lambda: time.monotonic() + LEASE_S
                await desk.until("closed", "not_renewed")
                await asyncio.sleep(0.5)
                assert await stored() == "running"

            async def closed():
                return await stored() == "closed"

            await until(closed)

    run(check())


def test_a_radio_out_of_service_is_closed_at_once():
    async def check():
        async with one_radio() as (_, machine, desk):
            await desk.open()
            assert (await desk.ask("devices.remove")).code == "not_offered"
            changed = await desk.ask("devices.change", {"enabled": False})
            assert changed.data["device"]["state"] == "disabled"
            assert (changed.data["session"]["state"], changed.data["session"]["error"]) == (
                "closed",
                "not_enabled",
            )
            assert changed.data["lease"] is None
            await until(lambda: machine.agent._radios[desk.places["device_id"]].idle)
            assert (await desk.take()).code == "not_enabled"
            machine.unplug()

            async def gone():
                return (await desk.ask("devices.remove")).status == 204

            await until(gone)
            assert (await desk.ask("devices.read")).code == "not_found"
            assert (await desk.p.ask("sessions.list", cookie=desk.cookie)).data["sessions"] == []

    run(check())
