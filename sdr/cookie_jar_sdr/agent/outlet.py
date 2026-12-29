"""Where the samples of an open radio leave its process, for ``dsp`` to fetch.

The process with the radio must never wait for whoever wants the samples, or the radio
loses some that nobody counts. So a thread sends them, a few pieces may wait for it, and
beyond that the oldest is thrown away, counted, and missed by the reader in the open.
"""

from __future__ import annotations

import logging
import socket
import threading
from collections import deque
from typing import Final

from ..drivers.base import Block
from ..link.samples import Tuned, samples_head, spectrum_head, tuned_piece
from ..link.sockets import caller_uid

log = logging.getLogger(__name__)

_WAITING: Final = 8
#: But if they are short, as many as are heard in this time. A chip that works out spectra
#: itself sends some thousand in a second, and not evenly.
_WAITING_US: Final = 150_000
_MOST: Final = 2048


def _head(piece: Block) -> bytes:
    if piece.finished is None:
        return samples_head(
            len(piece.data),
            start_us=piece.start_us,
            lost=piece.dropped,
            overload=piece.overload,
        )
    return spectrum_head(
        len(piece.data),
        start_us=piece.start_us,
        lost=piece.dropped,
        overload=piece.overload,
        spanned=piece.finished.spanned,
        transforms=piece.finished.transforms,
        floor_dbfs=piece.finished.floor_dbfs,
        step_db=piece.finished.step_db,
    )


class Outlet:
    """One listener at a time. A newer one takes the place of one that has gone."""

    def __init__(self, listener: socket.socket, user: int) -> None:
        listener.setblocking(True)
        self._listener = listener
        self._user = user
        self._change = threading.Condition()
        self._tuned: Tuned | None = None
        #: Whether the listener has not heard of the setting yet.
        self._to_tell = False
        #: Samples of this setting. ``None`` as long as nobody listens.
        self._waiting: deque[Block] | None = None
        threading.Thread(target=self._serve, name="outlet", daemon=True).start()

    def tune(self, tuned: Tuned) -> None:
        """What comes from now on was heard with this setting. What still waits is of the
        one before, and nobody wants to see it first."""
        with self._change:
            self._tuned, self._to_tell = tuned, True
            if self._waiting is not None:
                self._waiting.clear()
                self._change.notify()

    def send(self, block: Block) -> int:
        """Hand samples on. Gives how many were thrown away because of that."""
        with self._change:
            waiting = self._waiting
            if waiting is None:
                return 0
            waiting.append(block)
            self._change.notify()
            passed_us = block.start_us - waiting[0].start_us
            if len(waiting) <= _WAITING or (0 <= passed_us < _WAITING_US and len(waiting) <= _MOST):
                return 0
            old = waiting.popleft()
            missed = waiting[0].dropped + old.dropped + old.samples
            waiting[0] = waiting[0]._replace(dropped=missed)
            return old.samples

    def _serve(self) -> None:
        while True:
            try:
                end, _ = self._listener.accept()
            except OSError:
                return
            with end:
                if caller_uid(end) != self._user:
                    log.warning("refused user %d", caller_uid(end))
                    continue
                try:
                    self._send_to(end)
                except OSError:
                    log.info("nobody listens any more")
                finally:
                    with self._change:
                        self._waiting = None

    def _send_to(self, end: socket.socket) -> None:
        waiting: deque[Block] = deque()
        with self._change:
            self._waiting = waiting
            self._to_tell = self._tuned is not None
        while True:
            tuned = piece = None
            with self._change:
                while not waiting and not self._to_tell:
                    self._change.wait()
                if self._to_tell:
                    tuned, self._to_tell = self._tuned, False
                else:
                    piece = waiting.popleft()
            if tuned is not None:
                for part in tuned_piece(tuned):
                    end.sendall(part)
            if piece is not None:
                end.sendall(_head(piece))
                end.sendall(piece.data)
