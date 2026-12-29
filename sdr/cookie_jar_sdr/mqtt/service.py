"""The service: what comes from the controller goes to the broker, and nothing comes back.

``status`` below the prefix says whether the platform is there. If this service ends without
a word, the broker says so in its place.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine, Mapping
from typing import Any

import aiohttp

from ..interface.facts import FACTS, Fact
from ..link.facts import FACTS_PATH
from ..link.ways import Local, keep_connected
from ..link.wire import Wire
from ..runtime import Paths, work_until_stopped
from .broker import Broker
from .settings import Settings

log = logging.getLogger(__name__)


async def publish(paths: Paths, broker: Broker) -> None:
    """Follow the platform until this is cancelled."""

    async def work(socket: aiohttp.ClientWebSocketResponse) -> None:
        there = Wire[Fact](socket, FACTS, "the controller")
        writer = asyncio.create_task(there.write_until_over())
        broker.platform_is(there=True)
        try:
            while (fact := await there.receive()) is not None:
                broker.publish(fact)
        finally:
            broker.platform_is(there=False)
            there.end()
            await writer

    async with Local(paths.facts_socket) as controller:
        await keep_connected("the controller", lambda: controller.connect(path=FACTS_PATH), work)


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    paths = Paths.read(environment)
    broker = Broker(Settings.read(environment))
    # The library for the broker works in a thread of its own. Should that end, so does the
    # service, and it is started again.
    talking = asyncio.create_task(asyncio.to_thread(broker.run))
    log.info("ready")
    try:
        await work_until_stopped(_both(talking, publish(paths, broker)))
    finally:
        await asyncio.to_thread(broker.stop)
        await talking


async def _both(talking: asyncio.Task[None], following: Coroutine[Any, Any, None]) -> None:
    """Until one of them ends, and neither should."""
    passing_on = asyncio.create_task(following)
    try:
        done, _ = await asyncio.wait({talking, passing_on}, return_when=asyncio.FIRST_COMPLETED)
        for one in done:
            one.result()
        raise RuntimeError("the connection to the broker has ended for good")
    finally:
        passing_on.cancel()
        await asyncio.gather(passing_on, return_exceptions=True)
