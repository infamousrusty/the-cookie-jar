"""RTL2832U sticks such as the NESDR SMArt v4, through librtlsdr.

What the library does not say, and what is done about it:

* It knows a stick by its number in a list that changes when something is plugged in.
  So the number is looked up right before the stick is opened, and after that it is
  compared which one was opened.
* It can report success and give no stick, when the television driver of the system
  does not let go of it.
* It reports success when the tuner does not hold the frequency, and writes a line to
  the error output instead. That line is read.
* It does not count lost samples. The agent compares with the clock.
"""

from __future__ import annotations

import collections
import ctypes
import logging
import threading
import time
from collections.abc import Mapping
from typing import Any, Final

from ..contracts import FoundRadio, Transport, now
from ..hardware import rtl2832u
from .base import Block, Driver, OpenRadio, RadioError
from .native import Function, library, overheard
from .usb import Stick, Usb, in_order_of_libusb, open_here

log = logging.getLogger(__name__)

NAME: Final = "rtlsdr"
_LIBRARY: Final = "librtlsdr.so.0"

_Pointer = ctypes.c_void_p
_Bytes = ctypes.POINTER(ctypes.c_ubyte)
_CALLBACK = ctypes.CFUNCTYPE(None, _Bytes, ctypes.c_uint32, _Pointer)
_int, _uint32 = ctypes.c_int, ctypes.c_uint32

#: Everything that is used of the library. What can write into the stick, feed a
#: device through the aerial socket or change its pins is not among it.
FUNCTIONS: Final[tuple[Function, ...]] = (
    ("rtlsdr_open", _int, (ctypes.POINTER(_Pointer), _uint32)),
    ("rtlsdr_close", _int, (_Pointer,)),
    ("rtlsdr_get_tuner_type", _int, (_Pointer,)),
    ("rtlsdr_get_tuner_gains", _int, (_Pointer, ctypes.POINTER(_int))),
    ("rtlsdr_set_sample_rate", _int, (_Pointer, _uint32)),
    ("rtlsdr_get_sample_rate", _uint32, (_Pointer,)),
    ("rtlsdr_set_center_freq", _int, (_Pointer, _uint32)),
    ("rtlsdr_get_center_freq", _uint32, (_Pointer,)),
    ("rtlsdr_set_freq_correction", _int, (_Pointer, _int)),
    ("rtlsdr_set_tuner_gain_mode", _int, (_Pointer, _int)),
    ("rtlsdr_set_tuner_gain", _int, (_Pointer, _int)),
    ("rtlsdr_set_agc_mode", _int, (_Pointer, _int)),
    ("rtlsdr_reset_buffer", _int, (_Pointer,)),
    ("rtlsdr_read_async", _int, (_Pointer, _CALLBACK, _Pointer, _uint32, _uint32)),
    ("rtlsdr_cancel_async", _int, (_Pointer,)),
)

#: The functions that tune. The others say nothing about the tuner.
_TUNES: Final = frozenset(
    {"rtlsdr_set_center_freq", "rtlsdr_set_sample_rate", "rtlsdr_set_freq_correction"}
)
#: The stick delivers in transfers of about this length. Shorter ones cost more work,
#: longer ones make a change of frequency slower.
_TRANSFER_S: Final = 0.02
_STEP: Final = 16_384
_TRANSFERS: Final = 15
#: What may wait for a slow reader. After that the oldest is thrown away.
_ROOM_S: Final = 0.25
#: How long the library may take to end the stream.
_ENDING_S: Final = 1.5


def create(environment: Mapping[str, str]) -> Driver:
    """The driver, or a :class:`RadioError` without its library."""
    return RtlSdrDriver(library(_LIBRARY, environment, FUNCTIONS), Usb(environment))


def as_found(stick: Stick, driver: str) -> FoundRadio:
    """What a search says about a stick, whichever driver has found it."""
    return FoundRadio(
        transport=Transport.USB,
        product=stick.product,
        serial=stick.serial,
        place=stick.place,
        drivers=(driver,),
        model=f"{stick.maker} {stick.name}".strip()[:80],
        chip="RTL2832U",
    )


def number_in_list(usb: Usb, radio: FoundRadio) -> tuple[int, Stick]:
    """The number by which librtlsdr knows this radio at the moment."""
    listed = in_order_of_libusb(usb.sticks(rtl2832u.USB_IDS))
    for number, stick in enumerate(listed):
        if (stick.place, stick.product, stick.serial) == (radio.place, radio.product, radio.serial):
            return number, stick
    raise RadioError("radio_lost", "there is no such stick in this socket")


class RtlSdrDriver(Driver):
    """Finds the sticks in ``/sys`` and opens them with the library."""

    name = NAME

    def __init__(self, rtl: Any, usb: Usb) -> None:
        self._rtl = rtl
        self._usb = usb

    def find(self) -> list[FoundRadio]:
        return [as_found(stick, NAME) for stick in self._usb.sticks(rtl2832u.USB_IDS)]

    def open(self, radio: FoundRadio, device_id: str) -> OpenRadio:
        number, stick = number_in_list(self._usb, radio)
        handle = _Pointer()
        with overheard() as said:
            result = self._rtl.rtlsdr_open(ctypes.byref(handle), number)
        for line in said:
            log.info("librtlsdr: %s", line)
        if result != 0 or not handle:
            raise self._usb.trouble(stick, f"librtlsdr cannot open it: {result}")
        try:
            if (stick.bus, stick.address) not in open_here():
                raise RadioError("radio_lost", "another stick answered in its place")
            return RtlSdr(self._rtl, handle, self._usb, radio.place, device_id)
        except BaseException:
            self._rtl.rtlsdr_close(handle)
            raise


class RtlSdr(OpenRadio):
    """An open stick. The library delivers on a thread of its own."""

    silence_s = 1.5

    def __init__(self, rtl: Any, handle: Any, usb: Usb, place: str, device_id: str) -> None:
        self._rtl, self._handle = rtl, handle
        self._usb, self._place = usb, place
        kind = rtl.rtlsdr_get_tuner_type(handle)
        if kind not in rtl2832u.TUNERS:
            raise RadioError("radio_failed", "its tuner is not known")
        tuner = rtl2832u.TUNERS[kind]
        self.capabilities = rtl2832u.stick(tuner, self._gains(), device_id, now())
        self._locked: bool | None = None
        self._says_lock = tuner.says_lock
        self._rate = 0
        self._blocks: collections.deque[Block] = collections.deque()
        self._news = threading.Condition()
        self._thread: threading.Thread | None = None
        self._ended = False
        #: What was heard before this moment is not delivered.
        self._not_before = 0.0
        # Kept here, because the library keeps only its address.
        self._callback = _CALLBACK(self._take)
        # This second control works on the numbers and hides an overload.
        self._do("rtlsdr_set_agc_mode", 0)

    def _gains(self) -> tuple[float, ...]:
        count = self._rtl.rtlsdr_get_tuner_gains(self._handle, None)
        tenths = (_int * max(count, 1))()
        self._rtl.rtlsdr_get_tuner_gains(self._handle, tenths)
        return tuple(sorted({value / 10 for value in tenths}))

    # --- settings ---

    def _do(self, function: str, *values: int, fine: tuple[int, ...] = (0,)) -> None:
        """Call a function that sets something."""
        with overheard() as said:
            result = getattr(self._rtl, function)(self._handle, *values)
        for line in said:
            log.info("librtlsdr: %s", line)
        if result not in fine:
            if not self._usb.there(self._place):
                raise RadioError("radio_lost")
            raise RadioError("radio_failed", f"{function}: {result}")
        if not self._says_lock:
            return
        if any("PLL not locked" in line for line in said):
            self._locked = False
        elif function in _TUNES:
            self._locked = True

    def set_sample_rate(self, samples_per_s: int) -> None:
        running = self._thread is not None
        if running:
            # The transfers are as long as the rate needs them.
            self.stop()
        try:
            self._do("rtlsdr_set_sample_rate", samples_per_s)
            self._rate = samples_per_s
        finally:
            if running:
                self.start()

    def set_frequency(self, hertz: int) -> None:
        self._do("rtlsdr_set_center_freq", hertz)

    def set_gain(self, value: float | None) -> None:
        self._do("rtlsdr_set_tuner_gain_mode", int(value is not None))
        if value is not None:
            self._do("rtlsdr_set_tuner_gain", round(value * 10))

    def set_correction(self, ppm: float) -> None:
        # -2 says that it has this value already.
        self._do("rtlsdr_set_freq_correction", round(ppm), fine=(0, -2))

    def locked(self) -> bool | None:
        return self._locked

    # --- samples ---

    def _length(self) -> int:
        """Bytes in a transfer: about 20 ms, in whole steps."""
        return _STEP * min(16, max(1, round(self._rate * 2 * _TRANSFER_S / _STEP)))

    def start(self) -> None:
        self._do("rtlsdr_reset_buffer")
        self._ended = False
        self._thread = threading.Thread(target=self._stream, args=(self._length(),), daemon=True)
        self._thread.start()

    def _stream(self, length: int) -> None:
        self._rtl.rtlsdr_read_async(self._handle, self._callback, None, _TRANSFERS, length)
        with self._news:
            self._ended = True
            self._news.notify()

    def _take(self, buffer: Any, length: int, _: Any) -> None:
        """Called by the library, on its thread. Must be quick."""
        arrived, moment = time.time_ns() // 1000, time.monotonic()
        data = ctypes.string_at(buffer, length - length % 2)
        samples = len(data) // 2
        lasted = samples / self._rate
        ends = data.count(0) + data.count(255)
        with self._news:
            if moment - lasted < self._not_before or not samples:
                return
            dropped = 0
            while (len(self._blocks) + 1) * lasted > _ROOM_S and self._blocks:
                old = self._blocks.popleft()
                dropped += old.samples + old.dropped
                if self._blocks:
                    self._blocks[0] = self._blocks[0]._replace(
                        dropped=self._blocks[0].dropped + dropped
                    )
                    dropped = 0
            self._blocks.append(
                Block(
                    data=data,
                    samples=samples,
                    start_us=arrived - round(lasted * 1_000_000),
                    dropped=dropped,
                    overload=ends > rtl2832u.OVERLOAD * len(data),
                )
            )
            self._news.notify()

    def read(self, patience_s: float) -> Block | None:
        with self._news:
            self._news.wait_for(lambda: self._blocks or self._ended, patience_s)
            if self._blocks:
                return self._blocks.popleft()
            if self._ended:
                raise RadioError("radio_lost", "the stick has stopped")
            return None

    def discard(self) -> None:
        with self._news:
            self._blocks.clear()
            self._not_before = time.monotonic() + rtl2832u.GUARD_S

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        end = time.monotonic() + _ENDING_S
        while thread.is_alive() and time.monotonic() < end:
            # It does nothing when the stream has not quite begun, so more than once.
            self._rtl.rtlsdr_cancel_async(self._handle)
            thread.join(0.02)
        if thread.is_alive():
            raise RadioError("no_answer", "the stream does not end")
        with self._news:
            self._blocks.clear()

    def close(self) -> None:
        try:
            self.stop()
        except RadioError:
            # Closing would wait for the stream. The process ends anyway.
            log.warning("the stick is left open because its stream does not end")
            return
        # The library frees it, so it must not see it a second time.
        handle, self._handle = self._handle, None
        if handle:
            self._rtl.rtlsdr_close(handle)
