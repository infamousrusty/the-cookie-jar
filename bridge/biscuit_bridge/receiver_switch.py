"""Whether the upload receiver runs, why not, and which port of the host leads to it.

The receiver is another process, and one that is not there cannot say why. So whoever
stopped it leaves the reason in a file beside its socket (``addon/receiver.sh``,
``wardrive_receiver.service.cli``), and it is read here for the page "Upload nodes".

Switching it on takes two settings of this app: the option, and a port of the host. An app
may change its own and no other's. The Supervisor gives both to the app when it starts it,
so the app starts again after each change.
"""

from __future__ import annotations

import json
import logging
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .supervisor import OWN_OPTIONS_PATH, Access, ServiceUnavailable, ask

log = logging.getLogger("biscuit_bridge.receiver_switch")

OPTION = "receiver_enabled"
#: The receiver's port as the manifest calls it, and the port of the host it gets by default.
PORT = "8443/tcp"
USUAL_PORT = 8443
#: Those below it belong to services that everybody knows.
LOWEST_PORT = 1024
_INFO_PATH = "/addons/self/info"
_RESTART_PATH = "/addons/self/restart"
#: It comes with the text of the app's page.
_LONGEST_INFO = 1024 * 1024

_REASON = re.compile(r"[a-z_]{1,40}")
_LONGEST_REASON = 2000


def why_stopped(admin_socket: Path) -> dict[str, str]:
    """``code`` and ``text`` of the reason why there is no receiver; empty if none was left."""
    try:
        with (admin_socket.parent / "stopped").open(encoding="utf-8", errors="replace") as file:
            code, _, text = file.read(_LONGEST_REASON).partition("\n")
    except OSError:
        return {}
    if not _REASON.fullmatch(code):
        return {}
    return {"code": code, "text": "".join(c for c in text.strip() if c.isprintable())}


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


class ReceiverSwitch:
    """The two settings. Every method may take some seconds: none belongs in the event loop."""

    def __init__(
        self,
        access: Access,
        *,
        exchange: Callable[..., tuple[int, bytes]] = ask,
        answers: Callable[[int], bool] = _answers,
    ) -> None:
        self._access = access
        self._exchange = exchange
        self._answers = answers

    @property
    def is_there(self) -> bool:
        """False where there is no Supervisor, and so nothing to switch."""
        return bool(self._access.ways)

    def port(self) -> int | None:
        """The port of the host that leads to the receiver, if there is one."""
        port = _ports(self._about()).get(PORT)
        return port if isinstance(port, int) and not isinstance(port, bool) else None

    def turn_on(self, port: int = USUAL_PORT) -> None:
        """Settings for a receiver that can be reached. A port that somebody has chosen in
        Home Assistant stays. If the wanted one is taken the Supervisor would not start the
        app at all, so that is tried before. Raises :class:`PortTaken`."""
        about = self._about()
        ports = _ports(about)
        if ports.get(PORT) is None:
            if self._answers(port):
                raise PortTaken(port)
            ports[PORT] = port
        self._change(about, {OPTION: True}, ports)

    def turn_off(self) -> None:
        """What it has stays where it is. The host gets its port back."""
        about = self._about()
        self._change(about, {OPTION: False}, {**_ports(about), PORT: None})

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

    def _about(self) -> dict[str, Any]:
        status, raw = self._exchange(self._access, "GET", _INFO_PATH, 10.0, limit=_LONGEST_INFO)
        try:
            about = json.loads(raw)["data"] if status == 200 else None
        except (ValueError, TypeError, KeyError):
            about = None
        if not isinstance(about, dict) or not isinstance(about.get("options"), dict):
            raise ServiceUnavailable("unreachable", f"the app's settings cannot be read ({status})")
        return about

    def _change(
        self, about: dict[str, Any], options: dict[str, Any], ports: dict[str, Any]
    ) -> None:
        """The Supervisor takes the options as a whole, and the ports too."""
        body = {"options": {**about["options"], **options}, "network": ports}
        status, _ = self._exchange(self._access, "POST", OWN_OPTIONS_PATH, 10.0, body)
        if status != 200:
            raise ServiceUnavailable("refused", f"HTTP {status}")


def _ports(about: dict[str, Any]) -> dict[str, Any]:
    ports = about.get("network")
    return dict(ports) if isinstance(ports, dict) else {}
