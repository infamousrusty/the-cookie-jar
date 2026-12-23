"""Device transports for the recon platform.

A transport moves bytes to and from one device over one link (serial/UART,
USB-CDC, or the existing BLE path) and yields bounded, framed lines. It gives
bytes no meaning — that is the adapter's job (``platform/adapter.py``). The
session supervisor (``platform/session.py``) drives a transport and an adapter
together under per-session budgets.

See ADR-0026 (transport abstraction and session supervision) and the contract
register in ``docs/architecture/unified-recon-integration/08-interface-contracts.md``.
"""

from __future__ import annotations

from .base import Transport, TransportHealth
from .serial import SerialTransport, TransportClosed

__all__ = ["SerialTransport", "Transport", "TransportClosed", "TransportHealth"]
