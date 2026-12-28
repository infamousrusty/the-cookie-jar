"""What the api lets in, and the form of what goes out."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3

import aiohttp
import pytest
from aiohttp import web
from bench import PASSWORD, platform, run

from cookie_jar_sdr.api import service
from cookie_jar_sdr.api.guard import COOKIE, Pace, address_of
from cookie_jar_sdr.api.service import BASE, Api
from cookie_jar_sdr.contracts import ERROR_CODES, ContractError
from cookie_jar_sdr.interface import OPERATIONS, status_of
from cookie_jar_sdr.interface.operations import _STATUS, USUAL_BODY
from cookie_jar_sdr.link import CallClient, UnixListener
from cookie_jar_sdr.link.ways import Local
from cookie_jar_sdr.runtime import ConfigError

JSON = {"Content-Type": "application/json"}


def test_the_table_of_operations_is_sound():
    assert set(_STATUS) == set(ERROR_CODES)
    addresses = [(operation.method, operation.path) for operation in OPERATIONS.values()]
    assert len(set(addresses)) == len(addresses)
    for name, operation in OPERATIONS.items():
        assert operation.name == name
        assert (operation.takes is None) or operation.writes
        assert (operation.query is None) or operation.method in ("GET", "PUT", "DELETE")
        assert operation.largest >= USUAL_BODY
        assert operation.token or not operation.proof or operation.role
        assert set(operation.refuses) <= set(ERROR_CODES)
    # What everyone may do without signing in is written down here once more.
    assert {n for n, op in OPERATIONS.items() if op.role is None} == {
        "health.read",
        "account.sign_in",
        "nodes.join",
    }


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({"Sec-Fetch-Site": "same-origin"}, True),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "https://elsewhere.example"}, True),
        ({"Sec-Fetch-Site": "same-site"}, False),
        ({"Sec-Fetch-Site": "cross-site"}, False),
        ({"Sec-Fetch-Site": "none"}, False),
        ({"Sec-Fetch-Site": "cross-site", "Origin": "this one"}, False),
        ({"Sec-Fetch-Site": "same-site", "Origin": "this one"}, False),
        ({"Origin": "this one"}, True),
        ({"Origin": "http://["}, False),
        ({"Origin": "https://elsewhere.example"}, False),
        ({"Origin": "null"}, False),
        ({"Origin": ""}, False),
        ({}, False),
    ],
)
def test_no_page_of_another_site_can_change_anything(headers, allowed):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            if headers.get("Origin") == "this one":
                headers["Origin"] = p.address
            for method, path, body in (
                ("PATCH", "/settings", {"idle_hours": 2}),
                ("POST", "/login", {"name": "alex", "password": PASSWORD}),
                ("POST", "/logout", None),
            ):
                got = await p.raw(
                    method, path, json=body, headers={"Cookie": f"{COOKIE}={admin}", **headers}
                )
                assert (got.code == "foreign_request") is not allowed, path
            assert (await p.ask("account.read", cookie=admin)).status == (401 if allowed else 200)

    run(check())


@pytest.mark.parametrize(
    ("body", "headers", "code", "status"),
    [
        (b"{", JSON, "bad_record", 400),
        (b"", JSON, "bad_record", 400),
        (b"[]", JSON, "bad_record", 400),
        (b"null", JSON, "bad_record", 400),
        (b'"\xff"', JSON, "bad_record", 400),
        (b'{"name":"\\ud800","password":"x"}', JSON, "bad_record", 400),
        (b'{"name":"a","password":"x","more":1}', JSON, "bad_record", 400),
        (b'{"name":"a\\nb","password":"x"}', JSON, "bad_record", 400),
        (b'{"name":"a","password":"x"}', {}, "bad_record", 400),
        (b'{"name":"a","password":"x"}', {"Content-Type": "text/plain"}, "bad_record", 400),
        (b"[" * 60_000, JSON, "bad_record", 400),
        (b" " * (USUAL_BODY + 1), JSON, "too_large", 413),
    ],
)
def test_a_body_that_is_not_what_was_agreed(body, headers, code, status):
    async def check() -> None:
        async with platform() as p:
            got = await p.raw("POST", "/login", data=body, headers={"Origin": p.address, **headers})
            assert (got.status, got.code) == (status, code)

    run(check())


def test_a_refusal_never_repeats_what_was_sent():
    async def check() -> None:
        async with platform() as p:
            secret = "hunter-two"
            for body in (
                {"name": 1, "password": secret},
                {"name": "x", "password": [secret]},
                {"name": "x", "password": "y", secret: 1},
                {"name": secret * 50, "password": "y"},
            ):
                got = await p.ask("account.sign_in", body)
                assert got.code == "bad_record"
                assert secret not in json.dumps(got.data)

    run(check())


def test_unknown_paths_methods_queries_and_bodies():
    async def check() -> None:
        async with platform() as p:
            admin = {"Cookie": f"{COOKIE}={await p.administrator()}", "Origin": p.address}
            assert (await p.raw("GET", "/nothing")).code == "not_found"
            assert (await p.raw("GET", "/../../etc/passwd")).code == "not_found"
            wrong = await p.raw("PUT", "/users", headers=admin)
            assert (wrong.status, wrong.code) == (405, "not_found")
            assert "GET" in wrong.headers["Allow"]
            for path in (
                "/users?x=1",
                "/audit?x=1",
                "/audit?limit=0",
                "/audit?limit=x",
                "/audit?limit=5&limit=6",
                "/audit?before=x",
            ):
                assert (await p.raw("GET", path, headers=admin)).code == "bad_record", path
            assert (await p.raw("GET", "/users", data=b"x", headers=admin)).code == "bad_record"
            assert (await p.raw("GET", "/audit?limit=5", headers=admin)).status == 200
            odd = await p.raw("DELETE", "/users/%00%2e%2e", headers=admin)
            assert odd.code == "not_found"

    run(check())


@pytest.mark.parametrize(
    "header",
    ["Basic YWxleDp4", "Bearer", "Bearer x", "Bearer cjt_" + "a" * 42, "Bearer cjt_" + "é" * 43],
)
def test_a_header_that_is_no_token(header):
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            # The cookie does not help a header that is wrong.
            got = await p.raw(
                "GET", "/me", headers={"Authorization": header, "Cookie": f"{COOKIE}={admin}"}
            )
            assert (got.status, got.code) == (401, "not_signed_in")

    run(check())


def test_every_answer_has_the_same_headers():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            for got in (
                await p.raw("GET", "/health"),
                await p.raw("GET", "/nothing"),
                await p.ask("users.list"),
                await p.ask("account.sign_out", cookie=admin),
            ):
                assert got.headers["Cache-Control"] == "no-store"
                assert got.headers["X-Content-Type-Options"] == "nosniff"
                assert "default-src 'none'" in got.headers["Content-Security-Policy"]
                assert got.headers["Server"] == "sdr"
                assert not [name for name in got.headers if name.startswith("Access-Control")]

    run(check())


def test_too_many_requests_from_one_address():
    async def check() -> None:
        async with platform() as p:
            p.pace._burst, p.pace._rate = 3.0, 0.0
            codes = [(await p.raw("GET", "/health")).code for _ in range(5)]
            assert codes == [None, None, None, "too_many_requests", "too_many_requests"]

    run(check())


def test_the_pace_recovers_and_forgets():
    moment = [0.0]
    pace = Pace(burst=2, per_second=1.0, remembered=2, clock=lambda: moment[0])
    for _ in range(2):
        pace.take("a")
    with pytest.raises(ContractError, match="too_many_requests"):
        pace.take("a")
    pace.take("b")  # another address is not affected
    moment[0] = 1.0
    pace.take("a")
    with pytest.raises(ContractError):
        pace.take("a")
    pace.take("c")
    assert len(pace._left) == 2


def test_health_says_one_word_and_only_when_the_database_answers(monkeypatch):
    async def check() -> None:
        async with platform() as p:
            assert (await p.raw("GET", "/health")).data == {"status": "ok"}

            def broken(*_: object) -> None:
                raise sqlite3.OperationalError("disk I/O error")

            monkeypatch.setattr(p.controller._database, "_transaction", broken)
            got = await p.raw("GET", "/health")
            assert (got.status, got.code) == (503, "unavailable")

    run(check())


def test_without_the_controller_every_answer_is_unavailable(tmp_path):
    async def check() -> None:
        path = tmp_path / "none.sock"
        async with CallClient(path) as client, Local(path) as nodes:
            runner = web.AppRunner(Api(client, nodes, front_uid=None).app)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            host, port = runner.addresses[0]
            async with (
                aiohttp.ClientSession() as http,
                http.get(f"http://{host}:{port}{BASE}/health") as got,
            ):
                assert got.status == status_of("unavailable") == 503
                assert (await got.json())["error"]["code"] == "unavailable"
            await runner.cleanup()

    run(check())


def test_behind_web_only_web_is_let_in_and_its_word_on_the_address_counts(monkeypatch):
    async def check(web_uid: int, expected: str | None, way: str = "https") -> None:
        async with platform() as p:
            path = p.paths.api_socket
            runner = web.AppRunner(Api(p.link, p.nodes, front_uid=web_uid).app)
            await runner.setup()
            await web.SockSite(runner, UnixListener(path).open()).start()
            async with (
                aiohttp.ClientSession(connector=aiohttp.UnixConnector(str(path))) as http,
                http.post(
                    f"http://console.example{BASE}/login",
                    json={"name": "nobody", "password": "x"},
                    headers={
                        "Origin": "https://console.example",
                        # The first is what the client claims, the last is what web saw.
                        "X-Forwarded-For": "203.0.113.9, 192.0.2.7",
                        "X-Forwarded-Proto": way,
                    },
                ) as got,
            ):
                assert (await got.json())["error"]["code"] == expected
            await runner.cleanup()
            if expected == "sign_in_failed":
                admin = await p.administrator()
                refused = [e for e in await p.log(admin) if e["outcome"] == "refused"]
                assert [e["address"] for e in refused] == ["192.0.2.7"]

    run(check(os.getuid(), "sign_in_failed"))
    run(check(os.getuid() + 1, "not_allowed"))
    # A page with encryption is another site than the same name without, and the other way.
    run(check(os.getuid(), "foreign_request", "http"))
    run(check(os.getuid(), "foreign_request", ""))


@pytest.mark.parametrize(
    ("header", "address"),
    [
        ("192.0.2.7", "192.0.2.7"),
        ("x, 2001:DB8::1", "2001:db8::1"),
        ("192.0.2.7, <script>", ""),
        ("", ""),
    ],
)
def test_an_address_is_an_address_or_nothing(header, address):
    from aiohttp.test_utils import make_mocked_request

    request = make_mocked_request("GET", "/", headers={"X-Forwarded-For": header})
    assert address_of(request, behind_web=True) == address


def test_a_fault_is_told_without_its_reason(monkeypatch, caplog):
    async def check() -> None:
        async with platform() as p:

            async def broken(*_: object) -> None:
                raise RuntimeError("the reason")

            monkeypatch.setattr(p.link, "call", broken)
            got = await p.raw("GET", "/health")
            assert (got.status, got.data) == (
                500,
                {"error": {"code": "internal_error", "detail": ""}},
            )

    run(check())
    assert "the reason" in caplog.text


def test_a_request_that_stops_half_way_is_dropped():
    async def check() -> None:
        async with platform() as p:
            host, port = p.address.removeprefix("http://").split(":")
            reader, writer = await asyncio.open_connection(host, int(port))
            writer.write(
                f"POST {BASE}/login HTTP/1.1\r\nHost: {host}:{port}\r\nOrigin: {p.address}\r\n"
                "Content-Type: application/json\r\nContent-Length: 50\r\n\r\n{".encode()
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()
            assert await reader.read() == b""
            assert (await p.raw("GET", "/health")).status == 200

    run(check())


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("", None),
        ("127.0.0.1:8460", ("127.0.0.1", 8460)),
        ("[::1]:8460", ("::1", 8460)),
    ],
)
def test_the_port_for_a_checkout(text, result):
    assert service._port({"SDR_API_LISTEN": text}) == result


@pytest.mark.parametrize("text", ["0.0.0.0:80", "192.0.2.1:80", "localhost:80", "x", "127.0.0.1:x"])
def test_a_port_that_others_could_reach_is_refused(text):
    with pytest.raises(ConfigError):
        service._port({"SDR_API_LISTEN": text})


# --- requests that are none ---


@pytest.mark.parametrize(
    "header",
    [b"Cookie: __Host-sdr=cjs_SECRET" + b"a" * 20_000, b"Authorization: Bearer cjt_SECRET\x01"],
)
def test_what_a_broken_request_holds_is_not_logged(header, caplog):
    async def check() -> None:
        async with platform() as p:
            caplog.clear()
            for level in ("INFO", "DEBUG"):
                caplog.set_level(level)
                got = await p.bytes(
                    b"GET /api/v1/health HTTP/1.1\r\nHost: x\r\n" + header + b"\r\n\r\n"
                )
                assert got[8:].startswith(b" 400 ")
                assert "SECRET" not in caplog.text
                lines = [r for r in caplog.records if r.name.endswith(".http")]
                assert len(lines) == (level == "DEBUG")

    run(check())


def test_the_cookies_of_other_services_on_this_machine_do_no_harm():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            more = "; ".join(f"other{n}={'x' * 200}" for n in range(40))
            cookie = {"Cookie": f"{more}; {COOKIE}={admin}"}
            assert (await p.raw("GET", "/me", headers=cookie)).status == 200

    run(check())


def test_a_body_that_never_comes_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(service, "_BODY_S", 0.2)

    async def check() -> None:
        async with platform() as p:
            host = p.address.removeprefix("http://")
            head = f"POST /api/v1/login HTTP/1.1\r\nHost: {host}\r\nOrigin: {p.address}\r\n"
            rest = "Content-Type: application/json\r\nContent-Length: 20\r\n\r\n{"
            begin = asyncio.get_running_loop().time()
            got = await p.bytes((head + rest).encode(), 10)
            assert b"the body did not arrive in time" in got
            # The connection is closed, or a thousand of them would stop the service.
            assert asyncio.get_running_loop().time() - begin < 5

    run(check())


def test_expect_does_not_get_round_the_checks():
    async def check() -> None:
        async with platform() as p:
            host = p.address.removeprefix("http://")
            head = f"POST /api/v1/login HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n"
            rest = "Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
            odd = await p.bytes(f"{head}Expect: something\r\n{rest}".encode())
            assert odd.startswith(b"HTTP/1.1 403 ")
            assert b"foreign_request" in odd
            assert b"Server: sdr\r\n" in odd
            usual = await p.bytes(
                f"{head}Expect: 100-continue\r\nOrigin: {p.address}\r\n{rest}".encode()
            )
            assert usual.startswith(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 400 ")

    run(check())


@pytest.mark.parametrize(
    ("host", "good"),
    [
        ("127.0.0.1:8460", True),
        ("127.0.0.1", True),
        ("localhost:8460", True),
        ("LOCALHOST", True),
        ("[::1]:8460", True),
        ("[::1]", True),
        ("attacker.example:8460", False),
        ("127.0.0.1.attacker.example", False),
        ("localhost.attacker.example", False),
        ("192.0.2.1:8460", False),
        ("", False),
    ],
)
def test_a_name_that_somebody_points_to_this_machine_is_refused(host, good):
    async def check() -> None:
        async with platform() as p:
            got = await p.raw("GET", "/health", headers={"Host": host})
            assert got.code == (None if good else "foreign_request")

    run(check())


def test_the_pace_counts_a_customer_with_ipv6_once():
    async def check() -> None:
        async with platform() as p:
            api = Api(p.link, p.nodes, front_uid=os.getuid(), pace=Pace(burst=2, per_second=0.001))
            runner = api.runner()
            await runner.setup()
            path = str(p.paths.api_socket)
            await web.UnixSite(runner, path).start()

            async def code_for(address: str) -> str | None:
                headers = {"X-Forwarded-For": address}
                async with http.get("http://web/api/v1/health", headers=headers) as response:
                    return response.headers.get("X-Sdr-Refused")

            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path)) as http:
                assert [await code_for(f"2001:db8::{n}") for n in (1, 2, 3)] == [
                    None,
                    None,
                    "too_many_requests",
                ]
                assert await code_for("2001:db8:0:1::1") is None
            await runner.cleanup()

    run(check())
