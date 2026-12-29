"""The dsp as a process: it keeps its connections."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Final

import aiohttp

from ..contracts import ContractError
from ..link.joining import NodeKey
from ..link.media import MEDIA_DOWN, MEDIA_PATH, FrameWire
from ..link.nodes import DOWN, NODE_PATH, UP
from ..link.ways import Connecting, Local, Remote, keep_connected
from ..link.wire import Wire
from ..runtime import ConfigError, Paths, work_until_stopped
from .listening import Listening
from .memory import keep_memory
from .relay import Relay

log = logging.getLogger(__name__)

AGENTS: Final = ("agent", "agent-net")


async def relay(paths: Paths, agents: tuple[str, ...], key: NodeKey | None) -> None:
    """Connect everything, and go on until cancelled."""
    clock = asyncio.get_running_loop().time
    listening = Listening(paths, clock)
    middle = Relay(agents, clock, listening)

    async def keep_agent(name: str) -> None:
        async with Local(paths.agent_socket(name)) as agent:
            await keep_connected(
                name, agent.connect, lambda s: middle.serve_agent(name, Wire(s, UP, name))
            )

    async def keep_both(who: str, connect: Callable[[str], Connecting]) -> None:
        """One connection for what must arrive, and one for what may be left out."""

        def orders(socket: aiohttp.ClientWebSocketResponse) -> Awaitable[None]:
            return middle.serve_controller(Wire(socket, DOWN, who))

        def spectra(socket: aiohttp.ClientWebSocketResponse) -> Awaitable[None]:
            return listening.serve(FrameWire(socket, MEDIA_DOWN, who))

        async with asyncio.TaskGroup() as both:
            both.create_task(keep_connected(who, lambda: connect(NODE_PATH), orders))
            both.create_task(
                keep_connected(f"{who} for spectra", lambda: connect(MEDIA_PATH), spectra)
            )

    async def keep_controller() -> None:
        if key is None:
            async with Local(paths.node_socket) as controller:
                await keep_both("the controller", lambda path: controller.connect(path=path))
        else:
            async with Remote(key.url, key.authority) as platform:
                await keep_both("the platform", lambda path: platform.connect(key.key, path=path))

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


def _key(environment: Mapping[str, str]) -> NodeKey | None:
    """What a remote machine got when it joined. Without it this is the machine of the
    platform itself."""
    text = environment.get("SDR_NODE_FILE")
    if not text:
        return None
    try:
        return NodeKey.load(Path(text))
    except FileNotFoundError:
        raise ConfigError(
            f"{text} is missing: this machine has not joined, see sdrctl join"
        ) from None
    except (OSError, ContractError) as exc:
        raise ConfigError(f"{text} cannot be read: {exc}") from None


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    keep_memory()
    work = relay(Paths.read(environment), _agents(environment), _key(environment))
    log.info("ready")
    await work_until_stopped(work)
