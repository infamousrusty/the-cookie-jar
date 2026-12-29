"""The boards through the interface's routes, down to a simulated board.

Who may use the routes at all is held for every control route together, in
``test_webui_control``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from boards.firmwares import GhostEsp, Sniffer802154
from boards.house import House, at_home

from biscuit_bridge.access import WRITE_HEADER
from biscuit_bridge.heard import HeardTable
from biscuit_bridge.webui import build_app

BOARDS, DEVICES = "/app/api/control/boards", "/app/api/control/devices"
STOP = {"key": "stopscan", "args": "", "confirm": ""}


class Page:
    """What the browser does: asks, and reads the JSON that comes back."""

    def __init__(self, client: TestClient, house: House) -> None:
        self._client = client
        self.house = house

    async def get(self, path: str, status: int = 200, **query: str) -> Any:
        async with self._client.get(path, params=query) as answer:
            data = await answer.json()
            assert answer.status == status, data
            assert answer.headers["Cache-Control"] == "no-store"
            return data

    async def post(self, path: str, body: object, status: int = 200) -> Any:
        async with self._client.post(path, json=body, headers={WRITE_HEADER: "1"}) as answer:
            data = await answer.json()
            assert answer.status == status, data
            assert answer.headers["Cache-Control"] == "no-store"
            return data

    async def add(self, port: str, name: str) -> str:
        places = (await self.post(BOARDS + "/look", {}))["places"]
        (word,) = [p["place"] for p in places if p["address"] == port]
        assert (await self.post(BOARDS + "/ask", {"place": word}))["can_add"]
        board = (await self.post(BOARDS, {"place": word, "name": name}, 201))["device_id"]
        await self.house.until(lambda: self.house.service.state(board) == "ready")
        return board


def on_the_page(tmp_path: Path, check: Callable[[Page], Awaitable[None]]) -> None:
    async def with_house(house: House) -> None:
        runner = SimpleNamespace(
            state_snapshot=dict, connected="", heard_from="", heard=HeardTable(), problem=""
        )
        client = TestClient(TestServer(build_app(runner, boards=house.service)))
        await client.start_server()
        try:
            await check(Page(client, house))
        finally:
            await client.close()

    at_home(tmp_path, with_house)


def test_from_looking_to_a_scan_and_its_results(tmp_path: Path) -> None:
    async def check(page: Page) -> None:
        board = page.house.plug("/dev/ttyACM0", GhostEsp())
        one = await page.add("/dev/ttyACM0", "Attic")
        listed = (await page.get(DEVICES))["boards"]
        assert [(d["name"], d["state"]) for d in listed["devices"]] == [("Attic", "ready")]
        assert [t["id"] for t in listed["topics"]] == [
            "networks",
            "clients",
            "bluetooth",
            "zigbee",
        ]
        at = f"{DEVICES}/board/{one}"
        started = await page.post(at + "/scan", {"listen": ["networks"], "seconds": 60}, 201)
        assert started["rota"]["turns"] == [["networks"]]
        assert board.running == "wifi"
        board.hears_network("02:AA:00:00:00:01", b"Home", -48, 6)
        await page.house.until(lambda: len(page.house.service.heard))
        heard = await page.get(at + "/heard")
        assert (heard["items"][0]["name"], heard["scan_state"]) == ("Home", "listening")
        assert await page.post(at + "/command", STOP) == {"sent": "stopscan"}
        assert board.running is None
        await page.post(at + "/heard/clear", {})
        assert (await page.get(at + "/heard"))["items"] == []
        # The list of all boards together is another one.
        assert len((await page.get(DEVICES + "/boards/heard"))["items"]) == 1
        await page.post(DEVICES + "/boards/heard/clear", {})
        assert (await page.get(DEVICES + "/boards/heard"))["items"] == []

    on_the_page(tmp_path, check)


def test_several_boards_together(tmp_path: Path) -> None:
    async def check(page: Page) -> None:
        ghost = page.house.plug("/dev/ttyACM0", GhostEsp())
        sniffer = page.house.plug("/dev/ttyACM1", Sniffer802154())
        ids = [await page.add("/dev/ttyACM0", "Attic"), await page.add("/dev/ttyACM1", "Hall")]
        plan = await page.get(
            BOARDS + "/plan", listen="networks,zigbee", boards=",".join(ids), everyone="1"
        )
        assert plan == {
            "shared": [
                {"board_id": ids[0], "name": "Attic", "turns": [["networks"]]},
                {"board_id": ids[1], "name": "Hall", "turns": [["zigbee"]]},
            ],
            "unheard": [],
        }
        assert ghost.running is None  # a plan starts nothing
        body = {"listen": ["networks", "zigbee"], "seconds": 60, "boards": ids, "everyone": False}
        started = await page.post(DEVICES + "/boards/scan", body, 201)
        assert started["rota"]["chosen"] == ["networks", "zigbee"]
        assert ghost.running == "wifi"
        await page.house.until(lambda: sniffer.receiving)
        await page.post(DEVICES + "/boards/command", STOP)
        assert (ghost.running, sniffer.receiving) == (None, False)

    on_the_page(tmp_path, check)


def test_a_board_is_changed_and_removed(tmp_path: Path) -> None:
    async def check(page: Page) -> None:
        page.house.plug("/dev/ttyACM0", GhostEsp())
        at = f"{BOARDS}/{await page.add('/dev/ttyACM0', 'Attic')}"
        assert (await page.post(at + "/name", {"name": "Shed"}))["name"] == "Shed"
        assert (await page.post(at + "/enabled", {"enabled": False}))["state"] == "off"
        await page.post(at + "/remove", {"confirm": "yes"}, 400)
        assert await page.post(at + "/remove", {"confirm": "remove"}) == {"removed": True}
        assert (await page.get(DEVICES))["boards"]["devices"] == []

    on_the_page(tmp_path, check)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/ask", {}),
        ("/ask", {"place": 5}),
        ("", {"place": "x"}),
        ("/d_0/name", {"name": None}),
        ("/d_0/enabled", {"enabled": 1}),
    ],
)
def test_a_request_that_makes_no_sense_is_refused(tmp_path: Path, path: str, body: object) -> None:
    async def check(page: Page) -> None:
        assert await page.post(BOARDS + path, body, 400) == {"error": "bad_request"}

    on_the_page(tmp_path, check)


def test_no_request_names_a_port_a_line_or_an_attack(tmp_path: Path) -> None:
    async def check(page: Page) -> None:
        board = page.house.plug("/dev/ttyACM0", GhostEsp())
        await page.post(BOARDS + "/ask", {"place": "/dev/ttyACM0"}, 404)
        await page.post(BOARDS + "/ask", {"place": "x", "port": "/dev/ttyACM0"}, 400)
        at = f"{DEVICES}/board/{await page.add('/dev/ttyACM0', 'Attic')}"
        before = list(board.received)
        for command in (
            {**STOP, "key": "attack"},
            {**STOP, "args": "-d"},
            {**STOP, "confirm": "x"},
            {"key": "stopscan"},
        ):
            await page.post(at + "/command", command, 400)
        for scan in (
            {"listen": ["wifi.attack.deauth"], "seconds": 60},
            {"listen": [], "seconds": 60},
            {"listen": "networks", "seconds": 60},
            {"listen": ["networks"], "seconds": 5},
            {"listen": ["networks"], "seconds": True},
            {"listen": ["networks"]},
        ):
            await page.post(at + "/scan", scan, 400)
        assert board.received == before

    on_the_page(tmp_path, check)


def test_a_group_request_that_makes_no_sense_is_refused(tmp_path: Path) -> None:
    good = {"listen": ["networks"], "seconds": 60, "boards": ["d_0"], "everyone": False}

    async def check(page: Page) -> None:
        for wrong in ({"boards": []}, {"boards": ["d_0"] * 17}, {"boards": [1]}, {"everyone": 1}):
            await page.post(DEVICES + "/boards/scan", {**good, **wrong}, 400)
        # One that was removed meanwhile.
        await page.post(DEVICES + "/boards/scan", good, 404)
        await page.get(BOARDS + "/plan", 400)
        await page.get(BOARDS + "/plan", 404, listen="networks", boards="d_0")
        await page.get(BOARDS + "/plan", 400, listen="networks", boards="d," * 600)

    on_the_page(tmp_path, check)


def test_a_board_that_is_not_there_or_away_says_so(tmp_path: Path) -> None:
    async def check(page: Page) -> None:
        for path in ("/heard",):
            assert await page.get(f"{DEVICES}/board/d_0{path}", 404) == {"error": "board_not_found"}
        board = page.house.plug("/dev/ttyACM0", GhostEsp())
        one = await page.add("/dev/ttyACM0", "Attic")
        board.unplug()
        await page.house.until(lambda: page.house.service.state(one) == "away")
        body = {"listen": ["networks"], "seconds": 60}
        answer = await page.post(f"{DEVICES}/board/{one}/scan", body, 504)
        assert answer == {"error": "board_link_lost"}

    on_the_page(tmp_path, check)


def test_without_a_place_for_the_list_there_are_no_boards(tmp_path: Path) -> None:
    async def check(page: Page) -> None:
        client = TestClient(TestServer(build_app(SimpleNamespace(state_snapshot=dict))))
        await client.start_server()
        try:
            answer = await Page(client, page.house).post(BOARDS + "/look", {}, 404)
            assert answer == {"error": "boards_not_enabled"}
        finally:
            await client.close()

    on_the_page(tmp_path, check)
