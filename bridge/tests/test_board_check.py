"""The hardware check (``scripts/board_check.py``) against stand-ins, and its page."""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys

import pytest
from boards.board import Board
from boards.firmwares import Bruce, EvilM5, GhostEsp, Marauder, Sniffer802154

from biscuit_bridge.adapters import MANAGED, RECOGNISED
from biscuit_bridge.groups import MENUS
from biscuit_bridge.transports.serial import SerialTransport

REPO = pathlib.Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("board_check", REPO / "scripts/board_check.py")
assert _spec is not None and _spec.loader is not None
board_check = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = board_check
_spec.loader.exec_module(board_check)

NAME, ADDRESS = "a private name", "AA:BB:CC:00:00:01"


def _check(board: Board, **options: object) -> tuple[int, str]:
    said: list[str] = []
    settings = {"seconds": 0.8, "settle": 0.3, "quiet": 0.4, "say": said.append, **options}
    code = asyncio.run(
        board_check.check(lambda: SerialTransport("unused", opener=board.open), **settings)
    )
    return code, "\n".join(said)


def test_a_board_that_scans_and_stops_passes_and_nothing_private_is_printed() -> None:
    board = EvilM5([(ADDRESS, NAME, -50, 1)])
    code, said = _check(board, seconds=3.0)
    assert code == board_check.PASSED, said
    assert "wifi.scan.ap: 1 readings" in said and "0 errors, stopped" in said
    assert NAME not in said and ADDRESS not in said


def test_a_board_that_hears_nothing_does_not_pass() -> None:
    code, said = _check(GhostEsp())
    assert code == board_check.FAILED
    assert "wifi.scan.ap: 0 readings" in said and "ble.scan: 0 readings" in said


@pytest.mark.parametrize("board", [Marauder(), Bruce()], ids=["marauder", "bruce"])
def test_one_that_is_only_recognised_is_asked_and_left_alone(board) -> None:
    code, said = _check(board)
    assert code == board_check.PASSED and "nothing to try" in said
    questions = b"".join(make().identify_request() or b"" for make in RECOGNISED.values()).decode()
    assert set(board.received) <= {line.strip() for line in questions.split("\n")}


def test_only_asking_starts_nothing() -> None:
    board = Sniffer802154()
    code, said = _check(board, identify=True)
    assert code == board_check.PASSED and "ieee802154.scan" in said
    assert "receive" not in board.received


def test_no_board_has_an_answer_of_its_own() -> None:
    board = GhostEsp()
    board.unplug()
    assert _check(board) == (board_check.NO_BOARD, "No board that the app knows: unavailable")


def test_every_command_of_an_adapter_is_on_the_page() -> None:
    page = (REPO / "docs/devices/commands.md").read_text(encoding="utf-8")
    sent = [make().identify_request() or b"" for make in RECOGNISED.values()]
    for name, make in MANAGED.items():
        adapter = make()
        sent.append(adapter.probe_request() or b"")
        sent += [adapter.encode(scan.key, {}) for scan in MENUS.get(name, ())]
        stop = getattr(adapter, "encode_stop", None)
        sent.append(stop() if stop else b"")
    lines = {line.strip() for data in sent for line in data.decode().split("\n")} - {""}
    assert len(lines) > 10
    assert {line for line in lines if f"`{line}`" not in page} == set()


def test_every_scan_of_a_biscuit_is_on_the_page() -> None:
    page = (REPO / "docs/devices/commands.md").read_text(encoding="utf-8")
    assert {scan.key for scan in MENUS["biscuit"] if f"`{scan.key}" not in page} == set()
