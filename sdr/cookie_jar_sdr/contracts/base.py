"""How a record of the SDR platform is defined, checked, read and written.

A contract is one frozen class. msgspec checks a record against it, and the JSON
Schema in ``docs/sdr/schemas/`` is made from the same class, so the check and the
published schema cannot say different things.

The rules of ADR-0024 hold here too:

* every record carries its version in ``v``;
* within a version, fields are only added, and always with a default;
* a reader ignores a field it does not know, and refuses a newer ``v``, at any
  depth, so the server can be updated before the nodes. Only the public interface
  refuses unknown fields (``strict``), because there one is a mistake of the client;
* a time is UTC and is written with a ``Z``, so that texts sort as times do;
* a writer sends only what the schema declares;
* a set of values that will grow, such as drivers and decoders, is a
  :data:`Slug` and not an enumeration.

A class can be built in code without a check, because msgspec checks when it
decodes. So :func:`encode` reads back what it has written, and refuses a record
that would come back as another one or not at all.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
from collections.abc import Iterator
from typing import Annotated, Any, Final, Literal, NamedTuple, get_args

import msgspec
from msgspec import Meta

from .errors import ContractError

VERSION: Final[Literal[1]] = 1


def whole(expression: str) -> str:
    """A pattern for the whole of a text, in Python and in JSON Schema alike.

    ``$`` alone is not enough: in Python it also matches before a last line break.
    """
    return rf"^(?:{expression})$(?!\n)"


#: Everything a reader could take for something else on a screen or in a log:
#: control characters, line separators, marks that reverse text, and characters
#: that nobody can see.
_HIDDEN: Final = (
    r"\u0000-\u001f\u007f-\u009f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f"
    r"\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ud800-\udfff\ufeff\uffa0\ufff9-\ufffb"
)
PLAIN: Final = whole(f"[^{_HIDDEN}]*")


def as_plain(text: str, longest: int = 80, *, instead: str = "?") -> str:
    """The text as a record can hold it. For names from devices, servers and libraries."""
    return re.sub(f"[{_HIDDEN}]", instead, text)[:longest]


Name = Annotated[str, Meta(min_length=1, max_length=80, pattern=PLAIN)]
Label = Annotated[str, Meta(max_length=80, pattern=PLAIN)]
Text = Annotated[str, Meta(max_length=500, pattern=PLAIN)]
#: A machine word such as the name of a driver or of a decoder.
Slug = Annotated[str, Meta(pattern=whole(r"[a-z][a-z0-9]*(-[a-z0-9]+)*"), max_length=40)]
Code = Annotated[str, Meta(pattern=whole(r"[a-z_]{1,48}"))]
Sha256 = Annotated[str, Meta(pattern=whole(r"[0-9a-f]{64}"))]

#: Whole hertz. The bound is far above any tuner and keeps sums within 64 bits.
Hertz = Annotated[int, Meta(ge=0, le=300_000_000_000)]
Width = Annotated[int, Meta(ge=1, le=1_000_000_000)]
SampleRate = Annotated[int, Meta(ge=1, le=1_000_000_000)]
#: Decibels below full scale. Not dBm, and never to be compared with it.
Dbfs = Annotated[float, Meta(ge=-200, le=20)]
Decibels = Annotated[float, Meta(ge=-200, le=200)]
Seconds = Annotated[float, Meta(ge=0, le=31_536_000)]
Count = Annotated[int, Meta(ge=0, le=2**53 - 1)]
Share = Annotated[float, Meta(ge=0, le=1)]
#: The form in which a time is written, from 1970 on.
_UTC: Final = whole(
    r"(19[7-9][0-9]|[2-9][0-9]{3})-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z"
)
UtcTime = Annotated[dt.datetime, Meta(tz=True, extra_json_schema={"pattern": _UTC})]


class Part(msgspec.Struct, frozen=True, kw_only=True):
    """A piece of a record. It has no version of its own."""


class Private(Part, frozen=True, kw_only=True):
    """A piece that holds a password or a key, and never shows it in a log."""

    def __repr__(self) -> str:
        return f"{type(self).__name__}(...)"


class Contract(msgspec.Struct, frozen=True, kw_only=True):
    """A record that is stored or sent. It carries the version of its schema."""

    v: Literal[1] = VERSION


def now() -> dt.datetime:
    """The present time, in the only time zone that records use."""
    return dt.datetime.now(dt.UTC)


def _named(kind: Any) -> Iterator[type]:
    """The records and times that a field's type is made of."""
    if isinstance(kind, type) and issubclass(kind, msgspec.Struct | dt.datetime):
        yield kind
    for part in get_args(kind):
        yield from _named(part)


@functools.cache
def _inner(kind: type[msgspec.Struct]) -> tuple[tuple[str, type], ...]:
    """The fields of a record that hold a time or another record."""
    return tuple(
        (field.encode_name, part)
        for field in msgspec.structs.fields(kind)
        for part in _named(field.type)
    )


#: More than any record may hold in one list.
_LONGEST_LIST: Final = 10_000


class _Fault(NamedTuple):
    """What is wrong with the form of a record, and where in it."""

    code: str
    words: str
    place: str = ""


def _fault(kind: type[msgspec.Struct], data: Any) -> _Fault | None:
    """The rules that msgspec does not know: versions, and how a time is written."""
    if not isinstance(data, dict):
        return None
    if "v" in kind.__struct_fields__:
        version = data.get("v")
        if isinstance(version, int) and not isinstance(version, bool) and version > VERSION:
            return _Fault("newer_schema", f"version {version}")
        # Only an entry of a file, which a person can write by hand, may be without one.
        if version is None and issubclass(kind, Contract):
            return _Fault("bad_record", "no version")
    for name, part in _inner(kind):
        value = data.get(name)
        items = value if isinstance(value, list) else (value,)
        if len(items) > _LONGEST_LIST:
            # Before looking at each of them, which takes time.
            return _Fault("bad_record", "too long", f".{name}")
        for index, item in enumerate(items):
            found: _Fault | None = None
            if issubclass(part, msgspec.Struct):
                found = _fault(part, item)
            elif isinstance(item, str) and not re.match(_UTC, item):
                found = _Fault("bad_record", "Expected UTC")
            if found is not None:
                at = f".{name}[{index}]" if items is value else f".{name}"
                return found._replace(place=at + found.place)
    return None


#: msgspec repeats a wrong enum value, and that could hold anything, a second
#: " - at " included. So only what follows the last one is kept.
_PLACE: Final = re.compile(r".* - at (`[^`]*`(?: in `[^`]*`)?)", re.DOTALL)


def _place(exc: Exception) -> str:
    """Where a record broke which rule, without the value that broke it."""
    message = str(exc)
    if message.startswith("Invalid enum value"):
        place = _PLACE.fullmatch(message)
        message = "Invalid enum value" + (f" - at {place[1]}" if place else "")
    return message[:300]


def _unknown(data: Any, known: Any) -> str | None:
    """Where ``data`` has a field that the record made from it lacks. The name of the
    field itself is not said, because anything could stand there."""
    if isinstance(data, dict):
        for key, value in data.items():
            if key not in known:
                return ""
            if (place := _unknown(value, known[key])) is not None:
                return f".{key}{place}"
    elif isinstance(data, list):
        for index, (one, other) in enumerate(zip(data, known, strict=True)):
            if (place := _unknown(one, other)) is not None:
                return f"[{index}]{place}"
    return None


def from_mapping[C: msgspec.Struct](kind: type[C], data: Any, *, strict: bool = False) -> C:
    """Read a record from decoded JSON, or refuse it."""
    if fault := _fault(kind, data):
        raise ContractError(fault.code, _said(kind, fault.words, fault.place))
    try:
        record = msgspec.convert(data, kind)
    except msgspec.ValidationError as exc:
        raise ContractError("bad_record", f"{kind.__name__}: {_place(exc)}") from None
    if strict and (place := _unknown(data, msgspec.to_builtins(record))) is not None:
        raise ContractError("bad_record", _said(kind, "unknown field", place))
    return record


def _said(kind: type[msgspec.Struct], words: str, place: str) -> str:
    """A fault in the way in which msgspec says one."""
    return f"{kind.__name__}: {words}" + (f" - at `${place}`" if place else "")


def decode[C: msgspec.Struct](kind: type[C], raw: bytes | str, *, strict: bool = False) -> C:
    """Read a record from JSON text, or refuse it."""
    try:
        data = msgspec.json.decode(raw)
    except (msgspec.DecodeError, UnicodeDecodeError, RecursionError):
        raise ContractError("bad_record", f"{kind.__name__}: not JSON") from None
    return from_mapping(kind, data, strict=strict)


def encode(record: msgspec.Struct) -> bytes:
    """A record as JSON. One that nobody could read is refused, not written."""
    name = type(record).__name__
    try:
        raw = msgspec.json.encode(record)
    except (TypeError, ValueError, msgspec.EncodeError) as exc:
        # The kind of the fault only: its words can hold what was to be written.
        raise ContractError("bad_record", f"{name}: {type(exc).__name__}") from None
    if decode(type(record), raw) != record:
        # JSON has no form for "not a number", which becomes "no value".
        raise ContractError("bad_record", f"{name}: would be read as another record")
    return raw


def as_data(record: msgspec.Struct) -> Any:
    """A record as the plain lists and dictionaries that a reader would get."""
    return msgspec.json.decode(encode(record))


def checked[C: msgspec.Struct](record: C) -> C:
    """The same record, once it is certain that it can be written and read."""
    encode(record)
    return record
