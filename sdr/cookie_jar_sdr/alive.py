"""Whether the program in a container still answers, for Docker's health check.

A service that hangs has not ended, so nobody would notice it. With ``SDR_HEALTH=on`` it
listens at a socket that has a name and no file. Such a name belongs to the network of the
container, and nobody outside sees it. ``python -m cookie_jar_sdr.alive`` calls there, and
ends with 0 if the service answers. It loads nothing else of the platform, because Docker
runs it every minute in every container.
"""

from __future__ import annotations

import contextlib
import socket
import sys
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import asyncio
    from collections.abc import AsyncIterator

_NAME: Final = "\0cookie-jar-sdr-alive"
_ANSWER: Final = b"alive"
_PATIENCE_S: Final = 5


async def _answer(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(ConnectionError):
        writer.write(_ANSWER)
        await writer.drain()
    writer.close()


@contextlib.asynccontextmanager
async def answering() -> AsyncIterator[None]:
    """Answer as long as the loop of this program goes round."""
    import asyncio  # The one that asks does well without it.

    server = await asyncio.start_unix_server(_answer, _NAME)
    try:
        yield
    finally:
        server.close()


def ask() -> bool:
    with socket.socket(socket.AF_UNIX) as line:
        line.settimeout(_PATIENCE_S)
        try:
            line.connect(_NAME)
            return line.recv(len(_ANSWER)) == _ANSWER
        except OSError:
            return False


if __name__ == "__main__":
    sys.exit(0 if ask() else 1)
