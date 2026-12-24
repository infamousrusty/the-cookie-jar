"""Firmware adapters for the recon platform.

An adapter is a pure translator between one firmware family's line protocol and
the platform contracts (``platform/adapter.py``): no I/O, no clock reads (time
arrives in the ``DecodeContext``), no logging of line content. Transports move
bytes; adapters give them meaning; the session supervisor drives the two
together.

``BiscuitAdapter`` is the reference implementation (ADR-0021, ADR-P13).
``MarauderAdapter`` is the first managed serial adapter (DEV-01).
"""

from __future__ import annotations

from .biscuit import ADAPTER_NAME, BiscuitAdapter
from .marauder import MarauderAdapter

__all__ = ["ADAPTER_NAME", "BiscuitAdapter", "MarauderAdapter"]
