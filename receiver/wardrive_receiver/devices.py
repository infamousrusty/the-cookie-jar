"""One record for each device, made of all that was heard of it.

The index has a row for each observation. Whoever listens all day has millions of them, and
asks about devices: which trackers, since when, how often. So each device has a record in
``devices``, brought up to date in the same transaction as the observations it comes from.

What one upload says of a device is a row of ``heard``. The record is all rows of its device
put together (:meth:`Heard.add`), so an upload can be taken out of it again: when that is
deleted, the device forgets what only that upload told.

An administrator can have devices remembered for longer than their observations. Then what an
upload said is added to a row of the device that belongs to no upload (:data:`PAST`) when its
time is up. That is a count and when it was heard, never where. It is not done for an address
that is made up anew every few minutes, since there would be no end of them and none is ever
heard again, nor for a network that asks to be left alone.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import astuple, dataclass, fields
from typing import Any

from .categories import BY_RADIO, GROUPS, group_of
from .map_layers import asks_not_to_be_mapped

#: Instead of an upload's id, for what was heard in uploads that are not there any more.
PAST = ""
#: More devices than this are not remembered beyond their uploads: the oldest go first.
MAX_REMEMBERED = 500_000
MAX_CATEGORIES = 20
# How many devices of an upload are in memory at a time.
_AT_ONCE = 20_000

_BLUETOOTH = frozenset({"BLE", "BLUETOOTH"})
# Whether a device is remembered: it asks not to be, there is no telling or no sense, or yes.
_NEVER, _NOT_LASTING, _LASTING = -1, 0, 1

_ABOUT = """
        received_at TEXT NOT NULL, first_heard TEXT NOT NULL, last_heard TEXT NOT NULL,
        times INTEGER NOT NULL, uploads INTEGER NOT NULL,
        rssi_times INTEGER NOT NULL, rssi_sum REAL NOT NULL, rssi_min REAL, rssi_max REAL,
        first_rssi REAL, last_rssi REAL, name TEXT, vendor TEXT, category TEXT NOT NULL,
        confidence REAL NOT NULL, rule TEXT, categories TEXT NOT NULL, lasting INTEGER NOT NULL"""
TABLES = {
    "devices": f"""(
        id INTEGER PRIMARY KEY, technology TEXT NOT NULL, address_key TEXT NOT NULL,
        address TEXT NOT NULL,{_ABOUT},
        UNIQUE(technology, address_key)
    )""",
    "heard": f"""(
        upload_id TEXT NOT NULL, device_id INTEGER NOT NULL,{_ABOUT},
        PRIMARY KEY(upload_id, device_id)
    ) WITHOUT ROWID""",
}
INDEXES = {
    # A page of the devices, the latest first, for each of its common filters.
    "idx_dev_last": "devices(last_heard)",
    "idx_dev_tech_last": "devices(technology,last_heard)",
    "idx_dev_category_last": "devices(category,last_heard)",
    # Whose devices there are, and those of one maker.
    "idx_dev_vendor": "devices(vendor,address_key)",
    # All that was heard of one device.
    "idx_heard_device": "heard(device_id)",
}


#: A number beyond this is no signal, and a sum of such numbers would be no number.
MOST_DBM = 1000.0


@dataclass(slots=True)
class Heard:
    """What is known of a device, from one observation up to all of them."""

    received_at: str
    first_heard: str
    last_heard: str
    times: int
    uploads: int
    rssi_times: int
    rssi_sum: float
    rssi_min: float | None
    rssi_max: float | None
    first_rssi: float | None
    last_rssi: float | None
    name: str | None
    vendor: str | None
    category: str
    confidence: float
    #: Which rule said the category (``classification.py``): it can say the model too.
    rule: str | None
    categories: str
    lasting: int

    def add(self, other: Heard) -> None:
        """Put the two together. It does not matter which of them is older."""
        if other.first_heard < self.first_heard:
            self.first_heard = other.first_heard
            self.first_rssi = _this_or(other.first_rssi, self.first_rssi)
        else:
            self.first_rssi = _this_or(self.first_rssi, other.first_rssi)
        if other.last_heard >= self.last_heard:
            self.last_heard = other.last_heard
            self.last_rssi = _this_or(other.last_rssi, self.last_rssi)
            self.name, self.vendor = other.name or self.name, other.vendor or self.vendor
        else:
            self.last_rssi = _this_or(self.last_rssi, other.last_rssi)
            self.name, self.vendor = self.name or other.name, self.vendor or other.vendor
        self.received_at = max(self.received_at, other.received_at)
        self.times += other.times
        self.uploads += other.uploads
        if other.rssi_times:
            self.rssi_times += other.rssi_times
            self.rssi_sum += other.rssi_sum
            self.rssi_min = _least(self.rssi_min, other.rssi_min)
            self.rssi_max = _most(self.rssi_max, other.rssi_max)
        if _rank(other) > _rank(self):
            self.category, self.confidence = other.category, other.confidence
            self.rule = other.rule
        if other.categories != self.categories:
            both = {*self.categories.split(","), *other.categories.split(",")}
            self.categories = ",".join(sorted(both)[:MAX_CATEGORIES])
        is_never = _NEVER in (self.lasting, other.lasting)
        self.lasting = _NEVER if is_never else max(self.lasting, other.lasting)


def _this_or(one: float | None, other: float | None) -> float | None:
    return other if one is None else one


def _least(one: float | None, other: float | None) -> float | None:
    return other if one is None else one if other is None else min(one, other)


def _most(one: float | None, other: float | None) -> float | None:
    return other if one is None else one if other is None else max(one, other)


def _rank(heard: Heard) -> tuple[bool, float, int, str]:
    """What a device is taken for: what somebody named it counts for more than its radio.

    Then the better reason does, and of two that are as good the kind that matters more.
    """
    return (
        heard.category not in BY_RADIO,
        heard.confidence,
        -_PLACE[group_of(heard.category)],
        heard.category,
    )


_PLACE = {group: place for place, group in enumerate(GROUPS)}
_FIELDS = tuple(field.name for field in fields(Heard))
_COLUMNS = ",".join(_FIELDS)
_SET = ",".join(f"{name}=?" for name in _FIELDS)
_MARKS = ",".join("?" * len(_FIELDS))
# All names and columns in these statements are constants of this module.
_FIND = f"SELECT id,{_COLUMNS} FROM devices WHERE technology=? AND address_key=?"  # nosec B608
_NEW = (
    f"INSERT INTO devices(technology,address_key,address,{_COLUMNS}) "  # nosec B608
    f"VALUES(?,?,?,{_MARKS})"
)
_CHANGE = f"UPDATE devices SET {_SET} WHERE id=?"  # nosec B608
_SAID = f"SELECT {_COLUMNS} FROM heard WHERE upload_id=? AND device_id=?"  # nosec B608
_SAY = f"INSERT OR REPLACE INTO heard(upload_id,device_id,{_COLUMNS}) VALUES(?,?,{_MARKS})"  # nosec B608
_ALL_OF_ONE = f"SELECT {_COLUMNS} FROM heard WHERE device_id=? ORDER BY last_heard"  # nosec B608

#: What :meth:`Devices.hear` is given of each observation, by the names of its columns.
OBSERVED = (
    "technology",
    "mac",
    "timestamp",
    "rssi",
    "ssid",
    "vendor_name",
    "vendor_prefix",
    "bluetooth_company_name",
    "detection_category",
    "classification_confidence",
    "classification_rule_id",
    "address_type",
)


def _is_lasting(technology: str, key: str, name: str | None, prefix: Any, address_type: Any) -> int:
    """Whether the address says for good which device it is."""
    if asks_not_to_be_mapped(name):
        return _NEVER
    if technology in _BLUETOOTH:
        kind = str(address_type or "").strip().lower()
        # Where nobody says so, one with the prefix of a maker is hardly made up.
        return _LASTING if (kind.startswith("public") if kind else prefix) else _NOT_LASTING
    if technology == "WIFI" and not name:
        # A phone that looks for networks makes itself one. So do some access points.
        return _NOT_LASTING if key[1:2] in tuple("2367abef") else _LASTING
    return _NOT_LASTING if technology == "UNKNOWN" else _LASTING


class Devices:
    """Takes in the observations of one upload, in the transaction that stores them."""

    def __init__(self, db: sqlite3.Connection, upload_id: str, received_at: str) -> None:
        self._db = db
        self._upload_id = upload_id
        self._received_at = received_at
        self._heard: dict[tuple[str, str], tuple[str, Heard]] = {}
        self._is_first = True

    def hear(self, key: str, observed: Sequence[Any]) -> None:
        """One observation: the key of its device, and the values of :data:`OBSERVED`."""
        if not key:
            return
        technology, address, when, rssi, name, vendor, prefix, company, *made = observed
        category, sure, rule, kind = made
        # Who made it, or else whose number it sends, which is most often the same.
        vendor = vendor or company
        technology = str(technology or "UNKNOWN").upper()
        category = str(category or "UNCLASSIFIED")
        when = str(when or self._received_at)
        name = str(name) if name else None
        is_heard = isinstance(rssi, (int, float)) and abs(rssi) <= MOST_DBM
        if not is_heard:
            rssi = None
        one = Heard(
            received_at=self._received_at,
            first_heard=when,
            last_heard=when,
            times=1,
            uploads=0,
            rssi_times=int(is_heard),
            rssi_sum=float(rssi) if is_heard else 0.0,
            rssi_min=rssi,
            rssi_max=rssi,
            first_rssi=rssi,
            last_rssi=rssi,
            name=name,
            vendor=str(vendor) if vendor else None,
            category=category,
            confidence=float(sure or 0),
            rule=str(rule) if rule else None,
            categories=category.replace(",", " "),
            lasting=_is_lasting(technology, key, name, prefix, kind),
        )
        if (known := self._heard.get((technology, key))) is not None:
            known[1].add(one)
            return
        if len(self._heard) >= _AT_ONCE:
            self.settle()
        self._heard[technology, key] = str(address).strip(), one

    def settle(self) -> None:
        """Write down what was heard since the last time."""
        for (technology, key), (address, heard) in self._heard.items():
            row = self._db.execute(_FIND, (technology, key)).fetchone()  # nosemgrep
            said = None
            if row is not None and not self._is_first:
                said = self._db.execute(_SAID, (self._upload_id, row[0])).fetchone()  # nosemgrep
            heard.uploads = int(said is None)
            device = _put(self._db, row, (technology, key, address), heard)
            if said is not None:
                before = Heard(*said)
                before.add(heard)
                heard = before
            self._db.execute(_SAY, (self._upload_id, device, *astuple(heard)))  # nosemgrep
            if heard.lasting == _NEVER and row is not None:
                # It did not ask before, and there may be something from then.
                query = "DELETE FROM heard WHERE upload_id='' AND device_id=?"
                if self._db.execute(query, (device,)).rowcount:
                    _count_again(self._db, device)
        self._heard.clear()
        self._is_first = False


def _put(
    db: sqlite3.Connection,
    row: Sequence[Any] | None,
    device: tuple[str, str, str],
    heard: Heard,
) -> int:
    """Add to the record of a device, or begin one. Return its number."""
    if row is None:
        return int(db.execute(_NEW, (*device, *astuple(heard))).lastrowid or 0)  # nosemgrep
    number, *known = row
    record = Heard(*known)
    record.add(heard)
    db.execute(_CHANGE, (*astuple(record), number))  # nosemgrep
    return int(number)


def _count_again(db: sqlite3.Connection, device: int) -> None:
    """Make the record of a device anew from what is left of it, or delete it."""
    record: Heard | None = None
    for row in db.execute(_ALL_OF_ONE, (device,)).fetchall():  # nosemgrep
        if record is None:
            record = Heard(*row)
        else:
            record.add(Heard(*row))
    if record is None:
        db.execute("DELETE FROM devices WHERE id=?", (device,))
    else:
        db.execute(_CHANGE, (*astuple(record), device))  # nosemgrep


def forget_upload(
    db: sqlite3.Connection, upload_id: str, some: int, *, is_remembered: bool = False
) -> bool:
    """Take what an upload said out of the records of ``some`` devices. Return whether all are done.

    With ``is_remembered`` its time is up, and nobody asked for it to be forgotten: then it
    goes to what is remembered of a device, if that is one that lasts.
    """
    rows = db.execute(  # nosemgrep
        f"SELECT device_id,{_COLUMNS} FROM heard WHERE upload_id=? LIMIT ?",  # nosec B608
        (upload_id, some),
    ).fetchall()
    for device, *said in rows:
        db.execute("DELETE FROM heard WHERE upload_id=? AND device_id=?", (upload_id, device))
        lasting = db.execute("SELECT lasting FROM devices WHERE id=?", (device,)).fetchone()
        if is_remembered and lasting is not None and lasting[0] == _LASTING:
            _remember(db, device, Heard(*said))
        else:
            _count_again(db, device)
    return len(rows) < some


def _remember(db: sqlite3.Connection, device: int, heard: Heard) -> None:
    before = db.execute(_SAID, (PAST, device)).fetchone()  # nosemgrep
    if before is not None:
        heard.add(Heard(*before))
    db.execute(_SAY, (PAST, device, *astuple(heard)))  # nosemgrep


def forget_past(
    db: sqlite3.Connection, before: str | None, some: int, most: int = MAX_REMEMBERED
) -> int:
    """Forget what was heard in uploads that are gone, if the last came ``before`` a time.

    ``None`` is all of it. Return for how many devices that was done, ``some`` at the most.
    """
    query = "SELECT device_id FROM heard WHERE upload_id='' "
    if before is None:
        rows = db.execute(f"{query} LIMIT ?", (some,)).fetchall()  # nosec B608 nosemgrep
    else:
        rows = db.execute(  # nosemgrep
            f"{query} AND received_at<? LIMIT ?",  # nosec B608
            (before, some),
        ).fetchall()
        if not rows:
            count = db.execute("SELECT count(*) FROM heard WHERE upload_id=''").fetchone()[0]
            rows = db.execute(  # nosemgrep
                f"{query} ORDER BY received_at LIMIT ?",  # nosec B608
                (min(some, max(0, count - most)),),
            ).fetchall()
    for (device,) in rows:
        db.execute("DELETE FROM heard WHERE upload_id='' AND device_id=?", (device,))
        _count_again(db, device)
    return len(rows)


def heard_in(source: sqlite3.Connection, upload_id: str = PAST) -> Iterator[tuple[Any, ...]]:
    """What an index has of an upload: the devices that last, and what it said of each."""
    names = ",".join(f"heard.{name}" for name in _FIELDS)
    yield from source.execute(  # nosemgrep
        f"SELECT technology,address_key,address,{names} FROM heard "  # nosec B608
        "JOIN devices ON devices.id=device_id WHERE upload_id=? AND devices.lasting>0",
        (upload_id,),
    )


def remember(db: sqlite3.Connection, rows: Iterable[tuple[Any, ...]]) -> None:
    """Add what :func:`heard_in` found to what this index remembers."""
    for technology, key, address, *said in rows:
        row = db.execute(_FIND, (technology, key)).fetchone()  # nosemgrep
        _remember(db, _put(db, row, (technology, key, address), Heard(*said)), Heard(*said))


def make_anew(db: sqlite3.Connection, key_of: Callable[[str], str]) -> None:
    """Make all records from the observations, and what is remembered with them."""
    past = list(heard_in(db))
    db.execute("DELETE FROM heard")
    db.execute("DELETE FROM devices")
    query = f"SELECT {','.join(OBSERVED)} FROM observations WHERE upload_id=? ORDER BY id"  # nosec B608
    for upload_id, received_at in db.execute(
        "SELECT upload_id,received_at FROM uploads ORDER BY received_at"
    ).fetchall():
        devices = Devices(db, upload_id, received_at)
        for row in db.execute(query, (upload_id,)):  # nosemgrep
            devices.hear(key_of(str(row[1] or "")), row)
        devices.settle()
    remember(db, past)
