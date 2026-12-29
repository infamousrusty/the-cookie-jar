"""What the public interface offers: its operations, requests and answers.

One table, :data:`OPERATIONS`, says for each operation its path, who may use it
and what goes in and out. The routes of ``api``, the checks of ``controller``, the
OpenAPI file and the reference page are all made from it.
"""

from __future__ import annotations

from .accounts import (
    AccountChange,
    AccountRequest,
    AuditPage,
    AuditQuery,
    Me,
    NewToken,
    PasswordChange,
    PasswordProof,
    PlatformSettings,
    Role,
    SettingsChange,
    SignIn,
    Token,
    TokenList,
    TokenRequest,
    User,
    UserList,
)
from .operations import OPERATIONS, Health, Operation, status_of
from .radios import (
    ConfigurationChange,
    DeviceChange,
    DriverList,
    DriverOnNode,
    Enrolment,
    EnrolmentRequest,
    InstalledDriver,
    Joined,
    JoinRequest,
    LeaseRequest,
    NodeChange,
    NodeList,
    Radio,
    RadioList,
    SessionPage,
    SessionQuery,
    SessionRequest,
)

__all__ = [
    "OPERATIONS",
    "AccountChange",
    "AccountRequest",
    "AuditPage",
    "AuditQuery",
    "ConfigurationChange",
    "DeviceChange",
    "DriverList",
    "DriverOnNode",
    "Enrolment",
    "EnrolmentRequest",
    "Health",
    "InstalledDriver",
    "JoinRequest",
    "Joined",
    "LeaseRequest",
    "Me",
    "NewToken",
    "NodeChange",
    "NodeList",
    "Operation",
    "PasswordChange",
    "PasswordProof",
    "PlatformSettings",
    "Radio",
    "RadioList",
    "Role",
    "SessionPage",
    "SessionQuery",
    "SessionRequest",
    "SettingsChange",
    "SignIn",
    "Token",
    "TokenList",
    "TokenRequest",
    "User",
    "UserList",
    "status_of",
]
