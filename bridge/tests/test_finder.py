"""Which firmware is on a port (``platform/finder.py``), against stand-ins for each."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence

import pytest
from boards.board import Board
from boards.firmwares import Bruce, EvilM5, GhostEsp, Marauder, Sniffer802154

from biscuit_bridge.adapters import MANAGED, RECOGNISED, GhostEspAdapter
from biscuit_bridge.platform.adapter import FirmwareInfo
from biscuit_bridge.platform.finder import Finding, FrameQuestion, Outcome, find, text_adapters
from biscuit_bridge.transports.base import TransportHealth
from biscuit_bridge.transports.serial import SerialTransport


def _find(board: Board, frames: Sequence[FrameQuestion] = (), **options: float) -> Finding:
    times = {"banner": 0.1, "answer": 0.4, **options}
    return asyncio.run(
        find(
            lambda: SerialTransport("unused", opener=board.open),
            text_adapters(RECOGNISED),
            frames,
            **times,
        )
    )


@pytest.mark.parametrize(
    ("board", "adapter", "version", "capabilities"),
    [
        (GhostEsp(), "ghostesp", "2.2.2", {"wifi.scan.ap", "wifi.scan.sta", "ble.scan"}),
        (EvilM5(), "evil_m5", "2", {"wifi.scan.ap"}),
        (Sniffer802154(), "sniffer802154", None, {"ieee802154.scan"}),
        (
            Sniffer802154(own="cookiejar-sniffer802154 1.0.0 (esp32c6)"),
            "sniffer802154",
            "1.0.0",
            {"ieee802154.scan"},
        ),
        (Bruce(), "bruce", "1.17", set()),
    ],
    ids=["ghostesp", "evil-m5", "nordic", "own-sniffer", "bruce"],
)
def test_each_board_is_told_by_its_own_answer(board, adapter, version, capabilities) -> None:
    finding = _find(board)
    assert finding.outcome is Outcome.FOUND
    assert finding.info is not None
    assert (finding.info.adapter, finding.info.version) == (adapter, version)
    assert finding.capabilities == capabilities


def test_marauder_is_told_by_its_answer() -> None:
    finding = _find(Marauder())
    assert finding.info == FirmwareInfo("marauder", "ESP32 Marauder", "1.22.0")


def test_a_board_that_restarts_when_its_port_is_opened_is_asked_nothing() -> None:
    board = Marauder(answers=False)
    board.restart()
    finding = _find(board, banner=2.0)
    assert finding.info == FirmwareInfo("marauder", "ESP32 Marauder", "1.22.0")
    assert board.received == []


def test_what_can_be_chosen_can_be_found() -> None:
    assert MANAGED.keys() <= RECOGNISED.keys()


def test_nothing_is_written_but_the_adapters_questions() -> None:
    class Stranger(Board):
        def command(self, line: str) -> None:
            self.print("?")

    board = Stranger()
    assert _find(board, answer=0.1) == Finding(Outcome.UNKNOWN)
    # A question that two firmwares understand is asked once.
    asked = b"".join(
        dict.fromkeys(make().identify_request() or b"" for make in RECOGNISED.values())
    )
    assert board.received == [line.strip() for line in asked.decode().split("\n") if line.strip()]


def test_a_board_that_says_nothing_is_silent() -> None:
    class Dead(Board):
        def command(self, line: str) -> None:
            pass

    assert _find(Dead(), answer=0.05) == Finding(Outcome.SILENT)


def test_a_port_that_cannot_be_opened_is_unavailable() -> None:
    board = GhostEsp()
    board.unplug()
    assert _find(board) == Finding(Outcome.UNAVAILABLE)


def test_two_adapters_that_claim_one_board_are_both_wrong() -> None:
    class Twin(GhostEspAdapter):
        name = "twin"

    board = GhostEsp()
    finding = asyncio.run(
        find(
            lambda: SerialTransport("unused", opener=board.open),
            [GhostEspAdapter(), Twin()],
            banner=0.0,
            answer=0.3,
        )
    )
    assert finding.outcome is Outcome.UNKNOWN


def test_an_adapter_that_fails_does_not_hide_the_board() -> None:
    class Broken(GhostEspAdapter):
        name = "broken"

        def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
            raise ValueError("never of what a board sent")

    board = GhostEsp()
    finding = asyncio.run(
        find(
            lambda: SerialTransport("unused", opener=board.open),
            [Broken(), GhostEspAdapter()],
            banner=0.0,
        )
    )
    assert finding.info is not None and finding.info.adapter == "ghostesp"


class _Radio:
    """A radio that speaks in frames, and the adapter for it."""

    name = "radio"

    def __init__(self, answers: bool = True) -> None:
        self.answers = answers
        self.asked: list[bytes] = []
        self.closed = 0
        self._said: asyncio.Queue[bytes] = asyncio.Queue()

    # the transport
    async def open(self) -> None: ...

    async def close(self) -> None:
        self.closed += 1

    async def write_frame(self, data: bytes, timeout: float) -> None:
        self.asked.append(data)
        if self.answers:
            self._said.put_nowait(b"\x01radio")

    async def frames(self) -> AsyncIterator[bytes]:
        while True:
            yield await self._said.get()

    def health(self) -> TransportHealth:
        return TransportHealth(open=True)

    # the adapter
    def identify_request(self) -> bytes | None:
        return b"\x00who"

    def parse_identity(self, frames: Sequence[bytes]) -> FirmwareInfo | None:
        return FirmwareInfo("radio", "Radio") if b"\x01radio" in frames else None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return frozenset({"device.info"})


def test_radios_that_speak_in_frames_are_asked_after_the_consoles() -> None:
    class Quiet(Board):
        def command(self, line: str) -> None:
            pass

    async def main() -> tuple[Finding, _Radio, _Radio]:
        deaf, radio = _Radio(answers=False), _Radio()
        finding = await find(
            lambda: SerialTransport("unused", opener=Quiet().open),
            text_adapters(RECOGNISED),
            [FrameQuestion(deaf, lambda: deaf), FrameQuestion(radio, lambda: radio)],  # type: ignore[arg-type]
            banner=0.0,
            answer=0.1,
        )
        return finding, deaf, radio

    finding, deaf, radio = asyncio.run(main())
    assert finding == Finding(
        Outcome.FOUND, FirmwareInfo("radio", "Radio"), frozenset({"device.info"})
    )
    assert deaf.asked == radio.asked == [b"\x00who"]
    assert deaf.closed == radio.closed == 1
