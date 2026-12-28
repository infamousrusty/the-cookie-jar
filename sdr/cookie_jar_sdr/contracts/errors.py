"""Stable error codes of the SDR platform (contract v1).

The grammar and the rules are those of the device platform (ADR-0024): a code is
a short machine token, never free text and never made from what a radio or a
decoder sent. A code is **never renamed or reused**; new codes are appended to
:data:`ERROR_CODES`. A code that means the same as one of the bridge's codes has
the same spelling.

``docs/sdr/schemas/error-codes.v1.txt`` is generated from this list.
"""

from __future__ import annotations

import re
from typing import Final

CODE_RE: Final = re.compile(r"[a-z_]{1,48}\Z")

ERROR_CODES: Final[dict[str, str]] = {
    "bad_frame": "A stream frame is damaged or not of this protocol.",
    "bad_record": "A record does not match its schema.",
    "newer_schema": "The record was written by a newer version and is not read.",
    "not_offered": "This radio does not offer the operation.",
    "out_of_range": "The value is outside what this radio offers.",
    "not_signed_in": "There is no valid sign-in or token.",
    "sign_in_failed": "The name or the password is wrong.",
    "too_many_attempts": "Too many attempts. Try again later.",
    "not_allowed": "The role does not allow this.",
    "password_needed": "The password must be given again before this.",  # nosec B105 - a sentence
    "foreign_request": "The request came from a page of another site.",
    "weak_password": "The password is too short or too easy to guess.",  # nosec B105 - a sentence
    "not_found": "There is no such object.",
    "name_taken": "Another object has this name.",
    "last_administrator": "At least one administrator must remain.",
    "too_many": "The limit for this kind of object is reached.",
    "too_large": "The request is too large.",
    "too_many_requests": "Too many requests. Try again later.",
    "unavailable": "The service is not ready.",
    "internal_error": "The service failed. Its log says why.",
    "in_use": "Somebody else has this radio.",
    "no_lease": "The radio must be reserved before this.",
    "not_enabled": "The radio is not in service.",
    "not_running": "The radio is not open.",
    "changed_meanwhile": "This has been changed since it was read. Read it again.",
    "node_offline": "The machine with this radio is not connected.",
    "node_not_admitted": "An administrator has not let this machine in.",
    "join_refused": "The code to join is wrong, used or too old.",
    "no_answer": "The radio did not answer in time.",
    "radio_lost": "The radio is gone.",
    "radio_busy": "Another program has the radio open.",
    "held_by_system": "A driver of the system has the radio, such as the one for television.",
    "no_permission": "The service may not open the radio.",
    "radio_failed": "The radio does not work. The log of the agent says why.",
    "driver_missing": "A library of the driver is missing. The log of the agent says which.",
    "driver_failed": "The driver has stopped, and is started again.",
    "wrong_setting": "A setting of the driver is not understood.",
    "interrupted": "The service was started again in the meantime.",
    "not_renewed": "Nobody has renewed the reservation.",
    "still_used": "Something else needs this. Remove it there first.",
    "built_in": "This comes with the platform and stays as it is. A copy can be changed.",
    "nothing_to_scan": "There is nothing to scan: no channel is left, or all are locked out.",
    "notice_needed": "An administrator has to accept the notice about this first.",
    "not_for_everyone": "The band plan does not say that this is meant for everyone.",
    "storage_full": "There is no room for more recordings.",
    "storage_failed": "The disk does not take or give the file. The log says why.",
}


class ContractError(Exception):
    """A record, a frame or a request was refused.

    ``code`` goes to clients. The message is for logs and names fields, never
    their contents.
    """

    __slots__ = ("code", "wait_s")

    def __init__(self, code: str, detail: str | None = None, *, wait_s: int | None = None) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code: {code!r}")
        self.code = code
        #: Seconds after which another try makes sense, where that is known.
        self.wait_s = wait_s
        #: More than the code says, in words. Often there is nothing more.
        self.detail = detail or ""
        super().__init__(detail or code)
