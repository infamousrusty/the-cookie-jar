"""The ports and radios around the app, and the boards on them, for tests of the whole way."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from biscuit_bridge.boards import BoardService
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.platform.registry import Endpoint, Registry
from biscuit_bridge.sighting import Policy
from biscuit_bridge.transports.serial import SerialTransport

from .board import Board

PACE = {"tick": 0.01}
ASKING = {"banner": 0.05, "answer": 0.4}


class House:
    """``service`` runs inside ``at_home``."""

    def __init__(self, tmp_path: Path) -> None:
        self.path = tmp_path / "devices.json"
        self.ports: dict[str, Board] = {}
        self.listed: list[dict[str, Any]] | HaDevicesError = []
        self.air: list[dict[str, Any]] | HaDevicesError = []
        self.min_rssi = -100
        self.wanted = 0  # how often Home Assistant was to load the integration
        self.service = self.start()

    def start(self) -> BoardService:
        self.service = BoardService(
            Registry.load(self.path),
            lambda table: Policy("raw", b"", self.min_rssi, table.ref_key),
            self._transport,
            allowed_ports=("/dev/ttyACM0", "/dev/ttyACM1", "/dev/ttyACM2"),
            ha=self,
            radios=self,
            app="local_the_cookie_jar",
            pace=PACE,
            retry=0.02,
            asking=ASKING,
        )
        return self.service

    def plug(self, port: str, board: Board) -> Board:
        self.ports[port] = board
        assert isinstance(self.listed, list)
        self.listed.append({"device": port, "description": "A stick", "present": True})
        return board

    def _transport(self, endpoint: Endpoint, *, stops: Sequence[str] = ()) -> SerialTransport:
        where = endpoint.locator
        if where not in self.ports:
            raise ValueError("no such place")
        return SerialTransport("unused", opener=self.ports[where].open)

    async def serial_ports(self) -> object:
        if isinstance(self.listed, HaDevicesError):
            raise self.listed
        return self.listed

    async def load_for_boards(self) -> None:
        self.wanted += 1
        raise HaDevicesError("ha_unavailable")

    async def heard(self, seconds: float = 5.0) -> list[dict[str, Any]]:
        if isinstance(self.air, HaDevicesError):
            raise self.air
        return self.air

    # -- short ways for the tests --

    async def place(self, title_or_address: str) -> str:
        for place in (await self.service.look())["places"]:
            if title_or_address in (place["title"], place["address"]):
                return place["place"]
        raise AssertionError(f"{title_or_address} is not listed")

    async def add(self, port: str, name: str) -> str:
        word = await self.place(port)
        assert (await self.service.ask(word))["can_add"]
        device = await self.service.add(word, name)
        await self.until(lambda: self.service.state(device["device_id"]) == "ready")
        return device["device_id"]

    async def until(self, seen: Callable[[], object]) -> None:
        for _ in range(500):
            if seen():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"did not happen: {self.service.overview()}")


def at_home(tmp_path: Path, check: Callable[[House], Awaitable[None]]) -> None:
    async def main() -> None:
        house = House(tmp_path)
        running = asyncio.create_task(house.service.run())
        await asyncio.sleep(0)
        try:
            await asyncio.wait_for(check(house), 20)
        finally:
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running

    asyncio.run(main())
