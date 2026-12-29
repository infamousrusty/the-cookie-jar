"""A page of the console, as far as the stream is concerned."""

from __future__ import annotations

import asyncio
import contextlib

import msgspec
from bench import until

from cookie_jar_sdr.api.guard import COOKIE
from cookie_jar_sdr.contracts import decode_frame
from cookie_jar_sdr.interface import stream
from cookie_jar_sdr.link.nodes import read
from cookie_jar_sdr.link.ways import API as BASE


class Page:
    """Keeps everything that comes, and confirms each frame unless it is told not to."""

    def __init__(self, socket):
        self.socket = socket
        self.messages, self.frames = [], {}
        self.draws = True
        self._reader = asyncio.create_task(self._read())

    async def _read(self):
        async for message in self.socket:
            if isinstance(message.data, str):
                known = read(message.data, stream.TO_PAGE, strict=True)
                assert known is not None, message.data
                self.messages.append(known)
                continue
            frame = decode_frame(message.data)
            number = frame.stamp.subscription
            self.frames.setdefault(number, []).append(frame)
            if self.draws:
                await self.say(stream.Drawn(subscription=number, sequence=frame.stamp.sequence))

    async def say(self, message):
        await self.socket.send_str(msgspec.json.encode(message).decode())

    async def watch(self, device_id, subscription=1, **view):
        await self.say(
            stream.Watch(
                subscription=subscription, device_id=device_id, view=stream.SpectrumView(**view)
            )
        )

    async def listen(self, device_id, channel, subscription=1):
        await self.say(
            stream.Listen(subscription=subscription, device_id=device_id, channel=channel)
        )

    def got(self, kind):
        return [message for message in self.messages if isinstance(message, kind)]

    async def frame(self, subscription=1, wanted=lambda _: True, patience_s=10.0):
        """The first frame from now on that is like this."""
        seen = len(self.frames.get(subscription, ()))

        def there():
            fresh = self.frames.get(subscription, [])[seen:]
            return next((frame for frame in fresh if wanted(frame)), None)

        return await until(there, patience_s)

    async def told(self, kind, wanted=lambda _: True, patience_s=10.0):
        """The first message of this kind that is like this, also one from before."""
        return await until(lambda: next(filter(wanted, self.got(kind)), None), patience_s)

    async def ended(self, patience_s=5.0):
        """Why the platform has ended it."""
        async with asyncio.timeout(patience_s):
            await self._reader
        return self.messages[-1].code

    async def leave(self):
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)
        await self.socket.close()


@contextlib.asynccontextmanager
async def page(p, cookie=None, token=None, **headers):
    sent = {"Origin": p.address, **headers}
    if cookie:
        sent["Cookie"] = f"{COOKIE}={cookie}"
    if token:
        sent["Authorization"] = f"Bearer {token}"
    socket = await p.http.ws_connect(p.address + BASE + "/stream", headers=sent, max_msg_size=0)
    one = Page(socket)
    try:
        yield one
    finally:
        await one.leave()
