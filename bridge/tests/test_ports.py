"""The list of serial ports, as Home Assistant 2026.12 answers (``ports.py``)."""

from __future__ import annotations

from typing import Any

import pytest

from biscuit_bridge.ports import MAX_PORTS, Port, Route, Use, read_ports

BY_ID = "/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_00-if00"


def _raw(**fields: Any) -> dict[str, Any]:
    return {
        "device": BY_ID,
        "resolved_device": "/dev/ttyACM0",
        "serial_number": "AA:BB",
        "manufacturer": "Espressif",
        "description": "USB JTAG/serial debug unit",
        "interface_description": None,
        "interface_num": 0,
        "matching_integrations": [],
        "present": True,
        "vid": "303A",
        "pid": "1001",
        "bcd_device": 257,
        "consumers": [],
        "discovery_flows": [],
        **fields,
    }


def _one(allowed: tuple[str, ...] = (BY_ID,), **fields: Any) -> Port:
    (port,) = read_ports([_raw(**fields)], allowed=allowed, app="abc_the-cookie-jar")
    return port


def test_a_free_port_that_was_allowed_can_be_asked() -> None:
    port = _one()
    assert port == Port(
        locator=BY_ID,
        route=Route.CABLE,
        use=Use.FREE,
        title="USB JTAG/serial debug unit",
        hint="ESP32 with its own USB port (C3, C5, C6, H2 or S3)",
        allowed=True,
    )
    assert port.can_ask


def test_a_serial_number_is_not_passed_on() -> None:
    assert "AA:BB" not in repr(_one())


def test_a_port_is_allowed_by_either_of_its_names_and_by_no_other() -> None:
    assert _one(allowed=("/dev/ttyACM0",)).allowed
    assert not _one(allowed=("/dev/ttyACM1",)).can_ask


def test_a_port_that_something_uses_is_never_asked() -> None:
    zigbee = {"kind": "config_entry", "title": "Sonoff Dongle", "active": True, "domain": "zha"}
    port = _one(consumers=[zigbee], matching_integrations=["zha"])
    assert (port.use, port.used_by, port.looks_like) == (Use.USED, ("Sonoff Dongle",), ("zha",))
    assert not port.can_ask
    # Also one of whom nothing can be read.
    assert _one(consumers=["?"]).use is Use.USED


def test_this_app_is_not_somebody_else() -> None:
    us = {"kind": "app", "title": "The Cookie Jar", "active": True, "slug": "abc_the-cookie-jar"}
    assert _one(consumers=[us]).use is Use.FREE
    assert _one(consumers=[{**us, "slug": "zigbee2mqtt"}]).use is Use.USED


def test_an_older_home_assistant_does_not_say_who_uses_it() -> None:
    raw = _raw()
    del raw["consumers"], raw["present"]
    (port,) = read_ports([raw], allowed=[BY_ID])
    assert port.use is Use.NOT_KNOWN and port.can_ask


def test_a_port_with_a_device_of_ours_is_not_asked_again() -> None:
    (port,) = read_ports([_raw()], allowed=[BY_ID], ours=[BY_ID])
    assert port.ours and not port.can_ask


def test_a_port_over_the_network_needs_no_permission_of_the_supervisor() -> None:
    url = "esphome-hass://esphome/01ABC?port_name=Board"
    port = _one(allowed=(), device=url, resolved_device=None)
    assert port.route is Route.NETWORK and port.can_ask


def test_one_that_is_gone_is_shown_as_gone() -> None:
    port = _one(present=False)
    assert port.use is Use.ABSENT and not port.can_ask


@pytest.mark.parametrize(
    "device",
    [None, 3, "", "/etc/passwd", "/dev/../etc/passwd", "socket://10.0.0.1:23", "/dev/tty ACM0"],
)
def test_what_is_no_port_is_left_out(device) -> None:
    assert read_ports([_raw(device=device)]) == ()


@pytest.mark.parametrize("answer", [None, {}, "x", [None, 1, "x", []], [{"device": []}]])
def test_an_answer_of_another_shape_is_an_empty_list(answer) -> None:
    assert read_ports(answer) == ()


def test_texts_and_the_list_have_a_limit() -> None:
    port = _one(description="a\x1b[31m\u202e" + "b" * 500, vid=7, pid="zz", matching_integrations=3)
    assert port.title.startswith("a[31mb") and len(port.title) == 64
    assert port.hint == "" and port.looks_like == ()
    assert _one(resolved_device=[1]).allowed
    assert len(read_ports([_raw(device=f"/dev/ttyS{i}") for i in range(500)])) == MAX_PORTS
