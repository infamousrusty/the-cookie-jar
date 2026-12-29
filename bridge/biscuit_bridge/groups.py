"""Several devices that listen together: who listens for what, and keeping them at it.

Every board does one job at a time, because it has one radio for it or one program. Two
boards can do two jobs, and then neither has to take turns: one stays on Wi-Fi and the
other on Bluetooth, and nothing is missed while a turn is elsewhere. So what the operator
chose is shared out (``share``), and each device then runs its own part (``Group``). One
that fails or goes away does not hold up the others.

What a device can hear is its *menu*: for a Biscuit ``scans.SCANS``, for the other boards
``MENUS``. No attack is on any menu, and each scan passes the same checks as one that is
started by itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from .scans import SCANS, TOPICS, Scan, Topic, turns

# More would be a second look at the same air, and a page that nobody can read.
MAX_DEVICES = 16

ZIGBEE = "zigbee"
# What only other boards hear. Not in ``scans.TOPICS``, which the Biscuit's page shows.
BOARD_TOPICS: tuple[Topic, ...] = (
    Topic(
        ZIGBEE, "802.15.4", "Zigbee and Thread devices", "That they are there, not what they say"
    ),
)
ALL_TOPICS: tuple[Topic, ...] = (*TOPICS, *BOARD_TOPICS)
_ORDER = {topic.id: place for place, topic in enumerate(ALL_TOPICS)}

_NETWORKS = Scan("wifi.scan.ap", ("networks",))

# By adapter. ``key`` is the capability. Marauder is missing on purpose: its scans can be
# started, and what they find cannot be read yet. The mesh radios are missing because
# they listen all the time, with nothing to start.
MENUS: Mapping[str, tuple[Scan, ...]] = MappingProxyType(
    {
        "biscuit": SCANS,
        "ghostesp": (
            _NETWORKS,
            Scan("wifi.scan.sta", ("clients",)),
            Scan("ble.scan", ("bluetooth",)),
        ),
        "evil_m5": (_NETWORKS,),
        "sniffer802154": (Scan("ieee802154.scan", (ZIGBEE,)),),
        # Hears everything at once, so it never has to take turns.
        "listener": (
            _NETWORKS,
            Scan("ble.scan", ("bluetooth",)),
            Scan("ieee802154.scan", (ZIGBEE,)),
            Scan("wifi.ble.scan", ("networks", "bluetooth")),
            Scan("radio.scan.all", ("networks", "bluetooth", ZIGBEE)),
        ),
    }
)


@dataclass(frozen=True, slots=True)
class Plan:
    """What each device of a group runs, and what none of them can hear."""

    turns: Mapping[str, tuple[Scan, ...]]
    unheard: tuple[str, ...] = ()


def share(
    topics: Iterable[str], menus: Mapping[str, Sequence[Scan]], *, everyone: bool = False
) -> Plan:
    """Share ``topics`` out among the devices, by name with the menu of each.

    The device with the most turns gets as few as this can find, going through the topics
    from the one that the fewest can hear. That is not always the very best division; it
    is a good one, and the same one each time. A device that would be left with nothing
    listens for what the fewest others do, from where it stands.

    With ``everyone`` each device listens for all that it can: for boards in different
    places, where what one hears another may not.

    Raises ``ValueError`` for no topic, an unknown one, no device or too many.
    """
    wanted = frozenset(topics)
    if not wanted or not wanted <= _ORDER.keys():
        raise ValueError("unknown topic" if wanted else "no topic")
    if not 0 < len(menus) <= MAX_DEVICES:
        raise ValueError("no device" if not menus else "too many devices")
    hears = {
        device: wanted & {topic for scan in menu for topic in scan.hears}
        for device, menu in menus.items()
    }
    unheard = wanted - frozenset().union(*hears.values())
    parts: dict[str, frozenset[str]] = dict.fromkeys(menus, frozenset())
    if everyone:
        parts = hears
    else:
        able = {t: [d for d in menus if t in hears[d]] for t in wanted - unheard}
        for topic in sorted(able, key=lambda t: (len(able[t]), _ORDER[t])):
            parts = min(
                ({**parts, device: parts[device] | {topic}} for device in able[topic]),
                key=lambda p: _cost(p, menus),
            )
        listeners = dict.fromkeys(able, 1)
        for device in menus:
            if not parts[device] and hears[device]:
                topic = min(hears[device], key=lambda t: (listeners[t], _ORDER[t]))
                parts[device] = frozenset({topic})
                listeners[topic] += 1
    return Plan(
        turns={
            device: turns(part, menus[device]) if part else () for device, part in parts.items()
        },
        unheard=tuple(sorted(unheard, key=_ORDER.__getitem__)),
    )


def _cost(
    parts: Mapping[str, frozenset[str]], menus: Mapping[str, Sequence[Scan]]
) -> tuple[int, int]:
    """The longest round of any device, and then all turns together."""
    counts = [len(turns(part, menus[device])) for device, part in parts.items() if part]
    return max(counts), sum(counts)


class Player(Protocol):
    """One device of a group, whichever way it is reached."""

    async def play(self, scans: tuple[Scan, ...], seconds: float) -> None:
        """Start the scans, in turns of ``seconds`` when there are several, and go on.

        Returns when the first one is on its way. Raises when it cannot be.
        """

    async def stop(self) -> None:
        """End what ``play`` has begun. Not what somebody else has started since."""


@dataclass(frozen=True, slots=True)
class Refused:
    """A device that did not start, or did not stop."""

    device: str
    error: Exception


class Group:
    """Devices that were started together, until they are stopped together."""

    def __init__(self, players: Mapping[str, Player]) -> None:
        self._players = dict(players)
        self._playing: set[str] = set()

    @property
    def playing(self) -> frozenset[str]:
        return frozenset(self._playing)

    async def start(self, plan: Plan, seconds: float) -> tuple[Refused, ...]:
        """Start all at once. The answer names those that did not; the others go on."""
        parts = {device: scans for device, scans in plan.turns.items() if scans}
        # What has nothing to do this time still does what it was given last time.
        await self._stop(self._playing - parts.keys())
        # Before anything is sent: whoever may have been started has to be stopped.
        self._playing |= parts.keys()
        refused = await self._each(
            {device: self._players[device].play(scans, seconds) for device, scans in parts.items()}
        )
        # A command that failed on the way may have arrived.
        await self._stop({one.device for one in refused})
        return refused

    async def stop(self) -> tuple[Refused, ...]:
        """Stop all, also when one of them fails. Those can be stopped again."""
        return await self._stop(self._playing)

    async def _stop(self, devices: Iterable[str]) -> tuple[Refused, ...]:
        some = sorted(devices)
        refused = await self._each({device: self._players[device].stop() for device in some})
        self._playing -= set(some) - {one.device for one in refused}
        return refused

    @staticmethod
    async def _each(work: Mapping[str, Coroutine[object, object, None]]) -> tuple[Refused, ...]:
        results = await asyncio.gather(*work.values(), return_exceptions=True)
        failed = []
        for device, result in zip(work, results, strict=True):
            if isinstance(result, Exception):
                failed.append(Refused(device, result))
            elif isinstance(result, BaseException):
                raise result
        return tuple(failed)


__all__ = [
    "ALL_TOPICS",
    "BOARD_TOPICS",
    "MAX_DEVICES",
    "MENUS",
    "Group",
    "Plan",
    "Player",
    "Refused",
    "share",
]
