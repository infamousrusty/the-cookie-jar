"""What a heard IEEE 802.15.4 frame says of its sender (Zigbee, Thread, Matter).

Only from the frame's header. The payload is not read, so there is no field for it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, get_args

from ..errors import CommandError

FrameType = Literal["beacon", "data", "ack", "command"]
FRAME_TYPES: tuple[str, ...] = get_args(FrameType)

# An extended address is one device's, everywhere. A short one is handed out by a
# network and means a device only together with it.
Scope = Literal["global", "network"]
SCOPES: tuple[str, ...] = get_args(Scope)

_PAN = "^[0-9A-F]{4}$"
LINK_QUALITY_MAX = 255


@dataclass(frozen=True, slots=True)
class Ieee802154Detail:
    """The ``detail`` of an ``ieee802154`` observation."""

    kind: ClassVar[str] = "ieee802154"

    scope: Scope
    frame_type: FrameType
    pan_id: str | None = None
    link_quality: int | None = None
    secured: bool = False

    def __post_init__(self) -> None:
        if self.scope not in SCOPES:
            raise CommandError("bad_observation", "unknown address scope")
        if self.frame_type not in FRAME_TYPES:
            raise CommandError("bad_observation", "unknown frame type")
        if self.pan_id is not None and (
            not isinstance(self.pan_id, str) or re.fullmatch(_PAN, self.pan_id) is None
        ):
            raise CommandError("bad_observation", "pan_id is not four hexadecimal digits")
        if self.scope == "network" and self.pan_id is None:
            raise CommandError("bad_observation", "a short address needs its network")
        if self.link_quality is not None and (
            type(self.link_quality) is not int or not 0 <= self.link_quality <= LINK_QUALITY_MAX
        ):
            raise CommandError("bad_observation", "link_quality out of range")
        if type(self.secured) is not bool:
            raise CommandError("bad_observation", "secured must be true or false")

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "frame_type": self.frame_type,
            "pan_id": self.pan_id,
            "link_quality": self.link_quality,
            "secured": self.secured,
        }

    @classmethod
    def schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["scope", "frame_type", "pan_id", "link_quality", "secured"],
            "properties": {
                "scope": {"enum": list(SCOPES)},
                "frame_type": {"enum": list(FRAME_TYPES)},
                "pan_id": {"type": ["string", "null"], "pattern": _PAN},
                "link_quality": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                    "maximum": LINK_QUALITY_MAX,
                },
                "secured": {"type": "boolean"},
            },
            "if": {"properties": {"scope": {"const": "network"}}},
            "then": {"properties": {"pan_id": {"type": "string"}}},
        }
