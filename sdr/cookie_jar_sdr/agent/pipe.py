"""What the agent and its child processes say to each other: one record in a line."""

from __future__ import annotations

from typing import Annotated, Any, Final

import msgspec
from msgspec import Meta

from ..contracts import (
    ContractError,
    DeviceCapabilities,
    DriverReport,
    FoundRadio,
    Part,
    ReceiverConfiguration,
    encode,
    from_mapping,
)
from ..contracts.base import Code, Count, Label, Slug
from ..contracts.devices import DeviceId
from ..contracts.sessions import Run
from ..link.nodes import MOST_RADIOS

#: No line is longer. The longest holds 64 radios.
LONGEST_LINE: Final = 256 * 1024


class Open(Part, frozen=True, kw_only=True, tag_field="type", tag="open"):
    """The first word to a child that shall open a radio."""

    device_id: DeviceId
    driver: Slug
    radio: FoundRadio
    run: Run
    wanted: ReceiverConfiguration


class Configure(Part, frozen=True, kw_only=True, tag_field="type", tag="configure"):
    """New settings for the open radio."""

    wanted: ReceiverConfiguration


class Close(Part, frozen=True, kw_only=True, tag_field="type", tag="close"):
    """Close the radio and end."""


class Opened(Part, frozen=True, kw_only=True, tag_field="type", tag="opened"):
    """The radio delivers."""

    configuration: ReceiverConfiguration
    capabilities: DeviceCapabilities


class Configured(Part, frozen=True, kw_only=True, tag_field="type", tag="configured"):
    """The settings that are in force now, and why they are not those wanted."""

    configuration: ReceiverConfiguration
    problem: Code | None = None
    detail: Label = ""


class Status(Part, frozen=True, kw_only=True, tag_field="type", tag="status"):
    """Once a second. The counts are those since this child opened the radio."""

    #: When they were counted, by a clock that is the same for all programs of this machine and
    #: is never set. A report can wait before it is read.
    counted_ms: Count = 0
    samples: Count = 0
    dropped: Count = 0
    missing: Count = 0
    locked: bool | None = None
    overload: bool = False


class Failed(Part, frozen=True, kw_only=True, tag_field="type", tag="failed"):
    """The last word of a child whose radio is gone or did not open."""

    code: Code
    detail: Label = ""
    #: If it got as far as asking the radio. After a refusal somebody needs to know
    #: which settings would have been right.
    capabilities: DeviceCapabilities | None = None


class Found(Part, frozen=True, kw_only=True, tag_field="type", tag="found"):
    """Every radio that one driver sees now, and how the driver is."""

    radios: Annotated[tuple[FoundRadio, ...], Meta(max_length=MOST_RADIOS)]
    driver: DriverReport


ToChild = Open | Configure | Close
FromChild = Opened | Configured | Status | Failed | Found
TO_CHILD: Final[dict[str, type[ToChild]]] = {
    "open": Open,
    "configure": Configure,
    "close": Close,
}
FROM_CHILD: Final[dict[str, type[FromChild]]] = {
    "opened": Opened,
    "configured": Configured,
    "status": Status,
    "failed": Failed,
    "found": Found,
}


def write_line(message: ToChild | FromChild) -> bytes:
    return encode(message) + b"\n"


def read_line[M: msgspec.Struct](line: bytes, known: dict[str, type[M]]) -> M:
    """Both ends are of one version, so an unknown message is an error."""
    try:
        data: Any = msgspec.json.decode(line)
        kind = known[data["type"]]
    except (msgspec.DecodeError, KeyError, TypeError):
        raise ContractError("bad_record", "a message of a child process") from None
    return from_mapping(kind, data)
