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
