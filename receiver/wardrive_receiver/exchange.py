"""The form in which observations leave the receiver and can be read again.

Every column of a file is here once, with how it is read and with what becomes of it in a
file that is meant to be handed on. ``exports.py`` writes the files, ``parser.py`` tells them
from others, and ``database.py`` reads their records without having to guess what a source
means by a name.

A file says which version of this form it has. The version is that of the columns and of the
rules of the two profiles. Up to 1.0.0-alpha.13 files said nothing of the kind: they are read
like those of any other program.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from math import isfinite
from typing import Any

from . import json_text
from .classification import is_shipped
from .enrichment import MAX_SERVICES, service_key

FORMAT = "cookie-jar-observations"
VERSION = 2

SHARE_SAFE = "share_safe"
EVIDENCE = "evidence"
PROFILES = (SHARE_SAFE, EVIDENCE)

# The last columns of a table, by which it is known. They stand in every row, because a line
# above the names of the columns would be one more thing that a program has to know.
VERSION_COLUMN = "export_version"
PROFILE_COLUMN = "export_profile"
STAMP_COLUMNS = (VERSION_COLUMN, PROFILE_COLUMN)

REDACTED = "REDACTED"

# A row with the longest text in every column, all of it quotation marks and characters that
# JSON has to write out, takes less than half of it as a line of a table.
LONGEST_ROW = 256 * 1024


class Kind(Enum):
    """How a column is read. What is ``MADE`` here is looked up or worked out again."""

    TEXT = "text"
    ADDRESS = "address"
    LABEL = "label"
    TIME = "time"
    REAL = "real"
    WHOLE = "whole"
    MADE = "made"


class Shared(Enum):
    """What a share-safe file has in a column."""

    AS_IS = "as it is"
    HIDDEN = "the word REDACTED"
    LEFT_OUT = "nothing"
    ROUNDED = "a rounded value"
    KNOWN = "the services that have a name in the lookup lists"
    SHIPPED = "what a rule of this package says, and REDACTED for one of somebody's own"


@dataclass(frozen=True, slots=True)
class Column:
    kind: Kind
    shared: Shared = Shared.AS_IS
    length: int = 0  # of a text, in characters


def _text(length: int, shared: Shared = Shared.AS_IS) -> Column:
    return Column(Kind.TEXT, shared, length)


_MADE = Column(Kind.MADE)
_REAL = Column(Kind.REAL)
_WHOLE = Column(Kind.WHOLE)

# In the order of a table. A new column goes to the end.
COLUMNS: dict[str, Column] = {
    # They say in what order things were heard, and which of them on one drive.
    "id": Column(Kind.MADE, Shared.LEFT_OUT),
    "upload_id": Column(Kind.MADE, Shared.LEFT_OUT),
    "source_row": Column(Kind.MADE, Shared.LEFT_OUT),
    # An exact time says more about a place than a rounded position does.
    "timestamp": Column(Kind.TIME, Shared.ROUNDED),
    "technology": _MADE,
    "radio_type": Column(Kind.LABEL),
    "detection_category": Column(Kind.MADE, Shared.SHIPPED),
    "classification_confidence": _MADE,
    "classification_rule_id": Column(Kind.MADE, Shared.SHIPPED),
    "vendor_name": _MADE,
    # The first 24 to 36 bits of an address. The vendor's name says as much to a reader.
    "vendor_prefix": Column(Kind.MADE, Shared.HIDDEN),
    "vendor_registry": _MADE,
    "bluetooth_company_name": _MADE,
    # A service that a maker numbered can be one device's own, or have its address in it.
    "service_uuid_names": Column(Kind.MADE, Shared.KNOWN),
    "mac": Column(Kind.ADDRESS, Shared.HIDDEN),
    "ssid": _text(512, Shared.HIDDEN),  # often has a person's name
    "auth_mode": _text(200),
    "channel": _WHOLE,
    "frequency": _WHOLE,
    "rssi": _REAL,
    "latitude": Column(Kind.REAL, Shared.ROUNDED),
    "longitude": Column(Kind.REAL, Shared.ROUNDED),
    # On a slope it narrows a rounded position again.
    "altitude": Column(Kind.REAL, Shared.LEFT_OUT),
    "accuracy": _REAL,
    "mcc": _text(8),
    "mnc": _text(8),
    # What names one mobile mast or sector. Public lists turn these into the mast's
    # position, which would undo the rounding of the row's own. ``pci`` is reused every few
    # cells, but beside a rounded position it names one of them.
    "lac": _text(32, Shared.HIDDEN),
    "tac": _text(32, Shared.HIDDEN),
    "cell_id": _text(64, Shared.HIDDEN),
    "enodeb_id": _text(32, Shared.HIDDEN),
    "nci": _text(64, Shared.HIDDEN),
    "pci": Column(Kind.WHOLE, Shared.HIDDEN),
    "band": _text(32),
    "network_generation": _text(32),
    "rsrp": _REAL,
    "rsrq": _REAL,
    "sinr": _REAL,
    # What people set or wrote. Who leaves a network off the map says that it matters to them.
    "review_status": Column(Kind.MADE, Shared.LEFT_OUT),
    "note": Column(Kind.MADE, Shared.LEFT_OUT),
    "map_excluded": Column(Kind.MADE, Shared.LEFT_OUT),
    # From version 2 on.
    "classification_evidence": Column(Kind.MADE, Shared.SHIPPED),
    "address_type": _text(100),
    "address_flags": _MADE,
    "bluetooth_company_id": _text(8),
    # What a device or a network says of itself, byte for byte: a serial number, an address
    # or a name can be anywhere in it. A source can put all of that into the first of them.
    "manufacturer_id": _text(200, Shared.HIDDEN),
    "manufacturer_data": _text(4000, Shared.HIDDEN),
    "service_uuids": _text(2000, Shared.HIDDEN),
    "service_data": _text(4000, Shared.HIDDEN),
    "advertising_data": _text(8000, Shared.HIDDEN),
    "serial": _text(200, Shared.HIDDEN),
    "rcois": _text(2000, Shared.HIDDEN),
    "node_mac": Column(Kind.ADDRESS, Shared.HIDDEN),
    "source_collection": _text(80),
    "record_type": _text(100),
    "method": _text(100),
    "signature_code": _text(100),
    "signature_profile": _text(100),
    "sf_flags": _WHOLE,
    "spam_hint": _WHOLE,
}

# Of the index these stay behind. The record as the source had it is in the original file,
# which can be downloaded; and the number of a set of lookup lists says nothing elsewhere.
STAYS_BEHIND = frozenset({"raw_json", "lookup_set_id"})

# What the index holds as JSON text.
JSON_COLUMNS = frozenset({"service_uuid_names", "classification_evidence", "address_flags"})


def evidence(rows: Iterable[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    """The rows as they are in the index, less what this release would not have stored.

    Up to 1.0.0-alpha.11 a text that was no time was stored as one, all the bytes of a
    manufacturer as the number of a company, and services without end. The original file has
    them.
    """
    for row in rows:
        time, company = row.get("timestamp"), row.get("bluetooth_company_id")
        services = row.get("service_uuid_names")
        yield {
            **row,
            **({"timestamp": None} if time and not _moment(time) else {}),
            **({"bluetooth_company_id": None} if company and not _is_company(company) else {}),
            **({"service_uuid_names": _the_first_of(services)} if services else {}),
        }


def _is_company(value: Any) -> bool:
    return re.fullmatch(r"[0-9A-F]{4}", str(value)) is not None


def _the_first_of(services: Any) -> Any:
    """As many services as are stored of one record. A short text cannot have more."""
    if not isinstance(services, str) or len(services) < 2 * MAX_SERVICES:
        return services
    said = as_json(services)
    return json_text.write(said[:MAX_SERVICES]) if isinstance(said, list) else services


def share_safe(rows: Iterable[Mapping[str, Any]], decimals: int) -> list[dict[str, Any]]:
    """What may be handed on of each row: nothing that is not in ``COLUMNS`` with a rule.

    Addresses, names, the identities of mobile cells and all that a device says of itself
    are hidden, and so is what a rule of somebody's own says. Altitude and what people wrote
    or set are left out, positions keep ``decimals`` decimal places and times the hour. The
    rows are in the order of what they say then, which tells nothing more. This REDUCES but
    does not end the risk that somebody is recognised: also a track of rounded positions can
    point to a home, and an unusual movement to a person. It is not anonymisation under UK
    GDPR. A share-safe file is still personal data, unless whoever hands it on has found
    otherwise for their case.
    """
    if not 0 <= decimals <= 2:
        raise ValueError("invalid_coordinate_decimals")
    shared = [
        {
            name: _shared(column, row[name], decimals, _is_shipped(row))
            for name, column in COLUMNS.items()
            if name in row
        }
        for row in evidence(rows)
    ]
    shared.sort(key=lambda row: repr([*row.values()]))
    shared.sort(key=lambda row: row.get("timestamp") or "", reverse=True)
    return shared


def _is_shipped(row: Mapping[str, Any]) -> bool:
    return is_shipped(row.get("classification_rule_id"), row.get("detection_category"))


def _shared(column: Column, value: Any, decimals: int, by_shipped_rule: bool) -> Any:
    if column.shared is Shared.AS_IS or value in (None, ""):
        return value
    if column.shared is Shared.SHIPPED:
        return value if by_shipped_rule else REDACTED
    if column.shared is Shared.HIDDEN:
        return REDACTED
    if column.shared is Shared.LEFT_OUT:
        return None
    if column.shared is Shared.KNOWN:
        return _with_a_name(value)
    if column.kind is Kind.TIME:
        return _to_the_hour(value)
    return round(float(value), decimals) + 0.0  # which has no -0.0


def _moment(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _to_the_hour(value: Any) -> str | None:
    moment = _moment(value)
    if moment is None:
        return None
    return moment.replace(minute=0, second=0, microsecond=0).isoformat()


def _with_a_name(value: Any) -> str:
    """Earlier releases found a name for a text with other things around the number."""
    services = as_json(value)
    known = [
        service
        for service in (services if isinstance(services, list) else ())
        if isinstance(service, dict) and service.get("name") and service_key(service.get("uuid"))
    ]
    return json_text.write(known)


def as_json(value: Any) -> Any:
    """What a column of the index with JSON in it says, or None."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        return None


# -- the cells of a table ------------------------------------------------------------

# First characters that make a spreadsheet read a cell as a formula (OWASP "CSV injection"),
# with their full-width forms, which some spreadsheet input paths fold to the ASCII ones.
_FORMULA = "=+\\-@\t\r\n\uff1d\uff0b\uff0d\uff20"
# Where a cell begins, also for a spreadsheet that separates them by something else than a
# comma, and what it takes away there: quotation marks, spaces if it is told to, and a NUL.
# With them the apostrophes that somebody else put there, so that the one of this module can
# be told from those.
_BEGINNING, _TAKEN_AWAY = r"(^|[;\t\r\n])", "[\"'\\x00 ]*"
_TO_GUARD = re.compile(f"{_BEGINNING}(?={_TAKEN_AWAY}[{_FORMULA}])")
_GUARDED = re.compile(f"{_BEGINNING}'(?={_TAKEN_AWAY}[{_FORMULA}])")


def can_be_run(text: Any) -> bool:
    """Whether a spreadsheet can take a part of this text for a formula."""
    return isinstance(text, str) and _TO_GUARD.search(text) is not None


def guarded(value: Any) -> Any:
    """A cell that no spreadsheet runs: an apostrophe goes before what would be a formula."""
    return _TO_GUARD.sub(r"\1'", value) if isinstance(value, str) else value


def unguarded(value: Any) -> Any:
    """The cell as it was before ``guarded``."""
    return _GUARDED.sub(r"\1", value) if isinstance(value, str) else value


# -- reading -------------------------------------------------------------------------


_NEEDED = {name for name, column in COLUMNS.items() if column.kind is not Kind.MADE}
_MEASURED = {
    name: column
    for name, column in COLUMNS.items()
    if column.kind in (Kind.TIME, Kind.REAL, Kind.WHOLE)
}


def is_own_table(names: Iterable[str]) -> bool:
    """Whether the columns of a table say that this project wrote it."""
    return set(STAMP_COLUMNS) <= set(names)


def is_complete(names: Iterable[str]) -> bool:
    """Whether a table still has every column that says what was heard."""
    return set(names) >= _NEEDED


def is_as_written(record: Mapping[str, Any]) -> bool:
    """Whether every time and number of a record is still the one that was written.

    A spreadsheet writes them in the way of its own country when it saves a table: 54.512 can
    be 54512 then. And it takes the number of a company for its own: 00E0 becomes 0. To read
    nothing where something stands, or something else, would lose it without a word.
    """
    hidden = _hidden_in(record)
    for name, column in _MEASURED.items():
        value = record.get(name)
        if value in (None, ""):
            continue
        if value != hidden and not (_moment if column.kind is Kind.TIME else _is_number)(value):
            return False
    company = record.get("bluetooth_company_id")
    return (
        (not company or _is_company(company))
        and _is_within(record.get("latitude"), 90)
        and _is_within(record.get("longitude"), 180)
    )


def _is_within(degrees: Any, most: int) -> bool:
    return degrees in (None, "") or abs(float(degrees)) <= most


def _hidden_in(record: Mapping[str, Any]) -> str | None:
    """The word for something that is hidden. A network can be called that in any other file."""
    return REDACTED if record.get(PROFILE_COLUMN) == SHARE_SAFE else None


def _is_number(value: Any) -> bool:
    try:
        return not isinstance(value, bool) and isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def is_readable(version: Any) -> bool:
    """Whether this release knows what a file of that version says."""
    return not isinstance(version, bool) and str(version).strip() == str(VERSION)


def heard(record: Mapping[str, Any]) -> dict[str, Any]:
    """What a record says of what was heard, by column: None where that is nothing."""
    hidden = _hidden_in(record)
    said = {
        name: record.get(name) for name, column in COLUMNS.items() if column.kind is not Kind.MADE
    }
    return {
        name: None if value == hidden or not str(value).strip() else value
        for name, value in said.items()
    }
