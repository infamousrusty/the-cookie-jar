"""Whether the app and the integration can work with each other (ADR-0034).

They are made and released together, and still meet in different versions: Home
Assistant loads the integration when it starts, so after an update of the app it
runs the earlier one until then, and somebody may look after the integration by
hand. So each says which version of the WebSocket commands between them it
speaks, and each judges the other's by the numbers below, which both halves of a
release share.

``API`` goes up when the other half would misread a message without knowing of the
change: a command, a field or a meaning that went or became another. A command or
an optional field that is only new is no such change. ``API_OLDEST`` goes up when a
release stops working with the earlier ones. docs/architecture.md has the table.
"""

from __future__ import annotations

API = 1
API_OLDEST = 1

FITS = "yes"
OLDER = "older"
NEWER = "newer"


def fits(api: object) -> str:
    """What this release makes of the other half's number.

    ``OLDER`` is not worked with. ``NEWER`` is: a later release is made to
    understand this one, or it says itself that it does not. A half that states
    none is older than the first that did.
    """
    if isinstance(api, bool) or not isinstance(api, int) or api < API_OLDEST:
        return OLDER
    return NEWER if api > API else FITS
