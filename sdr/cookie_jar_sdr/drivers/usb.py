"""Which USB sticks there are, without opening any.

Linux describes every USB device in ``/sys/bus/usb/devices``, in a folder that is named
after the socket: ``1-1.4`` is the fourth socket of a hub in the first one of bus 1.
That name stays when a stick is pulled out and put back, so it is the place of a radio.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final, NamedTuple

from ..contracts import as_plain
from .base import RadioError
from .native import Function, declare

#: The devices themselves have such names. ``1-1.4:1.0`` is a part of one, ``usb1`` a bus.
_SOCKET: Final = re.compile(r"\d+-\d+(\.\d+)*\Z")
_LONGEST: Final = 80
#: A device as its node says it: the numbers that it has on the bus for now.
_NODE: Final = re.compile(r"/dev/bus/usb/(\d{3})/(\d{3})\Z")
#: Where the folder of a device is, whatever leads to it. Its last part is the socket.
_FOLDERS: Final = "/sys/"


def only_place(environment: Mapping[str, str]) -> str:
    """The setting for the one stick that this agent uses, or nothing if it uses them all.

    Linux shows every stick of the machine in every container, also where the container may
    open one of them only. Those it may not open would be found, and fail one after the other.

    The stick is named by its socket (``1-1.4``), by the folder that Linux has for it
    (``/sys/devices/…/1-1.4``), or by its node (``/dev/bus/usb/001/007``), which is what a
    container is told. ``ValueError`` if the setting is none of these.
    """
    wish = environment.get("SDR_USB_PLACE", "")
    if wish and not (_SOCKET.match(_named(wish)) or _NODE.match(wish)):
        raise ValueError(
            "SDR_USB_PLACE is a USB socket such as 1-1.4, its folder in /sys or a node in /dev"
        )
    return wish


def _named(wish: str) -> str:
    """The socket that a name or a folder means."""
    return wish.rpartition("/")[2] if wish.startswith(_FOLDERS) else wish


class Stick(NamedTuple):
    """One USB device."""

    place: str
    #: Its numbers on the bus. They are new each time it is plugged in.
    bus: int
    address: int
    #: Such as ``0bda:2838``.
    product: str
    #: What is written in it. Anybody can write there, so it is a hint and no proof.
    maker: str
    name: str
    serial: str


def _word(folder: Path, name: str) -> str:
    """One of the files, as something that a record can hold."""
    try:
        text = (folder / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return as_plain(text.strip(), _LONGEST)


class Usb:
    """The USB devices of this machine."""

    def __init__(self, environment: Mapping[str, str]) -> None:
        self._folder = Path(environment.get("SDR_SYSFS_DIR", "/sys")) / "bus" / "usb" / "devices"
        # Linux shows the sticks of the machine in every container, also in the one for
        # radios in the network, which could open none of them.
        self._reachable = environment.get("SDR_AGENT") != "agent-net"
        self._only = only_place(environment)

    def sticks(self, products: frozenset[str]) -> list[Stick]:
        """Those with one of these numbers, in the order of their places."""
        if not self._reachable:
            return []
        try:
            names = sorted(name for name in os.listdir(self._folder) if _SOCKET.match(name))
        except OSError:
            return []
        if self._only:
            names = [name for name in names if name == self._the_one(names)]
        found = []
        for name in names:
            folder = self._folder / name
            # Where every device is blocked until somebody admits it, as on a gateway, it is
            # no radio before that. Without such a guard this is always 1.
            if _word(folder, "authorized") == "0":
                continue
            product = f"{_word(folder, 'idVendor')}:{_word(folder, 'idProduct')}".lower()
            bus, address = _word(folder, "busnum"), _word(folder, "devnum")
            # One that is being pulled out has only a part of its files.
            if product in products and bus.isdecimal() and address.isdecimal():
                found.append(
                    Stick(
                        place=name,
                        bus=int(bus),
                        address=int(address),
                        product=product,
                        maker=_word(folder, "manufacturer"),
                        name=_word(folder, "product"),
                        serial=_word(folder, "serial"),
                    )
                )
        return found

    def _the_one(self, names: list[str]) -> str:
        """The socket of the one stick that may be used, or nothing if that stick is gone. The
        numbers of a node are new each time a stick is plugged in, so they are looked up now."""
        node = _NODE.match(self._only)
        if node is None:
            return _named(self._only)
        numbers = (str(int(node[1])), str(int(node[2])))
        for name in names:
            folder = self._folder / name
            if (_word(folder, "busnum"), _word(folder, "devnum")) == numbers:
                return name
        return ""

    def there(self, place: str) -> bool:
        """Whether something is still in this socket."""
        return bool(_SOCKET.match(place)) and (self._folder / place / "idVendor").exists()

    def driver(self, place: str) -> str:
        """The driver of the system that has the stick, or nothing."""
        try:
            link = os.readlink(self._folder / place / f"{place}:1.0" / "driver")
        except OSError:
            return ""
        return "" if os.path.basename(link) == "usbfs" else os.path.basename(link)

    def trouble(self, stick: Stick, detail: str) -> RadioError:
        """Why this stick did not open. The libraries above libusb say that it did not,
        or not even that. So it is tried once more, one step after the other."""
        opened, claimed = _try(stick)
        if opened == _NO_DEVICE or not self.there(stick.place):
            return RadioError("radio_lost")
        if opened == _ACCESS:
            return RadioError("no_permission", "the rule for USB sticks is missing on this machine")
        if driver := self.driver(stick.place):
            return RadioError("held_by_system", f"the driver {driver} has it")
        if claimed == _BUSY:
            return RadioError("radio_busy")
        return RadioError("radio_failed", detail)


_Pointer = ctypes.c_void_p
_Devices = ctypes.POINTER(_Pointer)
_FUNCTIONS: Final[tuple[Function, ...]] = (
    ("libusb_init", ctypes.c_int, (ctypes.POINTER(_Pointer),)),
    ("libusb_exit", None, (_Pointer,)),
    ("libusb_get_device_list", ctypes.c_ssize_t, (_Pointer, ctypes.POINTER(_Devices))),
    ("libusb_free_device_list", None, (_Devices, ctypes.c_int)),
    ("libusb_get_bus_number", ctypes.c_uint8, (_Pointer,)),
    ("libusb_get_device_address", ctypes.c_uint8, (_Pointer,)),
    ("libusb_open", ctypes.c_int, (_Pointer, ctypes.POINTER(_Pointer))),
    ("libusb_close", None, (_Pointer,)),
    ("libusb_claim_interface", ctypes.c_int, (_Pointer, ctypes.c_int)),
)
#: What libusb answers.
_ACCESS, _NO_DEVICE, _BUSY = -3, -4, -6


@contextlib.contextmanager
def _listed() -> Iterator[tuple[Any, list[tuple[tuple[int, int], Any]]]]:
    """libusb, and bus, address and pointer of its devices in its own order.

    Must be used after a library that uses libusb was loaded, and uses the same one.
    """
    usb = ctypes.CDLL("libusb-1.0.so.0")
    declare(usb, "libusb", _FUNCTIONS)
    context, devices = _Pointer(), _Devices()
    if usb.libusb_init(ctypes.byref(context)) != 0:
        yield usb, []
        return
    try:
        count = usb.libusb_get_device_list(context, ctypes.byref(devices))
        try:
            yield (
                usb,
                [
                    (
                        (
                            usb.libusb_get_bus_number(devices[i]),
                            usb.libusb_get_device_address(devices[i]),
                        ),
                        devices[i],
                    )
                    for i in range(count)
                ],
            )
        finally:
            if count >= 0:
                usb.libusb_free_device_list(devices, 1)
    finally:
        usb.libusb_exit(context)


def in_order_of_libusb(sticks: list[Stick]) -> list[Stick]:
    """The same sticks in the order in which libusb lists them now.

    librtlsdr knows a stick only by its number in that list.
    """
    known = {(stick.bus, stick.address): stick for stick in sticks}
    with _listed() as (_, devices):
        return [known[number] for number, _ in devices if number in known]


def _try(stick: Stick) -> tuple[int, int]:
    """What libusb answers when it opens this stick, and then when it claims it."""
    with _listed() as (usb, devices):
        for number, device in devices:
            if number == (stick.bus, stick.address):
                handle = _Pointer()
                if result := usb.libusb_open(device, ctypes.byref(handle)):
                    return result, 0
                try:
                    return 0, usb.libusb_claim_interface(handle, 0)
                finally:
                    usb.libusb_close(handle)
    return _NO_DEVICE, 0


def open_here() -> set[tuple[int, int]]:
    """Bus and address of every USB device that this process has open."""
    found = set()
    for name in os.listdir("/proc/self/fd"):
        try:
            path = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if match := re.search(r"/bus/usb/(\d{3})/(\d{3})\Z", path):
            found.add((int(match[1]), int(match[2])))
    return found
