"""Between the agents of a machine and the controller.

A machine can have two agents: the one with the devices and the one with the network.
To the controller they are one node. The relay remembers what counts now, so that
either side can go away and come back without the other noticing more than it must.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Final, NamedTuple

import msgspec

from .. import __version__
from ..contracts import ContractError, DriverReport, FoundRadio
from ..link.nodes import (
    MOST_DRIVERS,
    MOST_RADIOS,
    Done,
    Down,
    Grant,
    Hello,
    Inventory,
    Order,
    Refusal,
    Report,
    Up,
    Withdraw,
)
from ..link.wire import Wire
from .listening import Listening

log = logging.getLogger(__name__)

_HELLO_S: Final = 5.0


class _Agent:
    """One agent, connected or not."""

    def __init__(self) -> None:
        self.wire: Wire[Up] | None = None
        self.machine = ""
        self.radios: tuple[FoundRadio, ...] = ()
        self.drivers: tuple[DriverReport, ...] = ()

    def has(self, locator: str) -> bool:
        return any(radio.locator == locator for radio in self.radios)


class _Lease(NamedTuple):
    grant: Grant
    ends: float


class Relay:
    """Passes messages on, and repeats what was missed after a break."""

    def __init__(
        self, agents: tuple[str, ...], clock: Callable[[], float], listening: Listening
    ) -> None:
        self._agents = {name: _Agent() for name in agents}
        self._clock = clock
        self._listening = listening
        self._controller: Wire[Down] | None = None
        #: The highest term that any agent knows, and the one the controller was told.
        self._highest_term = self._told_term = 0
        #: For each radio the agent that has it, the lease, and how it was last.
        self._routes: dict[str, str] = {}
        self._leases: dict[str, _Lease] = {}
        self._reports: dict[str, Report] = {}

    # --- the controller ---

    async def serve_controller(self, wire: Wire[Down]) -> None:
        """Work with the controller until the connection ends."""
        self._controller = wire
        writer = asyncio.create_task(wire.write_until_over())
        try:
            self._told_term = self._highest_term
            machine = next((a.machine for a in self._agents.values() if a.machine), "")
            wire.send(Hello(software=__version__, machine=machine, highest_term=self._highest_term))
            self._tell_radios()
            for report in self._reports.values():
                wire.send(report)
            while (message := await wire.receive()) is not None:
                self._down(message)
        except ContractError as exc:
            log.warning("the controller cannot be understood: %s", exc)
        finally:
            wire.end()
            self._controller = None
            await writer

    def _tell_radios(self) -> None:
        if self._controller is None:
            return
        found: dict[str, FoundRadio] = {}
        drivers: dict[str, DriverReport] = {}
        for agent in self._agents.values():
            for radio in agent.radios:
                found.setdefault(radio.locator, radio)
            for driver in agent.drivers:
                # If two agents have it, a problem of one is what counts.
                if driver.name not in drivers or driver.problem is not None:
                    drivers[driver.name] = driver
        self._controller.send(
            Inventory(
                radios=tuple(found.values())[:MOST_RADIOS],
                drivers=tuple(drivers.values())[:MOST_DRIVERS],
            )
        )

    def _down(self, message: Down) -> None:
        """Pass on to the agent that has the radio."""
        if isinstance(message, Grant):
            self._highest_term = max(self._highest_term, message.term)
            self._told_term = max(self._told_term, message.term)
            self._route(message)
            self._leases[message.device_id] = _Lease(message, self._clock() + message.valid_s)
        elif isinstance(message, Withdraw):
            held = self._leases.get(message.device_id)
            over = (message.term, message.fence)
            if held is not None and (held.grant.term, held.grant.fence) <= over:
                del self._leases[message.device_id]
        name = self._routes.get(message.device_id)
        wire = None if name is None else self._agents[name].wire
        if wire is not None:
            wire.send(message)
        elif isinstance(message, Order) and self._controller is not None:
            self._controller.send(Done(order=message.order, problem=Refusal(code="radio_lost")))

    def _route(self, grant: Grant) -> None:
        """Find the agent. A radio that is away for a moment stays where it was."""
        for name, agent in self._agents.items():
            if agent.has(grant.locator):
                self._routes[grant.device_id] = name
                return

    # --- the agents ---

    async def serve_agent(self, name: str, wire: Wire[Up]) -> None:
        """Work with an agent until the connection ends."""
        agent = self._agents[name]
        writer = asyncio.create_task(wire.write_until_over())
        try:
            async with asyncio.timeout(_HELLO_S):
                hello = await wire.receive()
            if not isinstance(hello, Hello):
                raise ContractError("bad_record", "an agent begins with hello")
            agent.wire, agent.machine = wire, hello.machine
            self._highest_term = max(self._highest_term, hello.highest_term)
            if self._highest_term > self._told_term and self._controller is not None:
                # The controller hears of it at the beginning, and before anything else.
                self._controller.end()
            first = True
            while (message := await wire.receive()) is not None:
                if isinstance(message, Inventory):
                    agent.radios, agent.drivers = message.radios, message.drivers
                    if first:
                        self._repeat_leases(name)
                        first = False
                    self._tell_radios()
                else:
                    self._up(name, message)
        except TimeoutError:
            log.warning("%s does not say hello", name)
        except ContractError as exc:
            log.warning("%s cannot be understood: %s", name, exc)
        finally:
            wire.end()
            agent.wire, agent.radios, agent.drivers = None, (), ()
            self._listening.agent_gone(name)
            for device_id in [i for i, n in self._routes.items() if n == name]:
                self._reports.pop(device_id, None)
            self._tell_radios()
            await writer

    def _up(self, name: str, message: Up) -> None:
        if isinstance(message, Report):
            message = self._listening.heard(name, message)
            # After a new start of ours only this says where an open radio is.
            self._routes[message.device_id] = name
            if message.state.ended:
                self._reports.pop(message.device_id, None)
            else:
                # What a radio offers is told once. Whoever asks later wants it too.
                before = self._reports.get(message.device_id)
                if message.capabilities is None and before is not None:
                    self._reports[message.device_id] = msgspec.structs.replace(
                        message, capabilities=before.capabilities
                    )
                else:
                    self._reports[message.device_id] = message
        if self._controller is not None:
            self._controller.send(message)

    def _repeat_leases(self, name: str) -> None:
        """An agent that was away gets the leases that still hold."""
        wire = self._agents[name].wire
        for device_id, lease in list(self._leases.items()):
            left = lease.ends - self._clock()
            if left <= 0:
                del self._leases[device_id]
                continue
            self._route(lease.grant)
            if self._routes.get(device_id) == name and wire is not None:
                wire.send(msgspec.structs.replace(lease.grant, valid_s=left))
