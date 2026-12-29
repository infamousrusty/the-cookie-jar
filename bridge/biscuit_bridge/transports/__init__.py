"""Device transports for the recon platform.

A transport moves bytes to and from one device over one link and yields bounded lines
(``lines.py``) or frames. What the link is made of, a cable, the network or a Bluetooth
connection of Home Assistant's, is known to its opener alone (``link.py``). It gives the
bytes no meaning — that is the adapter's job (``platform/adapter.py``). The
session supervisor (``platform/session.py``) drives a transport and an adapter
together under per-session budgets.

See ADR-0026 (transport abstraction and session supervision) and the contract
register in ``docs/architecture/unified-recon-integration/08-interface-contracts.md``.
"""

from __future__ import annotations

from .base import Transport, TransportHealth
from .lines import LineTransport
from .link import ByteLink, HungUp, LinkLost, LinkOpener
from .serial import SerialTransport

__all__ = [
    "ByteLink",
    "HungUp",
    "LineTransport",
    "LinkLost",
    "LinkOpener",
    "SerialTransport",
    "Transport",
    "TransportHealth",
]
