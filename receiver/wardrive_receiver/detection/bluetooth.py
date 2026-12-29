"""Bluetooth: trackers that come along, and floods of made-up devices.

An address that is made up changes every few minutes on most devices, so nothing here takes
two addresses for one device, however alike they are.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from ..categories import GROUP_OF, TRACKERS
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
)

ALONG = Rule(
    id="bluetooth.tracker-along",
    title="A tracker is heard at several places on your way",
    verdict=Verdict.SUSPICIOUS,
    severity=Grade.HIGH,
    impact=Grade.HIGH,
    sure=0.45,
    quality=Quality.SCAN,
    could_be=(
        "A tracker of your own, or of somebody who travels with you",
        "Somebody who goes the same way, as on a train",
    ),
    missing=(
        "Whose tracker it is",
        "What it did under other addresses: a tracker changes its address, often once a day",
    ),
)
FLOOD = Rule(
    id="bluetooth.flood",
    title="A flood of new Bluetooth devices that are all alike",
    verdict=Verdict.ANOMALOUS,
    severity=Grade.LOW,
    impact=Grade.LOW,
    sure=0.4,
    quality=Quality.SCAN,
    could_be=("Many people at one place, such as a station or an event",),
    missing=("Which device sends them",),
)

ALONG_HOURS = 24
ALONG_METRES, ALONG_SECONDS, ALONG_PLACES = 1000.0, 1200.0, 3
PLACE_METRES = 250.0
FLOOD_SECONDS, FLOOD_DEVICES, FLOOD_SHARE = 60.0, 150, 0.9
MAX_TRACKERS, MAX_PLACES = 2000, 5000
_METRES = 111_320.0  # of a degree of latitude

_KINDS = sorted(name for name, group in GROUP_OF.items() if group == TRACKERS)
_HERE = f"""SELECT {DEVICE_KEY_SQL} AS key,mac,technology,detection_category,max(timestamp) AS last
    FROM observations WHERE upload_id=? AND latitude IS NOT NULL AND mac IS NOT NULL
    AND technology IN ('BLE','BLUETOOTH')
    AND detection_category IN ({",".join("?" * len(_KINDS))})
    AND timestamp IS NOT NULL GROUP BY 1,technology LIMIT ?"""  # nosec B608
_WAY = f"""SELECT id,timestamp,latitude,longitude FROM observations
    WHERE {DEVICE_KEY_SQL}=? AND technology=? AND latitude IS NOT NULL
    AND timestamp BETWEEN ? AND ? ORDER BY timestamp LIMIT ?"""  # nosec B608
_NEW = """SELECT heard.first_heard,heard.vendor FROM heard JOIN devices ON devices.id=device_id
    WHERE upload_id=? AND devices.technology='BLE' AND devices.uploads=1 AND devices.lasting=0"""


class Bluetooth:
    name = "bluetooth"
    title = "Bluetooth"
    radios: tuple[str, ...] = ("BLE", "BLUETOOTH")
    needs = "Advertisements; for trackers that come along, also the position of the sensor"
    rules: tuple[Rule, ...] = (ALONG, FLOOD)

    def look(self, view: View) -> Iterator[Found]:
        yield from _along(view)
        yield from _flood(view)


def _along(view: View) -> Iterator[Found]:
    for tracker in list(view.rows(_HERE, view.upload.id, *_KINDS, MAX_TRACKERS)):
        last = tracker["last"]
        try:
            since = datetime.fromisoformat(last) - timedelta(hours=ALONG_HOURS)
        except (ValueError, OverflowError):
            continue  # The clock of the sensor was not set, or there are no years left.
        fixes = [
            (row["id"], row["timestamp"], row["latitude"], row["longitude"])
            for row in view.rows(
                _WAY,
                *(tracker["key"], tracker["technology"]),
                *(since.astimezone(UTC).isoformat(), last, MAX_PLACES),
            )
        ]
        begin, end = seconds(fixes[0][1]), seconds(fixes[-1][1])
        if begin is None or end is None or end - begin < ALONG_SECONDS:
            continue
        # A degree of longitude is shorter away from the equator.
        wide = _METRES * max(0.01, math.cos(math.radians(fixes[0][2])))
        north, east = [f[2] * _METRES for f in fixes], [f[3] * wide for f in fixes]
        far = math.hypot(max(north) - min(north), max(east) - min(east))
        places = {
            (round(y / PLACE_METRES), round(x / PLACE_METRES))
            for y, x in zip(north, east, strict=True)
        }
        if far < ALONG_METRES or len(places) < ALONG_PLACES:
            continue
        minutes = round((end - begin) / 60)
        reasons = []
        if far >= 5 * ALONG_METRES:
            reasons.append(Reason("The places are more than 5 km apart", 0.15))
        if minutes >= 60:
            reasons.append(Reason("It has gone on for more than an hour", 0.1))
        yield Found(
            rule=ALONG,
            technology=tracker["technology"],
            subject=tracker["key"],
            said=(
                f"{tracker['mac']} was heard at {len(places)} places up to "
                f"{far / 1000:.1f} km apart, over {minutes} minutes."
            ),
            first=fixes[0][1],
            last=fixes[-1][1],
            times=len(fixes),
            reasons=tuple(reasons),
            facts={
                "kind": tracker["detection_category"],
                "places": len(places),
                "metres": round(far),
                "minutes": minutes,
            },
            observations=tuple(_spread([fix[0] for fix in fixes], MAX_OBSERVATIONS)),
        )


def _spread(those: list[int], most: int) -> list[int]:
    """So many of them at the most, from the first to the last."""
    if len(those) <= most:
        return those
    return [those[round(at * (len(those) - 1) / (most - 1))] for at in range(most)]


def _flood(view: View) -> Iterator[Found]:
    new = [
        (at, (row["vendor"], row["first_heard"]))
        for row in view.rows(_NEW, view.upload.id)
        if (at := seconds(row["first_heard"])) is not None
    ]
    if len(new) < FLOOD_DEVICES:
        return
    those, _ = busiest(new, FLOOD_SECONDS)
    maker, alike = Counter(maker for maker, _ in those).most_common(1)[0]
    if len(those) < FLOOD_DEVICES or not maker or alike < FLOOD_SHARE * len(those):
        return
    more = len(those) >= 2 * FLOOD_DEVICES
    yield Found(
        rule=FLOOD,
        technology="BLE",
        subject=view.upload.source_id,
        said=(
            f"{len(those)} new Bluetooth devices came within a minute, and {alike} of them "
            f"give the same maker, {maker}."
        ),
        first=those[0][1],
        last=those[-1][1],
        times=len(those),
        reasons=(Reason("It is twice as many as the rule asks for", 0.2),) if more else (),
        facts={"devices": len(those), "alike": alike, "maker": maker},
    )
