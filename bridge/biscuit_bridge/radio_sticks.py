"""The radio's stick: which ones are plugged in, and which one the Supervisor gives the app.

The app may open one USB device and no other: the one in its option ``radio_stick``. The
Supervisor opens that one to the container when it starts it. So choosing a stick means to
write the option, which an app may do for itself and for no other, and to start again.

A stick is chosen by its socket and not by its number on the bus, which is new each time
that it is plugged in (``/sys/devices/…/1-1.4`` and not ``/dev/bus/usb/001/007``). A
number that somebody has chosen in Home Assistant is written as its socket at the next start.

The Supervisor does not start an app at all if a device in its options is missing. While the
app runs, a stick can go and come back. If it stays away for a minute, or is gone when the app
stops, the option is taken back, and the choice is remembered here: the radio waits for its
stick, and nothing else does. The app has to start once more to open it again.

The gate for radios on other machines (ADR-0061) is another choice of the same kind: an option,
and a port of the host that the Supervisor gives the app when it starts it. If that port is
taken, the Supervisor does not start the app either, so whether it is free is tried before.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .supervisor import OWN_OPTIONS_PATH, Access, ServiceUnavailable, ask

log = logging.getLogger("biscuit_bridge.radio")

ENABLED_OPTION = "radio_enabled"
STICK_OPTION = "radio_stick"
MACHINES_OPTION = "radio_machines"
#: The port of the gate as the manifest calls it, and which one of the host it gets by default.
GATE_PORT = "8444/tcp"
USUAL_PORT = 8444
#: Those below it belong to services that everybody knows, and Home Assistant has 8123.
LOWEST_PORT = 1024
_INFO_PATH = "/addons/self/info"
_RESTART_PATH = "/addons/self/restart"
#: It comes with the text of the app's page.
_LONGEST_INFO = 1024 * 1024

DEVICES = Path("/sys/bus/usb/devices")
#: Where the folder of a device is, whatever leads to it.
_ROOT = "/sys/"
#: The devices themselves have such names. ``1-1.4:1.0`` is a part of one, ``usb1`` a bus.
_SOCKET = re.compile(r"\d{1,3}-\d{1,3}(\.\d{1,3}){0,6}\Z")
_NODE = re.compile(r"/dev/bus/usb/(\d{3})/(\d{3})\Z")
_LONGEST_WORD = 60
#: For so long a stick may be out before the app lets go of it. Somebody who puts it into the
#: socket again, or a hub that starts anew, needs less.
AWAY_S = 60.0

#: Sticks with the chip that the radio can use, as librtlsdr has them. A test compares this
#: with the platform's own list (sdr/cookie_jar_sdr/hardware/rtl2832u.py).
PRODUCTS = frozenset(
    f"{maker}:{product}"
    for maker, products in (
        ("0bda", "2832 2838"),
        ("0413", "6680 6f0f"),
        ("0458", "707f"),
        ("0ccd", "00a9 00b3 00b4 00b5 00b7 00b8 00b9 00c0 00c6 00d3 00d7 00e0"),
        ("1554", "5020"),
        ("15f4", "0131 0133"),
        ("185b", "0620 0650 0680"),
        ("1b80", "d393 d394 d395 d397 d398 d39d d3a4 d3a8 d3af d3b0"),
        ("1d19", "1101 1102 1103 1104"),
        ("1f4d", "a803 b803 c803 d286 d803"),
    )
    for product in products.split()
)


@dataclass(frozen=True)
class Stick:
    """One that is plugged in."""

    #: Its socket: ``1-1.4`` is the fourth one of a hub in the first one of bus 1.
    place: str
    #: The same as a path, which is what the option holds.
    path: str
    #: What is written in it. Anybody can write there, so it is shown as text only.
    name: str
    serial: str

    def view(self) -> dict[str, str]:
        return {"place": self.place, "name": self.name, "serial": self.serial}


def _word(folder: Path, name: str) -> str:
    try:
        text = (folder / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "".join(letter for letter in text.strip() if letter.isprintable())[:_LONGEST_WORD]


def plugged_in(folder: Path = DEVICES) -> list[Stick]:
    """The sticks that the radio could use, in the order of their sockets."""
    try:
        names = sorted(name for name in os.listdir(folder) if _SOCKET.match(name))
    except OSError:
        return []
    found = []
    for name in names:
        device = folder / name
        if f"{_word(device, 'idVendor')}:{_word(device, 'idProduct')}".lower() in PRODUCTS:
            about = " ".join(
                filter(None, (_word(device, "manufacturer"), _word(device, "product")))
            )
            found.append(
                Stick(name, str(device.resolve()), about or "RTL2832U", _word(device, "serial"))
            )
    return found


def place_of(option: str, folder: Path = DEVICES, root: str = _ROOT) -> str:
    """The socket that an option means, or nothing. It need not have a stick in it."""
    if (node := _NODE.match(option)) is not None:
        wanted = tuple(map(int, node.groups()))
        for stick in plugged_in(folder):
            numbers = (_word(folder / stick.place, name) for name in ("busnum", "devnum"))
            if tuple(int(number) for number in numbers if number.isdecimal()) == wanted:
                return stick.place
        return ""
    name = option.rpartition("/")[2]
    return name if option.startswith(root) and _SOCKET.match(name) else ""


class PortTaken(Exception):
    """Something else on this machine listens there."""


def _host(table: Path = Path("/proc/net/route")) -> str:
    """The machine that the container runs on, as seen from inside: the way out."""
    for line in table.read_text("ascii").splitlines()[1:]:
        fields = line.split()
        if fields[1] == "00000000":
            return socket.inet_ntoa(bytes.fromhex(fields[2])[::-1])
    raise OSError("there is no way out of this container")


def _answers(port: int) -> bool:
    """Whether something listens at this port of the machine."""
    try:
        with socket.create_connection((_host(), port), timeout=1.0):
            return True
    except OSError:
        return False


class Sticks:
    """The app's choice. Every method may take some seconds, and none belongs into the event
    loop. ``remembered`` is the file for a choice that waits for its stick."""

    def __init__(
        self,
        access: Access,
        chosen: str,
        remembered: Path,
        *,
        folder: Path = DEVICES,
        root: str = _ROOT,
        exchange: Callable[..., tuple[int, bytes]] = ask,
        clock: Callable[[], float] = time.monotonic,
        answers: Callable[[int], bool] = _answers,
    ) -> None:
        self._answers = answers
        self._access = access
        self._folder = folder
        self._root = root
        self._remembered = remembered
        self._exchange = exchange
        self._clock = clock
        #: What the option holds, as far as this app knows.
        self.option = chosen
        #: The socket whose stick the Supervisor has opened to this container.
        self.given = self._place_of(chosen)
        self._away_since: float | None = None

    @property
    def place(self) -> str:
        """The socket whose stick the radio uses, or waits for."""
        return self._place_of(self.option) or self._waiting()

    def plugged_in(self) -> list[Stick]:
        return plugged_in(self._folder)

    def _place_of(self, option: str) -> str:
        return place_of(option, self._folder, self._root)

    def view(self) -> dict[str, Any]:
        """What the interface shows. A stick that is ``place`` and not ``given`` can be used
        only after another start of the app."""
        sticks = [stick.view() for stick in self.plugged_in()]
        return {"sticks": sticks, "place": self.place, "given": self.given}

    def _waiting(self) -> str:
        try:
            name = self._remembered.read_text("utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""
        return name if _SOCKET.match(name) else ""

    def _found(self, place: str) -> Stick | None:
        return next((stick for stick in self.plugged_in() if stick.place == place), None)

    # --- what somebody wants ---

    def use(self, place: str) -> None:
        """Have the app start again with this stick. Raises ``LookupError`` if it is gone."""
        stick = self._found(place)
        if stick is None:
            raise LookupError(place)
        self._write({ENABLED_OPTION: True, STICK_OPTION: stick.path})
        self._forget()

    def stop_using(self) -> None:
        """Have the app start again without the radio."""
        self._write({ENABLED_OPTION: False}, without=STICK_OPTION)
        self._forget()

    def open_gate(self, port: int = USUAL_PORT) -> None:
        """Have the app start again with a port for radios on other machines. A port that
        somebody has chosen in Home Assistant stays. Raises :class:`PortTaken`."""
        about = self._about()
        ports = _ports(about)
        if ports.get(GATE_PORT) is None:
            if self._answers(port):
                raise PortTaken(port)
            ports[GATE_PORT] = port
        self._change({ENABLED_OPTION: True, MACHINES_OPTION: True}, about, ports=ports)

    def close_gate(self) -> None:
        """Have the app start again without it. The host gets its port back as well."""
        about = self._about()
        ports = {**_ports(about), GATE_PORT: None}
        self._change({MACHINES_OPTION: False}, about, ports=ports)

    def gate_port(self) -> int | None:
        """The port of the host that leads to the gate, if there is one."""
        port = _ports(self._about()).get(GATE_PORT)
        return port if isinstance(port, int) else None

    def restart(self) -> None:
        """Ask the Supervisor to start the app again. As a rule there is no answer to wait for:
        this process ends before it."""
        try:
            status, _ = self._exchange(self._access, "POST", _RESTART_PATH, 60.0)
        except ServiceUnavailable as err:
            log.info("asked for a restart of the app (%s)", err)
            return
        if status != 200:
            log.warning("the Supervisor did not start the app again (HTTP %s)", status)

    # --- at the start and at the end ---

    def begin(self) -> bool:
        """Put the option right when the app starts. True if the app has to start once more,
        because a stick that was waited for is there again."""
        try:
            if self.option:
                stick = self._found(self.given)
                if stick is not None and stick.path != self.option:
                    self._write({STICK_OPTION: stick.path})
                    log.info("the radio's stick is chosen by its socket now, %s", stick.place)
                self._forget()
                return False
            stick = self._found(self._waiting())
            if stick is None:
                return False
            self._write({STICK_OPTION: stick.path})
        except (OSError, ServiceUnavailable) as err:
            log.warning("the option for the radio's stick was not put right: %s", err)
            return False
        self._forget()
        log.info("the radio's stick is back in %s; the app starts again with it", stick.place)
        return True

    def look(self) -> None:
        """Now and then while the app runs. An app that is killed, or a machine without power,
        does not come to :meth:`end`."""
        if not self.option or self._found(self.given or self._place_of(self.option)) is not None:
            self._away_since = None
            return
        now = self._clock()
        if self._away_since is None:
            self._away_since = now
        elif now - self._away_since >= AWAY_S:
            # Again in a minute, if the Supervisor does not take it.
            self._away_since = None
            self.end()

    def end(self) -> None:
        """Take the option back if its stick is gone: with it the Supervisor would not start
        the app again. What counts is the option as it is now. Somebody may have chosen
        another stick since the app started, here or in Home Assistant."""
        try:
            present = self._read()
            option = str(present.get(STICK_OPTION) or "")
            place = self._place_of(option) or (self.given if option == self.option else "")
            self.option = option
            if not option or self._is_there(option, place):
                return
            if place:
                self._remembered.write_text(place + "\n", "utf-8")
            self._write({}, without=STICK_OPTION)
        except (OSError, ServiceUnavailable) as err:
            log.warning("whether the radio's stick is missing in the options is not known: %s", err)
            return
        self.given = ""
        log.info("the radio's stick is gone; the app can start without it")

    def _is_there(self, option: str, place: str) -> bool:
        # An option that names no socket is a node, which has a stick or does not exist.
        return self._found(place) is not None if place else Path(option).exists()

    # --- the Supervisor ---

    def _forget(self) -> None:
        self._remembered.unlink(missing_ok=True)

    def _about(self) -> dict[str, Any]:
        """What the Supervisor knows of this app, its options and its ports among it."""
        status, raw = self._exchange(self._access, "GET", _INFO_PATH, 10.0, limit=_LONGEST_INFO)
        about = _data(raw) if status == 200 else None
        if about is None:
            raise ServiceUnavailable("unreachable", f"the app's options cannot be read ({status})")
        return about

    def _read(self) -> dict[str, Any]:
        """All options of this app, as they are now."""
        options: dict[str, Any] = self._about()["options"]
        return options

    def _write(self, options: dict[str, Any], *, without: str = "") -> None:
        self._change(options, self._about(), without=without)

    def _change(
        self,
        options: dict[str, Any],
        about: dict[str, Any],
        *,
        without: str = "",
        ports: dict[str, Any] | None = None,
    ) -> None:
        """Change these options of this app and leave the others as they are. The Supervisor
        takes all of them or none, and the same goes for the ports."""
        wanted = {**about["options"], **options}
        wanted.pop(without, None)
        body: dict[str, Any] = {"options": wanted}
        if ports is not None:
            body["network"] = ports
        status, _ = self._exchange(self._access, "POST", OWN_OPTIONS_PATH, 10.0, body)
        if status != 200:
            raise ServiceUnavailable("refused", f"HTTP {status}")
        self.option = str(wanted.get(STICK_OPTION) or "")


def _data(raw: bytes) -> dict[str, Any] | None:
    """What is known of the app, or nothing if this is no answer. Its options are in there as
    somebody has written them."""
    try:
        about = json.loads(raw)["data"]
        options = about["options"]
    except (ValueError, TypeError, KeyError):
        return None
    return about if isinstance(options, dict) and options else None


def _ports(about: dict[str, Any]) -> dict[str, Any]:
    ports = about.get("network")
    return dict(ports) if isinstance(ports, dict) else {}
