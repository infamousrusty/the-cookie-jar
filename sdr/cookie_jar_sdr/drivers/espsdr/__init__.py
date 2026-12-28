"""ESP32 boards with the ordinary ESP-SDR firmware, by USB or by a serial line.

A port does not say what is at its other end, and to ask can disturb it: another board may be
flashed there, or be at work for another program. So only ports that somebody has listed in
``SDR_SERIAL`` count as radios, and a search does not open them::

    /dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_12:34-if00; /dev/ttyUSB0

Whether the board has the firmware turns out when the radio is opened for the first time.
"""

from __future__ import annotations

import os
import re
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Final, NamedTuple

from ...contracts import FoundRadio, Transport, as_plain
from ..base import Driver, OpenRadio, RadioError
from .line import SerialLine
from .radio import EspRadio
from .words import Talk, know

NAME: Final = "espsdr"
_PORT: Final = re.compile(r"/dev/[A-Za-z0-9_.:/@+-]{1,200}\Z")
_SOCKET: Final = re.compile(r"\d+-\d+(\.\d+)*\Z")
#: The USB interface that the chips have themselves, and the one of the ESP32-S2.
_NATIVE, _NATIVE_S2 = "303a:1001", "303a:0002"
_LONGEST: Final = 80


def ports(text: str) -> tuple[str, ...]:
    """The ports in ``SDR_SERIAL``, or ``ValueError``."""
    found = tuple(dict.fromkeys(port.strip() for port in text.split(";") if port.strip()))
    for port in found:
        if not _PORT.match(port) or ".." in port:
            raise ValueError(f"SDR_SERIAL: not a port such as /dev/ttyUSB0: {port}")
    return found


def create(environment: Mapping[str, str]) -> Driver:
    listed = ports(environment.get("SDR_SERIAL", ""))
    return EspSdrDriver(listed, Path(environment.get("SDR_SYSFS_DIR", "/sys")))


class _Port(NamedTuple):
    """A listed port that is there now."""

    path: str
    #: The USB socket, or its own name where it has none.
    place: str
    product: str
    serial: str
    maker: str


class EspSdrDriver(Driver):
    """The listed ports."""

    name = NAME

    def __init__(self, listed: tuple[str, ...], sysfs: Path) -> None:
        self._listed = listed
        # Linux has a folder for each device by its numbers. The name of the port is of no use
        # here, because a container can have the port under another one.
        self._devices = sysfs / "dev" / "char"

    def find(self) -> list[FoundRadio]:
        there = self._there()
        known = {port.path for port in there}
        self.absent = tuple(path for path in self._listed if path not in known)
        return [
            FoundRadio(
                transport=Transport.USB
                if port.product in (_NATIVE, _NATIVE_S2)
                else Transport.SERIAL,
                product=port.product,
                serial=port.serial,
                place=port.place,
                drivers=(NAME,),
                model="ESP32 board with ESP-SDR",
            )
            for port in there
        ]

    def _there(self) -> list[_Port]:
        """Each port once, also if it is listed under two names."""
        found: dict[str, _Port] = {}
        for path in self._listed:
            try:
                device = os.path.realpath(path, strict=True)
                about = os.stat(device)
                if not stat.S_ISCHR(about.st_mode):
                    continue
            except OSError:
                continue
            if device not in found:
                found[device] = self._described(path, about.st_rdev)
        return list(found.values())

    def _described(self, path: str, numbers: int) -> _Port:
        """What Linux knows of the USB device that this port belongs to."""
        try:
            entry = self._devices / f"{os.major(numbers)}:{os.minor(numbers)}"
            folder = (entry / "device").resolve(strict=True)
        except OSError:
            folder = Path()
        for one in (folder, *folder.parents):
            if _SOCKET.match(one.name):
                product = f"{_word(one, 'idVendor')}:{_word(one, 'idProduct')}".lower()
                serial, maker = _word(one, "serial"), _word(one, "manufacturer")
                return _Port(path, one.name, product, serial, maker)
        return _Port(path, as_plain(os.path.basename(path), _LONGEST), "", "", "")

    def open(self, radio: FoundRadio, device_id: str) -> OpenRadio:
        for port in self._there():
            if (port.place, port.product, port.serial) == (
                radio.place,
                radio.product,
                radio.serial,
            ):
                break
        else:
            raise RadioError("radio_lost", "its port is not there, or not in SDR_SERIAL any more")
        line = SerialLine(port.path)
        try:
            _wake(line, port.product)
            talk = Talk(line)
            talk.find()
            return EspRadio(talk, know(talk), device_id)
        except BaseException:
            line.close()
            raise


def _wake(line: SerialLine, product: str) -> None:
    """Let the control lines go so that the program on the chip goes on."""
    if product == _NATIVE_S2:
        # Here the other order would lead into the boot loader. It starts again in any case.
        line.set_lines(dtr=False)
        line.set_lines(rts=False)
        time.sleep(0.2)
        return
    line.set_lines(rts=False)
    line.set_lines(dtr=False)


def _word(folder: Path, name: str) -> str:
    try:
        text = (folder / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return as_plain(text.strip(), _LONGEST)
