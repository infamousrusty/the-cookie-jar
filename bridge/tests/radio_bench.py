"""What the tests of the radio's part of the app have in common: USB sticks as Linux shows
them, and a Supervisor that keeps the app's options."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from biscuit_bridge.radio_sticks import Sticks
from biscuit_bridge.supervisor import Access, ServiceUnavailable

REALTEK = {
    "idVendor": "0bda",
    "idProduct": "2838",
    "manufacturer": "Realtek",
    "product": "RTL2838UHIDIR",
    "serial": "00000001",
}


def plug(folder: Path, socket: str, number: int = 7, **words: str) -> str:
    """A device in a USB socket. Gives the path of its folder, which is what an option holds."""
    device = folder / socket
    device.mkdir(parents=True)
    for name, word in {**REALTEK, "busnum": "1", "devnum": str(number), **words}.items():
        (device / name).write_text(word + "\n", "utf-8")
    return str(device.resolve())


def unplug(folder: Path, socket: str) -> None:
    shutil.rmtree(folder / socket)


class Supervisor:
    """It keeps the options of the app, and counts how often the app asks to start again."""

    def __init__(self, **options: Any) -> None:
        self.options: dict[str, Any] = options
        self.ports: dict[str, int | None] = {"8443/tcp": None, "8444/tcp": None}
        self.restarts = 0
        self.asked: list[tuple[str, str]] = []
        #: What it answers in place of doing something: a status, or bytes for the options.
        self.instead: dict[tuple[str, str], Any] = {}

    def __call__(
        self, _access: Access, method: str, path: str, _timeout: float, body: Any = None, **_: Any
    ) -> tuple[int, bytes]:
        self.asked.append((method, path))
        instead = self.instead.get((method, path))
        if isinstance(instead, Exception):
            raise instead
        if isinstance(instead, bytes):
            return 200, instead
        if isinstance(instead, int):
            return instead, b"{}"
        if (method, path) == ("GET", "/addons/self/info"):
            # As the Supervisor does: the options as they were written, among much else.
            about = {"name": "The Cookie Jar", "long_description": "x" * 50_000}
            return 200, json.dumps(
                {"data": {**about, "options": self.options, "network": self.ports}}
            ).encode()
        if (method, path) == ("POST", "/addons/self/options"):
            assert {"options"} <= set(body) <= {"options", "network"}
            self.ports = body.get("network", self.ports)
            self.options = body["options"]
            return 200, b"{}"
        if (method, path) == ("POST", "/addons/self/restart"):
            self.restarts += 1
            return 200, b"{}"
        raise ServiceUnavailable("unreachable", "no such path")


def sticks(tmp_path: Path, supervisor: Supervisor, chosen: str = "", **more: Any) -> Sticks:
    """The app's choice, with the folder ``usb`` for the sockets."""
    folder = tmp_path / "usb"
    folder.mkdir(exist_ok=True)
    return Sticks(
        Access(),
        chosen,
        tmp_path / "radio-stick",
        folder=folder,
        root=str(folder.resolve()),
        exchange=supervisor,
        **more,
    )
