"""How the services of one machine talk: HTTP over Unix sockets.

The kernel says which user is calling (``SO_PEERCRED``), so there are no internal
passwords and no internal ports (ADR-0051).
"""

from __future__ import annotations

from .addresses import network_of
from .calls import (
    LOCAL_OPERATIONS,
    Allowed,
    Answer,
    Call,
    CallClient,
    Caller,
    NewAdministrator,
    Problem,
)
from .sockets import Service, UnixListener, caller_uid, connects_as, expected_uid

__all__ = [
    "LOCAL_OPERATIONS",
    "Allowed",
    "Answer",
    "Call",
    "CallClient",
    "Caller",
    "NewAdministrator",
    "Problem",
    "Service",
    "UnixListener",
    "caller_uid",
    "connects_as",
    "expected_uid",
    "network_of",
]
