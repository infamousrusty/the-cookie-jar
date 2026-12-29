"""What the names of a source's columns are taken to mean.

Exports name the same thing in many ways. The names that say who was heard, or where,
are here once: the index reads them, and a file in which nothing has one of them is not
taken for a recording.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from functools import lru_cache
from typing import Any

from .device_lines import COLLECTIONS, NoObservation, read_record

ADDRESS = (
    "MAC",
    "BSSID",
    "macAddress",
    "address",
    "deviceAddress",
    "bluetoothAddress",
    "btAddress",
)
NAME = (
    "SSID",
    "name",
    "localName",
    "deviceName",
    "advertisedName",
    "bluetoothName",
    "serviceName",
)
LATITUDE = ("CurrentLatitude", "Latitude", "lat", "gpsLatitude", "gps_lat", "latitudeDegrees")
LONGITUDE = (
    "CurrentLongitude",
    "Longitude",
    "lon",
    "lng",
    "gpsLongitude",
    "gps_lon",
    "longitudeDegrees",
)
TIME = ("FirstSeen", "LastSeen", "timestamp", "time", "observedAt", "createdAt", "date")
CELL_ID = ("CellID", "cell_id", "CID", "eci")
NR_CELL_ID = ("NCI", "nrCellIdentity")
AREA = ("LAC", "locationAreaCode")
TRACKING_AREA = ("TAC", "trackingAreaCode")
BASE_STATION = ("eNodeB", "enodebId", "eNBID")

_WHO_OR_WHERE = (
    *ADDRESS,
    *NAME,
    *LATITUDE,
    *LONGITUDE,
    *CELL_ID,
    *NR_CELL_ID,
    *AREA,
    *TRACKING_AREA,
    *BASE_STATION,
)

_LONGEST_NAME_KEPT = 64


@lru_cache(maxsize=1024)
def fold(name: str) -> str:
    """A column's name as names are compared: no case, no separators.

    Remembered, because the same names come again with every record.
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def fold_any(name: str) -> str:
    """The same for a name that an upload chose.

    One longer than any in this package is not remembered: what is stays small, whatever
    an upload holds.
    """
    return fold(name) if len(name) <= _LONGEST_NAME_KEPT else fold.__wrapped__(name)


class Fields:
    """What a source record says, by folded name. Of two names that are one, the later counts."""

    __slots__ = ("said",)

    def __init__(self, row: Mapping[str, Any]) -> None:
        self.said = {fold_any(name): value for name, value in row.items()}

    def pick(self, *aliases: str) -> Any:
        """What the first of these names says that says anything."""
        for alias in aliases:
            value = self.said.get(fold(alias))
            if value is not None and str(value).strip() != "":
                return value
        return None

    def each(self, *aliases: str) -> Iterator[Any]:
        """What those of these names say that say anything."""
        return (value for alias in aliases if (value := self.pick(alias)) is not None)


_FOLDED_WHO_OR_WHERE = frozenset(map(fold, _WHO_OR_WHERE))

# The parts of an event such as ``{"type": "DATA:AP", "data": ...}``.
_EVENT_TYPE = ("type", "frame", "eventType")
_EVENT_DATA = ("data", "fields", "payload")
_EVENT_PARTS = frozenset(map(fold, (*_EVENT_TYPE, *_EVENT_DATA)))


def names_who_or_where(names: Iterable[str]) -> bool:
    """Whether one of a table's columns holds an address, a name, a cell or a position."""
    return any(fold_any(name) in _FOLDED_WHO_OR_WHERE for name in names)


def read_event(fields: Fields) -> dict[str, Any] | None:
    """The record in a JSON event, if this is one and there is something in it.

    What stands beside the record belongs to it: a line of a Biscuit has no time and no
    position, so whoever made an event of one could only put them there.
    """
    frame = str(fields.pick(*_EVENT_TYPE) or "").strip().upper()
    if not frame.startswith("DATA:"):
        return None
    if fields.pick("MAC", "BSSID", "SSID", "Name") is not None:
        return None
    data = fields.pick(*_EVENT_DATA)
    if isinstance(data, dict):
        record = {
            "_record_type": frame,
            "_source_collection": COLLECTIONS.get(frame[5:], "unknown"),
            "type": frame,
            **data,
        }
    elif isinstance(data, str):
        try:
            record = {**read_record(frame[5:], data), "_event_wrapper": True}
        except NoObservation:
            return None
    else:
        return None
    known = {fold_any(name) for name in record} | _EVENT_PARTS
    beside = {name: value for name, value in fields.said.items() if name not in known}
    return {**beside, **record}


def says_who_or_where(record: Mapping[str, Any]) -> bool:
    """Whether a record, or the one in an event, has an address, a name, a cell or a position."""
    fields = Fields(record)
    if fields.pick(*_WHO_OR_WHERE) is None and (inner := read_event(fields)) is not None:
        fields = Fields(inner)
    return fields.pick(*_WHO_OR_WHERE) is not None
