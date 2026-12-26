"""The lines of a Biscuit that Home Assistant is connected to (ADR-0016, ADR-0027).

A Biscuit takes one Bluetooth connection, and the ``the_cookie_jar`` integration
holds it. So the integration records the window, within its own limits, and this
source collects it page by page while it is open. The integration drops its raw
lines when told to, or by itself a few minutes after the window ends.

It can run a scan for as long as the window is open. The scan is started and
stopped from here and not by the page, so that it ends with the window even when
the browser has gone.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

from ..ha_devices import CAPTURE_PAGE, UNAVAILABLE, HaDevices, HaDevicesError
from ..scan_state import IDLE
from .service import ENDED_LOST, RawLine

_POLL_SECONDS = 1.0
# The integration keeps the lines while Home Assistant is briefly unreachable,
# and a page asked for twice is the same page, so a lost answer is retried.
_ATTEMPTS = 4

# The scans a capture may run: catalogue keys, passive scans only.
SCANS = frozenset({"scan_all", "sniffbt_all"})
_STOP_SCAN = "stopscan"


class BiscuitCapture:
    """One capture window on one Biscuit. Implements ``CaptureSource``."""

    def __init__(
        self, ha: HaDevices, device_id: str, *, scan: str = "", poll: float = _POLL_SECONDS
    ) -> None:
        if scan and scan not in SCANS:
            raise ValueError("not a scan a capture may run")
        self._ha = ha
        self._device_id = device_id
        self._scan = scan
        self._scanning = False
        self._began = False  # that is known
        # How the scan is stopped at the end. The app puts another way here when
        # that must not stop a scan the operator has started since.
        self.stop_scan: Callable[[], Awaitable[object]] = self._send_stop
        self._poll = poll
        self._stopped = asyncio.Event()
        self.ended = ENDED_LOST

    async def start(self, seconds: int, lines: int) -> None:
        try:
            await self._ha.capture_start(self._device_id, seconds=seconds, lines=lines)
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
            await self._ha.command(self._device_id, self._scan)
        except BaseException:
            try:
                await self.close()
            except HaDevicesError:
                pass
            raise
        self._began = True

    async def lines(self) -> AsyncIterator[RawLine]:
        cursor = failures = 0
        while True:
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
                self.ended = page.ended or ENDED_LOST
                return
            if len(page.items) < CAPTURE_PAGE:  # that was all there is for now
                await self._pause()

    async def _pause(self) -> None:
        """Wait for more lines, but not once the window has been stopped."""
        try:
            await asyncio.wait_for(self._stopped.wait(), self._poll)
        except TimeoutError:
            pass

    async def stop(self) -> None:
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
