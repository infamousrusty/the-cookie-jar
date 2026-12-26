"""Whether the app and the integration can work with each other (ADR-0034).

They are made and released together, and still meet in different versions: Home
Assistant loads the integration when it starts, so after an update of the app it
runs the earlier one until then, and somebody may look after the integration by
hand. So each says which version of the WebSocket commands between them it speaks
(``api``) and the oldest it still works with (``oldest``), and each judges the
other's by the two numbers below, which both halves of a release share.

``API`` goes up when the other half would misread or refuse a message without
knowing of the change: a command, a field or a meaning that went or became
another, and any new field in what the app sends, because Home Assistant refuses a
message with a field it does not know. The app leaves such a field out for an
integration that states a lower number. A new command, and a new field in an
answer, is no such change. The list (``the_cookie_jar/devices``) is what is asked
before anything is known, so what the app sends for it stays as it is.

``API_OLDEST`` goes up when a release stops working with the earlier ones.
docs/architecture.md has the table.
"""

from __future__ import annotations

API = 1
API_OLDEST = 1

FITS = "yes"
OLDER = "older"  # the other half is too old for this one
NEWER = "newer"  # the other half is ahead, and still works with this one
BEHIND = "behind"  # the other half is ahead, and no longer does

# What is worked with, and what is not.
TOGETHER = frozenset({FITS, NEWER})
APART = frozenset({OLDER, BEHIND})


def _number(value: object) -> int:
    """A version of the commands, or 0: a half that states none is older than the first."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def fits(api: object, oldest: object) -> str:
    """What this release makes of the other half's two numbers."""
    if _number(api) < API_OLDEST:
        return OLDER
    if _number(oldest) > API:
        return BEHIND
    return NEWER if _number(api) > API else FITS
