"""The Home Assistant script for the development image, run with two fake boards.

The fakes answer like ``radio_test.cpp``: ``accepted`` and ``refusal`` to a start,
and a report with the names used there.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from harness import MockConfigEntry, async_fire_time_changed
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

SCRIPT = Path(__file__).parents[2] / "esphome" / "home-assistant" / "radio-test-script.yaml"
ACCEPTED = {"accepted": True, "refusal": ""}


class Board:
    """A test board as Home Assistant sees it."""

    def __init__(self, hass: HomeAssistant, entry: MockConfigEntry, mac: str) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.answer: dict[str, Any] = ACCEPTED
        self.out_of_reach_for: set[str] = set()
        self.report: dict[str, Any] = {}
        self.run_id = ""
        self.device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
            name=f"Cookie Jar test {mac[-5:]}",
        )
        prefix = f"cookie_jar_test_{mac.replace(':', '')[-6:]}"
        for name in ("broadcast", "listen", "echo"):
            self._register(hass, prefix, name, self._start)
        self._register(hass, prefix, "report", self._report)
        hass.services.async_register("esphome", f"{prefix}_stop", self._stop)

    def _register(
        self,
        hass: HomeAssistant,
        prefix: str,
        name: str,
        handler: Callable[[ServiceCall], dict[str, Any]],
    ) -> None:
        hass.services.async_register(
            "esphome",
            f"{prefix}_{name}",
            handler,
            supports_response=SupportsResponse.ONLY,
        )

    def _note(self, call: ServiceCall) -> None:
        name = call.service.rsplit("_", 1)[1]
        self.calls.append((name, dict(call.data)))
        if name in self.out_of_reach_for:
            raise HomeAssistantError("the board is out of reach")

    def _start(self, call: ServiceCall) -> dict[str, Any]:
        self._note(call)
        if self.answer["accepted"]:
            self.run_id = call.data["run_id"]
        return self.answer

    def _stop(self, call: ServiceCall) -> None:
        self._note(call)

    def _report(self, call: ServiceCall) -> dict[str, Any]:
        self._note(call)
        return {"run_id": self.run_id, **self.report}


@pytest.fixture
def boards(hass: HomeAssistant) -> tuple[Board, Board]:
    """A sender and a listener in a test that went well."""
    entry = MockConfigEntry(domain="esphome")
    entry.add_to_hass(hass)
    sender = Board(hass, entry, "02:00:00:aa:bb:01")
    listener = Board(hass, entry, "02:00:00:cc:dd:02")
    sender.report = {
        "end": "finished",
        "elapsed_ms": 10000,
        "listening_ms": 10000,
        "sent": 10,
        "heard": 10,
        "heard_numbers": "1-10",
        "power_level": 8,
    }
    listener.report = {
        "end": "stopped",
        "elapsed_ms": 13000,
        "listening_ms": 12900,
        "sent": 0,
        "heard": 10,
        "heard_numbers": "1-10",
        "rssi_min": -60,
        "rssi_median": -50,
        "rssi_max": -45,
    }
    return sender, listener


async def _run(
    hass: HomeAssistant, sender: Board, listener: Board, **fields: Any
) -> dict[str, Any]:
    config = yaml.safe_load(SCRIPT.read_text(encoding="utf-8"))
    assert await async_setup_component(hass, "persistent_notification", {})
    assert await async_setup_component(hass, "script", {"script": {"radio": config}})
    task = hass.async_create_task(
        hass.services.async_call(
            "script",
            "radio",
            {
                "sender": sender.device.id,
                "listener": listener.device.id,
                "seconds": 10,
                **fields,
            },
            blocking=True,
            return_response=True,
        )
    )
    now = dt_util.utcnow()
    for step in range(1, 200):
        if task.done():
            break
        await asyncio.sleep(0)
        async_fire_time_changed(hass, now + timedelta(minutes=step))
    result: dict[str, Any] = await task
    return result


async def test_pass(hass: HomeAssistant, boards: tuple[Board, Board]) -> None:
    sender, listener = boards
    result = await _run(hass, sender, listener)

    assert result["result"] == "pass"
    assert [name for name, _ in listener.calls] == ["listen", "stop", "report"]
    assert [name for name, _ in sender.calls] == ["broadcast", "stop", "report"]
    listen, broadcast = listener.calls[0][1], sender.calls[0][1]
    run_id = listen["run_id"]
    assert isinstance(run_id, str)
    assert len(run_id) == 16
    assert int(run_id, 16)
    assert run_id[0] == "a"  # with digits only, Home Assistant would make it a number
    assert broadcast == {
        "run_id": run_id,
        "seconds": 10,
        "interval_ms": 1000,
        "hear_echoes": False,
    }
    assert listen["seconds"] == 16


async def test_answers(hass: HomeAssistant, boards: tuple[Board, Board]) -> None:
    sender, listener = boards
    assert (await _run(hass, sender, listener, answers=True))["result"] == "pass"
    assert listener.calls[0][0] == "echo"
    assert sender.calls[0][1]["hear_echoes"] is True
    assert sender.calls[0][1]["interval_ms"] == 2000


@pytest.mark.parametrize(
    ("who", "change", "fields", "expected"),
    [
        ("listener", {"heard": 8}, {}, "fail"),
        ("listener", {"heard": 8}, {"needed": 80}, "pass"),
        ("listener", {"heard": 0, "heard_numbers": ""}, {"needed": 1}, "fail"),
        ("sender", {"heard": 8}, {}, "pass"),
        ("sender", {"heard": 8}, {"answers": True}, "fail"),
        ("listener", {"listening_ms": 11900, "heard": 0}, {}, "inconclusive"),
        ("listener", {"listening_ms": 12000, "heard": 0}, {}, "fail"),
        ("listener", {"end": "button", "heard": 3}, {}, "inconclusive"),
        ("sender", {"end": "link_lost"}, {}, "error"),
        ("sender", {"end": "radio_error"}, {}, "error"),
        ("sender", {"sent": 0}, {}, "error"),
        ("listener", {"run_id": "00000000000000ff"}, {}, "error"),
    ],
)
async def test_other_results(
    hass: HomeAssistant,
    boards: tuple[Board, Board],
    who: str,
    change: dict[str, Any],
    fields: dict[str, Any],
    expected: str,
) -> None:
    sender, listener = boards
    (sender if who == "sender" else listener).report |= change
    assert (await _run(hass, sender, listener, **fields))["result"] == expected


async def test_listener_refuses(hass: HomeAssistant, boards: tuple[Board, Board]) -> None:
    """Nothing is sent when nobody listens."""
    sender, listener = boards
    listener.answer = {"accepted": False, "refusal": "busy"}
    result = await _run(hass, sender, listener)
    assert result["result"] == "error"
    assert "busy" in result["why"]
    assert "broadcast" not in [name for name, _ in sender.calls]


async def test_sender_refuses(hass: HomeAssistant, boards: tuple[Board, Board]) -> None:
    sender, listener = boards
    sender.answer = {"accepted": False, "refusal": "pause"}
    result = await _run(hass, sender, listener)
    assert result["result"] == "error"
    assert "pause" in result["why"]
    assert "stop" in [name for name, _ in listener.calls]


@pytest.mark.parametrize("who", [0, 1])
@pytest.mark.parametrize("since", ["start", "report"])
async def test_board_out_of_reach(
    hass: HomeAssistant, boards: tuple[Board, Board], who: int, since: str
) -> None:
    """There is a result, and the other board is stopped."""
    lost = boards[who]
    lost.out_of_reach_for = {"stop", "report"}
    if since == "start":
        lost.out_of_reach_for |= {"broadcast", "listen"}
    result = await _run(hass, *boards)
    assert result["result"] == "error"
    assert ("no answer" if since == "start" else "did not report") in result["why"]
    assert "stop" in [name for name, _ in boards[1 - who].calls]


async def test_one_board_is_not_two(hass: HomeAssistant, boards: tuple[Board, Board]) -> None:
    result = await _run(hass, boards[0], boards[0])
    assert result["result"] == "error"
    assert "two different boards" in result["why"]
    assert boards[0].calls == []
