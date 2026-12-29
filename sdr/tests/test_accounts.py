"""Accounts, rights and the audit log, through the real api and controller."""

from __future__ import annotations

import asyncio

import msgspec
import pytest
from bench import PASSWORD, Platform, full_disk, platform, run

from cookie_jar_sdr.api import service as api_service
from cookie_jar_sdr.contracts import ContractError, IdKind, new_id
from cookie_jar_sdr.controller import accounts as handlers
from cookie_jar_sdr.controller import desk as desks
from cookie_jar_sdr.controller import passwords as hashing
from cookie_jar_sdr.controller.attempts import PER_ADDRESS
from cookie_jar_sdr.controller.notices import LISTENING
from cookie_jar_sdr.controller.service import Controller
from cookie_jar_sdr.interface import OPERATIONS, Role
from cookie_jar_sdr.link import LOCAL_OPERATIONS, Call, Caller
from cookie_jar_sdr.store import accounts as store
from cookie_jar_sdr.store.times import HOUR, MINUTE

NEW = "a new and longer passphrase"

BOOKMARK = {"name": "Beacon", "frequency_hz": 144_430_000, "mode": "cw", "bandwidth_hz": 500}
PROFILE = {
    "name": "Airband",
    "mode": "range",
    "ranges": [{"low_hz": 118_000_000, "high_hz": 137_000_000, "step_hz": 25_000, "mode": "am"}],
}
PLAN = {"name": "Mine", "region": "Here", "source": "Me", "licence": "None", "entries": []}

#: A body that is right in form, for every operation that takes one.
BODIES = {
    "account.sign_in": {"name": "alex", "password": PASSWORD},
    "account.prove": {"password": PASSWORD},
    "account.password": {"current": PASSWORD, "new": NEW},
    "users.create": {"name": "another", "password": PASSWORD},
    "users.change": {"role": "viewer"},
    "tokens.create": {"name": "Another"},
    "settings.change": {"idle_hours": 5},
    "nodes.change": {"name": "Loft"},
    "enrolments.create": {"name": "Shed", "url": "https://sdr.example"},
    "nodes.join": {"code": "cje_" + "x" * 43},
    "devices.change": {"name": "Airband"},
    "lease.take": {},
    "session.open": {"centre_hz": 100_000_000, "sample_rate_sps": 1_000_000},
    "session.configure": {"run": 1, "revision": 1, "centre_hz": 101_000_000},
    "bookmarks.create": BOOKMARK,
    "bookmarks.change": BOOKMARK,
    "scan_profiles.create": PROFILE,
    "scan_profiles.change": PROFILE,
    "band_plans.create": PLAN,
    "band_plans.change": PLAN,
    "catalogue.import": {"bookmarks": [BOOKMARK]},
    "scan_jobs.start": {
        "profile_id": new_id(IdKind.PROFILE),
        "device_id": new_id(IdKind.DEVICE),
        "sample_rate_sps": 1_000_000,
    },
    "scan_jobs.control": {"action": "stop"},
    "notices.accept": {"version": LISTENING.version},
    "recordings.start": {
        "device_id": new_id(IdKind.DEVICE),
        "frequency_hz": 100_000_000,
        "bandwidth_hz": 12_500,
        "mode": "nfm",
    },
    "decoders.create": {
        "kind": "rtl-433",
        "name": "Sensors",
        "device_id": new_id(IdKind.DEVICE),
        "frequency_hz": 433_920_000,
    },
    "decoders.change": {"enabled": False},
}


def places(name: str) -> dict[str, str]:
    kinds = {
        "user_id": IdKind.USER,
        "token_id": IdKind.TOKEN,
        "node_id": IdKind.NODE,
        "device_id": IdKind.DEVICE,
        "bookmark_id": IdKind.BOOKMARK,
        "plan_id": IdKind.PLAN,
        "profile_id": IdKind.PROFILE,
        "job_id": IdKind.JOB,
        "decoder_id": IdKind.DECODER,
        "recording_id": IdKind.RECORDING,
    }
    return {
        place: "listening" if place == "notice" else new_id(kinds[place])
        for place in OPERATIONS[name].places
    }


def test_every_operation_has_a_handler_and_a_body_here():
    async def check() -> None:
        async with platform() as p:
            # A file is no answer of the desk. The service passes it on as it comes.
            files = {name for name, one in OPERATIONS.items() if one.file}
            assert files == {"recordings.file"}
            known = set(OPERATIONS) | set(LOCAL_OPERATIONS)
            assert set(p.controller.desk._handlers) == known - files

    run(check())
    assert set(BODIES) == {name for name, op in OPERATIONS.items() if op.takes}


def test_every_operation_against_every_role():
    """Nobody, a viewer, an operator and an administrator, each at each operation."""

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            keys = {
                None: None,
                Role.VIEWER: await p.person(admin, "vera", "viewer"),
                Role.OPERATOR: await p.person(admin, "olga", "operator"),
                Role.ADMINISTRATOR: await p.person(admin, "anna", "administrator"),
            }
            # These end the sign-in that the others need.
            last = ["account.password", "account.sign_in", "account.sign_out"]
            for name in [*(set(OPERATIONS) - set(last)), *last]:
                operation = OPERATIONS[name]
                for role, key in keys.items():
                    if name == "account.sign_out" and role is not None:
                        key = await p.sign_in({"v": "vera", "o": "olga", "a": "anna"}[role[0]], NEW)
                    body = BODIES.get(name)
                    if name == "account.password" and role is None:
                        body = {"current": "x", "new": NEW}
                    got = await p.ask(name, body, cookie=key, places=places(name))
                    if name == "nodes.join":
                        assert got.code == "join_refused"
                    elif operation.role is None:
                        assert got.status == 200, (name, role, got.data)
                    elif role is None:
                        assert (got.status, got.code) == (401, "not_signed_in"), name
                    elif not role.includes(operation.role):
                        assert (got.status, got.code) == (403, "not_allowed"), (name, role)
                    else:
                        assert got.status not in (401, 403), (name, role, got.data)

    run(check())


def test_a_role_is_read_again_for_each_request():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            second = await p.person(admin, "anna", "administrator")
            users = (await p.ask("users.list", cookie=second)).data["users"]
            anna = next(user["user_id"] for user in users if user["name"] == "anna")
            changed = await p.ask(
                "users.change", {"role": "viewer"}, cookie=admin, places={"user_id": anna}
            )
            assert changed.data["role"] == "viewer"
            assert (await p.ask("users.list", cookie=second)).code == "not_signed_in"
            again = await p.sign_in("anna")
            assert (await p.ask("users.list", cookie=again)).code == "not_allowed"

    run(check())


def test_sign_in_sets_a_cookie_that_no_page_can_read():
    async def check() -> None:
        async with platform() as p:
            await p.administrator()
            got = await p.ask("account.sign_in", {"name": " Alex ", "password": PASSWORD})
            header = got.headers["Set-Cookie"]
            assert header.startswith("__Host-sdr=cjs_")
            for part in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
                assert part in header
            assert "Domain" not in header
            assert got.cookie not in str(got.data)
            assert got.data["user"]["name"] == "alex"
            assert (await p.ask("account.read", cookie=got.cookie)).data == got.data

    run(check())


def test_signing_in_again_ends_the_sign_in_that_the_browser_forgets():
    async def check() -> None:
        async with platform() as p:
            first = await p.administrator()
            got = await p.ask(
                "account.sign_in", {"name": "alex", "password": PASSWORD}, cookie=first
            )
            assert got.cookie != first
            assert (await p.ask("account.read", cookie=first)).code == "not_signed_in"
            assert (await p.ask("account.read", cookie=got.cookie)).status == 200

    run(check())


def test_signing_out_ends_it_on_the_server_too():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            got = await p.ask("account.sign_out", cookie=admin)
            assert got.status == 204
            assert "Max-Age=0" in got.headers["Set-Cookie"]
            after = await p.ask("account.read", cookie=admin)
            assert after.code == "not_signed_in"
            # The browser is told to forget what no longer works.
            assert "Max-Age=0" in after.headers["Set-Cookie"]

    run(check())


def test_the_answer_does_not_say_whether_an_account_exists():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            await p.person(admin, "vera", "viewer")
            users = (await p.ask("users.list", cookie=admin)).data["users"]
            vera = next(user["user_id"] for user in users if user["name"] == "vera")
            await p.ask("users.change", {"disabled": True}, cookie=admin, places={"user_id": vera})
            answers = [
                await p.ask("account.sign_in", {"name": name, "password": password})
                for name, password in (
                    ("alex", "wrong"),
                    ("nobody-like-that", "wrong"),
                    ("vera", PASSWORD),  # right, but shut out
                )
            ]
            assert {(a.status, str(a.data)) for a in answers} == {
                (401, "{'error': {'code': 'sign_in_failed', 'detail': ''}}")
            }

    run(check())


def test_an_address_that_guesses_is_made_to_wait():
    async def check() -> None:
        async with platform() as p:
            await p.administrator()
            wrong = {"name": "alex", "password": "wrong"}
            # At once, so that none has failed when the others begin.
            many = await asyncio.gather(
                *(p.ask("account.sign_in", wrong) for _ in range(PER_ADDRESS + 5))
            )
            codes = [answer.code for answer in many]
            assert codes.count("sign_in_failed") == PER_ADDRESS
            assert codes.count("too_many_attempts") == 5
            blocked = await p.ask("account.sign_in", {"name": "alex", "password": PASSWORD})
            assert (blocked.status, blocked.code) == (429, "too_many_attempts")
            assert 800 < int(blocked.headers["Retry-After"]) <= 900

    run(check())


@pytest.mark.parametrize("name", [n for n, op in OPERATIONS.items() if op.proof])
def test_powerful_actions_need_the_password_again(name, monkeypatch):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            later = 6 * MINUTE
            now = p.controller.desk.now
            monkeypatch.setattr(p.controller.desk, "now", lambda: now() + later)
            body = BODIES.get(name)
            assert (
                await p.ask(name, body, cookie=admin, places=places(name))
            ).code == "password_needed"
            wrong = await p.ask("account.prove", {"password": "wrong"}, cookie=admin)
            assert wrong.code == "sign_in_failed"
            assert (
                await p.ask(name, body, cookie=admin, places=places(name))
            ).code == "password_needed"
            proved = await p.ask("account.prove", {"password": PASSWORD}, cookie=admin)
            assert proved.status == 200
            got = await p.ask(name, body, cookie=admin, places=places(name))
            assert got.code in (None, "not_found")

    run(check())


def test_a_new_password_ends_all_other_sign_ins():
    async def check() -> None:
        async with platform() as p:
            here = await p.administrator()
            elsewhere = await p.sign_in("alex")
            short = await p.ask(
                "account.password", {"current": PASSWORD, "new": "too short"}, cookie=here
            )
            assert short.code == "weak_password"
            wrong = await p.ask("account.password", {"current": NEW, "new": NEW}, cookie=here)
            assert wrong.code == "sign_in_failed"
            changed = await p.ask(
                "account.password", {"current": PASSWORD, "new": NEW}, cookie=here
            )
            assert changed.status == 204
            assert (await p.ask("account.read", cookie=here)).status == 200
            assert (await p.ask("account.read", cookie=elsewhere)).code == "not_signed_in"
            old = await p.ask("account.sign_in", {"name": "alex", "password": PASSWORD})
            assert old.code == "sign_in_failed"
            await p.sign_in("alex", NEW)

    run(check())


def test_the_last_administrator_stays():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            me = {"user_id": (await p.ask("account.read", cookie=admin)).data["user"]["user_id"]}
            for name, body in (
                ("users.change", {"role": "operator"}),
                ("users.change", {"disabled": True}),
                ("users.remove", None),
            ):
                got = await p.ask(name, body, cookie=admin, places=me)
                assert (got.status, got.code) == (409, "last_administrator")
            # Nothing of the refused changes is left.
            mine = (await p.ask("account.read", cookie=admin)).data["user"]
            assert (mine["role"], mine["disabled"]) == ("administrator", False)
            await p.person(admin, "anna", "administrator")
            gone = await p.ask("users.remove", cookie=admin, places=me)
            assert gone.status == 204
            assert "Max-Age=0" in gone.headers["Set-Cookie"]
            assert (await p.ask("account.read", cookie=admin)).code == "not_signed_in"

    run(check())


def test_a_token_works_without_a_cookie_and_within_its_role():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            made = await p.ask(
                "tokens.create", {"name": "Script", "role": "administrator"}, cookie=admin
            )
            secret, token = made.data["secret"], made.data["token"]
            assert secret.startswith("cjt_")
            await p.ask("tokens.list", token=secret)
            listed = await p.ask("tokens.list", token=secret)
            assert [t["token_id"] for t in listed.data["tokens"]] == [token["token_id"]]
            assert listed.data["tokens"][0]["last_used_at"]
            assert secret not in str(listed.data)
            me = await p.ask("account.read", token=secret)
            assert me.data["token_id"] == token["token_id"]
            assert me.data["verified_until"] is None
            # It is no sign-in: it cannot make accounts, or end or prove one.
            closed = {n for n, op in OPERATIONS.items() if op.role and (op.proof or not op.token)}
            assert {"users.create", "users.change", "tokens.create", "account.password"} <= closed
            for name in sorted(closed):
                got = await p.ask(name, BODIES.get(name), token=secret, places=places(name))
                assert got.code == "not_allowed", name
            # No page of another site can send it, so where it came from is no matter.
            foreign = await p.ask(
                "settings.change",
                {"idle_hours": 9},
                token=secret,
                headers={"Origin": "https://elsewhere.example"},
            )
            assert foreign.data["idle_hours"] == 9

            await p.person(admin, "anna", "administrator")
            anna = await p.sign_in("anna")
            me_id = {"user_id": me.data["user"]["user_id"]}
            await p.ask("users.change", {"role": "viewer"}, cookie=anna, places=me_id)
            assert (await p.ask("account.read", token=secret)).data["role"] == "viewer"
            assert (await p.ask("tokens.list", token=secret)).code == "not_allowed"
            await p.ask("users.change", {"disabled": True}, cookie=anna, places=me_id)
            assert (await p.ask("account.read", token=secret)).code == "not_signed_in"
            await p.ask("users.change", {"disabled": False}, cookie=anna, places=me_id)
            assert (await p.ask("account.read", token=secret)).status == 200
            removed = await p.ask(
                "tokens.remove", cookie=anna, places={"token_id": token["token_id"]}
            )
            assert removed.status == 204
            assert (await p.ask("account.read", token=secret)).code == "not_signed_in"

    run(check())


def test_sign_ins_and_tokens_run_out(monkeypatch):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            made = await p.ask("tokens.create", {"name": "Short", "days": 1}, cookie=admin)
            moment = [p.controller.desk.now()]
            monkeypatch.setattr(p.controller.desk, "now", lambda: moment[0])
            for _ in range(29):  # used every 20 hours, it lasts beyond the idle time
                moment[0] += 20 * HOUR
                assert (await p.ask("account.read", cookie=admin)).status == 200
            assert (await p.ask("account.read", token=made.data["secret"])).code == "not_signed_in"
            idle = await p.sign_in("alex")
            moment[0] += 24 * HOUR
            assert (await p.ask("account.read", cookie=idle)).code == "not_signed_in"
            used = await p.sign_in("alex")
            for _ in range(31):
                moment[0] += 23 * HOUR
                assert (await p.ask("account.read", cookie=used)).status == 200
            moment[0] += 8 * HOUR  # not idle, but older than 30 days
            assert (await p.ask("account.read", cookie=used)).code == "not_signed_in"

    run(check())


def test_a_sign_in_of_an_account_that_is_shut_out_counts_for_nothing():
    """Shutting somebody out ends the sign-ins too. This holds even if one is left."""

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            anna = await p.person(admin, "anna", "viewer")

            def shut_out(connection):
                user = store.by_name(connection, "anna").user
                store.set_disabled(connection, user.user_id, True)

            await p.controller._database.run(shut_out)
            assert (await p.ask("account.read", cookie=anna)).code == "not_signed_in"
            # The right password of such an account is a failure like any other.
            right = {"name": "anna", "password": PASSWORD}
            codes = [(await p.ask("account.sign_in", right)).code for _ in range(PER_ADDRESS + 1)]
            assert codes == ["sign_in_failed"] * PER_ADDRESS + ["too_many_attempts"]

    run(check())


def test_the_machine_works_as_long_for_a_name_that_does_not_exist(monkeypatch):
    """And it does not work at all for somebody without the right."""
    from cookie_jar_sdr.controller import passwords

    derived = []
    derive = passwords._derive
    monkeypatch.setattr(passwords, "_derive", lambda *a: derived.append(a[2:]) or derive(*a))

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            guest = await p.person(admin, "vera", "viewer")
            counts = []
            for name in ("alex", "nobody-like-that"):
                derived.clear()
                await p.ask("account.sign_in", {"name": name, "password": "wrong"})
                counts.append(list(derived))
            assert counts[0] == counts[1]
            assert len(counts[0]) == 1
            derived.clear()
            body = BODIES["users.create"]
            assert (await p.ask("users.create", body, cookie=guest)).code == "not_allowed"
            assert (await p.ask("users.create", body)).code == "not_signed_in"
            assert derived == []

    run(check())


def test_limits_of_accounts_tokens_and_sign_ins(monkeypatch):
    monkeypatch.setattr(handlers, "MOST_USERS", 2)
    monkeypatch.setattr(handlers, "MOST_TOKENS", 1)
    monkeypatch.setattr(handlers, "MOST_SIGN_INS", 2)

    async def check() -> None:
        async with platform() as p:
            first = await p.administrator()
            second, third = await p.sign_in("alex"), await p.sign_in("alex")
            assert (await p.ask("account.read", cookie=first)).code == "not_signed_in"
            assert (await p.ask("account.read", cookie=second)).status == 200
            await p.person(third, "vera", "viewer")
            many = {"name": "olga", "password": PASSWORD}
            assert (await p.ask("users.create", many, cookie=third)).code == "too_many"
            assert (await p.ask("tokens.create", {"name": "One"}, cookie=third)).status == 200
            assert (await p.ask("tokens.create", {"name": "Two"}, cookie=third)).code == "too_many"

    run(check())


def test_names_are_taken_once():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            same = {"name": "alex", "password": PASSWORD}
            assert (await p.ask("users.create", same, cookie=admin)).code == "name_taken"
            await p.ask("tokens.create", {"name": "One"}, cookie=admin)
            again = await p.ask("tokens.create", {"name": "One"}, cookie=admin)
            assert again.code == "name_taken"

    run(check())


def test_each_change_has_one_line_in_the_log_and_no_secret():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            user = (
                await p.ask("users.create", {"name": "vera", "password": PASSWORD}, cookie=admin)
            ).data
            token = (await p.ask("tokens.create", {"name": "One"}, cookie=admin)).data
            here = {"user_id": user["user_id"]}
            await p.ask("users.change", {"role": "operator"}, cookie=admin, places=here)
            await p.ask("settings.change", {"idle_hours": 48, "audit_days": 90}, cookie=admin)
            await p.ask("users.remove", cookie=admin, places=here)
            await p.ask("account.prove", {"password": PASSWORD}, cookie=admin)
            log = await p.log(admin)
            me = (await p.ask("account.read", cookie=admin)).data["user"]["user_id"]
            assert [(e["action"], e["object_id"]) for e in reversed(log)] == [
                ("local.administrator", me),
                ("account.sign_in", ""),
                ("users.create", user["user_id"]),
                ("tokens.create", token["token"]["token_id"]),
                ("users.change", user["user_id"]),
                ("settings.change", "audit_days,idle_hours"),
                ("users.remove", user["user_id"]),
                ("account.prove", ""),
            ]
            assert [e["actor"] for e in log] == [me] * 7 + ["sdrctl"]
            assert {e["address"] for e in log[:-1]} == {"127.0.0.1"}
            text = str(log)
            for secret in (PASSWORD, token["secret"], admin):
                assert secret not in text

    run(check())


def test_refusals_are_noted_once_a_minute_and_without_the_typed_name():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            viewer = await p.person(admin, "vera", "viewer")
            for _ in range(3):
                await p.ask("account.sign_in", {"name": "my secret word", "password": "x"})
                await p.ask("users.list", cookie=viewer)
            refused = [e for e in await p.log(admin) if e["outcome"] == "refused"]
            assert [(e["action"], e["code"]) for e in refused] == [
                ("users.list", "not_allowed"),
                ("account.sign_in", "sign_in_failed"),
            ]
            assert refused[1]["actor"] == "nobody"
            assert refused[0]["actor"].startswith("u_")
            assert "secret word" not in str(refused)

    run(check())


def test_the_log_is_read_page_by_page():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            for hours in range(1, 8):
                await p.ask("settings.change", {"idle_hours": hours}, cookie=admin)
            whole = await p.log(admin)
            seen, before = [], None
            while True:
                query = {"limit": "4"} | ({"before": before} if before else {})
                page = (await p.ask("audit.list", cookie=admin, query=query)).data
                assert len(page["events"]) <= 4
                seen += page["events"]
                before = page["next"]
                if before is None:
                    break
            assert seen == whole
            assert len(seen) == 9

    run(check())


def test_an_administrator_changes_an_account():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            anna = await p.person(admin, "anna", "viewer")
            place = {"user_id": (await p.ask("account.read", cookie=anna)).data["user"]["user_id"]}
            got = await p.ask("users.change", {}, cookie=admin, places=place)
            assert (got.status, got.code) == (400, "bad_record")
            got = await p.ask("users.change", {"password": "short"}, cookie=admin, places=place)
            assert got.code == "weak_password"
            assert (await p.ask("account.read", cookie=anna)).status == 200
            got = await p.ask("users.change", {"password": NEW}, cookie=admin, places=place)
            assert (got.status, got.data["role"]) == (200, "viewer")
            # Whoever knew the old password is out.
            assert (await p.ask("account.read", cookie=anna)).code == "not_signed_in"
            got = await p.ask("account.sign_in", {"name": "anna", "password": PASSWORD})
            assert got.code == "sign_in_failed"
            await p.sign_in("anna", NEW)

    run(check())


def test_settings_keep_what_is_not_named():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            assert (await p.ask("settings.read", cookie=admin)).data == {
                "audit_days": 365,
                "band_plan": "",
                "history_days": 30,
                "idle_hours": 24,
                "recording_days": 7,
                "recordings_mb": 2_000,
            }
            await p.ask("settings.change", {"idle_hours": 3}, cookie=admin)
            assert (await p.ask("settings.read", cookie=admin)).data == {
                "audit_days": 365,
                "band_plan": "",
                "history_days": 30,
                "idle_hours": 3,
                "recording_days": 7,
                "recordings_mb": 2_000,
            }
            for wrong in ({}, {"idle_hours": 0}, {"idle_hours": None}, {"other": 1}):
                got = await p.ask("settings.change", wrong, cookie=admin)
                assert (got.status, got.code) == (400, "bad_record"), wrong

    run(check())


def test_the_machine_itself_lets_an_administrator_in_again():
    async def check() -> None:
        async with platform() as p:
            old = await p.administrator()
            await p.person(old, "anna", "administrator")
            anna = await p.sign_in("anna")
            me = (await p.ask("account.read", cookie=old)).data["user"]["user_id"]
            await p.ask(
                "users.change",
                {"disabled": True, "role": "viewer"},
                cookie=anna,
                places={"user_id": me},
            )
            again = await p.administrator(password=NEW)
            assert (await p.ask("users.list", cookie=again)).status == 200

    run(check())


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("account.sign_in", {"name": "alex", "password": PASSWORD}),
        ("account.prove", {"password": PASSWORD}),
        ("account.password", {"current": PASSWORD, "new": NEW + " again"}),
    ],
)
def test_a_change_that_races_with_the_loss_of_the_password_does_not_count(name, body, monkeypatch):
    """The password is compared outside of the transaction that uses the result."""

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            passwords = p.controller._passwords
            compare = passwords.matches

            async def slowly(password: str, stored: str | None, **options: bool) -> bool:
                good = await compare(password, stored, **options)
                fresh = await passwords.hash(NEW)

                def replace(connection):
                    user = store.by_name(connection, "alex")
                    store.set_password(connection, user.user.user_id, fresh)

                await p.controller._database.run(replace)
                return good

            monkeypatch.setattr(passwords, "matches", slowly)
            got = await p.ask(name, body, cookie=admin)
            assert got.code == "sign_in_failed"

    run(check())


def test_an_old_hash_is_renewed_at_the_next_sign_in(monkeypatch):
    from cookie_jar_sdr.controller import passwords

    async def check() -> None:
        async with platform() as p:
            await p.administrator()
            monkeypatch.setattr(passwords, "_NOW", (5, 8, 1))
            await p.sign_in("alex")
            stored = await p.controller._database.run(lambda c: store.by_name(c, "alex"))
            assert stored.password.startswith("scrypt$5$8$1$")
            await p.sign_in("alex")

    run(check())


def test_local_operations_are_not_reachable_from_the_api():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            for name in LOCAL_OPERATIONS:
                from cookie_jar_sdr.link import Call, Caller

                got = await p.link.call(Call(operation=name, caller=Caller(secret=admin)))
                assert got.problem and got.problem.code == "not_found"

    run(check())


def test_the_controller_checks_the_form_again():
    """A taken-over api could send anything."""
    from cookie_jar_sdr.link import Call, Caller

    async def check(p: Platform, admin: str) -> None:
        who = Caller(secret=admin)
        for call, code in (
            (Call(operation="users.create", caller=who, body={"name": "x y"}), "bad_record"),
            (Call(operation="users.create", caller=who, body=None), "bad_record"),
            (Call(operation="users.list", caller=who, body={"a": 1}), "bad_record"),
            (Call(operation="users.remove", caller=who), "bad_record"),
            (Call(operation="users.remove", caller=who, places={"user_id": "x"}), "not_found"),
            (Call(operation="audit.list", caller=who, query={"limit": 501}), "bad_record"),
            (Call(operation="audit.list", caller=who, query={"other": 1}), "bad_record"),
            (Call(operation="nothing", caller=who), "not_found"),
        ):
            got = await p.link.call(call)
            assert got.problem and got.problem.code == code, msgspec.to_builtins(call)

    async def whole() -> None:
        async with platform() as p:
            await check(p, await p.administrator())

    run(whole())


# --- under attack ---


def test_a_try_that_nobody_looked_at_does_not_count():
    """While too many sign in at once, the right password must not close the address."""

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            passwords = p.controller._passwords
            passwords._running = hashing._AT_ONCE + hashing._STRANGERS
            right = {"name": "alex", "password": PASSWORD}
            for _ in range(PER_ADDRESS + 2):
                got = await p.ask("account.sign_in", right)
                assert got.data["error"]["detail"] == "too many sign-ins at once"
            # Places are kept for whoever is signed in.
            assert (
                await p.ask("account.prove", {"password": PASSWORD}, cookie=admin)
            ).status == 200
            passwords._running = 0
            attempts = p.controller.desk._handlers["account.sign_in"].__self__._attempts
            assert not attempts._accounts.of("alex")
            assert (await p.ask("account.sign_in", right)).status == 200

    run(check())


async def no_housekeeping(_: object) -> None:
    """It sleeps for an hour, and makes room on a disk that is full."""


def test_strangers_who_try_a_name_do_not_slow_down_its_owner(monkeypatch):
    monkeypatch.setattr(Controller, "_housekeeping", no_housekeeping)

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            attempts = p.controller.desk._handlers["account.sign_in"].__self__._attempts
            for number in range(20):
                attempts.begin(f"192.0.2.{number}", "alex")
            waited = []
            sleep = asyncio.sleep

            async def note(seconds: float) -> None:
                waited.append(seconds)
                await sleep(0)

            monkeypatch.setattr(handlers.asyncio, "sleep", note)
            await p.ask("account.prove", {"password": PASSWORD}, cookie=admin)
            assert waited == []
            await p.ask("account.sign_in", {"name": "alex", "password": PASSWORD})
            assert waited == [4.0]

    run(check())


def test_whoever_is_signed_in_does_not_wait_behind_sign_ins(monkeypatch):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            begun, go_on = asyncio.Semaphore(0), asyncio.Event()

            async def slow(*_: object) -> None:
                begun.release()
                await go_on.wait()
                raise ContractError("sign_in_failed")

            monkeypatch.setitem(p.controller.desk._handlers, "account.sign_in", slow)
            body = {"name": "alex", "password": "x"}
            waiting = [
                asyncio.create_task(p.ask("account.sign_in", body))
                for _ in range(api_service._SIGN_INS)
            ]
            for _ in waiting:
                await begun.acquire()
            one_more = await p.ask("account.sign_in", body)
            assert (one_more.status, one_more.code) == (429, "too_many_requests")
            assert one_more.headers["Retry-After"]
            assert (await p.ask("account.read", cookie=admin)).status == 200
            go_on.set()
            assert {got.code for got in await asyncio.gather(*waiting)} == {"sign_in_failed"}
            assert (await p.ask("account.sign_in", body)).code == "sign_in_failed"

    run(check())


def test_a_flood_of_refusals_does_not_fill_the_log(monkeypatch):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            moment = [1000.0]
            monkeypatch.setattr(p.controller.desk, "clock", lambda: moment[0])

            async def try_from(address: str, secret: str | None = None) -> None:
                answer = await p.link.call(
                    Call(
                        operation="account.sign_in",
                        caller=Caller(address=address, secret=secret),
                        body={"name": f"x{address[-3:]}", "password": "y"},
                    )
                )
                assert answer.problem

            async def refused() -> list[dict]:
                return [e for e in await p.log(admin) if e["outcome"] == "refused"]

            for number in range(10):  # one customer with IPv6
                await try_from(f"2001:db8::{number:x}")
            assert len(await refused()) == 1
            for number in range(40):
                await try_from(f"192.0.2.{number}", f"cjs_{number:043d}")
            assert len(await refused()) == desks._NOTES_OF_STRANGERS
            # What somebody with an account does is written down all the same.
            viewer = await p.person(admin, "vera", "viewer")
            await p.ask("users.list", cookie=viewer)
            assert (await refused())[0]["code"] == "not_allowed"
            moment[0] += 61
            await try_from("192.0.2.200")
            assert len(await refused()) == desks._NOTES_OF_STRANGERS + 2

    run(check())


def test_refusals_of_different_people_do_not_hide_each_other():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            for name, role in (("vera", "viewer"), ("olga", "operator")):
                await p.ask("users.list", cookie=await p.person(admin, name, role))
            token = (await p.ask("tokens.create", {"name": "One"}, cookie=admin)).data["secret"]
            await p.ask("users.list", token=token)
            refused = [e["actor"] for e in await p.log(admin) if e["outcome"] == "refused"]
            assert len(refused) == len(set(refused)) == 3

    run(check())


@pytest.mark.parametrize("name", ["users.create", "users.change"])
def test_a_right_that_is_lost_while_a_password_is_hashed_does_not_count(name, monkeypatch):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            await p.person(admin, "vera", "viewer")
            users = (await p.ask("users.list", cookie=admin)).data["users"]
            ids = {user["name"]: user["user_id"] for user in users}
            passwords = p.controller._passwords
            hash_it = passwords.hash

            async def slowly(password: str) -> str:
                made = await hash_it(password)
                await p.controller._database.run(
                    lambda c: store.set_role(c, ids["alex"], Role.VIEWER)
                )
                return made

            monkeypatch.setattr(passwords, "hash", slowly)
            body = {"password": NEW} | ({"name": "anna"} if name == "users.create" else {})
            here = {"user_id": ids["vera"]} if name == "users.change" else {}
            assert (await p.ask(name, body, cookie=admin, places=here)).code == "not_allowed"
            monkeypatch.undo()
            assert (await p.ask("account.sign_in", {"name": "vera", "password": NEW})).status == 401

    run(check())


def test_reading_goes_on_when_the_disk_is_full(monkeypatch):
    monkeypatch.setattr(Controller, "_housekeeping", no_housekeeping)

    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            now = p.controller.desk.now
            monkeypatch.setattr(p.controller.desk, "now", lambda: now() + 2 * MINUTE)
            with full_disk():
                for number in range(100):
                    body = {"name": f"Token {number}"}
                    if (await p.ask("tokens.create", body, cookie=admin)).status != 200:
                        break
                else:
                    pytest.fail("the disk is not full")
                for name in ("account.read", "users.list", "audit.list", "settings.read"):
                    assert (await p.ask(name, cookie=admin)).status == 200, name
                assert (await p.ask("health.read")).code == "unavailable"
            assert (await p.ask("health.read")).status == 200

    run(check())
