"""RTL-SDR sticks that do not exist, under libraries that do.

The stand-in for libusb is in ``native/usb.c``. The libraries above it are the real
ones, built by ``sdr/native/build.sh`` into the folder that ``SDR_TEST_NATIVE`` names.
"""

from __future__ import annotations

import ctypes
import functools
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).parent
NAME = "NESDR SMArt v4"


@functools.cache
def native() -> Path:
    """Where the real libraries are. Without them there is nothing to test, and only
    outside of the checks of the repository that is no failure."""
    folder = Path(os.environ.get("SDR_TEST_NATIVE", "/nonexistent"))
    if (folder / "lib" / "librtlsdr.so.0").exists():
        return folder
    advice = "run sdr/native/build.sh FOLDER and set SDR_TEST_NATIVE=FOLDER"
    if os.environ.get("CI"):
        pytest.fail(advice)
    pytest.skip(advice)


@functools.cache
def stand_in() -> Path:
    """The compiled stand-in. It takes the place of libusb by having its name."""
    folder = Path(tempfile.mkdtemp(prefix="sdr-usb-"))
    subprocess.run(
        [
            *("gcc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC"),
            *("-I", str(native() / "include" / "libusb-1.0"), str(HERE / "native" / "usb.c")),
            *("-o", str(folder / "libusb-1.0.so.0"), "-Wl,-soname,libusb-1.0.so.0"),
            *("-lm", "-lpthread"),
        ],
        check=True,
    )
    return folder


@functools.cache
def other_module() -> Path:
    """The compiled SoapySDR module with a radio that is no stick."""
    module = Path(tempfile.mkdtemp(prefix="sdr-module-")) / "libotherSupport.so"
    subprocess.run(
        [
            *("g++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC"),
            *("-I", str(native() / "include"), str(HERE / "native" / "other.cpp")),
            *("-L", str(native() / "lib"), "-lSoapySDR", "-o", str(module)),
        ],
        check=True,
    )
    return module


class Sockets:
    """The USB sockets of a machine."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.library = stand_in() / "libusb-1.0.so.0"
        self._devices = folder / "sys" / "bus" / "usb" / "devices"
        self._devices.mkdir(parents=True)
        self._nodes = folder / "dev" / "bus" / "usb" / "001"
        self._nodes.mkdir(parents=True)
        self._address = 3
        self.environment = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(HERE.parent),
            "LD_LIBRARY_PATH": str(self.library.parent),
            "STAND_IN": str(folder),
            "SDR_NATIVE_DIR": str(native() / "lib"),
            "SDR_SYSFS_DIR": str(folder / "sys"),
            "SDR_DRIVERS": "rtlsdr",
        }
        # In this process: a library that is loaded already is taken by its name.
        ctypes.CDLL(str(self.library))

    def plug(self, place: str, *, serial: str = "00000001", **files: str) -> Path:
        """Put a stick into a socket."""
        self._address += 1
        node = self._nodes / f"{self._address:03}"
        node.touch()
        stick = self._devices / f".{place}"
        stick.mkdir()
        for name, text in {
            "idVendor": "0bda",
            "idProduct": "2838",
            "busnum": "1",
            "devnum": str(self._address),
            "manufacturer": "Nooelec",
            "product": NAME,
            "serial": serial,
            "signals": "100300000 -40",
            **files,
        }.items():
            (stick / name).write_text(f"{text}\n", encoding="utf-8")
        return stick.rename(self._devices / place)

    def pull(self, place: str) -> None:
        """Take it out. The folder goes at once, as it does in Linux."""
        shutil.rmtree((self._devices / place).rename(self._devices / f".{place}-gone"))

    def fault(self, place: str, word: str) -> None:
        """From now on this is wrong with it."""
        (self._devices / place / "fault").write_text(word, encoding="utf-8")

    def hold(self, place: str, driver: str) -> None:
        """This driver of the system has taken it, and does not let go."""
        part = self._devices / place / f"{place}:1.0"
        part.mkdir()
        (part / "driver").symlink_to(f"../../../../bus/usb/drivers/{driver}")
        self.fault(place, "stuck")
