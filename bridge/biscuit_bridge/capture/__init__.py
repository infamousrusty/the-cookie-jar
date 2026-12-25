"""Record a short window of a device's raw lines, for writing decoders (ADR-0027).

``redact``   turns a raw line into one that can be shared.
``service``  runs one capture at a time and holds its redacted result.
``biscuit``  the one source so far: a Biscuit that Home Assistant is connected to.

``redact`` and ``service`` know nothing of Home Assistant; another source (a
board on a serial port) implements ``service.CaptureSource``.
"""

from __future__ import annotations

from .service import CaptureError, CaptureService, CaptureSource, RawLine

__all__ = ["CaptureError", "CaptureService", "CaptureSource", "RawLine"]
