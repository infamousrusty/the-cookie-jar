"""One setting of the C library, without which a third of the time is lost."""

from __future__ import annotations

import ctypes
from typing import Final

_M_TRIM_THRESHOLD: Final = -1
_M_MMAP_THRESHOLD: Final = -3
_KEPT: Final = 64 << 20
_FROM_THE_SYSTEM: Final = 32 << 20


def keep_memory() -> bool:
    """Reuse the memory of one transform for the next one. Gives whether that is possible.

    By default glibc gives every large piece back to the system at once, and gets it
    back page by page, each of them filled with zeros. On a long transform that takes
    longer than the transform. Another C library has no such setting, and works anyway.
    """
    mallopt = getattr(ctypes.CDLL(None), "mallopt", None)
    if mallopt is None:
        return False
    return bool(mallopt(_M_TRIM_THRESHOLD, _KEPT) and mallopt(_M_MMAP_THRESHOLD, _FROM_THE_SYSTEM))
