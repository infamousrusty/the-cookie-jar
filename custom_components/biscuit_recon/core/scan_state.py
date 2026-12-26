"""What a Biscuit was last told to do, and whether it took it.

A Biscuit does not say which scan it runs. What is known is the command that was
written to it last, that it can reject one (``RSP:<command>:ERROR``, about a
tenth of a second later), and that nothing is known right after connecting: it
may still be running what it was told over an earlier link, or have been switched
off and on.

Two questions are answered from that. What does it do now (``key``, ``kind`` and
``known``)? That is about the present link. And what did somebody last want of it
(``told``)? That is for the app, whose scans take turns and end when somebody
else wants something. It outlives a link, and a command that was not to be
delivered counts too: a Stop is a Stop, also when the Biscuit is out of range.

Pure, apart from the clock.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .commands import command_word
from .parser import RspFrame
from .scans import looked_for

IDLE = "idle"
# ``told`` when nothing has gone out yet, when the last command was rejected, and
# when it did not come from the app.
NOTHING_TOLD = ""
REJECTED = "rejected"
ELSEWHERE = "elsewhere"
# Reports of the scan before can still be on their way when the next one starts:
# the vendor speaks of a few hundred milliseconds.
_LEFTOVERS_SECONDS = 2.0


def scan_name(key: str, kind: str) -> str:
    """A scan by its catalogue key, and its type where the key has several."""
    return f"{key} type={kind}" if kind else key


class ScanState:
    """``key``: the catalogue key of the scan, or "idle"."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # The name (``scan_name``) of the scan the app told it last, or "idle".
        self.told = NOTHING_TOLD
        self._by_app = True
        self.lost()

    def lost(self) -> None:
        """The link is new, or gone."""
        self.key = IDLE
        # Which kind of device, for the one catalogue entry that has several.
        self.kind = ""
        # Whether the two above are what the Biscuit was told, and did not reject.
        self.known = False
        self._written = ""
        self._rejected = False
        self._since = 0.0

    def asked(self, *, by_app: bool) -> None:
        """A command has passed the checks and is to be sent, by the app or by somebody else."""
        self._by_app = by_app
        if not by_app:
            self.told = ELSEWHERE

    def writing(self, ble_command: str) -> None:
        """A command is about to be written. The answer can come before ``written``."""
        self._written, self._rejected = command_word(ble_command), False

    def written(self, key: str, kind: str = "") -> None:
        """That command has gone out, and this is what the Biscuit does with it."""
        if self._rejected:
            return
        quiet = self.known and self.key == IDLE
        self._since = self._clock() + (0.0 if quiet else _LEFTOVERS_SECONDS)
        self.key, self.kind, self.known = key, kind, True
        if self._by_app:
            self.told = scan_name(key, kind)

    def rejected(self, answer: RspFrame) -> bool:
        """Note an answer; whether it rejects the command that was written last.

        The Biscuit may then go on with what it did before, so that it is idle
        is not known.
        """
        if answer.refusal is None or answer.command.lower() != self._written:
            return False
        self.key, self.kind, self.known, self._rejected = IDLE, "", False, True
        if self._by_app:
            self.told = REJECTED
        return True

    def looked_for(self, device_type: str) -> str:
        """The topic (``scans``) that a device of this type, reported now, was found for.

        "" when the scan reports every device, or says itself what it found.
        """
        if self._clock() < self._since:
            return ""
        return looked_for(self.key, self.kind, device_type)
