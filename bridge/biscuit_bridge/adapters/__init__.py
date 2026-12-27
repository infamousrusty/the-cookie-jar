"""Firmware adapters for the recon platform.

An adapter is a pure translator between one firmware family's line protocol and
the platform contracts (``platform/adapter.py``): no I/O, no clock reads (time
arrives in the ``DecodeContext``), no logging of line content. Transports move
bytes; adapters give them meaning; the session supervisor drives the two
together.

``BiscuitAdapter`` is the reference implementation (ADR-0021, ADR-P13).
The managed serial adapters: ``MarauderAdapter`` (DEV-01), ``GhostEspAdapter``
(DEV-02), ``EvilM5Adapter`` (DEV-04) and ``Sniffer802154Adapter`` (DEV-07, DEV-08).

``MANAGED`` is the list of what an operator can choose for a serial device. Two of them
remember where they are, so each session makes an instance of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from ..platform.adapter import Adapter
from .biscuit import ADAPTER_NAME, BiscuitAdapter
from .evil_m5 import EvilM5Adapter
from .ghostesp import GhostEspAdapter
from .marauder import MarauderAdapter
from .sniffer802154 import Sniffer802154Adapter

MANAGED: Mapping[str, Callable[[], Adapter]] = MappingProxyType(
    {
        adapter.name: adapter
        for adapter in (MarauderAdapter, GhostEspAdapter, EvilM5Adapter, Sniffer802154Adapter)
    }
)

__all__ = [
    "ADAPTER_NAME",
    "MANAGED",
    "BiscuitAdapter",
    "EvilM5Adapter",
    "GhostEspAdapter",
    "MarauderAdapter",
    "Sniffer802154Adapter",
]
