"""Why something is refused, in a module of its own.

Kept apart from ``receiver`` so the stores it uses (saved searches, lookup
lists) can raise it without importing the receiver itself.
"""

from __future__ import annotations

from dataclasses import dataclass


class AdminError(Exception):
    """An administration request was refused."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True, slots=True)
class Refusal:
    """A reason for which the receiver as a whole does not take something now.

    The same for a node's upload and for an administrator's request. ``retry_after``
    is how many seconds a node is asked to wait before it tries again.
    """

    status: int
    code: str
    retry_after: int


# A newer release wrote the data: until somebody updates the app or restores its backup.
NEWER_DATA = Refusal(503, "data_from_newer_release", 3600)
# Until an administrator has the index made anew.
INDEX_DAMAGED = Refusal(503, "index_damaged", 3600)
INDEX_BEING_REBUILT = Refusal(503, "index_being_rebuilt", 120)
BACKUP_RUNNING = Refusal(503, "backup_running", 60)
# Retention, or somebody else, may make room.
NOT_ENOUGH_DISK_SPACE = Refusal(507, "not_enough_disk_space", 600)
ARCHIVE_QUOTA_EXCEEDED = Refusal(507, "archive_quota_exceeded", 3600)


class Unavailable(AdminError):
    """What was asked needs something that the receiver cannot give now."""

    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.status, refusal.code)
        self.refusal = refusal
