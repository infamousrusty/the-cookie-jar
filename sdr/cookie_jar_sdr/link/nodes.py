"""What a node and the controller say to each other, over one WebSocket.

The same messages go between ``agent`` and ``dsp`` and between ``dsp`` and the
controller, because ``dsp`` passes them on. Each is a JSON object with its kind in
``type``. A kind or a field that a reader does not know is ignored, so a node may be
older or newer than the server.

**Up** go :class:`Hello`, :class:`Inventory`, :class:`Report` and :class:`Done`.
**Down** go :class:`Grant`, :class:`Order` and :class:`Withdraw`.
"""

from __future__ import annotations

import logging
from enum import StrEnum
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
    SessionState,
    encode,
    from_mapping,
)
from ..contracts.base import PLAIN, Code, Count, Dbfs, Label, Share, Slug
from ..contracts.devices import DeviceId

log = logging.getLogger(__name__)

NODE_PATH: Final = "/node"
#: Where a gateway brings its serial devices. They are no radios, and nothing here reads what is
#: said about them (``docs/gateway/serial-messages.md``).
SERIAL_PATH: Final = "/node/serial"
#: By this ``api`` tells the controller which remote node it speaks for.
KEY_HEADER: Final = "X-Sdr-Node-Key"
#: And by these the controller tells the bridge of the app whose serial devices are coming.
GATEWAY_HEADER: Final = "X-Gateway-Id"
GATEWAY_NAME_HEADER: Final = "X-Gateway-Name"
PROTOCOL: Final = 1
LARGEST_MESSAGE: Final = 256 * 1024
MOST_DRIVERS: Final = 16
MOST_RADIOS: Final = 64
#: Pings keep a connection alive in proxies, and find one that is dead.
#: A dead one is noticed after one and a half times this.
HEARTBEAT_S: Final = 5.0
#: How long a lease lasts at the agent after the last word about it.
LEASE_S: Final = 30.0

Number = Annotated[int, Meta(ge=0, le=2**53 - 1)]


class Hello(Part, frozen=True, kw_only=True, tag_field="type", tag="hello"):
    """The first message of a node."""

    protocol: Annotated[int, Meta(ge=1)] = PROTOCOL
    software: Label = ""
    machine: Label = ""
    #: The highest term that any lease here had. A controller whose database was
    #: restored may be behind, and then starts above it.
    highest_term: Number = 0


class Inventory(Part, frozen=True, kw_only=True, tag_field="type", tag="inventory"):
    """Every radio that is connected now. One that is missing here is gone."""

    radios: Annotated[tuple[FoundRadio, ...], Meta(max_length=MOST_RADIOS)]
    #: What looks for them there. A radio can be missing because its driver is.
    drivers: Annotated[tuple[DriverReport, ...], Meta(max_length=MOST_DRIVERS)] = ()


class Report(Part, frozen=True, kw_only=True, tag_field="type", tag="report"):
    """How an open radio is. Sent at every change, and once a second."""

    device_id: DeviceId
    term: Number
    fence: Number
    state: SessionState
    configuration: ReceiverConfiguration | None = None
    #: Given when they have changed.
    capabilities: DeviceCapabilities | None = None
    error: Code | None = None
    samples: Count = 0
    dropped_samples: Count = 0
    missing_samples: Count = 0
    reconnects: Count = 0
    locked: bool | None = None
    #: These two are added by ``dsp``.
    level_dbfs: Dbfs | None = None
    load: Share | None = None
    overload: bool = False

    def __post_init__(self) -> None:
        for part in (self.configuration, self.capabilities):
            if part is not None and part.device_id != self.device_id:
                raise ValueError("about another radio")


class Refusal(Part, frozen=True, kw_only=True):
    """Why an order was not carried out. A person reads both, so both are short and
    plain, whatever a node sends."""

    code: Code
    detail: Label = ""


class Done(Part, frozen=True, kw_only=True, tag_field="type", tag="done"):
    """The answer to an order."""

    order: Number
    problem: Refusal | None = None
    configuration: ReceiverConfiguration | None = None


class Grant(Part, frozen=True, kw_only=True, tag_field="type", tag="grant"):
    """Who may use a radio from now on: whoever has these two numbers.

    A higher pair replaces the one before. The same pair again makes it last longer.
    """

    device_id: DeviceId
    locator: Annotated[str, Meta(max_length=400, pattern=PLAIN)]
    driver: Slug
    term: Number
    fence: Number
    valid_s: Annotated[float, Meta(gt=0, le=300)] = LEASE_S


class Action(StrEnum):
    """What can be ordered."""

    #: Open the radio with these settings, or give them to it if it is open.
    OPEN = "open"
    CONFIGURE = "configure"
    CLOSE = "close"


class Order(Part, frozen=True, kw_only=True, tag_field="type", tag="order"):
    """Something to do with a radio, in the name of a lease."""

    order: Number
    device_id: DeviceId
    term: Number
    fence: Number
    action: Action
    wanted: ReceiverConfiguration | None = None

    def __post_init__(self) -> None:
        if (self.action is Action.CLOSE) != (self.wanted is None):
            raise ValueError("settings are given exactly when the radio shall work")


class Withdraw(Part, frozen=True, kw_only=True, tag_field="type", tag="withdraw"):
    """This lease is over. The radio is closed if nobody has a newer one."""

    device_id: DeviceId
    term: Number
    fence: Number


Up = Hello | Inventory | Report | Done
Down = Grant | Order | Withdraw
UP: Final[dict[str, type[Up]]] = {
    "hello": Hello,
    "inventory": Inventory,
    "report": Report,
    "done": Done,
}
DOWN: Final[dict[str, type[Down]]] = {"grant": Grant, "order": Order, "withdraw": Withdraw}


def write(message: msgspec.Struct) -> str:
    """A message as the text of a WebSocket message."""
    return encode(message).decode()


def read[M: msgspec.Struct](
    raw: str | bytes, known: dict[str, type[M]], *, strict: bool = False
) -> M | None:
    """The message, ``None`` if its kind is not known, or a refusal. ``strict`` refuses a
    field that is not known as well."""
    if len(raw) > LARGEST_MESSAGE:
        raise ContractError("too_large")
    try:
        data: Any = msgspec.json.decode(raw)
    except (msgspec.DecodeError, UnicodeDecodeError, RecursionError):
        raise ContractError("bad_record", "not JSON") from None
    name = data.get("type") if isinstance(data, dict) else None
    if not isinstance(name, str):
        raise ContractError("bad_record", "no type")
    kind = known.get(name)
    return None if kind is None else from_mapping(kind, data, strict=strict)
