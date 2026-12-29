"""Notices about the law: the bodies of requests and answers."""

from __future__ import annotations

from typing import Annotated

from msgspec import Meta

from ..contracts import Part
from ..contracts.base import Name, UtcTime
from .accounts import UserId

NoticeVersion = Annotated[int, Meta(ge=1, le=2**31 - 1)]


class Acceptance(Part, frozen=True, kw_only=True):
    """That somebody has accepted a notice."""

    version: NoticeVersion
    at: UtcTime
    user_id: UserId
    #: Their name at that time.
    user_name: Name


class Notice(Part, frozen=True, kw_only=True):
    """What an administrator has to read and accept before something can be used."""

    name: Annotated[str, Meta(min_length=1, max_length=32)]
    version: NoticeVersion
    title: str
    #: Its paragraphs.
    text: tuple[str, ...]
    #: Absent if nobody has accepted it, or only an earlier version of it.
    accepted: Acceptance | None = None


class NoticeList(Part, frozen=True, kw_only=True):
    """All notices."""

    notices: tuple[Notice, ...]


class NoticeConsent(Part, frozen=True, kw_only=True):
    """I have read this version, and accept it for this platform."""

    version: NoticeVersion
