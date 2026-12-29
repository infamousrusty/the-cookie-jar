"""Errors from the upload receiver's admin socket.

Kept apart from :mod:`receiver_admin` so that code which only needs to
recognise a refusal (the MQTT side) does not import the HTTP client with it.
"""

from __future__ import annotations

# The receiver's answer where a newer release of the app wrote the data asked for.
DATA_FROM_NEWER_RELEASE = "data_from_newer_release"
# Its answers while it has no index to look into (``wardrive_receiver.service.errors``).
INDEX_DAMAGED = "index_damaged"
INDEX_BEING_REBUILT = "index_being_rebuilt"
# And while it takes no uploads.
NOT_ENOUGH_DISK_SPACE = "not_enough_disk_space"
ARCHIVE_QUOTA_EXCEEDED = "archive_quota_exceeded"


class ReceiverError(Exception):
    """A request the receiver, or its client, refused. ``code`` is safe to show, and so is
    ``reason``, which says more about it where there is more to say."""

    def __init__(self, status: int, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.reason = reason


class ReceiverUnavailable(ReceiverError):
    """The receiver could not be reached or did not answer sensibly.

    ``cause`` is for the log only: the class name of the error underneath
    (``FileNotFoundError``, ``ConnectionRefusedError``, ``TimeoutError``), or
    empty. It is never text from the receiver and never shown to a browser.
    """

    def __init__(self, code: str = "receiver_unavailable", cause: str = "") -> None:
        super().__init__(503, code)
        self.cause = cause
