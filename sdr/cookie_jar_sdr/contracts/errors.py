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
}


class ContractError(Exception):
    """A record, a frame or a request was refused.

    ``code`` goes to clients. The message is for logs and names fields, never
    their contents.
    """

    __slots__ = ("code",)

    def __init__(self, code: str, detail: str | None = None) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code: {code!r}")
        self.code = code
        super().__init__(detail or code)
