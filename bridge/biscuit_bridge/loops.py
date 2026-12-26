"""Keep the bridge's long-running loops running, or say that one is not.

A task that ends in asyncio says nothing until somebody asks for its result,
and nobody asks a loop that is meant to run for ever. The bridge would go on
serving its interface and its broker connection with a part of it missing. So
each loop runs inside :meth:`Loops.keep`:

* An unexpected end, for whatever reason, is logged with its traceback and
  shown as the ``APP-01`` finding, and the loop is started again. It is
  waited for longer each time it ends soon after a start.
* The command loop is different: without it a Stop is taken and never carried
  out. It is started again once. If it ends again soon after, the bridge stops
  with :data:`EXIT_LOOP_ENDED`, because an app that is seen to be stopped is
  safer than one that looks ready and obeys nothing.

A single command that goes wrong does not end the command loop; the runner
contains it (``Runner._command_loop``). What arrives here is a fault in the
loop itself.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .preflight import Finding

log = logging.getLogger("biscuit_bridge.loops")

# Set-up finding: a part of the bridge ended by itself and was started again.
LOOP_ENDED = "APP-01"
# sysexits.h EX_SOFTWARE: a fault in the program. Not zero, so that whatever
# started the bridge can tell this from being asked to stop.
EXIT_LOOP_ENDED = 70

# Seconds before a loop that ended is started again: doubled each time it ends
# soon after a start, up to the maximum.
RESTART_DELAY = 1.0
RESTART_DELAY_MAX = 300.0
_DOUBLINGS_MAX = 10  # past the maximum, and far from what a float can hold
# A loop that has run this long since it last ended counts as sound again.
SOUND_AFTER = 900.0


@dataclass
class _Trouble:
    """What is known about a loop that has ended."""

    ended: int = 0  # times in a row, each soon after a start
    at: float = 0.0  # when it ended last (monotonic)


class Loops:
    """The long-running loops of one bridge."""

    def __init__(self, stop: asyncio.Event) -> None:
        self._stop = stop
        self._trouble: dict[str, _Trouble] = {}
        # What the process should exit with; not zero once a loop that must
        # run could not be kept running.
        self.exit_code = 0

    def finding(self) -> Finding | None:
        """The loops that ended lately, or ``None`` when all are sound."""
        now = time.monotonic()
        names = [name for name, t in self._trouble.items() if now - t.at < SOUND_AFTER]
        if not names:
            return None
        return Finding(
            LOOP_ENDED,
            f"a fault in the app ended a part of it, which was started again: {', '.join(names)}",
            "Nothing is needed if this goes away by itself within 15 minutes. If it stays or "
            "comes back, restart the app and report it with the app's log, which has the cause",
            rechecked=True,
        )

    async def keep(
        self, name: str, loop: Callable[[], Awaitable[None]], *, essential: bool = False
    ) -> None:
        """Run ``loop`` until the bridge stops; ``name`` is for the operator.

        An ``essential`` loop that ends twice within ``SOUND_AFTER`` stops the
        bridge instead.
        """
        while not self._stop.is_set():
            cause: BaseException | None = None
            try:
                await loop()
            except asyncio.CancelledError as exc:
                if being_cancelled():
                    raise
                # Not this task's: something the loop waited for was cancelled.
                cause = exc
            except Exception as exc:
                cause = exc
            if self._stop.is_set():
                return
            trouble = self._note_end(name)
            if essential and trouble.ended > 1:
                self._give_up(name, cause)
                return
            doublings = min(trouble.ended - 1, _DOUBLINGS_MAX)
            delay = min(RESTART_DELAY * 2**doublings, RESTART_DELAY_MAX)
            log.error(
                "a part of the app ended unexpectedly (%s); starting it again in %d s",
                name,
                delay,
                exc_info=cause,
            )
            await asyncio.sleep(delay)

    def _note_end(self, name: str) -> _Trouble:
        now = time.monotonic()
        trouble = self._trouble.setdefault(name, _Trouble())
        # Counted from the last end, which is a little before the last start.
        if now - trouble.at >= SOUND_AFTER:
            trouble.ended = 0
        trouble.ended += 1
        trouble.at = now
        return trouble

    def _give_up(self, name: str, cause: BaseException | None) -> None:
        log.critical(
            "a part the app cannot do without ended again (%s), so the app stops now: "
            "running on, it would look ready and carry out no command. Start the app "
            "again; with Watchdog switched on, on the app's page in Home Assistant, that "
            "happens by itself. Please report this with the log above",
            name,
            exc_info=cause,
        )
        self.exit_code = EXIT_LOOP_ENDED
        self._stop.set()


def being_cancelled() -> bool:
    """Whether the running task itself was asked to end.

    A ``CancelledError`` also comes out of an ``await`` on something that was
    cancelled. Only the first kind has to be passed on.
    """
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0
