"""Errors from the upload receiver's admin socket.

Kept apart from :mod:`receiver_admin` so that code which only needs to
recognise a refusal (the MQTT side) does not import the HTTP client with it.
"""

from __future__ import annotations

# The receiver's answer where a newer release of the app wrote the data asked for.
DATA_FROM_NEWER_RELEASE = "data_from_newer_release"


class ReceiverError(Exception):
    """A request the receiver, or its client, refused. ``code`` is safe to show."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class ReceiverUnavailable(ReceiverError):
    """The receiver could not be reached or did not answer sensibly.

    ``cause`` is for the log only: the class name of the error underneath
    (``FileNotFoundError``, ``ConnectionRefusedError``, ``TimeoutError``), or
    empty. It is never text from the receiver and never shown to a browser.
    """

    def __init__(self, code: str = "receiver_unavailable", cause: str = "") -> None:
        super().__init__(503, code)
        self.cause = cause
