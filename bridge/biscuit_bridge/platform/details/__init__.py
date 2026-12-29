"""What one kind of observation has beyond the shared fields (contract v1, ADR-0070).

:class:`~biscuit_bridge.platform.observation.LiveObservation` keeps what nearly every
radio reports: an identifier, a name, a signal, a channel. What only one kind has (the
network identifier of a Zigbee frame, the hop count of a mesh node) is in a small typed
record of its own, in a module of its own. The record is made once, checks itself, and
says what its JSON looks like, so the published schema cannot differ from the code.

A kind that is registered here always carries its record; the others never do.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar, Protocol

from .ieee802154 import Ieee802154Detail


class Detail(Protocol):
    """The record of one kind."""

    kind: ClassVar[str]

    def to_dict(self) -> dict[str, Any]:
        """The wire form: every field, in a fixed order."""
        ...

    @classmethod
    def schema(cls) -> dict[str, Any]:
        """JSON Schema of :meth:`to_dict`."""
        ...


# kind -> its record. A new kind is one module, one line here and one word in
# ``observation.Kind``.
DETAILS: Mapping[str, type[Detail]] = MappingProxyType({Ieee802154Detail.kind: Ieee802154Detail})

__all__ = ["DETAILS", "Detail", "Ieee802154Detail"]
