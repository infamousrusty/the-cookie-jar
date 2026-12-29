"""Which USB devices can be admitted, and what the rule for one says."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_set_up import load

usb = load("usb")


def device(interfaces: str, *, serial: str = "AB0123456", name: str = "Adapter", number: int = 7,
           target: str = "block", port: str = "1-1.2") -> str:  # fmt: skip
    return (
        f'{number}: {target} id 0403:6001 serial "{serial}" name "{name}" hash "aGFzaA=="'
        f' parent-hash "cGFyZW50" via-port "{port}" with-interface {interfaces}'
        ' with-connect-type "hotplug"'
    )


@pytest.mark.parametrize(
    "interfaces",
    [
        "ff:ff:ff",  # FTDI, CP210x, CH340 and RTL-SDR sticks
        "{ 02:02:01 0a:00:00 }",
        "{ 02:02:01 0a:00:00 ff:ff:01 }",  # ESP32-S3, C3, C5 and C6
        "{ 02:02:01 0a:00:00 fe:01:01 }",
    ],
)
def test_radios_boards_and_adapters_can_be_admitted(interfaces: str) -> None:
    rule = usb.Device.parse(device(interfaces)).rule()
    assert rule == (
        'allow id 0403:6001 serial "AB0123456" with-interface equals '
        f"{{ {interfaces.strip('{} ')} }}"
    )


@pytest.mark.parametrize(
    ("interfaces", "words"),
    [
        ("03:01:01", "keyboard"),
        ("{ 02:02:01 0a:00:00 03:01:01 }", "keyboard"),
        ("{ ff:ff:ff 08:06:50 }", "disk"),
        ("{ 02:06:00 0a:00:00 }", "network"),
        ("{ 02:0d:00 0a:00:01 }", "network"),
        ("e0:01:01", "wireless"),
        ("fe:03:01", "class fe"),
        ("09:00:00", "hub"),
        ("{ }", "nothing that can be used"),
    ],
)
def test_everything_else_is_refused(interfaces: str, words: str) -> None:
    with pytest.raises(usb.Refused, match=words):
        usb.Device.parse(device(interfaces)).rule()


@pytest.mark.parametrize("serial", ["", "0", "0001", "12345"])
def test_without_a_serial_number_the_socket_counts(serial: str) -> None:
    assert ' via-port "1-1.2" ' in usb.Device.parse(device("ff:ff:ff", serial=serial)).rule()


def test_what_a_device_calls_itself_stays_inside_its_quotation_marks() -> None:
    evil = r"x\" with-interface 03:01:01 allow \x1b[2J"
    found = usb.Device.parse(device("ff:ff:ff", serial=evil, name=evil))
    assert found.interfaces == ("ff:ff:ff",)
    assert found.rule().startswith(f'allow id 0403:6001 serial "{evil}" with-interface equals')
    assert "\x1b" not in found.shown("name") and '"' not in found.shown("name")


@pytest.mark.parametrize(
    "line", ["", "7: allow", "7: match id 0403:6001", '7: block id "x"', "x y"]
)
def test_an_answer_that_cannot_be_read_is_an_error(line: str) -> None:
    with pytest.raises(ValueError, match="cannot be read"):
        usb.Device.parse(line)


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    listed = "\n".join(
        [
            device("09:00:00", number=1, target="allow", port="usb1", name="Root hub"),
            device("ff:ff:ff", number=7),
            device("03:01:01", number=8, name="Keys"),
        ]
    )
    monkeypatch.setattr(usb, "usbguard", lambda *_: listed + "\n")
    monkeypatch.setattr(usb.os, "geteuid", lambda: 0)
    monkeypatch.setattr(usb, "reload_rules", lambda: calls.append("reload"))
    return calls


def test_admit_and_forget(tmp_path: Path, daemon: list[str]) -> None:
    tmp_path = tmp_path / "usb.d"
    tmp_path.mkdir()
    assert usb.admit(7, tmp_path) == "Admitted: Adapter"
    (rule,) = tmp_path.iterdir()
    assert rule.name.startswith("50-") and rule.suffix == ".conf"
    assert rule.stat().st_mode & 0o777 == 0o600  # usbguard refuses to start otherwise
    assert usb.admit(7, tmp_path) == "Admitted: Adapter"
    assert len(list(tmp_path.iterdir())) == 1
    assert usb.forget(7, tmp_path) == "Forgotten: Adapter"
    assert list(tmp_path.iterdir()) == []
    assert daemon == ["reload"] * 3


def test_what_runs_on_a_board_is_ended_before_it_is_blocked(
    tmp_path: Path, daemon: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rules, system, serial = (tmp_path / name for name in ("usb.d", "system", "serial"))
    for folder in ("1-1.2:1.0/ttyUSB3", "1-1.2:1.1/tty/ttyACM0", "1-1.21:1.0/ttyUSB4"):
        (system / folder).mkdir(parents=True)
    rules.mkdir()
    serial.write_text(f'#!/bin/sh\necho "$@" $(ls {rules} | wc -l) >> {tmp_path}/asked\nexit 1\n')
    serial.chmod(0o755)
    monkeypatch.setattr(usb, "SERIAL", serial)
    monkeypatch.setattr(usb.stop_serial, "__defaults__", (system,))
    usb.admit(7, rules)
    assert usb.forget(7, rules) == "Forgotten: Adapter"
    asked = (tmp_path / "asked").read_text().splitlines()
    assert asked == ["lock ttyUSB3 1", "lock ttyACM0 1"]  # while the rule was still there
    assert list(rules.iterdir()) == []


@pytest.mark.parametrize("number", [1, 8, 99])
def test_nothing_is_written_for_what_is_refused(
    tmp_path: Path, daemon: list[str], number: int
) -> None:
    with pytest.raises(usb.Refused):
        usb.admit(number, tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert daemon == []


def test_forgetting_what_was_never_admitted(tmp_path: Path, daemon: list[str]) -> None:
    with pytest.raises(usb.Refused, match="no rule of its own"):
        usb.forget(7, tmp_path)


def test_the_list_leaves_out_hubs(daemon: list[str]) -> None:
    lines = usb.show(usb.devices()).splitlines()
    assert len(lines) == 3
    assert "maker's own" in lines[1] and "blocked" in lines[1]
    assert "keyboard" in lines[2]


def test_the_new_numbers_are_shown_after_a_change(
    daemon: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(usb, "admit", lambda number: f"Admitted: {number}")
    assert usb.main(["admit", "7"]) == 0
    printed = capsys.readouterr().out
    assert "The numbers are new now" in printed and "keyboard" in printed
