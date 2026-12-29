"""The radio's part of the interface: what the app passes on, for whom, and what it keeps.

The platform is played by a server on a Unix socket that remembers what it was asked. The
app in front of it is the real one. That the two fit together is tested where both are real
(``sdr/tests/test_browser_app.py``).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import WSMsgType, WSServerHandshakeError, web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from radio_bench import Supervisor, plug, sticks  # noqa: E402
from yarl import URL  # noqa: E402

from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.radio_sticks import (  # noqa: E402
    ENABLED_OPTION,
    MACHINES_OPTION,
    STICK_OPTION,
)
from biscuit_bridge.webui import build_app  # noqa: E402
from biscuit_bridge.webui_app import radio as radio_module  # noqa: E402
from biscuit_bridge.webui_app.radio import Radio, Tickets  # noqa: E402
from biscuit_bridge.webui_app.server import build_shell_app  # noqa: E402

ALEX = "4f1c0a5e8b7d4c2f9a3e6b1d0c8f7a52"
SAM = "9e2b7c4d1a6f4b3e8c5d0a7f2b9e6c13"
WRITE = {WRITE_HEADER: "1"}


def person(user: str = ALEX, name: str = "Alex Smith", groups: str = "system-admin") -> dict:
    """What the Supervisor says about whoever sent a request."""
    return {
        "X-Remote-User-Id": user,
        "X-Remote-User-Display-Name": name,
        "X-Remote-User-Groups": groups,
    }


class Runner:
    def state_snapshot(self) -> dict[str, Any]:
        return {"node_id": "node-01", "name": "Cookie Jar", "transport": "ble", "counts": {}}


class Platform:
    """The radio's side of the socket."""

    def __init__(self, path: str) -> None:
        self.path = path
        #: Every request: method, address as it was written, headers, body.
        self.asked: list[tuple[str, str, dict[str, str], bytes]] = []
        self.answer: Callable[[web.Request], Awaitable[web.StreamResponse]] = self._fine
        #: The connections for the stream, and what came over them.
        self.streams: list[web.WebSocketResponse] = []
        self.heard: list[Any] = []
        self._runner: web.AppRunner | None = None

    async def _fine(self, _: web.Request) -> web.StreamResponse:
        return web.json_response({"fine": True})

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.asked.append((request.method, request.raw_path, dict(request.headers), body))
        return await self.answer(request)

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        self.asked.append((request.method, request.raw_path, dict(request.headers), b""))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.streams.append(ws)
        await ws.send_str('{"type": "hello"}')
        await ws.send_bytes(b"\x00\x01frame")
        async for message in ws:
            self.heard.append(message.data)
        return ws

    async def start(self) -> None:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_get("/api/v1/stream", self._stream)
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app, shutdown_timeout=1)
        await self._runner.setup()
        await web.UnixSite(self._runner, self.path).start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()


class Bench:
    def __init__(self, folder: Path, *, on: bool, listening: bool) -> None:
        self.folder = folder
        self.platform = Platform(str(folder / "api.sock"))
        self.listening = listening
        self.supervisor = Supervisor(log_level="info")
        (folder / "pages").mkdir()
        (folder / "pages" / "desk.js").write_text("export const PAGES = [];\n", "utf-8")
        self.stick = plug(folder / "usb", "1-1.4")
        chosen = self.stick if on else ""
        self.supervisor.options |= {ENABLED_OPTION: True, STICK_OPTION: chosen} if on else {}
        self.sticks = sticks(folder, self.supervisor, chosen)
        self.radio = Radio(self.platform.path if on else "", str(folder / "pages"), self.sticks)
        self.client: TestClient | None = None

    async def __aenter__(self) -> Bench:
        if self.listening:
            await self.platform.start()
        self.client = TestClient(TestServer(build_app(Runner(), radio=self.radio)))
        await self.client.start_server()
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self.client is not None
        await self.client.close()
        await self.platform.stop()

    async def ask(self, method: str, path: str, *, who: dict | None = None, **more: Any) -> Any:
        """One request as ingress passes it on. Gives the response, read to its end."""
        assert self.client is not None
        headers = {**(person() if who is None else who), **more.pop("headers", {})}
        response = await self.client.request(method, "/app/" + path, headers=headers, **more)
        await response.read()
        return response

    async def raw(self, method: str, path: str, **headers: str) -> Any:
        """One request whose address goes out as it is written here."""
        assert self.client is not None
        address = URL(str(self.client.make_url("/app/")) + path, encoded=True)
        sent = {**person(), **headers}
        response = await self.client.session.request(method, address, headers=sent)
        await response.read()
        return response

    async def ticket(self, who: dict | None = None) -> str:
        response = await self.ask("POST", "api/radio/ticket", who=who, headers=WRITE)
        assert response.status == 200, await response.text()
        return (await response.json())["ticket"]

    def stream(self, ticket: str, who: dict | None = None) -> Any:
        assert self.client is not None
        return self.client.ws_connect(
            URL("/app/api/radio/v1/stream").with_query(ticket=ticket),
            headers=person() if who is None else who,
        )


def serve(scenario: Callable[[Bench], Awaitable[None]], *, on: bool = True, listening: bool = True):
    async def go() -> None:
        # The path of a Unix socket has 107 characters at most.
        folder = Path(tempfile.mkdtemp(prefix="cj-"))
        try:
            async with Bench(folder, on=on, listening=listening) as bench:
                await asyncio.wait_for(scenario(bench), 30)
        finally:
            shutil.rmtree(folder)

    asyncio.run(go())


# --- what is passed on, and what is not ---


def test_a_request_is_passed_on_with_the_person_and_little_else():
    async def scenario(bench: Bench) -> None:
        async def answer(_: web.Request) -> web.StreamResponse:
            headers = {"Retry-After": "7", "Set-Cookie": "sdr=1", "X-Sdr-Refused": "too_many"}
            return web.json_response({"error": {"code": "too_many"}}, status=429, headers=headers)

        bench.platform.answer = answer
        sent = {
            **WRITE,
            "Accept": "application/json",
            "Cookie": "ingress_session=secret",
            "Authorization": "Bearer of-the-browser",
            "X-Sdr-Person": "somebody-else",
            "X-Sdr-Name": "Somebody",
            "X-Forwarded-For": "10.0.0.1",
            "Origin": "http://homeassistant.local:8123",
        }
        assert bench.client is not None
        address = str(bench.client.make_url("/app/api/radio/v1/bookmarks"))
        response = await bench.client.session.post(
            URL(address + "?after=b%2F1&name=a+b", encoded=True),
            headers={**person(name="Zoë Ünal"), **sent},
            json={"name": "one"},
        )
        assert response.status == 429
        assert await response.json() == {"error": {"code": "too_many"}}
        assert response.content_type == "application/json"
        # How long to wait is kept. Nothing else of the answer's headers comes through.
        assert response.headers["Retry-After"] == "7"
        assert response.headers["Cache-Control"] == "no-store"
        assert "Set-Cookie" not in response.headers
        assert "X-Sdr-Refused" not in response.headers
        assert "Content-Security-Policy" in response.headers, "the app's own headers stay"

        [(method, address, headers, body)] = bench.platform.asked
        assert (method, address) == ("POST", "/api/v1/bookmarks?after=b%2F1&name=a+b")
        assert json.loads(body) == {"name": "one"}
        assert headers["X-Sdr-Person"] == ALEX
        assert headers["X-Sdr-Name"] == "Zo%C3%AB%20%C3%9Cnal"
        assert headers["Content-Type"] == "application/json"
        assert headers["Accept"] == "application/json"
        passed = {name.lower() for name in headers}
        assert passed <= {
            *("x-sdr-person", "x-sdr-name", "accept", "content-type"),
            # What the connection itself needs.
            *("host", "user-agent", "transfer-encoding", "content-length", "accept-encoding"),
        }

    serve(scenario)


def test_an_answer_without_a_body_stays_without_one():
    async def scenario(bench: Bench) -> None:
        async def answer(_: web.Request) -> web.StreamResponse:
            return web.Response(status=204)

        bench.platform.answer = answer
        response = await bench.ask("DELETE", "api/radio/v1/bookmarks/b_1", headers=WRITE)
        assert (response.status, await response.read()) == (204, b"")
        assert bench.platform.asked[0][:2] == ("DELETE", "/api/v1/bookmarks/b_1")
        # A wait that is no number is nobody's business.
        bench.platform.answer = lambda _: _answer(503, {"Retry-After": "Fri, 1 Jan 2027"})
        response = await bench.ask("GET", "api/radio/v1/me")
        assert response.status == 503 and "Retry-After" not in response.headers

    serve(scenario)


async def _answer(status: int, headers: dict[str, str]) -> web.StreamResponse:
    return web.json_response({}, status=status, headers=headers)


@pytest.mark.parametrize(
    ("sent", "passed"),
    [
        ({}, ("home-assistant", "")),
        ({"X-Remote-User-Id": "not an id"}, ("home-assistant", "")),
        ({"X-Remote-User-Id": "../../x"}, ("home-assistant", "")),
        ({"X-Remote-User-Id": "a" * 65}, ("home-assistant", "")),
        ({"X-Remote-User-Id": ALEX, "X-Remote-User-Name": "alex"}, (ALEX, "alex")),
        (
            {
                "X-Remote-User-Id": ALEX,
                "X-Remote-User-Name": "alex",
                "X-Remote-User-Display-Name": " ",
            },
            (ALEX, "alex"),
        ),
        ({"X-Remote-User-Id": ALEX, "X-Remote-User-Display-Name": "n" * 300}, (ALEX, "n" * 200)),
    ],
)
def test_who_asks_is_what_home_assistant_says_or_nobody_in_particular(sent, passed):
    async def scenario(bench: Bench) -> None:
        response = await bench.ask("GET", "api/radio/v1/me", who=sent)
        assert response.status == 200
        headers = bench.platform.asked[0][2]
        assert (headers["X-Sdr-Person"], headers["X-Sdr-Name"]) == passed

    serve(scenario)


@pytest.mark.parametrize(
    "path",
    [
        "..",
        "../local",
        "a/../b",
        "%2e%2e/local",
        "me.json",
        "a//b",
        "a/",
        "/a",
        "a b",
        "a%00b",
        "a%0d%0ab",
        "a/b/c/d/e/f/g",
        "x" * 65,
        "é",
        "a;b",
        "a?",
    ],
)
def test_an_address_that_no_page_of_the_radio_asks_for_goes_nowhere(path):
    async def scenario(bench: Bench) -> None:
        response = await bench.raw("GET", "api/radio/v1/" + path)
        if path == "a?":  # an empty query is none
            assert response.status == 200
            return
        assert response.status in (400, 404), path
        assert bench.platform.asked == []

    serve(scenario)


@pytest.mark.parametrize(
    "query", ['a="b"', "a=<b>", "a=b c", "a=" + "x" * 2048, "a=\u00e9", "a=b#c"]
)
def test_a_query_is_passed_on_as_it_is_written_or_not_at_all(query):
    async def scenario(bench: Bench) -> None:
        response = await bench.raw("GET", "api/radio/v1/signals?" + query)
        if query == "a=b#c":  # what follows # never leaves a browser, or this client
            assert bench.platform.asked[0][1] == "/api/v1/signals?a=b"
            return
        assert response.status == 400
        assert bench.platform.asked == []
        # A space or a letter beyond ASCII does not get as far as the app's own check.
        if response.content_type == "application/json":
            assert await response.json() == {"error": {"code": "bad_record", "detail": ""}}
        else:
            assert query in ("a=b c", "a=\u00e9")

    serve(scenario)


def test_a_request_and_an_answer_have_a_largest_size(monkeypatch):
    monkeypatch.setattr(radio_module, "_LARGEST_REQUEST", 1000)
    monkeypatch.setattr(radio_module, "_LARGEST_ANSWER", 2000)

    async def pieces():
        for _ in range(3):
            yield b"x" * 400

    async def scenario(bench: Bench) -> None:
        # One that says how long it is, and one that does not.
        response = await bench.ask("POST", "api/radio/v1/import", headers=WRITE, data=b"x" * 1001)
        assert response.status == 413
        assert (await response.json())["error"]["code"] == "too_large"
        assert bench.platform.asked == []
        response = await bench.ask("POST", "api/radio/v1/import", headers=WRITE, data=pieces())
        assert response.status == 413
        response = await bench.ask("POST", "api/radio/v1/import", headers=WRITE, data=b"x" * 1000)
        assert response.status == 200
        assert bench.platform.asked[-1][3] == b"x" * 1000

        async def long(_: web.Request) -> web.StreamResponse:
            return web.Response(body=b"[" + b"1," * 1000 + b"1]", content_type="application/json")

        bench.platform.answer = long
        response = await bench.ask("GET", "api/radio/v1/signals")
        assert response.status == 502
        assert (await response.json())["error"]["code"] == "too_large"

    serve(scenario)


def test_without_the_platform_the_pages_are_told_so():
    async def scenario(bench: Bench) -> None:
        response = await bench.ask("GET", "api/radio/v1/me")
        assert response.status == 503
        assert await response.json() == {"error": {"code": "unavailable", "detail": ""}}
        assert bench.client is not None
        ticket = await bench.ticket()
        with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
            await bench.stream(ticket)
        assert refused.value.status == 503

    serve(scenario, listening=False)


def test_a_platform_that_breaks_off_is_no_failure_of_the_app():
    async def scenario(bench: Bench) -> None:
        async def broken(request: web.Request) -> web.StreamResponse:
            assert request.transport is not None
            request.transport.close()
            return web.Response()

        bench.platform.answer = broken
        response = await bench.ask("GET", "api/radio/v1/me")
        assert response.status == 503

    serve(scenario)


# --- who may ---


def test_every_route_of_the_radio_is_for_administrators():
    async def scenario(bench: Bench) -> None:
        shell = build_shell_app(Runner(), radio=bench.radio)
        routes = {
            (route.method, route.resource.canonical)
            for route in shell.router.routes()
            if route.resource is not None and route.resource.canonical.startswith("/api/radio")
        }
        assert len(routes) >= 6
        other = person(SAM, "Sam", "system-users")
        for method, canonical in sorted(routes):
            path = canonical.removeprefix("/").replace("{path}", "me")
            for used in ("GET", "POST", "DELETE") if method == "*" else (method,):
                response = await bench.ask(used, path, who=other, headers=WRITE)
                assert response.status == 403, (used, path)
                if used == "HEAD":
                    continue
                answer = await response.json()
                # The radio's own pages read a refusal as the platform writes one.
                if "/v1/" in path:
                    assert answer == {"error": {"code": "not_allowed", "detail": ""}}
                else:
                    assert answer == {"error": "admin_required"}
        assert bench.platform.asked == []
        assert bench.supervisor.asked == []

    serve(scenario)


def test_a_request_that_changes_something_has_to_come_from_the_app_s_own_page():
    async def scenario(bench: Bench) -> None:
        for path in (
            "api/radio/v1/bookmarks",
            "api/radio/ticket",
            "api/radio/use",
            "api/radio/off",
            "api/radio/gate/open",
            "api/radio/gate/close",
        ):
            response = await bench.ask("POST", path, json={})
            assert (response.status, await response.json()) == (
                403,
                {"error": "missing_request_header"},
            )
            foreign = {**WRITE, "Sec-Fetch-Site": "cross-site"}
            response = await bench.ask("POST", path, headers=foreign, json={})
            assert (await response.json()) == {"error": "cross_site_request"}
        assert bench.platform.asked == []
        assert bench.supervisor.asked == []

    serve(scenario)


# --- the stream ---


def test_a_ticket_works_once_for_one_person_and_not_for_long():
    now = [1000.0]
    tickets = Tickets(lambda: now[0])
    mine = tickets.give(ALEX)
    assert len(mine) >= 32
    assert not tickets.take(mine, SAM), "somebody else's"
    assert not tickets.take(mine, ALEX), "and it is gone by that"
    second = tickets.give(ALEX)
    assert second != mine
    assert tickets.take(second, ALEX)
    assert not tickets.take(second, ALEX)
    assert not tickets.take("", ALEX)

    late = tickets.give(ALEX)
    now[0] += 30.1
    assert not tickets.take(late, ALEX)

    # Nobody piles them up: the oldest make room.
    many = [tickets.give(ALEX) for _ in range(70)]
    assert not tickets.take(many[0], ALEX)
    assert tickets.take(many[-1], ALEX)
    assert len(tickets._given) <= 64


def test_the_stream_needs_a_ticket_of_the_same_person():
    async def scenario(bench: Bench) -> None:
        for ticket, who in (("", None), ("made-up", None), (await bench.ticket(), person(SAM))):
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await bench.stream(ticket, who)
            assert refused.value.status == 403
        assert bench.platform.asked == []

        ticket = await bench.ticket()
        async with bench.stream(ticket) as ws:
            assert (await ws.receive()).data == '{"type": "hello"}'
            assert (await ws.receive()).data == b"\x00\x01frame"
            await ws.send_str('{"type": "watch"}')
            await _until(lambda: bench.platform.heard == ['{"type": "watch"}'])
            [(_, address, headers, _)] = bench.platform.asked
            assert address == "/api/v1/stream", "the ticket stays with the app"
            assert headers["X-Sdr-Person"] == ALEX
            assert "Cookie" not in headers

            # It does not work twice.
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await bench.stream(ticket)

            # When the platform ends it, the page hears of that.
            await bench.platform.streams[0].close()
            assert (await ws.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)

    serve(scenario)


def test_a_page_cannot_send_much_and_the_app_ends_the_streams_when_it_stops():
    async def scenario(bench: Bench) -> None:
        async with bench.stream(await bench.ticket()) as ws:
            await ws.receive()
            await ws.send_str("x" * 5000)
            closing = [await ws.receive() for _ in range(2)]
            assert closing[-1].type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            await _until(lambda: bench.platform.streams[0].closed)
        assert bench.platform.heard == []

        async with bench.stream(await bench.ticket()) as ws:
            await ws.receive()
            await ws.receive()
            assert len(bench.radio._open) == 1
            await bench.radio.shut(web.Application())
            assert (await ws.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        await _until(lambda: not bench.radio._open)

    serve(scenario)


def test_too_many_streams_do_not_keep_everybody_else_out(monkeypatch):
    monkeypatch.setattr(radio_module, "_MOST_STREAMS", 2)

    async def scenario(bench: Bench) -> None:
        async with bench.stream(await bench.ticket()), bench.stream(await bench.ticket()):
            with pytest.raises(WSServerHandshakeError) as refused:
                await bench.stream(await bench.ticket())
            assert refused.value.status == 503
            assert (await bench.ask("GET", "api/radio/v1/me")).status == 200
        await _until(lambda: not bench.radio._open)
        async with bench.stream(await bench.ticket()) as ws:
            assert (await ws.receive()).data == '{"type": "hello"}'

    serve(scenario)


def test_all_streams_together_leave_connections_for_requests():
    async def scenario(bench: Bench) -> None:
        opened = [
            await bench.stream(await bench.ticket()) for _ in range(radio_module._MOST_STREAMS)
        ]
        assert (await bench.ask("GET", "api/radio/v1/me")).status == 200
        for ws in opened:
            await ws.close()

    serve(scenario)


async def _until(what: Callable[[], Any], patience: float = 5.0) -> None:
    for _ in range(int(patience / 0.02)):
        if what():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it did not happen")


# --- setting it up ---


def test_the_app_says_what_it_has_and_starts_again_with_a_stick():
    async def scenario(bench: Bench) -> None:
        overview = await (await bench.ask("GET", "api/overview")).json()
        assert overview["radio"] == "off"
        about = await (await bench.ask("GET", "api/radio")).json()
        run = about.pop("run")
        assert len(run) == 16
        assert about == {
            "state": "off",
            "leaving": False,
            "sticks": [{"place": "1-1.4", "name": "Realtek RTL2838UHIDIR", "serial": "00000001"}],
            "place": "",
            "given": "",
            "gate": {"open": False, "port": None},
        }

        # While it is off there is nothing to pass a request on to, and no ticket.
        response = await bench.ask("GET", "api/radio/v1/me")
        assert (response.status, (await response.json())["error"]["code"]) == (404, "not_found")
        response = await bench.ask("POST", "api/radio/ticket", headers=WRITE)
        assert (response.status, await response.json()) == (404, {"error": "radio_off"})

        for body in (b"", b"[]", b'{"place": 7}', b'{"other": "1-1.4"}', b"{" * 2000):
            response = await bench.ask("POST", "api/radio/use", headers=WRITE, data=body)
            assert (response.status, await response.json()) == (400, {"error": "bad_request"})
        response = await bench.ask("POST", "api/radio/use", headers=WRITE, json={"place": "1-2"})
        assert (response.status, await response.json()) == (404, {"error": "radio_stick_gone"})
        assert bench.supervisor.options == {"log_level": "info"}

        response = await bench.ask("POST", "api/radio/use", headers=WRITE, json={"place": "1-1.4"})
        assert (response.status, await response.json()) == (202, {"leaving": True})
        assert bench.supervisor.options == {
            "log_level": "info",
            ENABLED_OPTION: True,
            STICK_OPTION: bench.stick,
        }
        # Nothing else is changed while the app is on its way out.
        assert (await (await bench.ask("GET", "api/radio")).json())["leaving"] is True
        response = await bench.ask("POST", "api/radio/off", headers=WRITE)
        assert (response.status, await response.json()) == (409, {"error": "radio_changing"})
        await _until(lambda: bench.supervisor.restarts == 1)
        # Still here: the Supervisor has not ended the app, so somebody can try again.
        await _until(lambda: not bench.radio._leaving)

    serve(scenario, on=False)


def test_the_port_for_other_machines_is_opened_and_closed():
    async def scenario(bench: Bench) -> None:
        taken = set()
        bench.sticks._answers = taken.__contains__

        async def post(path: str, body: Any = None) -> tuple[int, Any]:
            response = await bench.ask("POST", "api/radio/gate/" + path, headers=WRITE, json=body)
            return response.status, await response.json()

        for port in (80, 1023, 65536, "8444", 8444.0, True, None):
            assert await post("open", {"port": port}) == (400, {"error": "bad_request"}), port
        taken.add(9000)
        assert await post("open", {"port": 9000}) == (409, {"error": "radio_port_taken"})
        assert bench.supervisor.ports["8444/tcp"] is None

        # Without a stick the radio is on for the others.
        assert await post("open", {"port": 9001}) == (202, {"leaving": True})
        assert bench.supervisor.options == {
            "log_level": "info",
            ENABLED_OPTION: True,
            MACHINES_OPTION: True,
        }
        assert bench.supervisor.ports == {"8443/tcp": None, "8444/tcp": 9001}
        await _until(lambda: bench.supervisor.restarts == 1)
        await _until(lambda: not bench.radio._leaving)

        # As it is after the start. The port is asked for once, and while it is not known the
        # next one who looks asks again.
        bench.radio._machines = True
        bench.supervisor.instead = {("GET", "/addons/self/info"): 500}
        about = await (await bench.ask("GET", "api/radio")).json()
        assert about["gate"] == {"open": True, "port": None}
        bench.supervisor.instead = {}
        bench.supervisor.asked.clear()
        for _ in range(3):
            about = await (await bench.ask("GET", "api/radio")).json()
            assert about["gate"] == {"open": True, "port": 9001}
        assert bench.supervisor.asked == [("GET", "/addons/self/info")]

        assert await post("close") == (202, {"leaving": True})
        assert bench.supervisor.options[MACHINES_OPTION] is False
        assert bench.supervisor.options[ENABLED_OPTION] is True
        assert bench.supervisor.ports == {"8443/tcp": None, "8444/tcp": None}

    serve(scenario, on=False)


def test_the_radio_is_switched_off_and_a_refusal_changes_nothing(caplog):
    async def scenario(bench: Bench) -> None:
        overview = await (await bench.ask("GET", "api/overview")).json()
        assert overview["radio"] == "on"
        about = await (await bench.ask("GET", "api/radio")).json()
        assert (about["state"], about["place"]) == ("on", "1-1.4")

        bench.supervisor.instead = {("POST", "/addons/self/options"): 400}
        response = await bench.ask("POST", "api/radio/off", headers=WRITE)
        assert (response.status, await response.json()) == (503, {"error": "radio_not_changed"})
        assert bench.supervisor.options[ENABLED_OPTION] is True
        assert bench.supervisor.restarts == 0

        bench.supervisor.instead = {}
        response = await bench.ask("POST", "api/radio/off", headers=WRITE)
        assert response.status == 202
        assert bench.supervisor.options == {"log_level": "info", ENABLED_OPTION: False}
        await _until(lambda: bench.supervisor.restarts == 1)

    serve(scenario)
    assert "were not changed" in caplog.text


def test_who_chose_a_stick_is_in_the_log_by_an_id_and_never_by_a_name(caplog):
    async def scenario(bench: Bench) -> None:
        who = person(name="Alex Smith")
        response = await bench.ask(
            "POST", "api/radio/use", who=who, headers=WRITE, json={"place": "1-1.4"}
        )
        assert response.status == 202

    with caplog.at_level("INFO"):
        serve(scenario, on=False)
    assert f"USB socket 1-1.4, chosen by {ALEX}" in caplog.text
    assert "Alex" not in caplog.text


def test_a_bridge_without_a_radio_has_none_of_this():
    async def scenario() -> None:
        client = TestClient(TestServer(build_app(Runner())))
        await client.start_server()
        try:
            overview = await (await client.get("/app/api/overview")).json()
            assert overview["radio"] == "none"
            for path in ("api/radio", "api/radio/v1/me", "assets/radio/desk.js"):
                assert (await client.get("/app/" + path, headers=person())).status == 404
        finally:
            await client.close()

    asyncio.run(scenario())


# --- the files of the radio's pages ---


def test_the_pages_of_the_radio_come_from_their_folder_and_take_the_app_s_helpers():
    async def scenario(bench: Bench) -> None:
        response = await bench.ask("GET", "assets/radio/desk.js")
        assert response.status == 200
        assert await response.text() == "export const PAGES = [];\n"
        assert response.headers["Cache-Control"] == "no-cache"
        assert "Content-Security-Policy" in response.headers
        helpers = await bench.ask("GET", "assets/radio/ui.js")
        assert await helpers.text() == 'export * from "../ui.js";\n'
        assert helpers.content_type == "text/javascript"
        assert helpers.headers["Cache-Control"] == "no-cache"
        assert bench.client is not None
        for path in ("assets/radio/../../api.sock", "assets/radio/%2e%2e/%2e%2e/api.sock"):
            outside = await bench.raw("GET", path)
            assert outside.status in (403, 404), path
        (bench.folder / "pages" / "link.js").symlink_to(bench.folder / "api.sock")
        assert (await bench.raw("GET", "assets/radio/link.js")).status in (403, 404)

    serve(scenario)


RECORDING = "r_" + "0" * 26


def test_a_recording_goes_through_as_a_file_and_in_parts():
    async def scenario(bench: Bench) -> None:
        async def answer(request: web.Request) -> web.StreamResponse:
            headers = {
                "Content-Type": "audio/wav",
                "Content-Range": "bytes 4-7/8",
                "Content-Disposition": 'attachment; filename="one.wav"',
                "Set-Cookie": "sdr=1",
                "Cache-Control": "public",
            }
            return web.Response(status=206, body=b"data", headers=headers)

        bench.platform.answer = answer
        path = f"api/radio/v1/recordings/{RECORDING}/file"
        sent = {"Range": "bytes=4-", "Cookie": "ingress_session=secret", "Accept": "audio/*"}
        response = await bench.ask("GET", path, headers=sent)
        assert (response.status, await response.read()) == (206, b"data")
        assert response.headers["Content-Range"] == "bytes 4-7/8"
        assert response.headers["Content-Type"] == "audio/wav"
        assert response.headers["Content-Disposition"] == 'attachment; filename="one.wav"'
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Content-Security-Policy"].endswith("sandbox")
        assert "Set-Cookie" not in response.headers
        [(method, address, headers, _)] = bench.platform.asked
        assert (method, address) == ("GET", f"/api/v1/recordings/{RECORDING}/file")
        assert (headers["Range"], headers["X-Sdr-Person"]) == ("bytes=4-", ALEX)
        assert "Cookie" not in headers

    serve(scenario)


@pytest.mark.parametrize(
    ("kind", "status", "told"),
    [("text/html", 200, 502), ("audio/wav", 302, 502), ("application/json", 404, 404)],
)
def test_what_is_no_recording_is_not_passed_on_as_one(kind, status, told):
    async def scenario(bench: Bench) -> None:
        async def answer(_: web.Request) -> web.StreamResponse:
            headers = {"Content-Type": kind, "Location": "http://elsewhere/"}
            return web.Response(status=status, body=b'{"error": {}}', headers=headers)

        bench.platform.answer = answer
        response = await bench.ask("GET", f"api/radio/v1/recordings/{RECORDING}/file")
        assert response.status == told
        assert response.content_type == "application/json"
        assert "Location" not in response.headers

    serve(scenario)


def test_a_recording_that_breaks_off_is_not_taken_for_a_whole_one():
    async def scenario(bench: Bench) -> None:
        async def answer(request: web.Request) -> web.StreamResponse:
            response = web.StreamResponse(headers={"Content-Type": "audio/wav"})
            response.content_length = 200_000
            await response.prepare(request)
            await response.write(bytes(100_000))
            assert request.transport is not None
            request.transport.close()
            return response

        bench.platform.answer = answer
        with pytest.raises(aiohttp.ClientError):
            await bench.ask("GET", f"api/radio/v1/recordings/{RECORDING}/file")

    serve(scenario)
