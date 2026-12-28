"""The platform inside the app of Home Assistant: nobody signs in here."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from bench import PASSWORD, platform, run

from cookie_jar_sdr.api import service
from cookie_jar_sdr.api.service import BASE, Api
from cookie_jar_sdr.contracts import IdKind, new_id
from cookie_jar_sdr.controller.house import account_name
from cookie_jar_sdr.interface import OPERATIONS
from cookie_jar_sdr.interface.operations import HOUSE_OPERATIONS
from cookie_jar_sdr.link import Call, Service
from cookie_jar_sdr.runtime import ConfigError, in_home_assistant

ALEX = ("4f1c0a5e8b7d4c2f9a3e6b1d0c8f7a52", "Alex Smith")
SAM = ("9e2b7c4d1a6f4b3e8c5d0a7f2b9e6c13", "Sam")


def test_somebody_comes_in_and_has_an_account_from_then_on():
    async def check() -> None:
        async with platform(in_house=True) as p:
            first = await p.ask("account.read", person=ALEX)
            assert first.status == 200
            assert first.cookie is None, "the sign-in stays inside"
            user = first.data["user"]
            assert (user["name"], user["role"]) == ("alex-smith", "administrator")
            again = await p.ask("account.read", person=ALEX)
            assert again.data["user"]["user_id"] == user["user_id"]
            other = await p.ask("account.read", person=SAM)
            assert other.data["user"]["user_id"] != user["user_id"]
            events = (await p.ask("audit.list", person=SAM)).data["events"]
            entered = [event for event in events if event["action"] == "house.enter"]
            assert [event["actor"] for event in entered] == [
                other.data["user"]["user_id"],
                user["user_id"],
            ]

    run(check())


def test_a_name_follows_the_person_and_two_people_have_two_names():
    async def check() -> None:
        async with platform(in_house=True) as p:

            async def name_of(person: tuple[str, str]) -> str:
                return (await p.ask("account.read", person=person)).data["user"]["name"]

            assert await name_of(ALEX) == "alex-smith"
            assert await name_of((SAM[0], "ALEX  Smith")) == "alex-smith-2"
            assert await name_of((SAM[0], "Sam")) == "sam"
            assert await name_of((SAM[0], "Alex Smith")) == "alex-smith-2"
            assert await name_of(ALEX) == "alex-smith"
            assert await name_of(("x", "")) == "home-assistant"
            assert await name_of(("y", "李")) == "home-assistant-2"

    run(check())


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("Alex", "alex"),
        ("Zoë Müller", "zoe-muller"),
        ("--a.b--", "a-b"),
        ("a", "home-assistant"),
        ("", "home-assistant"),
        ("x" * 200, "x" * 30),
        ("a" * 29 + " b", "a" * 29),
        ("Robert'); DROP TABLE users;--", "robert-drop-table-users"),
    ],
)
def test_names_that_an_account_can_have(given, expected):
    assert account_name(given) == expected


def test_what_belongs_to_passwords_is_not_there():
    gone = set(OPERATIONS) - set(HOUSE_OPERATIONS)
    assert {name.split(".")[0] for name in gone} == {
        *("account", "users", "tokens", "nodes"),
        # Only a program with a token would ask for them.
        "metrics",
    }

    async def check() -> None:
        async with platform(in_house=True) as p:
            headers = {"X-Sdr-Person": ALEX[0], "X-Sdr-Name": "Alex"}
            for name in sorted(gone):
                operation = OPERATIONS[name]
                path = operation.path.format(user_id=new_id(IdKind.USER), token_id="t_1")
                got = await p.raw(operation.method, path, headers=headers)
                assert got.code == "not_found", name
                if name == "nodes.join":
                    continue  # a machine asks for this, at another door
                # And the controller knows nothing of it either, whoever asks there.
                answer = await p.link.call(Call(operation=name))
                assert answer.problem is not None and answer.problem.code == "not_found"
            answer = await p.local.call(
                Call(operation="local.administrator", body={"name": "alex", "password": PASSWORD})
            )
            assert answer.problem is not None and answer.problem.code == "not_found"
            assert (await p.raw("GET", "/node", headers=headers)).code == "not_found"

    run(check())


def test_elsewhere_nobody_comes_in_this_way():
    async def check() -> None:
        async with platform() as p:
            for name in ("house.enter", "account.confirm"):
                body = {"person_id": "x", "name": "x"}
                answer = await p.link.call(Call(operation=name, body=body))
                assert answer.problem is not None and answer.problem.code == "not_found"
            headers = {"X-Sdr-Person": ALEX[0], "X-Sdr-Name": "Alex"}
            assert (await p.raw("GET", "/me", headers=headers)).code == "not_signed_in"

    run(check())


def test_every_operation_has_a_handler():
    async def check() -> None:
        async with platform(in_house=True) as p:
            handled = set(p.controller.desk._handlers)
            files = {name for name, one in HOUSE_OPERATIONS.items() if one.file}
            assert (set(HOUSE_OPERATIONS) - files) | {"house.enter"} <= handled

    run(check())


def test_nobody_is_kept_out_by_a_letter_that_cannot_be_shown() -> None:
    async def check() -> None:
        async with platform(in_house=True) as p:
            # As Home Assistant may have them: the Hangul filler, a mark that turns the writing
            # direction, half a pair, and more letters than a name has.
            for number, written in enumerate(
                ("%E3%85%A4", "%E2%80%AEAlex", "%ED%A0%80", "x" * 900)
            ):
                headers = {"X-Sdr-Person": f"{number:032x}", "X-Sdr-Name": written}
                assert (await p.raw("GET", "/me", headers=headers)).status == 200, written

    run(check())


@pytest.mark.parametrize("person_id", [None, "", "a b", "x" * 65, "../x", "é"])
def test_without_a_person_nothing_is_answered(person_id):
    async def check() -> None:
        async with platform(in_house=True) as p:
            headers = {"X-Sdr-Name": "Alex"}
            if person_id is not None:
                headers["X-Sdr-Person"] = person_id
            for path in ("/me", "/health", "/stream", "/receivers"):
                assert (await p.raw("GET", path, headers=headers)).code == "not_signed_in", path

    run(check())


def test_a_confirmation_stands_where_a_password_would():
    async def check() -> None:
        async with platform(in_house=True) as p:

            async def accept(person: tuple[str, str]) -> Any:
                places = {"notice": "listening"}
                return await p.ask("notices.accept", {"version": 2}, places=places, person=person)

            assert (await accept(ALEX)).code == "password_needed"
            before = (await p.ask("account.read", person=ALEX)).data
            assert before["verified_until"] is None
            after = await p.ask("account.confirm", person=ALEX)
            assert after.data["verified_until"] is not None
            assert (await accept(ALEX)).status == 200
            # It holds for the one who gave it.
            assert (await accept(SAM)).code == "password_needed"

    run(check())


def test_a_sign_in_that_has_ended_is_made_again():
    async def check() -> None:
        async with platform(in_house=True) as p:
            before = (await p.ask("account.read", person=ALEX)).data["user"]["user_id"]

            def end_all(connection: sqlite3.Connection) -> None:
                connection.execute("DELETE FROM sign_ins")

            await p.controller._database.run(end_all)
            after = (await p.ask("account.read", person=ALEX)).data["user"]["user_id"]
            assert after == before
            await p.controller._database.run(end_all)
            async with _stream(p, ALEX) as socket:
                assert json.loads(await socket.receive_str())["type"]

    run(check())


def test_an_account_that_is_gone_or_shut_out():
    async def check() -> None:
        async with platform(in_house=True) as p:
            before = (await p.ask("account.read", person=ALEX)).data["user"]["user_id"]

            def shut_out(connection: sqlite3.Connection) -> None:
                connection.execute("UPDATE users SET disabled = 1")
                connection.execute("DELETE FROM sign_ins")

            def remove(connection: sqlite3.Connection) -> None:
                connection.execute("DELETE FROM users")

            await p.controller._database.run(shut_out)
            assert (await p.ask("account.read", person=ALEX)).code == "not_allowed"
            await p.controller._database.run(remove)
            got = await p.ask("account.read", person=ALEX)
            assert got.data["user"]["user_id"] != before

    run(check())


def test_many_pages_at_once_make_one_sign_in():
    async def check() -> None:
        async with platform(in_house=True) as p:
            answers = await asyncio.gather(*(p.ask("account.read", person=ALEX) for _ in range(20)))
            assert {answer.status for answer in answers} == {200}

            def count(connection: sqlite3.Connection) -> int:
                return connection.execute("SELECT count(*) FROM sign_ins").fetchone()[0]

            assert await p.controller._database.run(count) == 1

    run(check())


@contextlib.asynccontextmanager
async def _stream(p, person):
    headers = {"X-Sdr-Person": person[0], "X-Sdr-Name": person[1]}
    async with p.http.ws_connect(p.address + BASE + "/stream", headers=headers) as socket:
        yield socket


def test_the_stream_is_opened_for_the_person():
    async def check() -> None:
        async with platform(in_house=True) as p, _stream(p, ALEX) as socket:
            assert json.loads(await socket.receive_str())["type"]

    run(check())


def test_a_long_body_is_taken_from_the_person():
    async def check() -> None:
        async with platform(in_house=True) as p:
            place = {
                "name": "Somewhere",
                "frequency_hz": 100_000_000,
                "mode": "wfm",
                "bandwidth_hz": 200_000,
            }
            got = await p.ask("catalogue.import", {"bookmarks": [place]}, person=ALEX)
            assert got.status == 200, got.data
            assert (await p.ask("bookmarks.list", person=SAM)).data["bookmarks"][0]["name"]

    run(check())


def test_the_pace_is_counted_for_each_person():
    async def check() -> None:
        async with platform(in_house=True) as p:
            p.pace._burst, p.pace._rate = 2.0, 0.0
            codes = [(await p.ask("health.read", person=ALEX)).code for _ in range(3)]
            assert codes == [None, None, "too_many_requests"]
            assert (await p.ask("health.read", person=SAM)).code is None

    run(check())


def test_only_the_app_is_let_in():
    async def check() -> None:
        async with platform(in_house=True) as p:
            api = Api(p.link, p.nodes, front_uid=os.getuid() + 1, in_house=True)
            runner = api.runner()
            await runner.setup()
            path = str(p.paths.run / "api" / "other.sock")
            await web.UnixSite(runner, path).start()
            headers = {"X-Sdr-Person": ALEX[0]}
            async with (
                aiohttp.ClientSession(connector=aiohttp.UnixConnector(path)) as http,
                http.get("http://sdr" + BASE + "/me", headers=headers) as got,
            ):
                assert (await got.json())["error"]["code"] == "not_allowed"
            await runner.cleanup()

    run(check())
    assert Service.APP == 0, "the app runs as root in its container"


def test_without_the_controller_it_says_so_and_goes_on_afterwards():
    async def check() -> None:
        async with platform(in_house=True) as p:
            await p.controller.stop()
            assert (await p.ask("account.read", person=ALEX)).code == "unavailable"
            await p.restart_controller()
            assert (await p.ask("account.read", person=ALEX)).status == 200

    run(check())


def test_the_setting_is_read():
    assert not in_home_assistant({})
    assert not in_home_assistant({"SDR_SIGN_IN": "password"})
    assert in_home_assistant({"SDR_SIGN_IN": "home-assistant"})
    with pytest.raises(ConfigError):
        in_home_assistant({"SDR_SIGN_IN": "none"})

    async def both() -> None:
        with pytest.raises(ConfigError, match="exclude"):
            await service.serve(
                {"SDR_SIGN_IN": "home-assistant", "SDR_API_LISTEN": "127.0.0.1:8460"}
            )

    run(both())
