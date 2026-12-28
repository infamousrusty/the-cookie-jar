"""The lines of a Biscuit that Home Assistant is connected to (ADR-0016, ADR-0027).

A Biscuit takes one Bluetooth connection, and the ``the_cookie_jar`` integration
holds it. So the integration records the window, within its own limits, and this
source collects it page by page while it is open. The integration drops its raw
lines when told to, or by itself a few minutes after the window ends.

It can run a scan meanwhile. The scan is started and stopped from here and not
by the page, so that it ends even when the browser has gone. It is stopped a few
seconds before the window is closed, so that a capture also shows the stop, what
the Biscuit answers and whether it goes quiet.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

from ..ha_devices import CAPTURE_PAGE, UNAVAILABLE, HaDevices, HaDevicesError, Objection
from ..scan_state import IDLE
from .service import ENDED_LOST, ENDED_STOPPED, ENDED_TIME, RawLine

_POLL_SECONDS = 1.0
# How long the window stays open after the scan was stopped. The Biscuit answers
# within a second.
TAIL_SECONDS = 5.0
# The integration closes the window by itself this much later, should the app
# not come to it.
_SPARE_SECONDS = 10
# The integration keeps the lines while Home Assistant is briefly unreachable,
# and a page asked for twice is the same page, so a lost answer is retried.
_ATTEMPTS = 4

# The scans a capture may run: catalogue keys, passive scans only.
SCANS = frozenset({"scan_all", "sniffbt_all"})
_STOP_SCAN = "stopscan"


def _now() -> float:
    return asyncio.get_running_loop().time()


class BiscuitCapture:
    """One capture window on one Biscuit. Implements ``CaptureSource``."""

    def __init__(
        self,
        ha: HaDevices,
        device_id: str,
        *,
        scan: str = "",
        user: str | None = None,
        poll: float = _POLL_SECONDS,
        objection: Objection | None = None,
    ) -> None:
        if scan and scan not in SCANS:
            raise ValueError("not a scan a capture may run")
        self._ha = ha
        self._device_id = device_id
        self._scan = scan
        self._user = user  # who asked for the window
        self._objection = objection  # why its scan is not to be started after all
        self._scanning = False
        self._began = False  # that is known
        # How the scan is stopped at the end. The app puts another way here when
        # that must not stop a scan the operator has started since.
        self.stop_scan: Callable[[], Awaitable[object]] = self._send_stop
        self._poll = poll
        self._stopped = asyncio.Event()
        self._scan_until: float | None = None  # when to stop the scan
        self._open_until: float | None = None  # when to close the window, after that
        self._why = ""  # the scan was stopped
        self.ended = ENDED_LOST

    async def start(self, seconds: int, lines: int) -> None:
        window = seconds + round(TAIL_SECONDS) + _SPARE_SECONDS if self._scan else seconds
        try:
            await self._ha.capture_start(
                self._device_id, seconds=window, lines=lines, user=self._user
            )
        except HaDevicesError as err:
            if err.code == UNAVAILABLE:
                # The answer was lost, so the window may be open: close it if
                # Home Assistant can be reached now. Otherwise it times out.
                try:
                    await self.close()
                except HaDevicesError:
                    pass
            raise
        if not self._scan:
            return
        # Taken as started before it is known to be: a lost answer, or a request
        # given up half way, must not leave it running.
        self._scanning = True
        try:
            await self._ha.command(
                self._device_id, self._scan, user=self._user, objection=self._objection
            )
        except BaseException:
            try:
                await self.close()
            except HaDevicesError:
                pass
            raise
        self._began = True
        self._scan_until = _now() + seconds

    async def lines(self) -> AsyncIterator[RawLine]:
        cursor = failures = 0
        while True:
            await self._end_when_due()
            try:
                page = await self._ha.capture_fetch(self._device_id, cursor)
            except HaDevicesError as err:
                failures += 1
                if err.code != UNAVAILABLE or failures == _ATTEMPTS:
                    raise
                await asyncio.sleep(self._poll)
                continue
            failures = 0
            for ms, direction, text in page.items:
                yield RawLine(ms, direction, text)
            cursor = page.next
            if page.finished:
                # That the window was closed from here is not why the capture ended.
                closed = page.ended in (ENDED_STOPPED, ENDED_TIME)
                self.ended = (self._why if closed else "") or page.ended or ENDED_LOST
                return
            if len(page.items) < CAPTURE_PAGE:  # that was all there is for now
                await self._pause()

    async def _end_when_due(self) -> None:
        """Stop the scan when its time is up or on request, and later close the window."""
        stopped = self._stopped.is_set()
        if self._scan_until is not None and (stopped or _now() >= self._scan_until):
            self._scan_until = None
            self._why = ENDED_STOPPED if stopped else ENDED_TIME
            self._open_until = _now()
            try:
                await self.stop_scan()
            except HaDevicesError:
                pass  # ``close`` tries again, and reports it
            else:
                self._scanning = False
                self._open_until = _now() + TAIL_SECONDS
        if self._open_until is not None and _now() >= self._open_until:
            self._open_until = None
            try:
                await self._ha.capture_stop(self._device_id)
            except HaDevicesError:
                pass  # the window closes by itself soon after

    async def _pause(self) -> None:
        """Wait for more lines, but not past the next thing to do."""
        due = self._scan_until if self._open_until is None else self._open_until
        wait = self._poll if due is None else min(self._poll, max(0.0, due - _now()))
        if self._why:  # stopped already: only the time is left to wait for
            await asyncio.sleep(wait)
            return
        try:
            await asyncio.wait_for(self._stopped.wait(), wait)
        except TimeoutError:
            pass

    async def stop(self, *, now: bool = False) -> None:
        if now or (self._scan_until is None and self._open_until is None):
            await self._ha.capture_stop(self._device_id)
        self._stopped.set()

    async def _send_stop(self) -> None:
        if not (self._began and await self._runs_another()):
            await self._ha.command(self._device_id, _STOP_SCAN)

    async def _runs_another(self) -> bool:
        """Whether the Biscuit is known to run a scan that somebody has started since.

        From Home Assistant, or from the app when the answer to that was lost.
        """
        try:
            devices = await self._ha.devices()
        except HaDevicesError:
            return False
        runs = {d["device_id"]: d["scan_state"] for d in devices if d["scan_known"]}
        return runs.get(self._device_id, IDLE) not in (IDLE, self._scan)

    async def close(self) -> None:
        try:
            if self._scanning:
                await self.stop_scan()
                self._scanning = False
        finally:
            await self._ha.capture_clear(self._device_id)
