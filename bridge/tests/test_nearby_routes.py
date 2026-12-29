"""Which boards Home Assistant hears, and how an address becomes a link."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from biscuit_bridge import routes
from biscuit_bridge.board_links import GHOSTESP_BRIDGE, NUS
from biscuit_bridge.ha_boards import HaBoards
from biscuit_bridge.nearby import MAX_BOARDS, MESHTASTIC_SERVICE, Nearby, Reach, boards
from biscuit_bridge.platform.registry import Endpoint
from biscuit_bridge.supervisor import Access, Way

A, B = "02:00:00:00:00:0A", "02:00:00:00:00:0B"


def heard(address: Any = A, name: Any = "", service: Any = NUS.service, **more: Any) -> dict:
    return {
        "address": address,
        "name": name,
        "service_uuids": [service],
        "rssi": -60,
        "connectable": True,
        **more,
    }


@pytest.mark.parametrize(
    ("one", "looks_like", "console", "reach"),
    [
        (heard(name="Bruce"), "bruce", "nus", Reach.READY),
        (heard(name="A lamp"), "", "nus", Reach.READY),
        (heard(service=NUS.service.upper()), "", "nus", Reach.READY),
        (heard(name="MeshCore-kitchen"), "meshcore", "", Reach.NEEDS_PIN),
        (heard(service=MESHTASTIC_SERVICE), "meshtastic", "", Reach.NEEDS_PIN),
        (heard(service=GHOSTESP_BRIDGE.service), "ghostesp", "ghostesp", Reach.READY),
        (
            heard(service=GHOSTESP_BRIDGE.service, connectable=False),
            "ghostesp",
            "ghostesp",
            Reach.NO_CONNECTIONS,
        ),
    ],
)
def test_what_a_board_looks_like(one, looks_like, console, reach):
    (found,) = boards([one])
    assert (found.looks_like, found.console, found.reach) == (looks_like, console, reach)


@pytest.mark.parametrize(
    "one",
    [
        heard(service="0000180f-0000-1000-8000-00805f9b34fb"),
        heard(address="not one"),
        heard(address=None),
        heard(service=None),
        heard(service_uuids="6e400001"),
        {},
    ],
)
def test_what_is_no_board(one):
    assert boards([one]) == []


def test_what_a_stranger_calls_itself_is_made_fit_to_show():
    (found,) = boards([heard(name="\x1b[31mred\u202e\n" + "x" * 90, rssi="loud")])
    assert found == Nearby(A, "[31mred" + "x" * 25, "", "nus", Reach.READY, None)
    assert boards([heard(name=A)])[0].name == ""
    assert boards([heard(name=7, rssi=-900)])[0] == Nearby(A, "", "", "nus", Reach.READY)


def test_the_nearest_that_can_be_used_comes_first():
    found = boards(
        [
            heard(A, rssi=-80),
            heard(B, rssi=-50),
            heard("02:00:00:00:00:0C", rssi=-20, connectable=False),
            heard("02:00:00:00:00:0D", rssi=None),
        ]
    )
    assert [b.address[-1] for b in found] == ["B", "A", "D", "C"]
    many = [heard(f"02:00:00:00:{i // 256:02X}:{i % 256:02X}") for i in range(500)]
    assert len(boards(many)) == MAX_BOARDS


# -- from an address to a link --------------------------------------------------------


@pytest.fixture
def opened(monkeypatch) -> list[tuple]:
    seen: list[tuple] = []

    def note(kind: str):
        return lambda *where: seen.append((kind, *where)) or asyncio.sleep

    monkeypatch.setattr(routes, "serial_link", note("serial"))
    monkeypatch.setattr(routes, "tcp_link", note("tcp"))
    monkeypatch.setattr(HaBoards, "bluetooth", lambda _s, *w: note("bluetooth")(*w))
    monkeypatch.setattr(HaBoards, "serial", lambda _s, *w: note("ha_serial")(*w))
    return seen


@pytest.mark.parametrize(
    ("kind", "locator", "opens"),
    [
        ("serial", "/dev/serial/by-id/usb-x", ("serial", "/dev/serial/by-id/usb-x")),
        ("tcp", "radio.local:4403", ("tcp", "radio.local", 4403)),
        ("tcp", "[fd00::1]:5000", ("tcp", "fd00::1", 5000)),
        ("ha_bluetooth", f"nus@{A}", ("bluetooth", A, "nus")),
        (
            "ha_serial",
            "esphome-hass://esphome/1?port_name=x",
            ("ha_serial", "esphome-hass://esphome/1?port_name=x"),
        ),
    ],
)
def test_every_route(opened, kind, locator, opens):
    transport = routes.line_transport(Endpoint(kind, locator), HaBoards(Access(Way(token="t"))))
    assert opened == [opens]
    assert transport.name == kind


@pytest.mark.parametrize(
    ("kind", "locator"),
    [
        ("serial", "/etc/passwd"),
        ("serial", "/dev/../etc/passwd"),
        ("tcp", "radio.local"),
        ("tcp", "radio.local:0"),
        ("tcp", "radio.local:70000"),
        ("ha_bluetooth", f"biscuit@{A}"),
        ("ha_bluetooth", A),
        ("ha_serial", "/dev/ttyUSB0"),
        ("pigeon", "home"),
    ],
)
def test_a_place_that_makes_no_sense_is_not_repeated(opened, kind, locator):
    with pytest.raises(ValueError, match="no such place") as refused:
        routes.link_opener(Endpoint(kind, locator), HaBoards(Access(Way(token="t"))))
    assert locator not in str(refused.value)
    assert opened == []


@pytest.mark.parametrize("kind", ["ha_bluetooth", "ha_serial"])
def test_without_home_assistant_two_routes_are_closed(kind):
    with pytest.raises(ValueError, match="Home Assistant"):
        routes.link_opener(Endpoint(kind, f"nus@{A}"))
