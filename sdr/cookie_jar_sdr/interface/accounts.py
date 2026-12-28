"""Requests and answers about people, tokens, settings and the audit log."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final

from msgspec import Meta

from ..contracts import AuditEvent, IdKind, Part
from ..contracts.base import PLAIN, Name, Private, UtcTime, whole
from ..contracts.ids import pattern
from .catalogue import PlanInUse


class Role(StrEnum):
    """What a person or a token may do. Each role includes the one before it."""

    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMINISTRATOR = "administrator"

    def includes(self, other: Role) -> bool:
        return _ORDER.index(self) >= _ORDER.index(other)


_ORDER: Final = (Role.VIEWER, Role.OPERATOR, Role.ADMINISTRATOR)

UserId = Annotated[str, Meta(pattern=pattern(IdKind.USER))]
TokenId = Annotated[str, Meta(pattern=pattern(IdKind.TOKEN))]
AuditId = Annotated[str, Meta(pattern=pattern(IdKind.AUDIT))]
#: Small letters and digits only, so that two names cannot look the same.
AccountName = Annotated[
    str, Meta(pattern=whole(r"[a-z0-9]([a-z0-9._-]*[a-z0-9])?"), min_length=2, max_length=40)
]
#: Long enough for any passphrase, short enough not to be a way to keep us busy.
Password = Annotated[str, Meta(min_length=1, max_length=256)]


class SignIn(Private, frozen=True, kw_only=True):
    """A name and a password."""

    name: Annotated[str, Meta(min_length=1, max_length=80, pattern=PLAIN)]
    password: Password


class PasswordProof(Private, frozen=True, kw_only=True):
    """The password again, before something powerful."""

    password: Password


class PasswordChange(Private, frozen=True, kw_only=True):
    """One's own new password."""

    current: Password
    new: Password


class User(Part, frozen=True, kw_only=True):
    """An account."""

    user_id: UserId
    name: AccountName
    role: Role
    disabled: bool
    created_at: UtcTime
    last_used_at: UtcTime | None = None


class UserList(Part, frozen=True, kw_only=True):
    """All accounts."""

    users: tuple[User, ...]


class AccountRequest(Private, frozen=True, kw_only=True):
    """A new account."""

    name: AccountName
    password: Password
    role: Role = Role.VIEWER


class AccountChange(Private, frozen=True, kw_only=True):
    """What to change of an account. What is absent stays."""

    role: Role | None = None
    disabled: bool | None = None
    password: Password | None = None


class Me(Part, frozen=True, kw_only=True):
    """Who is asking, as the server sees it."""

    user: User
    #: The role in force. That of a token can be lower than that of its owner.
    role: Role
    #: The token that is used, if it is not a sign-in.
    token_id: TokenId | None = None
    expires_at: UtcTime
    #: Until when powerful actions need no password again.
    verified_until: UtcTime | None = None


class Token(Part, frozen=True, kw_only=True):
    """A key for a program. Its secret is shown once and never again."""

    token_id: TokenId
    name: Name
    owner: UserId
    role: Role
    created_at: UtcTime
    expires_at: UtcTime
    last_used_at: UtcTime | None = None


class TokenList(Part, frozen=True, kw_only=True):
    """All tokens."""

    tokens: tuple[Token, ...]


class TokenRequest(Part, frozen=True, kw_only=True):
    """A new token. It ends by itself."""

    name: Name
    role: Role = Role.VIEWER
    days: Annotated[int, Meta(ge=1, le=366)] = 90


class NewToken(Private, frozen=True, kw_only=True):
    """A token with its secret."""

    token: Token
    secret: str


class AuditQuery(Part, frozen=True, kw_only=True):
    """Which part of the audit log to read, newest first."""

    before: AuditId | None = None
    limit: Annotated[int, Meta(ge=1, le=500)] = 100


class AuditPage(Part, frozen=True, kw_only=True):
    """Entries of the audit log, newest first."""

    events: tuple[AuditEvent, ...]
    #: Give this as ``before`` to read on. Absent at the end.
    next: AuditId | None = None


Days = Annotated[int, Meta(ge=30, le=3650)]
Hours = Annotated[int, Meta(ge=1, le=720)]


#: How long a recording is kept. Unlike the other records it holds what people have said.
RecordingDays = Annotated[int, Meta(ge=1, le=365)]
Megabytes = Annotated[int, Meta(ge=10, le=10_000_000)]


class PlatformSettings(Part, frozen=True, kw_only=True):
    """Settings of the whole platform."""

    #: How long entries of the audit log are kept.
    audit_days: Days = 365
    #: After how long without use a sign-in ends.
    idle_hours: Hours = 24
    #: How long is kept which radio was open and when.
    history_days: Days = 30
    #: The band plan that the console shows below the spectrum. Empty for none.
    band_plan: PlanInUse = ""
    #: After how long recordings are deleted.
    recording_days: RecordingDays = 7
    #: The room for all of them together. Once it is full nothing more is recorded.
    recordings_mb: Megabytes = 2_000


class SettingsChange(Part, frozen=True, kw_only=True):
    """What to change of the settings. What is absent stays."""

    audit_days: Days | None = None
    idle_hours: Hours | None = None
    history_days: Days | None = None
    band_plan: PlanInUse | None = None
    recording_days: RecordingDays | None = None
    recordings_mb: Megabytes | None = None
