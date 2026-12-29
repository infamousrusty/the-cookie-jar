"""Libraries in C: how they are loaded, and what they say.

Only a driver uses this, and a driver runs in a child process of the agent. What goes
wrong inside a library takes one radio along and nothing else.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
from collections.abc import Iterator, Mapping
from typing import Any, Final

from .base import RadioError

#: Name, result, arguments.
Function = tuple[str, Any, tuple[Any, ...]]


def library(name: str, environment: Mapping[str, str], functions: tuple[Function, ...]) -> Any:
    """Load a library, with exactly these functions.

    It comes from the folder ``SDR_NATIVE_DIR``, or from where the system keeps its
    libraries. A library of another kind or age has not all the functions, and that is
    noticed here and not in the middle of the work.
    """
    folder = environment.get("SDR_NATIVE_DIR", "")
    try:
        loaded = ctypes.CDLL(os.path.join(folder, name))
    except OSError as exc:
        raise RadioError("driver_missing", f"{name} cannot be loaded: {exc}") from None
    declare(loaded, name, functions)
    return loaded


def declare(loaded: ctypes.CDLL, name: str, functions: tuple[Function, ...]) -> None:
    """Say what goes into each function and what comes out.

    Without this, ctypes passes a pointer as a number of 32 bits.
    """
    for function, result, arguments in functions:
        try:
            symbol = getattr(loaded, function)
        except AttributeError:
            raise RadioError("driver_missing", f"{name} has no {function}") from None
        symbol.restype, symbol.argtypes = result, arguments


#: What fits into a pipe before anybody reads it. More than a library says in one call.
_LONGEST: Final = 1 << 16


@contextlib.contextmanager
def overheard() -> Iterator[list[str]]:
    """Collect what is written to the error output, and give the lines at the end.

    Some libraries tell only there what has happened. The output belongs to the whole
    process, so this is for a short call and not for a long one.
    """
    lines: list[str] = []
    before = os.dup(2)
    reading, writing = os.pipe()
    try:
        for end in (reading, writing):
            # A library that says too much loses words, and does not wait for us.
            os.set_blocking(end, False)
        os.dup2(writing, 2)
        try:
            yield lines
        finally:
            os.dup2(before, 2)
            with contextlib.suppress(BlockingIOError):
                said = os.read(reading, _LONGEST).decode("utf-8", "replace")
                lines += [line.strip() for line in said.splitlines() if line.strip()]
    finally:
        for end in (before, reading, writing):
            os.close(end)
