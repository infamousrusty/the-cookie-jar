#!/usr/bin/python3
"""Pass serial devices on to The Cookie Jar, and decide here what they may be sent.

The guard connects to ``uplink``, which holds the way to the app. It never has a network
of its own. The messages are in docs/gateway/serial-messages.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import signal
import struct
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from socket import SHUT_RDWR
from typing import Any, Final

import aiohttp
from boards import ID, OWED, Board, now, offered, unlocked_for
from lines import may_send
from stream import ENDINGS, Mode, Refusal, Stream

log = logging.getLogger("guard")

UPLINK: Final = Path("/run/cookie-jar-uplink/serial.sock")
#: Until when somebody wants detailed messages (cookie-jar-debug).
DEBUG_UNTIL: Final = Path("/run/cookie-jar-debug/until")
LONGEST_DEBUG_S: Final = 3600
#: In one go. The journal is for everything else as well.
MOST_DETAILS: Final = 50_000
VERSION: Final = 1
#: In front of what a device said: its stream, and the number of the first byte.
SAID: Final = struct.Struct(">IQ")
#: In front of what a device is told: its stream, and the number of the request.
TOLD: Final = struct.Struct(">II")
LONGEST_MESSAGE: Final = 8192
#: The app is away: a scan may go on for this long, then the devices are let go.
AWAY_S: Final = 30.0
LOOK_EVERY_S: Final = 1.0
#: An app that does not answer this often is gone.
HEARTBEAT_S: Final = 10.0
TRY_AGAIN_S: Final = 5.0
MOST_STREAMS: Final = 16
#: The app does not read: what waits for it, and for how long.
PIECES_AHEAD: Final = 16
MOST_WAITING: Final = 256
SEND_TIMEOUT_S: Final = 5.0


class Garbled(Exception):
    """The other side does not speak this protocol. The connection ends."""


def _whole(message: dict[str, Any], name: str, most: int = 0xFFFFFFFF) -> int:
    value = message.get(name)
    if type(value) is not int or not 0 <= value <= most:
        raise Garbled(name)
    return value


class Details(logging.Filter):
    """Detailed messages, only while somebody wants them and never too many.

    They say what went to and fro and never what a device said: that can be the name of a
    network or a person. The app has a debug log of its own for the lines.
    """

    def __init__(self, until: Path = DEBUG_UNTIL) -> None:
        super().__init__()
        self._until = until
        self._left = 0

    def look(self) -> None:
        try:
            left = float(self._until.read_text(encoding="ascii")) - now()
        except (OSError, ValueError):
            left = 0
        wanted = 0 < left <= LONGEST_DEBUG_S
        if wanted != log.isEnabledFor(logging.DEBUG):
            self._left = MOST_DETAILS
            log.setLevel(logging.DEBUG if wanted else logging.INFO)
            log.info("detailed messages are %s", "on" if wanted else "off")

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno > logging.DEBUG:
            return True
        self._left -= 1
        if self._left == 0:
            record.msg, record.args = "no more detailed messages: that was the limit", ()
        return self._left >= 0


class Owed:
    """The devices that still have to be told to stop, on the disk.

    A device is written down before it is sent the first byte that was unlocked, and
    crossed out only after it has been told to stop. So neither a crash nor a restart
    nor a device that does not listen leaves an attack running unnoticed.
    """

    def __init__(self, folder: Path = OWED) -> None:
        self._folder = folder

    def __contains__(self, board: str) -> bool:
        return (self._folder / board).exists()

    def add(self, board: str) -> None:
        with (self._folder / board).open("a", encoding="ascii") as file:
            os.fsync(file.fileno())
        self._settle()

    def remove(self, board: str) -> None:
        (self._folder / board).unlink(missing_ok=True)
        self._settle()

    def _settle(self) -> None:
        handle = os.open(self._folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


class Connection:
    """The way to the app. Nobody ever waits for an app that does not read."""

    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        self.socket = socket
        self._waiting: asyncio.Queue[str | bytes] = asyncio.Queue()
        self._room = asyncio.Semaphore(PIECES_AHEAD)

    def say(self, **message: Any) -> None:
        if self._waiting.qsize() > MOST_WAITING:
            self.hang_up()
        else:
            self._waiting.put_nowait(json.dumps(message, separators=(",", ":")))

    async def pass_on(self, data: bytes) -> None:
        """In one row with the messages, so that "opened" is before it and "closed" after."""
        await self._room.acquire()
        self._waiting.put_nowait(data)

    async def send(self) -> None:
        try:
            while True:
                message = await self._waiting.get()
                async with asyncio.timeout(SEND_TIMEOUT_S):
                    if isinstance(message, str):
                        await self.socket.send_str(message)
                    else:
                        self._room.release()
                        await self.socket.send_bytes(message)
        except (ConnectionError, TimeoutError):
            self.hang_up()

    def hang_up(self) -> None:
        """At once. A polite end would wait for the other side."""
        if line := self.socket.get_extra_info("socket"):
            with contextlib.suppress(OSError):
                line.shutdown(SHUT_RDWR)


class Guard:
    def __init__(
        self,
        look: Callable[[], dict[str, Board]] = offered,
        unlocked: Callable[[str], float] = unlocked_for,
        owed: Owed | None = None,
        details: Details | None = None,
    ) -> None:
        self._look = look
        self._unlocked = unlocked
        self._owed = owed or Owed()
        self._details = details or Details()
        log.addFilter(self._details)
        self._streams: dict[int, Stream] = {}
        self._passing: dict[int, asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        #: Devices that a connection is being made to, so that nobody else tries.
        self._busy: set[str] = set()
        self._app: Connection | None = None
        self._told = ""

    async def run(self, uplink: Path = UPLINK) -> None:
        """Until it is cancelled. If one half fails, the other must not go on alone."""
        try:
            async with asyncio.TaskGroup() as both:
                both.create_task(self._watch())
                both.create_task(self._connect(uplink))
        finally:
            await asyncio.gather(
                *(self._let_go(stream, "gateway_stops") for stream in list(self._streams.values()))
            )
            await asyncio.gather(*self._endings())

    # The way to the app

    async def _connect(self, uplink: Path) -> None:
        waits = False
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(str(uplink))) as http:
            while True:
                try:
                    async with http.ws_connect(
                        "http://uplink/node/serial",
                        heartbeat=HEARTBEAT_S,
                        max_msg_size=LONGEST_MESSAGE,
                        compress=0,
                    ) as socket:
                        log.info("connected to the app")
                        waits = False
                        await self._serve(socket)
                    log.info("the connection to the app ended")
                except (aiohttp.ClientError, OSError, TimeoutError) as error:
                    # Once: a gateway that has not joined yet waits here for good.
                    if not waits:
                        log.info("no way to the app yet (%s)", type(error).__name__)
                    waits = True
                await asyncio.sleep(TRY_AGAIN_S)

    async def _serve(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        app = self._app = Connection(socket)
        self._told = ""
        sending = asyncio.create_task(app.send())
        try:
            self._tell_boards()
            async for message in socket:
                if message.type is aiohttp.WSMsgType.BINARY:
                    await self._told_a_device(message.data)
                elif message.type is aiohttp.WSMsgType.TEXT:
                    await self._asked(message.data)
        except Garbled as what:
            log.warning("a message that cannot be read (%s)", what)
        finally:
            self._app = None
            sending.cancel()
            app.hang_up()
            for number, passing in self._passing.items():
                passing.cancel()
                self._streams[number].left_at = asyncio.get_running_loop().time()
            self._passing.clear()

    def _say(self, **message: Any) -> None:
        if self._app:
            self._app.say(**message)

    # What the app asks for

    async def _asked(self, text: str) -> None:
        try:
            message = json.loads(text)
        except (ValueError, RecursionError) as error:
            raise Garbled("json") from error
        if not isinstance(message, dict):
            raise Garbled("json")
        request = _whole(message, "request")
        try:
            match message.get("type"):
                case "open":
                    await self._open(request, message)
                case "close":
                    stream = self._streams.get(_whole(message, "stream"))
                    if stream is None:
                        raise Refusal("not_there")
                    await self._let_go(stream, "closed")
                case other:
                    raise Garbled(f"type {str(other)[:20]!r}")
        except Refusal as why:
            log.debug("request %d is refused (%s)", request, why)
            self._say(type="refused", request=request, why=str(why))

    async def _open(self, request: int, message: dict[str, Any]) -> None:
        device, stops = message.get("device"), message.get("stops", [])
        if not isinstance(device, str) or not ID.fullmatch(device):
            raise Garbled("device")
        if not (
            isinstance(stops, list) and len(stops) <= 4 and all(isinstance(s, str) for s in stops)
        ):
            raise Garbled("stops")
        try:
            mode = Mode(str(message.get("mode")))
        except ValueError as error:
            raise Garbled("mode") from error
        if mode is Mode.FULL and not self._unlocked(device):
            raise Refusal("not_unlocked")

        if "stream" in message:
            stream = self._again(message, device, mode)
        else:
            stream = await self._new(device, mode, tuple(stops))
        stream.left_at = None
        how = "again" if "stream" in message else "anew"
        log.debug("request %d: board %s is stream %d, %s", request, device, stream.number, how)
        self._say(
            type="opened",
            request=request,
            stream=stream.number,
            mode=stream.mode.value,
            next=stream.seek(_whole(message, "next", 2**63) if "stream" in message else 0),
        )
        if self._app:
            passing = asyncio.create_task(self._pass_on(stream, self._app))
            self._passing[stream.number] = passing
            self._tasks.add(passing)
            passing.add_done_callback(self._tasks.discard)

    def _again(self, message: dict[str, Any], device: str, mode: Mode) -> Stream:
        """The stream from before the connection was lost."""
        number = _whole(message, "stream")
        stream = self._streams.get(number)
        if (
            stream is None
            or stream.board.id != device
            or stream.mode is not mode
            or number in self._passing
        ):
            raise Refusal("not_there")
        return stream

    async def _new(self, device: str, mode: Mode, stops: tuple[str, ...]) -> Stream:
        board = self._look().get(device)
        if board is None:
            raise Refusal("not_there")
        # One holder. What is left from a lost connection gives way to a new one.
        for old in [s for s in self._streams.values() if s.board.id == device]:
            if old.number in self._passing:
                raise Refusal("in_use")
            await self._let_go(old, "closed")
        if device in self._busy or (mode is not Mode.FULL and self._must_stop(device)):
            raise Refusal("stopping")
        if len(self._streams) >= MOST_STREAMS:
            raise Refusal("too_many")
        # Not counted: after a restart of the guard an old number must not fit by chance.
        number = secrets.randbits(32)
        stream = Stream(number, board, mode, stops)
        self._busy.add(device)
        try:
            if mode is Mode.FULL:
                self._owed.add(device)
            await stream.open()
            self._streams[number] = stream
        except OSError as error:
            raise Refusal("disk_full") from error
        finally:
            self._busy.discard(device)
        log.info("board %s: in use, mode %s", device, mode.value)
        return stream

    async def _told_a_device(self, message: bytes) -> None:
        if len(message) <= TOLD.size:
            raise Garbled("length")
        number, request = TOLD.unpack_from(message)
        stream = self._streams.get(number)
        try:
            if stream is None or number not in self._passing:
                raise Refusal("not_there")
            if stream.mode is Mode.FULL and not self._unlocked(stream.board.id):
                raise Refusal("not_unlocked")  # the watch lets go of it
            data = message[TOLD.size :]
            log.debug("request %d for stream %d: %s", request, number, self._shown(data))
            await stream.write(data)
        except Refusal as why:
            log.debug("request %d is refused (%s)", request, why)
            if str(why) == "not_on_the_list" and stream:
                # Not what it was: it can hold the name of a network or a person.
                log.warning("board %s: a line that is not on the list", stream.board.id)
            self._say(type="refused", request=request, why=str(why))
        else:
            self._say(type="written", request=request)

    @staticmethod
    def _shown(data: bytes) -> str:
        """The lines, if all are on the list, which has no room for a name."""
        return repr(data.decode("ascii")) if may_send(data) else f"{len(data)} bytes"

    # What the devices say

    async def _pass_on(self, stream: Stream, app: Connection) -> None:
        while True:
            stream.news.clear()
            while piece := stream.next_piece():
                at, data = piece
                log.debug("stream %d says %d bytes, from byte %d", stream.number, len(data), at)
                await app.pass_on(SAID.pack(stream.number, at) + data)
            if stream.ended:
                break
            await stream.news.wait()
        # From another task, because letting go cancels this one.
        self._passing.pop(stream.number, None)
        await self._let_go(stream, stream.ended)

    # Letting go

    async def _let_go(self, stream: Stream, why: str) -> None:
        if self._streams.pop(stream.number, None) is None:
            return
        if passing := self._passing.pop(stream.number, None):
            passing.cancel()
        await stream.close()
        log.info("board %s: let go (%s)", stream.board.id, why)
        self._say(type="closed", stream=stream.number, why=why)

    def _must_stop(self, device: str) -> bool:
        """Whether it was sent what somebody unlocked, and is not in use with that now.

        Not while it is trusted: that is a radio which does not understand our lines. It
        stays written down for the day when somebody takes the trust back.
        """
        return (
            device in self._owed
            and self._unlocked(device) < float("inf")
            and not any(
                s.board.id == device and s.mode is Mode.FULL for s in self._streams.values()
            )
        )

    async def _end_what_was_unlocked(self, board: Board) -> None:
        """Over a new connection: whatever still waits in the old one is then gone."""
        self._busy.add(board.id)
        stream = Stream(0, board, Mode.FULL)
        told = False
        try:
            await stream.open()
            told = await stream.last_words(ENDINGS)
        except Refusal:
            pass  # the watch tries again
        finally:
            await stream.close()
            self._busy.discard(board.id)
        if told:
            self._owed.remove(board.id)
            log.info("board %s: told to stop what was unlocked", board.id)

    def _endings(self) -> list[Coroutine[Any, Any, None]]:
        return [
            self._end_what_was_unlocked(board)
            for board in self._look().values()
            if board.id not in self._busy and self._must_stop(board.id)
        ]

    async def _watch(self) -> None:
        """What has to happen without the app, and whatever the app does."""
        async with asyncio.TaskGroup() as each:
            while True:
                self._details.look()
                await asyncio.sleep(LOOK_EVERY_S)
                now = asyncio.get_running_loop().time()
                for stream in list(self._streams.values()):
                    if stream.mode is Mode.FULL and not self._unlocked(stream.board.id):
                        each.create_task(self._let_go(stream, "unlock_over"))
                    elif stream.left_at is not None and now - stream.left_at > AWAY_S:
                        each.create_task(self._let_go(stream, "app_away"))
                for ending in self._endings():
                    each.create_task(ending)
                self._tell_boards()

    def _tell_boards(self) -> None:
        """The whole list, when it is not what the app was told last."""
        boards = [
            {
                "id": board.id,
                "vendor": board.vendor,
                "product": board.product,
                "name": board.name,
                "has_serial": board.has_serial,
                "unlocked": self._unlocked(board.id) > 0,
            }
            for board in self._look().values()
        ]
        told = json.dumps(boards)
        if self._app and told != self._told:
            self._say(type="devices", version=VERSION, devices=boards)
            self._told = told


async def _until_stopped() -> None:
    running = asyncio.create_task(Guard().run())
    # Without this the process would end at once, and leave every scan running.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, running.cancel)
    with contextlib.suppress(asyncio.CancelledError):
        await running


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    asyncio.run(_until_stopped())
    return 0


if __name__ == "__main__":
    sys.exit(main())
