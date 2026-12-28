#!/usr/bin/python3
"""The app's end of the serial connection, for the test of the image. Runs on the gateway.

Each line that arrives at ``APP/ask`` is a request: JSON goes out as it is, and
``{"tell": stream, "text": ...}`` as bytes for a device. What comes back is in ``APP/log``.
"""

import asyncio
import json
import os
import struct
from pathlib import Path

from aiohttp import WSMsgType, web

APP = Path("/run/app")
SOCKET = Path("/run/cookie-jar-uplink/serial.sock")


async def ask(socket: web.WebSocketResponse) -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    handle = os.open(APP / "ask", os.O_RDWR | os.O_NONBLOCK)
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(handle, "rb", 0)
    )
    while line := await reader.readline():
        request = json.loads(line)
        if "tell" in request:
            await socket.send_bytes(
                struct.pack(">II", request["tell"], 0) + request["text"].encode()
            )
        else:
            await socket.send_str(line.decode())


async def serve(request: web.Request) -> web.WebSocketResponse:
    socket = web.WebSocketResponse()
    await socket.prepare(request)
    asking = asyncio.create_task(ask(socket))
    with (APP / "log").open("a") as log:
        async for message in socket:
            if message.type is WSMsgType.BINARY:
                number, at = struct.unpack_from(">IQ", message.data)
                text = message.data[12:].decode("latin-1")
                print(json.dumps({"said": number, "at": at, "text": text}), file=log, flush=True)
            else:
                print(message.data, file=log, flush=True)
    asking.cancel()
    return socket


APP.mkdir(exist_ok=True)
(APP / "ask").unlink(missing_ok=True)
os.mkfifo(APP / "ask")
SOCKET.parent.mkdir(exist_ok=True)
SOCKET.unlink(missing_ok=True)
os.umask(0)
application = web.Application()
application.router.add_get("/node/serial", serve)
web.run_app(application, path=str(SOCKET), print=None)
