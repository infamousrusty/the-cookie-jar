"""The process that has one radio open, or that looks for radios.

``python -m cookie_jar_sdr.agent.child FD open [LISTENER USER]`` or ``... FD find
DRIVER``, started by the agent with one end of a socket. It ends when the agent closes the
other end, however that happens. At the socket ``LISTENER`` that user can fetch the samples.
"""

from __future__ import annotations

import logging
import os
import queue
import resource
import socket
import sys
import threading
import time
from collections.abc import Mapping
from typing import Final, NoReturn

import msgspec

from ..contracts import (
    ContractError,
    Delivery,
    DriverReport,
    FoundRadio,
    ReceiverConfiguration,
    as_plain,
    checked,
)
from ..drivers import TITLES, Driver, OpenRadio, RadioError, load
from ..link.nodes import MOST_RADIOS
from ..link.samples import Tuned
from ..runtime import ConfigError, configure_log
from .meter import Meter
from .outlet import Outlet
from .pipe import (
    TO_CHILD,
    Close,
    Configure,
    Configured,
    Failed,
    Found,
    FromChild,
    Open,
    Opened,
    Status,
    ToChild,
    read_line,
    write_line,
)

log = logging.getLogger("agent.child")

#: The longest wait for samples. A new setting waits this long at most.
_PATIENCE_S: Final = 0.05
_STATUS_S: Final = 1.0
_SEARCH_S: Final = 1.0
#: More memory than any radio needs. A server that names a huge length gets no more.
_MOST_MEMORY: Final = 512 << 20
#: How long a radio may take to close once the agent is gone.
_CLOSING_S: Final = 2.0


class _Pipe:
    """The end of the socket in this process."""

    def __init__(self, end: socket.socket) -> None:
        self._end = end
        #: ``None`` says that it is over.
        self.orders: queue.SimpleQueue[ToChild | None] = queue.SimpleQueue()
        self.closed = threading.Event()
        threading.Thread(target=self._listen, daemon=True).start()

    def say(self, message: FromChild) -> None:
        self._end.sendall(write_line(message))

    def _listen(self) -> None:
        try:
            with self._end.makefile("rb") as lines:
                for line in lines:
                    order = read_line(line, TO_CHILD)
                    if isinstance(order, Close):
                        break
                    self.orders.put(order)
        except (OSError, ContractError):
            log.exception("the agent cannot be understood")
        self.closed.set()
        self.orders.put(None)
        # The thread with the radio may hang in a library. Nobody would notice.
        time.sleep(_CLOSING_S)
        os._exit(1)


def _detail(exc: object) -> str:
    """What fits into a message, without line breaks."""
    return as_plain(" ".join(str(exc).split()))


class Work:
    """One open radio, from the first setting to the last sample."""

    def __init__(self, pipe: _Pipe, radio: OpenRadio, order: Open, outlet: Outlet | None) -> None:
        self._pipe = pipe
        self._radio = radio
        self._outlet = outlet
        self._run = order.run
        self._meter = Meter()
        self._overload = False
        radio.capabilities.check(order.wanted)
        radio.apply(order.wanted, None)
        radio.start()
        radio.discard()
        self._present = self._in_force(order.wanted, 1)
        self._began()
        pipe.say(Opened(configuration=self._present, capabilities=radio.capabilities))

    def _in_force(self, wanted: ReceiverConfiguration, revision: int) -> ReceiverConfiguration:
        return msgspec.structs.replace(wanted, run=self._run, revision=revision)

    def _began(self) -> None:
        self._last = time.monotonic()
        # Only a stream has a number of samples that should have come by now.
        streams = self._present.delivery is Delivery.STREAM
        self._meter.begin(self._present.sample_rate_sps if streams else 0)
        if self._outlet is None:
            return
        offer = self._radio.capabilities
        mode = offer.mode(self._present)
        narrow = mode.widest_span_hz < self._present.sample_rate_sps
        self._outlet.tune(
            Tuned(
                configuration=self._present,
                applied_ppm=offer.own_correction(self._present.correction_ppm),
                sample_format=mode.sample_format,
                full_scale=mode.full_scale,
                simulated=offer.simulated,
                filter_hz=mode.widest_span_hz if narrow else None,
            )
        )

    def configure(self, wanted: ReceiverConfiguration) -> None:
        """Change the settings. The old ones are put back if that does not work."""
        problem, detail = None, ""
        in_force = wanted
        try:
            self._radio.capabilities.check(wanted)
        except ContractError as exc:
            self._pipe.say(
                Configured(configuration=self._present, problem=exc.code, detail=_detail(exc))
            )
            return
        try:
            self._radio.apply(wanted, self._present)
        except RadioError as exc:
            log.warning("the radio did not take the settings: %s", exc)
            problem, detail, in_force = exc.code, _detail(exc), self._present
            self._radio.apply(self._present, None)
        self._radio.discard()
        # Also after a failure: samples in between may have been heard elsewhere.
        self._present = self._in_force(in_force, self._present.revision + 1)
        self._began()
        self._pipe.say(Configured(configuration=self._present, problem=problem, detail=detail))

    def go_on(self) -> None:
        """Read until the agent has had enough."""
        next_status = time.monotonic() + _STATUS_S
        while True:
            order = self._next_order()
            if order is None:
                return
            if isinstance(order, Configure):
                self.configure(order.wanted)
            block = self._radio.read(_PATIENCE_S)
            at = time.monotonic()
            if block is not None:
                self._last = at
                self._meter.add(block.samples, block.dropped, at)
                if self._outlet is not None:
                    self._meter.throw_away(self._outlet.send(block))
                self._overload |= block.overload
            elif at - self._last > self._radio.silence_s:
                raise RadioError("radio_lost", "no samples come any more")
            if at >= next_status:
                next_status = at + _STATUS_S
                self._report(at)

    def _next_order(self) -> ToChild | Status | None:
        try:
            return self._pipe.orders.get_nowait()
        except queue.Empty:
            return Status()  # nothing to do

    def _report(self, at: float) -> None:
        self._meter.look(at)
        self._pipe.say(
            Status(
                counted_ms=int(at * 1000),
                samples=self._meter.samples,
                dropped=self._meter.dropped,
                missing=self._meter.missing,
                locked=self._radio.locked(),
                overload=self._overload,
            )
        )
        self._overload = False


def work(pipe: _Pipe, environment: Mapping[str, str], outlet: Outlet | None) -> None:
    """Open the radio that the agent names, and keep it until it says otherwise."""
    order = pipe.orders.get()
    if not isinstance(order, Open):
        return
    radio = None
    try:
        radio = load(order.driver, environment).open(order.radio, order.device_id)
        Work(pipe, radio, order, outlet).go_on()
    except (RadioError, ContractError) as exc:
        log.warning("the radio is not open any more: %s", exc)
        offer = None if radio is None else radio.capabilities
        pipe.say(Failed(code=exc.code, detail=_detail(exc), capabilities=offer))
    finally:
        if radio is not None:
            radio.close()


def _driver(name: str, environment: Mapping[str, str]) -> tuple[Driver | None, DriverReport]:
    """The driver, or why it cannot work here. That does not change while this runs."""
    report = DriverReport(name=name, title=TITLES[name])
    try:
        return load(name, environment), report
    except ValueError as exc:
        problem, detail = "wrong_setting", _detail(exc)
    except RadioError as exc:
        problem, detail = exc.code, _detail(exc)
    return None, msgspec.structs.replace(report, problem=problem, detail=detail)


def _usable(radios: list[FoundRadio]) -> tuple[FoundRadio, ...]:
    """Those that can be told to the agent. One that says something impossible of
    itself must not hide the others."""
    good = []
    for radio in radios[:MOST_RADIOS]:
        try:
            good.append(checked(radio))
        except ContractError as exc:
            log.debug("a radio is left out: %s", exc)
    return tuple(good)


def search(pipe: _Pipe, environment: Mapping[str, str], name: str) -> None:
    """Tell the agent once a second which radios this driver finds."""
    driver, works = _driver(name, environment)
    before, radios, left_out = works, tuple[FoundRadio, ...](), 0
    if driver is None:
        log.warning("the driver %s: %s: %s", name, works.problem, works.detail)
    while not pipe.closed.is_set():
        report = works
        if driver is not None:
            problem, detail = None, ""
            try:
                found = driver.find()
                radios = _usable(found)
                missing = len(found) - len(radios)
                if missing not in (0, left_out):
                    log.warning("the driver %s: radios left out: %d", name, missing)
                left_out = missing
                if driver.absent:
                    problem, detail = "no_answer", _detail(", ".join(driver.absent))
            except RadioError as exc:
                # What it found a moment ago is more likely right than nothing.
                problem, detail = exc.code, _detail(exc)
            report = msgspec.structs.replace(works, problem=problem, detail=detail)
            if report != before:
                now = f"{problem}: {detail}" if problem else "works again"
                log.warning("the driver %s: %s", name, now)
                before = report
        pipe.say(Found(radios=radios, driver=report))
        pipe.closed.wait(_SEARCH_S)


def main(arguments: list[str], environment: Mapping[str, str]) -> NoReturn:
    """Do one of the two, and leave without waiting for anything that may hang."""
    code = 1
    # Drivers read what a library writes to the error output. The log goes past that.
    sys.stderr = os.fdopen(os.dup(2), "w", buffering=1)
    try:
        configure_log(environment)
        # A dump of the memory would hold what was heard.
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_DATA, (_MOST_MEMORY, _MOST_MEMORY))
        pipe = _Pipe(socket.socket(fileno=int(arguments[1])))
        if arguments[2] == "find":
            search(pipe, environment, arguments[3])
        else:
            outlet = None
            if len(arguments) > 3:
                outlet = Outlet(socket.socket(fileno=int(arguments[3])), int(arguments[4]))
            work(pipe, environment, outlet)
        code = 0
    except (ConfigError, ValueError) as exc:
        log.error("%s", exc)
    except BrokenPipeError:
        log.warning("the agent is gone")
    except Exception:
        log.exception("a child process failed")
    logging.shutdown()
    os._exit(code)


if __name__ == "__main__":
    main(sys.argv, os.environ)
