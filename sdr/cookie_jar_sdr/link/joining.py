"""The text by which a new machine joins, and the two keys that belong to it.

The text holds the address of the server, the certificate of the authority behind
that address, and a code that works once. The new machine checks the server with
this certificate **before** it sends the code, so a false server learns nothing.
"""

from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
from typing import Annotated, Final

from msgspec import Meta

from ..contracts import ContractError, decode, encode
from ..contracts.base import PLAIN, Private
from ..contracts.devices import NodeId
from ..interface.radios import ServerUrl

CODE_PREFIX: Final = "cje_"
KEY_PREFIX: Final = "cjn_"
_MARK: Final = "cookie-jar-sdr."
_LONGEST: Final = 64 * 1024


class Invitation(Private, frozen=True, kw_only=True):
    """What the text holds."""

    url: ServerUrl
    #: Certificates in PEM. Empty where a public authority vouches for the server.
    authority: Annotated[str, Meta(max_length=32_768)] = ""
    #: Whether that is the certificate of the server itself. Then it is known by its key, and
    #: it does not matter under which name or number somebody reaches it.
    pinned: bool = False
    code: Annotated[str, Meta(max_length=80, pattern=PLAIN)]


def as_text(invitation: Invitation) -> str:
    """One word without spaces, to copy as a whole."""
    return _MARK + base64.urlsafe_b64encode(encode(invitation)).decode().rstrip("=")


def from_text(text: str) -> Invitation:
    """Read such a text, or refuse it without repeating it."""
    word = "".join(text.split())
    if not word.startswith(_MARK) or len(word) > _LONGEST:
        raise ContractError("bad_record", "this is not the text of an invitation")
    body = word.removeprefix(_MARK)
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise ContractError("bad_record", "a part of the text is missing") from None
    return decode(Invitation, raw)


class NodeKey(Private, frozen=True, kw_only=True):
    """What a remote machine keeps once it has joined."""

    url: ServerUrl
    authority: Annotated[str, Meta(max_length=32_768)] = ""
    pinned: bool = False
    node_id: NodeId
    key: Annotated[str, Meta(max_length=80, pattern=PLAIN)]

    @classmethod
    def load(cls, path: Path) -> NodeKey:
        """Read the file, or ``OSError`` or ``ContractError``."""
        return decode(cls, path.read_bytes())

    def save(self, path: Path) -> None:
        """Write the file for this user alone, whole or not at all."""
        fresh = path.with_name(path.name + ".new")
        fresh.unlink(missing_ok=True)
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            if os.geteuid() == 0:
                # The service that reads it is not root, but the folder is its own.
                owner = path.parent.stat()
                os.fchown(file.fileno(), owner.st_uid, owner.st_gid)
            file.write(encode(self))
            file.flush()
            os.fsync(file.fileno())
        fresh.replace(path)
