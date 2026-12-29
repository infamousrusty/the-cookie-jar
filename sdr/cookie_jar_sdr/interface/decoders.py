"""Decoders and what they understood: the bodies of requests and answers."""

from __future__ import annotations

from typing import Annotated, Literal

import msgspec
from msgspec import Meta

from ..contracts import Area, DecoderInstance, DecoderKind, DecoderLimits, DecoderResult, Part
from ..contracts.activity import DecoderId, ResultId
from ..contracts.base import PLAIN, Hertz, Name, Slug, UtcTime
from ..contracts.devices import DeviceId
from .radios import Gain, Ppm


class KindList(Part, frozen=True, kw_only=True):
    """The decoders that this platform has."""

    kinds: tuple[DecoderKind, ...]


class DecoderList(Part, frozen=True, kw_only=True):
    """The decoders that were set up, the oldest first."""

    decoders: tuple[DecoderInstance, ...]


class DecoderRequest(Part, frozen=True, kw_only=True):
    """Let a decoder of this kind work with this radio. The frequency is that of one of the
    places of the kind. How the radio is set counts only while no person has it."""

    kind: Slug
    name: Name
    device_id: DeviceId
    frequency_hz: Hertz
    enabled: bool = True
    automatic_gain: bool = False
    gain: Gain | None = None
    correction_ppm: Ppm = 0.0
    limits: DecoderLimits = DecoderLimits()
    #: For kinds that tell where something is.
    area: Area | None = None

    def __post_init__(self) -> None:
        if self.automatic_gain and self.gain is not None:
            raise ValueError("gain is either automatic or a value")


class DecoderChange(Part, frozen=True, kw_only=True):
    """What to change of a decoder. What is absent stays. A gain ends the automatic one, and
    the other way round. ``anywhere`` takes the area away. To start one that has failed, enable
    it again."""

    name: Name | None = None
    frequency_hz: Hertz | None = None
    enabled: bool | None = None
    automatic_gain: bool | None = None
    gain: Gain | None = None
    correction_ppm: Ppm | None = None
    limits: DecoderLimits | None = None
    area: Area | None = None
    anywhere: Literal[True] | None = None

    def __post_init__(self) -> None:
        if self.automatic_gain and self.gain is not None:
            raise ValueError("gain is either automatic or a value")
        if self.area is not None and self.anywhere:
            raise ValueError("either an area or anywhere")

    def applied_to(self, one: DecoderInstance) -> DecoderInstance:
        """The decoder as it is after this."""
        given = {
            name: value for name, value in msgspec.structs.asdict(self).items() if value is not None
        }
        if self.gain is not None:
            given["automatic_gain"] = False
        elif self.automatic_gain is not None:
            given["gain"] = None
        if given.pop("anywhere", None):
            given["area"] = None
        return msgspec.structs.replace(one, **given)


class ResultQuery(Part, frozen=True, kw_only=True):
    """Which results to read, the newest first. With ``after`` it is the oldest first, for a
    program that reads on from where it was."""

    before: ResultId | None = None
    after: ResultId | None = None
    device_id: DeviceId | None = None
    decoder_id: DecoderId | None = None
    subject_kind: Slug | None = None
    #: Exactly as it is in a result.
    subject: Annotated[str, Meta(min_length=1, max_length=80, pattern=PLAIN)] | None = None
    #: Heard at this time or after it, and before the other one.
    since: UtcTime | None = None
    until: UtcTime | None = None
    limit: Annotated[int, Meta(ge=1, le=1000)] = 100


class ResultPage(Part, frozen=True, kw_only=True):
    """Results, in the order that was asked for."""

    results: tuple[DecoderResult, ...]
    #: Give this as ``before`` to read on, or as ``after`` if that was given. Absent at the end.
    next: ResultId | None = None
