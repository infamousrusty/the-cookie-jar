"""The dsp as a process: it keeps its connections."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Mapping
from typing import Final

import aiohttp

from ..link.media import MEDIA_DOWN, MEDIA_PATH, FrameWire
from ..link.nodes import DOWN, NODE_PATH, UP
from ..link.ways import Local, keep_connected
from ..link.wire import Wire
from ..runtime import ConfigError, Paths, work_until_stopped
from .listening import Listening
from .memory import keep_memory
from .relay import Relay

log = logging.getLogger(__name__)

AGENTS: Final = ("agent", "agent-net")


async def relay(paths: Paths, agents: tuple[str, ...]) -> None:
    """Connect everything, and go on until cancelled.

    On a machine that has joined another one, ``uplink`` stands where the controller is
    here, and nothing else is different.
    """
    clock = asyncio.get_running_loop().time
    listening = Listening(paths, clock)
    middle = Relay(agents, clock, listening)

    async def keep_agent(name: str) -> None:
        async with Local(paths.agent_socket(name)) as agent:
            await keep_connected(
                name, agent.connect, lambda s: middle.serve_agent(name, Wire(s, UP, name))
            )

    async def keep_controller() -> None:
        """One connection for what must arrive, and one for what may be left out."""
        who = "the controller"

        def orders(socket: aiohttp.ClientWebSocketResponse) -> Awaitable[None]:
            return middle.serve_controller(Wire(socket, DOWN, who))

        def spectra(socket: aiohttp.ClientWebSocketResponse) -> Awaitable[None]:
            return listening.serve(FrameWire(socket, MEDIA_DOWN, who))

        async with Local(paths.node_socket) as controller, asyncio.TaskGroup() as both:
            both.create_task(
                keep_connected(who, lambda: controller.connect(path=NODE_PATH), orders)
            )
            both.create_task(
                keep_connected(
                    f"{who} for spectra", lambda: controller.connect(path=MEDIA_PATH), spectra
                )
            )

    try:
        async with asyncio.TaskGroup() as tasks:
            for name in agents:
                tasks.create_task(keep_agent(name))
            tasks.create_task(keep_controller())
    finally:
        await listening.stop()


def _agents(environment: Mapping[str, str]) -> tuple[str, ...]:
    text = environment.get("SDR_AGENTS", "agent")
    agents = tuple(dict.fromkeys(name.strip() for name in text.split(",")))
    if not set(agents) <= set(AGENTS):
        raise ConfigError(f"SDR_AGENTS: choose from {', '.join(AGENTS)}")
    return agents


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    keep_memory()
    work = relay(Paths.read(environment), _agents(environment))
    log.info("ready")
    await work_until_stopped(work)
