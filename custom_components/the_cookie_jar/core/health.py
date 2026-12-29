"""What a Biscuit says about itself in its Status characteristic.

The vendor documents it as "JSON health" and not what is in it, so nothing here
depends on a name in there: it is a short table of words for a person to read. It is
read when a link comes back, and kept in memory only.

It is untrusted input. So it is cut to a size, and what is not a plain value is left out.
"""

from __future__ import annotations

import json

# How long a read of it may take. The link is there all the same if it fails.
READ_SECONDS = 5.0

# A characteristic holds 512 bytes at most (Bluetooth Core, Vol 3, Part F, 3.2.9).
_MOST_BYTES = 512
_MOST_ROWS = 24
_LONGEST = 48


def _words(value: object) -> str:
    text = "".join(c if c.isprintable() else " " for c in str(value))
    return " ".join(text.split())[:_LONGEST]


def read_health(raw: bytes) -> dict[str, str]:
    """Its plain values by their names, as text; empty when there are none."""
    if len(raw) > _MOST_BYTES:
        return {}
    try:
        told = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    if not isinstance(told, dict):
        return {}
    rows: dict[str, str] = {}
    for name, value in told.items():
        if isinstance(value, bool):
            value = "yes" if value else "no"
        if not isinstance(value, str | int | float):
            continue
        shown, words = _words(name), _words(value)
        if shown and words and len(rows) < _MOST_ROWS:
            rows[shown] = words
    return rows
