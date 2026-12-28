"""The app's side of a link through Home Assistant, against a stand-in for it.

The same with the real thing in between is ``tests/ha_integration/test_boards.py``. Here is
what that one never does: answers that make no sense, silence, and going away.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from biscuit_bridge import ha_boards
from biscuit_bridge.ha_boards import HaBoards
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.supervisor import Access, Way
from biscuit_bridge.transports.link import LinkLost

TOKEN = "a-token-for-tests"


def over_network(port: int) -> Access:
    return Access(Way(token=TOKEN, host="127.0.0.1", port=port))


BOARD = "02:00:00:00:00:01"

Answer = Callable[[web.WebSocketResponse, dict[str, Any]], Awaitable[None]]


async def yes(ws: web.WebSocketResponse, message: dict[str, Any]) -> None:
    await ws.send_json({"id": message["id"], "type": "result", "success": True, "result": {}})


def no(code: str, reason: str = "") -> Answer:
    async def answer(ws: web.WebSocketResponse, message: dict[str, Any]) -> None:
        error = {"code": code, "message": reason}
        await ws.send_json(
            {"id": message["id"], "type": "result", "success": False, "error": error}
        )

    return answer


def event(**said: Any) -> dict[str, Any]:
    return {"id": 1, "type": "event", "event": said}


def printed(text: bytes) -> dict[str, Any]:
    return event(data=base64.b64encode(text).decode())


def run(
    scenario: Callable[[HaBoards, list[dict[str, Any]]], Awaitable[None]],
    opening: Answer = yes,
    sending: Answer = yes,
) -> None:
    async def main() -> None:
        asked: list[dict[str, Any]] = []

        async def handle(request: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({"type": "auth_required"})
            assert (await ws.receive_json())["access_token"] == TOKEN
            await ws.send_json({"type": "auth_ok"})
            async for message in ws:
                asked.append(message.json())
                await (sending if asked[-1]["type"].endswith("/send") else opening)(ws, asked[-1])
            return ws

        app = web.Application()
        app.router.add_get("/", handle)
        async with TestServer(app) as server:
            boards = HaBoards(over_network(server.port or 0), "/")
            await asyncio.wait_for(scenario(boards, asked), 20)

    asyncio.run(main())


def test_it_asks_for_the_board_and_sends_whole_lines():
    async def scenario(boards: HaBoards, asked: list) -> None:
        link = await boards.bluetooth(BOARD, "nus")()
        await link.write(b"\r\ninfo\r\nhal")
        await link.write(b"f\n")
        await link.close()
        assert asked == [
            {
                "id": 1,
                "type": "the_cookie_jar/board/open",
                "to": {"address": BOARD, "console": "nus"},
            },
            {"id": 2, "type": "the_cookie_jar/board/send", "link": 1, "line": ""},
            {"id": 3, "type": "the_cookie_jar/board/send", "link": 1, "line": "info"},
            {"id": 4, "type": "the_cookie_jar/board/send", "link": 1, "line": "half"},
        ]

    run(scenario)


def test_what_came_before_the_end_is_still_read():
    async def opening(ws: web.WebSocketResponse, message: dict[str, Any]) -> None:
        await yes(ws, message)
        await ws.send_json(printed(b"one\n"))
        await ws.send_json(printed(b"two\n"))
        await ws.send_json(event(gone="lost"))

    async def scenario(boards: HaBoards, asked: list) -> None:
        link = await boards.serial("esphome-hass://esphome/1?port_name=x")()
        read = b""
        with pytest.raises(LinkLost, match="gone"):
            while True:
                read += await link.read()
        assert read == b"one\ntwo\n"
        with pytest.raises(LinkLost, match="gone"):
            await link.write(b"info\n")
        await link.close()

    run(scenario, opening)


def test_nothing_for_a_while_is_no_loss(monkeypatch):
    monkeypatch.setattr(ha_boards, "IDLE_S", 0.01)

    async def scenario(boards: HaBoards, asked: list) -> None:
        link = await boards.bluetooth(BOARD, "nus")()
        assert await link.read() == b""
        await link.close()

    run(scenario)


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (no("unreachable", "not_seen"), "not_seen"),
        (no("unknown_command", "Unknown command."), "integration_missing"),
        (no("unreachable", "02:00:00:00:00:01 said no"), "refused"),
    ],
)
def test_why_it_did_not_open_in_words_that_are_known(answer, why):
    async def scenario(boards: HaBoards, asked: list) -> None:
        with pytest.raises(LinkLost) as lost:
            await boards.bluetooth(BOARD, "nus")()
        assert str(lost.value) == why

    run(scenario, answer)


@pytest.mark.parametrize("said", [event(data="not base64!"), {"id": 1, "type": 5}, "no object"])
def test_an_answer_that_makes_no_sense_ends_the_link_or_is_passed_over(said):
    async def opening(ws: web.WebSocketResponse, message: dict[str, Any]) -> None:
        await yes(ws, message)
        await ws.send_json(said)
        await ws.close()

    async def scenario(boards: HaBoards, asked: list) -> None:
        link = await boards.bluetooth(BOARD, "nus")()
        with pytest.raises(LinkLost, match="ha_unavailable"):
            while True:
                await link.read()
        await link.close()

    run(scenario, opening)


def test_whoever_waits_is_told_when_home_assistant_goes():
    async def sending(ws: web.WebSocketResponse, message: dict[str, Any]) -> None:
        await ws.close()

    async def scenario(boards: HaBoards, asked: list) -> None:
        link = await boards.bluetooth(BOARD, "nus")()
        with pytest.raises(LinkLost, match="ha_unavailable"):
            await link.write(b"info\n")
        await link.close()

    run(scenario, sending=sending)


def test_without_home_assistant():
    async def main() -> None:
        boards = HaBoards(over_network(9))
        with pytest.raises(LinkLost, match="ha_unavailable"):
            await boards.bluetooth(BOARD, "nus")()
        with pytest.raises(HaDevicesError):
            await boards.heard(1)

    asyncio.run(main())


def test_what_is_heard_is_gathered_by_address_and_bounded(monkeypatch):
    monkeypatch.setattr(ha_boards, "_MAX_HEARD", 2)
    adverts = [
        {"address": "A", "rssi": -50},
        "nonsense",
        {"address": 5},
        {"address": "B"},
        {"address": "A", "rssi": -40},
        {"address": "C"},
    ]

    async def opening(ws: web.WebSocketResponse, message: dict[str, Any]) -> None:
        assert message["type"] == "bluetooth/subscribe_advertisements"
        await yes(ws, message)
        await ws.send_json(event(add=adverts))
        await ws.send_json(event(remove=[{"address": "A"}]))

    async def scenario(boards: HaBoards, asked: list) -> None:
        assert await boards.heard(0.1) == [{"address": "A", "rssi": -40}, {"address": "B"}]

    run(scenario, opening)


def test_who_may_not_hear_is_told_so():
    async def scenario(boards: HaBoards, asked: list) -> None:
        with pytest.raises(HaDevicesError) as refused:
            await boards.heard(5)
        assert refused.value.code == "ha_unauthorized"

    run(scenario, no("unauthorized"))


def test_the_token_stays_out_of_sight():
    boards = HaBoards(over_network(9))
    assert TOKEN not in repr(boards)
    with pytest.raises(ValueError):
        HaBoards(Access())
    with pytest.raises(ValueError):
        boards.bluetooth(BOARD, "biscuit")
