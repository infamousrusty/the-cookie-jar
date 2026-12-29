"""Unix sockets that let in one service each."""

from __future__ import annotations

import logging
import os
import socket
import stat
import struct
from enum import IntEnum
from pathlib import Path
from typing import Final

from aiohttp import web

log = logging.getLogger(__name__)

_UCRED: Final = struct.Struct("3i")  # process, user, group
_BACKLOG: Final = 64


class Service(IntEnum):
    """The user id under which each service runs in its image."""

    #: The app of Home Assistant, where the platform lies inside of it.
    APP = 0
    WEB = 7100
    API = 7101
    CONTROLLER = 7102
    DSP = 7103
    AGENT = 7104
    AGENT_NET = 7105
    SCANNER = 7106
    GATE = 7107
    UPLINK = 7108
    #: Not a part of the platform: what decides on the gateway what a serial device is sent.
    GUARD = 7109
    # The decoders, each by the name of its kind.
    RTL433 = 7110
    ADSB = 7111
    AIS = 7112
    APRS = 7113
    ACARS = 7114
    LORA = 7115
    #: Not a decoder.
    MQTT = 7116


def decoder_user(kind: str) -> Service:
    """The user of the decoder of this kind."""
    service = Service.__members__.get(kind.upper())
    if service is None or not Service.RTL433 <= service <= Service.LORA:
        raise ValueError(f"no such decoder: {kind}")
    return service


def expected_uid(service: Service, *, listener: Service) -> int:
    """The user id that ``service`` has when it calls ``listener``.

    In the images each service has its own user. In a checkout they all run as
    whoever started them, and then that user is the only one let in. This is no
    switch to weaken: it follows from the user that the kernel says we are.
    """
    own = os.getuid()
    return int(service) if own == int(listener) else own


def caller_uid(connection: socket.socket) -> int:
    """The user of the process at the other end, from the kernel."""
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
    return int(_UCRED.unpack(raw)[1])


def connects_as(request: web.BaseRequest) -> int | None:
    """The user of the process that sent this request, or ``None`` if unknown."""
    connection = request.transport.get_extra_info("socket") if request.transport else None
    if connection is None or connection.family != socket.AF_UNIX:
        return None
    return caller_uid(connection)


class UnixListener:
    """A listening socket at a path, made so that nobody can slip in before."""

    def __init__(self, path: Path, *, mode: int = 0o660) -> None:
        self.path = path
        self._mode = mode

    def open(self) -> socket.socket:
        """Take the place of a socket that a stopped process left, and listen."""
        self._clear()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            # The mode of the process applies while the socket appears, so it is
            # never open to more users than in the end.
            before = os.umask(0o777 & ~self._mode)
            try:
                listener.bind(str(self.path))
            finally:
                os.umask(before)
            listener.listen(_BACKLOG)
            listener.setblocking(False)
        except OSError:
            listener.close()
            raise
        return listener

    def _clear(self) -> None:
        try:
            found = self.path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(found.st_mode):
            raise FileExistsError(f"{self.path} is not a socket")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(self.path))
            except (ConnectionRefusedError, FileNotFoundError):
                self.path.unlink(missing_ok=True)
                return
        raise FileExistsError(f"another process listens at {self.path}")
