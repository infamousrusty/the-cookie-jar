"""A child process, seen from the agent."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import sys
from collections.abc import Callable, Mapping
from typing import Final

from ..contracts import ContractError
from ..link import UnixListener
from .pipe import (
    FROM_CHILD,
    LONGEST_LINE,
    Close,
    Configured,
    Failed,
    FromChild,
    Opened,
    ToChild,
    read_line,
    write_line,
)

log = logging.getLogger(__name__)

#: How long a child may take to close its radio before it is killed.
_CLOSING_S: Final = 2.0


class Child:
    """Started with :meth:`start` and ended with :meth:`stop`, always both."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        lines: asyncio.StreamReader,
        end: asyncio.StreamWriter,
        tell: Callable[[Child, FromChild], None],
        listener: UnixListener | None,
    ) -> None:
        self._process = process
        self._listener_path = None if listener is None else listener.path
        self._lines = lines
        self._end = end
        self._tell = tell
        self._reply: asyncio.Future[Opened | Configured | Failed] | None = None
        #: On the clock that does not jump.
        self.heard = asyncio.get_running_loop().time()
        self.gone = False
        self._listener = asyncio.create_task(self._listen())

    @property
    def pid(self) -> int:
        return self._process.pid

    @classmethod
    async def start(
        cls,
        environment: Mapping[str, str],
        tell: Callable[[Child, FromChild], None],
        *task: str,
        listener: UnixListener | None = None,
        user: int = 0,
    ) -> Child:
        """Start the process for this task. ``tell`` gets everything that answers no request,
        and ``Failed`` once at the end. A process with an open radio gets a socket at which
        ``user`` can fetch the samples."""
        ours, its = socket.socketpair()
        with contextlib.ExitStack() as undo, its:
            # Before there is a process, so that nothing can come between it and its owner.
            lines, end = await asyncio.open_connection(sock=ours, limit=LONGEST_LINE)
            undo.callback(end.close)
            handed = [its.fileno()]
            if listener is not None:
                outlet = undo.enter_context(listener.open())
                undo.callback(listener.path.unlink, missing_ok=True)
                handed.append(outlet.fileno())
                task = (*task, str(outlet.fileno()), str(user))
            process = await asyncio.create_subprocess_exec(
                # -P: no module is loaded from the folder where it happens to start.
                *(sys.executable, "-P", "-m", f"{__package__}.child", str(its.fileno()), *task),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                env=dict(environment),
                pass_fds=handed,
            )
            undo.pop_all()
            if listener is not None:
                outlet.close()
        return cls(process, lines, end, tell, listener)

    async def _listen(self) -> None:
        last = Failed(code="radio_failed", detail="its process ended")
        try:
            while line := await self._lines.readline():
                self.heard = asyncio.get_running_loop().time()
                message = read_line(line, FROM_CHILD)
                if isinstance(message, Failed):
                    last = message
                elif not self._answers(message):
                    self._tell(self, message)
        except (ContractError, ValueError, ConnectionError):
            log.exception("a child process cannot be understood")
        self.gone = True
        if not self._answers(last):
            self._tell(self, last)

    def _answers(self, message: FromChild) -> bool:
        waiting = self._reply
        if (
            waiting is None
            or waiting.done()
            or not isinstance(message, Opened | Configured | Failed)
        ):
            return False
        waiting.set_result(message)
        return True

    async def request(self, message: ToChild, patience_s: float) -> Opened | Configured | Failed:
        """Ask for something. A child that does not answer in time is of no more use."""
        if self.gone:
            return Failed(code="radio_failed", detail="its process ended")
        self._reply = asyncio.get_running_loop().create_future()
        try:
            self._end.write(write_line(message))
            async with asyncio.timeout(patience_s):
                return await self._reply
        except TimeoutError:
            return Failed(code="no_answer")
        finally:
            self._reply = None

    def give_up(self) -> None:
        """Whoever waits for an answer need not wait any longer."""
        self._answers(Failed(code="no_lease"))

    async def stop(self) -> None:
        """Let it close its radio, and kill it if it does not."""
        try:
            with contextlib.suppress(ConnectionError):
                self._end.write(write_line(Close()))
            async with asyncio.timeout(_CLOSING_S):
                await self._process.wait()
        except TimeoutError:
            log.warning("a child process does not end by itself and is killed")
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()
            await self._process.wait()
        finally:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
            self._end.close()
            if self._listener_path is not None:
                self._listener_path.unlink(missing_ok=True)
