"""The gateway's debug report: what gets into it, and how long detailed messages last."""

from __future__ import annotations

import ipaddress
import json
import logging
import random
import stat

import pytest
from test_serial import guard
from test_set_up import load

debug = load("debug")


@pytest.mark.parametrize(
    "text",
    [
        "from 192.0.2.17 port 40",
        "[2001:db8::17]:8788",
        "at 2001:db8:1:2:3:4:5:6",
        "fe80::1%eth0",
        "MAC=02:00:5e:10:00:01:02:00:5e:10:00:02:08:00 SRC",
        "02-00-5E-10-00-01",
        "the app at cookie.example, port 8788",
        "attic: started",
    ],
)
def test_addresses_and_names_are_taken_out(text: str) -> None:
    clean = debug.cleaned(text, ["cookie.example", "attic"])
    for word in ("192.0", "2001", "db8", "fe80", "5e", "5E", "cookie.example", "attic"):
        assert word not in clean


@pytest.mark.parametrize(
    "text",
    [
        "1-1.2: 303a:1001, admitted 1, serial number yes; 02:02 cdc_acm, 0a:00 cdc_acm",
        "[  12.345678] cookie-jar-link: ready",
        "stream 4294967295 says 57 bytes, from byte 1234",
        "cookie-jar-serial@ttyACM0.service loaded active running",
        "Debian GNU/Linux 13 (trixie), kernel 6.12.57+deb13-amd64",
        "at 16:23:10",
    ],
)
def test_what_helps_stays(text: str) -> None:
    assert debug.cleaned(text, ["cookie.example"]) == text


def test_every_address_is_taken_out() -> None:
    chance = random.Random(1)
    for _ in range(2000):
        # Few digits, so that many of them are written in short with "::".
        few = sum(chance.choice((0, 0, 1, 0xDB8)) << at for at in range(16, 128, 16)) + 1
        for address in (
            ipaddress.IPv4Address(chance.getrandbits(32)),
            ipaddress.IPv6Address(chance.getrandbits(128)),
            ipaddress.IPv6Address(few),
        ):
            text = f"from {address} to [{address}]:443"
            assert debug.cleaned(text, []) == "from <address> to [<address>]:443", address


def test_the_names_of_the_app_and_of_this_machine_are_known(tmp_path, monkeypatch) -> None:
    joined = tmp_path / "node.json"
    joined.write_text(json.dumps({"url": "https://home.example:8788/x", "key": "secret"}))
    monkeypatch.setattr(debug.os, "uname", lambda: type("Name", (), {"nodename": "attic"})())
    for socket, serial in (("1-1", "STICK0001"), ("1-2", "1")):
        (tmp_path / "usb" / socket).mkdir(parents=True)
        (tmp_path / "usb" / socket / "serial").write_text(f"{serial}\n")
    assert debug.private(joined, tmp_path / "usb") == ["attic", "STICK0001", "home.example"]
    assert debug.private(tmp_path / "none", tmp_path / "none") == ["attic"]


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("usb 1-1: new full-speed USB device number 5 using xhci_hcd", True),
        ("usb 1-1: New USB device found, idVendor=303a, idProduct=1001, bcdDevice= 1.01", True),
        ("usb 1-1: Device is not authorized for usage", True),
        ("cdc_acm 1-1:1.0: ttyACM0: USB ACM device", True),
        ("usb 1-1: cp210x converter now attached to ttyUSB0", True),
        ("usb 1-1: USB disconnect, device number 5", True),
        ("usb 1-1: device descriptor read/64, error -71", True),
        ("usb 1-1: SerialNumber: 02:00:5E:10:00:01", False),
        ("usb 1-1: Product: Smith's stick", False),
        ("cookie-jar-drop IN=eth0 SRC=192.0.2.1", False),
        ("eth0: renamed from Smith", False),
    ],
)
def test_the_kernel_is_quoted_about_devices_only(line: str, kept: bool) -> None:
    assert (debug.KERNEL.fullmatch(line) is not None) is kept


def test_a_part_that_fails_does_not_take_the_others_with_it(monkeypatch) -> None:
    def broken():
        yield "first"
        raise RuntimeError("Smith")

    monkeypatch.setattr(debug, "PARTS", (("One", broken), ("Two", lambda: iter(["second"]))))
    monkeypatch.setattr(debug, "MOST_BYTES", 1000)
    text = debug.report()
    assert "== One ==\nfirst\n(this part failed: RuntimeError)" in text and "second" in text
    assert "Smith" not in text
    monkeypatch.setattr(debug, "PARTS", (("One", lambda: iter(["x " * 5000, "the end"])),))
    text = debug.report()
    assert len(text) < 1100 and "left out" in text and text.endswith("the end\n")


def test_the_file_is_for_the_administrator_alone(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(debug, "report", lambda: "how things stand")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("somebody's")
    path = tmp_path / "report.txt"
    path.symlink_to(elsewhere)
    debug.save(path)
    assert not path.is_symlink() and path.read_text() == "how things stand"
    assert elsewhere.read_text() == "somebody's"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_it_ends_by_itself(tmp_path, monkeypatch) -> None:
    until = tmp_path / "run" / "until"
    assert debug.left(until) == 0
    debug.switch_on(5, until)
    assert 295 < debug.left(until) <= 300
    # The longest one is not taken for a wrong one.
    monkeypatch.setattr(debug, "now", lambda: 1000.6)
    debug.switch_on(debug.LONGEST_MINUTES, until)
    assert debug.left(until) > 3590
    monkeypatch.undo()
    debug.switch_on(5, until)
    assert stat.S_IMODE(until.stat().st_mode) == 0o644, "the guard has to read it"
    before = debug.now()
    monkeypatch.setattr(debug, "now", lambda: before + 301)
    assert debug.left(until) == 0
    monkeypatch.undo()
    for text in ("", "soon", f"{debug.now() + 4000}", "inf", "nan"):
        until.write_text(text)
        assert debug.left(until) == 0
    debug.switch_off(until)
    debug.switch_off(until)
    assert not until.exists()


def test_the_guard_says_more_while_it_is_wanted_and_not_without_end(
    tmp_path, monkeypatch, caplog
) -> None:
    until = tmp_path / "run" / "until"
    monkeypatch.setattr(guard, "MOST_DETAILS", 3)
    details = guard.Details(until)
    guard.log.addFilter(details)
    try:
        details.look()
        guard.log.debug("before")
        debug.switch_on(5, until)
        for _ in range(2):
            details.look()
        for number in range(5):
            guard.log.debug("number %d", number)
        guard.log.warning("something that matters")
        debug.switch_off(until)
        details.look()
        guard.log.debug("after")
    finally:
        guard.log.removeFilter(details)
        guard.log.setLevel(logging.NOTSET)
    said = [record.getMessage() for record in caplog.records]
    assert [one for one in said if one != "detailed messages are off"] == [
        "detailed messages are on",
        "number 0",
        "number 1",
        "no more detailed messages: that was the limit",
        "something that matters",
    ]


def test_the_guard_shows_only_lines_from_its_list() -> None:
    assert guard.Guard._shown(b"version\r\n") == r"'version\r\n'"
    assert guard.Guard._shown(b"join Smith secret\n") == "18 bytes"
    assert guard.Guard._shown(b"\xff\x00") == "2 bytes"
