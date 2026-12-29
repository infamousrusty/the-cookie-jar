"""Wi-Fi: networks that imitate, change or appear in floods.

Most senders give lists of networks, as a phone or an ESP32 finds them. From such a list
nobody can tell who sent a beacon, so an imitation is suspected and never shown. Only
``wifi.disconnects`` rests on frames, and only some boards take those down.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator

from ..map_layers import distance_m
from ..schema import DEVICE_KEY_SQL
from .model import (
    MAX_OBSERVATIONS,
    Found,
    Grade,
    Quality,
    Reason,
    Rule,
    Verdict,
    View,
    busiest,
    seconds,
    shown,
)

NO_SENDER = "Who sent it: a list of networks names an address, and addresses can be copied"

TWIN = Rule(
    id="wifi.open-twin",
    title="An open network has the name of a protected one",
    verdict=Verdict.SUSPICIOUS,
    severity=Grade.MEDIUM,
    impact=Grade.HIGH,
    sure=0.35,
    quality=Quality.SCAN,
    could_be=(
        "A guest network with the same name",
        "A network that changes over to encryption without a password (OWE)",
        "A new or reset access point that is still being set up",
    ),
    missing=(NO_SENDER, "Whether a device was led to it"),
)
CHANGED = Rule(
    id="wifi.protection-lost",
    title="A network that was protected is open now",
    verdict=Verdict.ANOMALOUS,
    severity=Grade.MEDIUM,
    impact=Grade.HIGH,
    sure=0.5,
    quality=Quality.SCAN,
    could_be=(
        "Its owner took the password away",
        "The access point was reset",
        "Somebody imitates it with its own address",
    ),
    missing=(NO_SENDER,),
)
NAMES = Rule(
    id="wifi.many-names",
    title="One access point answers to many names",
    verdict=Verdict.SUSPICIOUS,
    severity=Grade.HIGH,
    impact=Grade.HIGH,
    sure=0.45,
    quality=Quality.SCAN,
    could_be=(
        "A device that asks for the networks it knows, by name",
        "An access point whose owner renamed it several times",
        "A device for tests, by somebody who may do that",
    ),
    missing=("Whether it let anybody in", NO_SENDER),
)
FLOOD = Rule(
    id="wifi.flood",
    title="A flood of new networks with made-up addresses",
    verdict=Verdict.ANOMALOUS,
    severity=Grade.MEDIUM,
    impact=Grade.LOW,
    sure=0.6,
    quality=Quality.SCAN,
    could_be=(
        "Somebody plays with a small board nearby",
        "Many phones that share their connection, at an event",
    ),
    missing=("Which device sends them",),
)
DISCONNECTS = Rule(
    id="wifi.disconnects",
    title="Many frames that throw devices out of a network",
    verdict=Verdict.ANOMALOUS,
    severity=Grade.HIGH,
    impact=Grade.MEDIUM,
    sure=0.5,
    quality=Quality.FRAMES,
    could_be=(
        "An access point that moves its devices to another channel or to a neighbour",
        "An access point that is overloaded or restarts",
        "A test by somebody who may do that",
    ),
    missing=("Who sent them: such frames can carry the address of the network",),
)

#: So many names of one address, in one upload.
MANY_NAMES = 4
FLOOD_SECONDS, FLOOD_NETWORKS, FLOOD_SHARE = 60.0, 80, 0.8
FRAMES_SECONDS, MANY_FRAMES = 300.0, 30
#: Both networks have to be heard within this time, and not further apart than this many metres.
TWIN_SECONDS, TWIN_METRES = 600.0, 500.0
#: With more open ones than this, a name is that of a chain of shops or of a town.
COMMON_NAME = 3
MAX_CHECKED = 5000

_PROTECTED = re.compile(r"WPA|WEP|RSN|SAE|PSK|EAP|OWE|802\.1X|ENTERPRISE", re.IGNORECASE)
_OPEN = re.compile(r"\b(?:OPEN|NONE|ESS)\b", re.IGNORECASE)


def is_protected(auth: str | None) -> bool | None:
    """Whether a network asks for something, by the words of whoever listed it. Or no telling."""
    if not auth:
        return None
    if _PROTECTED.search(auth):
        return True
    return False if _OPEN.search(auth) else None


def is_made_up(key: str) -> bool:
    """Whether an address says of itself that no maker gave it."""
    return key[1:2] in tuple("2367abef")


_NAMED = f"""SELECT id,timestamp,ssid,auth_mode,vendor_prefix,rssi,mac,latitude,longitude,
    {DEVICE_KEY_SQL} AS key
    FROM observations WHERE upload_id=? AND technology='WIFI' AND mac IS NOT NULL
    AND ssid<>'' ORDER BY timestamp"""  # nosec B608 - a constant
_EARLIER = f"""SELECT auth_mode,timestamp FROM observations
    WHERE {DEVICE_KEY_SQL}=? AND technology='WIFI' AND timestamp<? AND auth_mode<>''
    ORDER BY timestamp DESC LIMIT 50"""  # nosec B608 - a constant
_NEW = """SELECT address_key,heard.first_heard FROM heard JOIN devices ON devices.id=device_id
    WHERE upload_id=? AND devices.technology='WIFI' AND devices.uploads=1"""
_THROWN_OUT = """SELECT id,timestamp,mac,
        CASE WHEN json_valid(raw_json) THEN json_extract(raw_json,'$.timesHeard') END AS n
    FROM observations WHERE upload_id=? AND detection_category='DISCONNECT_FRAMES'"""


class _Point:
    """An access point in one upload."""

    __slots__ = (
        *("address", "first", "ids", "is_open", "key", "last", "loudest", "maker", "names"),
        "place",
    )

    def __init__(self, key: str, address: str, maker: str | None, first: str) -> None:
        self.key, self.address, self.maker = key, address, maker
        self.first = self.last = first
        self.names: dict[str, None] = {}
        self.ids: list[int] = []
        self.is_open: bool | None = None
        self.loudest: float | None = None
        #: Where the sensor was when it heard this one best.
        self.place: tuple[float, float] | None = None


class Wifi:
    name = "wifi"
    title = "Wi-Fi"
    radios: tuple[str, ...] = ("WIFI",)
    needs = "A list of networks; for thrown out devices, a radio that takes down frames"
    rules: tuple[Rule, ...] = (TWIN, CHANGED, NAMES, FLOOD, DISCONNECTS)

    def look(self, view: View) -> Iterator[Found]:
        points: dict[tuple[str, str], _Point] = {}
        names: dict[str, _Point] = {}
        for row in view.rows(_NAMED, view.upload.id):
            when = str(row["timestamp"] or view.upload.received_at)
            made = (row["key"], row["mac"], row["vendor_prefix"], when)
            point = points.setdefault((row["ssid"], row["key"]), _Point(*made))
            all_of_it = names.setdefault(row["key"], _Point(*made))
            for one in (point, all_of_it):
                one.last = when
                one.names[row["ssid"]] = None
                if len(one.ids) < MAX_OBSERVATIONS:
                    one.ids.append(row["id"])
            if (state := is_protected(row["auth_mode"])) is not None:
                point.is_open = not state
            is_best = row["rssi"] is not None and (
                point.loudest is None or row["rssi"] > point.loudest
            )
            if is_best:
                point.loudest = row["rssi"]
            if row["latitude"] is not None and (is_best or point.place is None):
                point.place = row["latitude"], row["longitude"]
        yield from _twins(points)
        yield from _changed(view, points)
        yield from _many_names(names)
        yield from _flood(view)
        yield from _thrown_out(view)


def _twins(points: dict[tuple[str, str], _Point]) -> Iterator[Found]:
    by_name: dict[str, list[_Point]] = defaultdict(list)
    for (name, _), point in points.items():
        if point.is_open is not None:
            by_name[name].append(point)
    for name, those in by_name.items():
        shut = [point for point in those if not point.is_open]
        opened = [point for point in those if point.is_open]
        opened.sort(key=lambda point: point.loudest or -200.0, reverse=True)
        for point in opened[:COMMON_NAME]:
            near = [
                other
                for other in shut
                if _apart(point, other) <= TWIN_SECONDS and _is_near(point, other)
            ]
            if not near:
                continue
            reasons = []
            makers = {other.maker for other in near}
            if point.maker and None not in makers and point.maker not in makers:
                reasons.append(Reason("Its address is of another maker than the others", 0.2))
            elif is_made_up(point.key) and not any(is_made_up(one.key) for one in near):
                reasons.append(
                    Reason("Its address is made up and those of the others are not", 0.15)
                )
            loudest = max((one.loudest for one in near if one.loudest is not None), default=None)
            if point.loudest is not None and loudest is not None and point.loudest > loudest + 6:
                reasons.append(Reason("It is heard more strongly than the others", 0.1))
            if len(near) > 1:
                reasons.append(Reason(f"{len(near)} protected ones have this name", 0.05))
            if len(opened) > COMMON_NAME:
                reasons.append(
                    Reason(f"{len(opened)} open ones have this name, as those of a chain do", -0.2)
                )
            yield Found(
                rule=TWIN,
                technology="WIFI",
                subject=point.key,
                said=(
                    f"{point.address} offers “{shown(name)}” without a password, and "
                    f"{near[0].address} offers the same name with one."
                ),
                first=point.first,
                last=point.last,
                times=len(point.ids),
                reasons=tuple(reasons),
                facts={
                    "name": shown(name),
                    "open": point.address,
                    "protected": [one.address for one in near[:10]],
                },
                observations=(*point.ids[:10], *near[0].ids[:10]),
            )


def _is_near(one: _Point, other: _Point) -> bool:
    """Whether both can be heard at one place. Without positions nothing speaks against it."""
    return not one.place or not other.place or distance_m(one.place, other.place) <= TWIN_METRES


def _apart(one: _Point, other: _Point) -> float:
    """The seconds between the times in which the two were heard."""
    ends = [seconds(moment) for moment in (one.first, one.last, other.first, other.last)]
    if None in ends:
        return float("inf")
    one_first, one_last, first, last = (end or 0.0 for end in ends)
    return max(0.0, first - one_last, one_first - last)


def _changed(view: View, points: dict[tuple[str, str], _Point]) -> Iterator[Found]:
    opened = [(name, point) for (name, _), point in points.items() if point.is_open]
    for name, point in opened[:MAX_CHECKED]:
        before = [
            (is_protected(row["auth_mode"]), row["timestamp"])
            for row in view.rows(_EARLIER, point.key, point.first)
        ]
        known = [(state, when) for state, when in before if state is not None]
        if not known or not known[0][0]:
            continue
        in_a_row = next((at for at, (state, _) in enumerate(known) if not state), len(known))
        reasons = []
        if in_a_row >= 5:
            reasons.append(Reason(f"It was protected the last {in_a_row} times", 0.15))
        yield Found(
            rule=CHANGED,
            technology="WIFI",
            subject=point.key,
            said=(
                f"{point.address}, “{shown(name)}”, was protected until {known[0][1]} "
                "and is open now."
            ),
            first=point.first,
            last=point.last,
            times=len(point.ids),
            reasons=tuple(reasons),
            facts={"name": shown(name), "protected_until": known[0][1]},
            observations=tuple(point.ids),
        )


def _many_names(points: dict[str, _Point]) -> Iterator[Found]:
    for point in points.values():
        if len(point.names) < MANY_NAMES:
            continue
        more = len(point.names) - MANY_NAMES
        some = [shown(name) for name in list(point.names)[:10]]
        yield Found(
            rule=NAMES,
            technology="WIFI",
            subject=point.key,
            said=f"{point.address} was heard with {len(point.names)} names, such as “{some[0]}”.",
            first=point.first,
            last=point.last,
            times=len(point.names),
            reasons=(Reason(f"{more} names more than the rule asks for", min(0.4, more * 0.05)),)
            if more
            else (),
            facts={"names": some, "count": len(point.names)},
            observations=tuple(point.ids),
        )


def _flood(view: View) -> Iterator[Found]:
    new = [
        (at, (row["address_key"], row["first_heard"]))
        for row in view.rows(_NEW, view.upload.id)
        if (at := seconds(row["first_heard"])) is not None
    ]
    if len(new) < FLOOD_NETWORKS:
        return
    those, _ = busiest(new, FLOOD_SECONDS)
    made_up = sum(is_made_up(key) for key, _ in those)
    if len(those) < FLOOD_NETWORKS or made_up < FLOOD_SHARE * len(those):
        return
    more = len(those) >= 2 * FLOOD_NETWORKS
    yield Found(
        rule=FLOOD,
        technology="WIFI",
        # The flood is one thing, whatever addresses it makes up.
        subject=view.upload.source_id,
        said=(
            f"{len(those)} networks that were never heard before came within a minute, "
            f"{made_up} of them with a made-up address."
        ),
        first=those[0][1],
        last=those[-1][1],
        times=len(those),
        reasons=(Reason("It is twice as many as the rule asks for", 0.15),) if more else (),
        facts={"networks": len(those), "made_up": made_up},
    )


def _thrown_out(view: View) -> Iterator[Found]:
    networks: dict[str, list[tuple[float, tuple[int, str, int]]]] = defaultdict(list)
    for row in view.rows(_THROWN_OUT, view.upload.id):
        if (at := seconds(row["timestamp"])) is None:
            continue
        count = row["n"] if type(row["n"]) is int and row["n"] > 0 else 1
        networks[str(row["mac"] or "")].append((at, (row["id"], row["timestamp"], count)))
    for address, frames in networks.items():
        those, _ = busiest(frames, FRAMES_SECONDS)
        count = sum(n for _, _, n in those)
        if count < MANY_FRAMES:
            continue
        reasons = [Reason("More than 200 came within five minutes", 0.2)] if count > 200 else []
        yield Found(
            rule=DISCONNECTS,
            technology="WIFI",
            subject=address.lower() or view.upload.source_id,
            said=(
                f"{count} frames within five minutes told devices to leave "
                f"{address or 'a network whose address is not known'}."
            ),
            first=those[0][1],
            last=those[-1][1],
            times=count,
            reasons=tuple(reasons),
            facts={"frames": count},
            observations=tuple(number for number, _, _ in those[:MAX_OBSERVATIONS]),
        )
