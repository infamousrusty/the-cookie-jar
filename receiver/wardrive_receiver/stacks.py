"""Room for deep nesting in every thread.

Python refuses JSON that is nested too deep with a ``RecursionError``, and counts for that as if
each thread had the 8 MiB of the first one. On Alpine, where the app runs, a thread has 1 MiB. A
damaged file that is read in one would end the process instead of being refused.
"""

from __future__ import annotations

import threading

STACK_BYTES = 8 * 1024 * 1024


def make_room() -> None:
    """For the threads that are started from now on. Memory is taken only where it is used."""
    threading.stack_size(STACK_BYTES)
