"""JSON that stands as text in one field of a record: a list of services, some reasons.

The limits on a file (``parser.py``) take a text whole and do not look into it. So what is
in one is read here, where a text that is longer or deeper than any of these is no JSON.
"""

from __future__ import annotations

import json
import re
from typing import Any

LONGEST = 64 * 1024  # characters
_DEEPEST = 4
_HALF = re.compile(r"[\ud800-\udfff]")  # what is left of a character that JSON writes in two
_MARKS = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|([\[{\]}])', re.DOTALL)


def read(text: str) -> Any:
    """What the text says, or None."""
    if len(text) > LONGEST:
        return None
    depth = 0
    for match in _MARKS.finditer(text):
        if match[1]:
            depth += 1 if match[1] in "[{" else -1
            if depth > _DEEPEST:
                return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def write(value: Any) -> str:
    """The text that a column holds. Half of a character cannot be stored and is replaced."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return _HALF.sub("\ufffd", text)
