"""Serial line reader for the WROOM->C5 UART tap.

The bridge is a *passive tap* on the inter-MCU link by default: it reads the
text records the WROOM already emits and does not inject anything onto the bus
unless command injection is explicitly enabled (see ``commands.py``), because
the exact command framing is not yet confirmed on hardware.

The reader is resilient to a desynced stream: it reads bytes, splits on LF, and
hands whole lines to the caller. Partial trailing data is buffered until the
next newline. It reconnects with capped backoff if the port disappears (USB
re-enumeration, unplug).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

try:
    import serial  # pyserial
except ImportError:  # pragma: no cover - import guard for test environments
    serial = None

from .config import SerialConfig

log = logging.getLogger("biscuit_bridge.uart")


class UartReader:
    def __init__(self, cfg: SerialConfig):
        if serial is None:
            raise RuntimeError("pyserial is not installed; install requirements.txt to read a port")
        self.cfg = cfg
        self._port: serial.Serial | None = None
        self._buf = bytearray()
        self._stop = False

    def stop(self) -> None:
        self._stop = True
        if self._port is not None:
            try:
                self._port.close()
            except Exception as exc:  # best-effort close on shutdown
                log.debug("serial close on stop failed: %s", exc)

    def _open(self) -> None:
        backoff = 0.5
        while not self._stop:
            try:
                self._port = serial.Serial(self.cfg.port, self.cfg.baud, timeout=1.0)
                return
            except (OSError, serial.SerialException):
                time.sleep(backoff)
                backoff = min(backoff * 2, self.cfg.reconnect_max)

    def read_lines(self, on_line: Callable[[str], None]) -> None:
        """Block, reading lines and invoking ``on_line`` for each complete one."""
        self._open()
        while not self._stop:
            try:
                chunk = self._port.read(256)  # type: ignore[union-attr]
            except (OSError, serial.SerialException):
                self._reopen()
                continue
            if not chunk:
                continue
            self._buf.extend(chunk)
            # Bound the buffer so a newline-free flood cannot grow memory.
            if len(self._buf) > 8192:
                del self._buf[:-512]
            while b"\n" in self._buf:
                raw, _, rest = self._buf.partition(b"\n")
                self._buf = bytearray(rest)
                try:
                    on_line(raw.decode("utf-8", "replace"))
                except Exception:
                    # A handler fault must never kill the reader loop.
                    log.exception("line handler raised")

    def _reopen(self) -> None:
        try:
            if self._port is not None:
                self._port.close()
        except Exception as exc:  # best-effort close before re-open
            log.debug("serial close on reopen failed: %s", exc)
        self._buf.clear()
        self._open()
