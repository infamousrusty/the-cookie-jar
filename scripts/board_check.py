#!/usr/bin/env python3
"""Try a real board on a real port: who is it, does it scan, does it stop?

The hardware check of ``docs/devices/commands.md``. It drives the board through the same
code as the app will (finder, session, dispatcher, adapter), on any computer that the
board is plugged into, and sends only what the adapters send: the questions that say who
is there, and the scans that receive.

It prints counts, a version and times. Names, addresses and lines from the board are
never printed, so its output can be shown to anybody.

Usage (with ``pyserial`` installed)::

    python scripts/board_check.py /dev/serial/by-id/usb-...   # or COM5 on Windows
    python scripts/board_check.py /dev/ttyACM0 --identify     # only ask who is there
    python scripts/board_check.py /dev/ttyACM0 --seconds 60

Exit status: 0 all passed, 1 something did not, 2 no board that the app knows.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BRIDGE = REPO / "bridge"
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from biscuit_bridge.adapters import MANAGED, RECOGNISED  # noqa: E402
from biscuit_bridge.groups import MENUS  # noqa: E402
from biscuit_bridge.platform.bus import EventBus, Subscription  # noqa: E402
from biscuit_bridge.platform.dispatcher import Dispatcher  # noqa: E402
from biscuit_bridge.platform.errors import CommandError  # noqa: E402
from biscuit_bridge.platform.finder import find, text_adapters  # noqa: E402
from biscuit_bridge.platform.registry import Endpoint, Registry  # noqa: E402
from biscuit_bridge.platform.session import Phase, Session  # noqa: E402
from biscuit_bridge.scans import Scan  # noqa: E402
from biscuit_bridge.transports.base import Transport  # noqa: E402
from biscuit_bridge.transports.serial import SerialTransport  # noqa: E402

PASSED, FAILED, NO_BOARD = 0, 1, 2
READY_S = 20.0
# What may still be on its way when a scan is stopped.
SETTLE_S = 2.0
QUIET_S = 3.0


async def check(
    transport: Callable[[], Transport],
    seconds: float,
    *,
    identify: bool = False,
    settle: float = SETTLE_S,
    quiet: float = QUIET_S,
    say: Callable[[str], None] = print,
) -> int:
    finding = await find(transport, text_adapters(RECOGNISED))
    if finding.info is None:
        say(f"No board that the app knows: {finding.outcome.value}")
        return NO_BOARD
    info = finding.info
    say(f"Board: {info.firmware}, version {info.version or 'not given'}")
    say(f"Offers: {', '.join(sorted(finding.capabilities)) or 'nothing'}")
    if identify:
        return PASSED
    scans = [s for s in MENUS.get(info.adapter, ()) if s.key in finding.capabilities]
    if info.adapter not in MANAGED or not scans:
        say("It is recognised. The app cannot read what it hears, so there is nothing to try.")
        return PASSED

    with tempfile.TemporaryDirectory() as folder:
        registry = Registry.load(Path(folder) / "devices.json")
        device = registry.add(
            label="check", adapter=info.adapter, endpoint=Endpoint("serial", "check")
        ).device_id
        bus = EventBus()
        session = Session(
            device_id=device, adapter=MANAGED[info.adapter](), transport=transport(), bus=bus
        )
        dispatcher = Dispatcher(registry)
        dispatcher.bind(device, session, finding.capabilities)
        sink = bus.subscribe("check", maxsize=100_000)
        running = asyncio.create_task(session.run())
        try:
            if not await _ready(session):
                say(f"FAILED: not ready after {READY_S:.0f} s ({session.phase.value})")
                return FAILED
            passed = [
                await _try(dispatcher, device, scan, sink, seconds, settle, quiet, say)
                for scan in scans
            ]
            return PASSED if all(passed) else FAILED
        finally:
            with suppress(CommandError):
                await dispatcher.stop(device)
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running


async def _ready(session: Session) -> bool:
    until = asyncio.get_running_loop().time() + READY_S
    while session.phase is not Phase.READY:
        if asyncio.get_running_loop().time() >= until:
            return False
        await asyncio.sleep(0.05)
    return True


async def _try(
    dispatcher: Dispatcher,
    device: str,
    scan: Scan,
    sink: Subscription,
    seconds: float,
    settle: float,
    quiet: float,
    say: Callable[[str], None],
) -> bool:
    _count(sink)
    try:
        await dispatcher.dispatch(device, scan.key, {})
        await asyncio.sleep(seconds)
        await dispatcher.stop(device)
    except CommandError as err:
        say(f"{scan.key}: FAILED, refused ({err.code})")
        return False
    await asyncio.sleep(settle)
    heard = _count(sink)
    await asyncio.sleep(quiet)
    late = _count(sink)["observation"]
    stopped = "stopped" if not late else f"FAILED to stop: {late} more afterwards"
    nothing = "" if heard["observation"] else " (nothing heard: is anything near?)"
    say(
        f"{scan.key}: {heard['observation']} readings in {seconds:.0f} s{nothing}, "
        f"{heard['error']} errors, {stopped}"
    )
    return bool(heard["observation"]) and not heard["error"] and not late


def _count(sink: Subscription) -> Counter[str]:
    kinds: Counter[str] = Counter()
    while not sink.queue.empty():
        kinds[sink.queue.get_nowait().type] += 1
    return kinds


def main() -> int:
    parser = argparse.ArgumentParser(description="Try a real board on a real port.")
    parser.add_argument("port", help="the serial port, such as /dev/ttyACM0 or COM5")
    parser.add_argument("--identify", action="store_true", help="only ask which firmware it is")
    parser.add_argument("--seconds", type=float, default=30.0, help="how long each scan runs")
    options = parser.parse_args()
    if not 1 <= options.seconds <= 600:
        parser.error("--seconds takes 1 to 600")
    return asyncio.run(
        check(lambda: SerialTransport(options.port), options.seconds, identify=options.identify)
    )


if __name__ == "__main__":
    raise SystemExit(main())
