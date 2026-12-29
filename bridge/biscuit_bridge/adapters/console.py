"""What the text consoles of the boards have in common (pure).

Boards print their records among what they print for a person: colours, a prompt, the
echo of what was typed.
"""

from __future__ import annotations

import re
import unicodedata

from ..platform.observation import SSID_MAX_BYTES

# ECMA-48: a control sequence, an operating system command, or a two-character escape.
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\^_])")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_NOBODY = frozenset({"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"})


def plain(line: str) -> str:
    """``line`` as it would read on paper."""
    return _CONTROL.sub("", _ANSI.sub("", line)).strip()


def address(text: str) -> str | None:
    """A device's address in the one form used here, or ``None`` when it is none."""
    upper = text.upper()
    return upper if _ADDRESS.fullmatch(text) and upper not in _NOBODY else None


def name(text: str) -> str | None:
    """A name that a device or network gives itself, fit to be shown; ``None`` for none.

    At most as long as a network name may be. Bytes that were no text count as one
    character each, so that such a network is still reported.
    """
    text = unicodedata.normalize("NFC", text.replace("\ufffd", "?"))
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cs"))
    cut = text.encode()[:SSID_MAX_BYTES].decode("utf-8", "ignore")
    return cut.strip() or None
