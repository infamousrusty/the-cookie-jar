"""The refusal every administration handler raises, in a module of its own.

Kept apart from ``receiver`` so the stores it uses (saved searches, lookup
lists) can raise it without importing the receiver itself.
"""

from __future__ import annotations


class AdminError(Exception):
    """An administration request was refused."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


# For a node's upload and for an administrator's request alike.
DATA_FROM_NEWER_RELEASE = "data_from_newer_release"


class NewerDataError(AdminError):
    """A newer release wrote what the request needs, so it is left as it is."""

    def __init__(self) -> None:
        super().__init__(503, DATA_FROM_NEWER_RELEASE)
