"""Radios through SoapySDR: RTL-SDR sticks, other modules, and SoapyRemote servers.

SoapySDR can look for radios by itself, and that is not harmless. Its module for
RTL-SDR opens every stick to read the tuner, and the one for SoapyRemote connects to
every server that answers in the network. So:

* sticks are found as :mod:`.usb` finds them, without the library;
* anything else is looked for only where ``SDR_SOAPY`` says so. That is a list of
  arguments as SoapySDR knows them, with a semicolon between two radios::

      driver=remote,remote=tcp://192.0.2.5:55132; driver=espsdr,usb=1; driver=airspy

  A server is asked again only now and then, because it opens its own radios for that.
  One that takes the call and says nothing holds the library up for half a minute or for
  ever. So each question has a thread of its own, and nobody waits for it for long.

Only receiving functions of the library are declared here. A SoapyRemote server can
transmit for a client that asks for it. This one never does.
"""

from __future__ import annotations

import ctypes
import functools
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Final, NamedTuple

import msgspec

from ..contracts import (
    CorrectionRange,
    Delivery,
    DeliveryMode,
    DeviceCapabilities,
    FoundRadio,
    FrequencyRange,
    GainRange,
    GainUnit,
    LockReport,
    Operation,
    RateRange,
    RetuneBoundary,
    SampleFormat,
    Transport,
    as_plain,
    now,
)
from ..hardware import esp32, rtl2832u
from .base import Block, Driver, OpenRadio, RadioError
from .native import Function, library, overheard
from .rtlsdr import as_found
from .usb import Usb, open_here

log = logging.getLogger(__name__)

NAME: Final = "soapy"
_LIBRARY: Final = "libSoapySDR.so.0.9"
#: The module for the streaming firmware of the ESP32-S31, and how its chip is called there.
_S31: Final = "espsdr"
_S31_KEY: Final = "ESP32-S31 RX"
_S31_BY_USB: Final = frozenset({"usb", "usb_serial"})
#: What it has counted of samples that got lost.
_S31_LOST: Final = b"rx_missing_samples"
#: The only direction that is ever used.
_RECEIVE: Final = 1
_CHANNEL: Final = 0

_Pointer, _Text, _Size = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
_int, _bool, _double = ctypes.c_int, ctypes.c_bool, ctypes.c_double
_Sizes = ctypes.POINTER(_Size)


class _Pairs(ctypes.Structure):
    """``SoapySDRKwargs``."""

    _fields_ = (
        ("size", _Size),
        ("keys", ctypes.POINTER(_Text)),
        ("values", ctypes.POINTER(_Text)),
    )

    def read(self) -> dict[str, str]:
        return {
            _plain(self.keys[i]): _plain(self.values[i])
            for i in range(self.size)
            if self.keys[i] is not None
        }


class _Range(ctypes.Structure):
    """``SoapySDRRange``."""

    _fields_ = (("low", _double), ("high", _double), ("step", _double))


_SAY = ctypes.CFUNCTYPE(None, _int, _Text)
_ONE = (_Pointer, _int, _Size)  # device, direction, channel

FUNCTIONS: Final[tuple[Function, ...]] = (
    ("SoapySDR_getABIVersion", _Text, ()),
    ("SoapySDR_registerLogHandler", None, (_SAY,)),
    ("SoapySDR_listModules", ctypes.POINTER(_Text), (_Sizes,)),
    ("SoapySDRStrings_clear", None, (ctypes.POINTER(ctypes.POINTER(_Text)), _Size)),
    ("SoapySDR_free", None, (_Pointer,)),
    ("SoapySDRKwargs_set", _int, (ctypes.POINTER(_Pairs), _Text, _Text)),
    ("SoapySDRKwargs_clear", None, (ctypes.POINTER(_Pairs),)),
    ("SoapySDRKwargsList_clear", None, (ctypes.POINTER(_Pairs), _Size)),
    ("SoapySDRDevice_enumerate", ctypes.POINTER(_Pairs), (ctypes.POINTER(_Pairs), _Sizes)),
    ("SoapySDRDevice_make", _Pointer, (ctypes.POINTER(_Pairs),)),
    ("SoapySDRDevice_unmake", _int, (_Pointer,)),
    ("SoapySDRDevice_lastError", _Text, ()),
    ("SoapySDRDevice_getHardwareKey", _Pointer, (_Pointer,)),
    ("SoapySDRDevice_getNumChannels", _Size, (_Pointer, _int)),
    ("SoapySDRDevice_getNativeStreamFormat", _Pointer, (*_ONE, ctypes.POINTER(_double))),
    ("SoapySDRDevice_getStreamFormats", ctypes.POINTER(_Text), (*_ONE, _Sizes)),
    ("SoapySDRDevice_getFrequencyRange", ctypes.POINTER(_Range), (*_ONE, _Sizes)),
    ("SoapySDRDevice_getSampleRateRange", ctypes.POINTER(_Range), (*_ONE, _Sizes)),
    ("SoapySDRDevice_getGainRange", _Range, _ONE),
    ("SoapySDRDevice_hasGainMode", _bool, _ONE),
    ("SoapySDRDevice_hasFrequencyCorrection", _bool, _ONE),
    ("SoapySDRDevice_setFrequency", _int, (*_ONE, _double, ctypes.POINTER(_Pairs))),
    ("SoapySDRDevice_setSampleRate", _int, (*_ONE, _double)),
    ("SoapySDRDevice_setGainMode", _int, (*_ONE, _bool)),
    ("SoapySDRDevice_setGain", _int, (*_ONE, _double)),
    ("SoapySDRDevice_setFrequencyCorrection", _int, (*_ONE, _double)),
    ("SoapySDRDevice_readSensor", _Pointer, (_Pointer, _Text)),
    (
        "SoapySDRDevice_setupStream",
        _Pointer,
        (_Pointer, _int, _Text, _Sizes, _Size, ctypes.POINTER(_Pairs)),
    ),
    ("SoapySDRDevice_closeStream", _int, (_Pointer, _Pointer)),
    (
        "SoapySDRDevice_activateStream",
        _int,
        (_Pointer, _Pointer, _int, ctypes.c_longlong, _Size),
    ),
    ("SoapySDRDevice_deactivateStream", _int, (_Pointer, _Pointer, _int, ctypes.c_longlong)),
    (
        "SoapySDRDevice_readStream",
        _int,
        (
            *(_Pointer, _Pointer, ctypes.POINTER(_Pointer), _Size),
            *(ctypes.POINTER(_int), ctypes.POINTER(ctypes.c_longlong), ctypes.c_long),
        ),
    ),
)

#: What a read answers instead of a number of samples.
_NOTHING_YET, _LOST_SOME = -1, -4
#: Its levels from "fatal" to the least as ours. What is an error for the library, or
#: for a server that writes here too, is none of this program yet.
_LEVELS: Final = (0, 30, 30, 30, 30, 20, 10, 10, 10, 10)
#: So many of its lines are kept in this time.
_MOST_LINES: Final = 20
_LINES_S: Final = 10.0

#: Formats that signal processing reads, the least work first, and bytes for one sample.
_FORMATS: Final = (
    (SampleFormat.CU8, "CU8", 2),
    (SampleFormat.CS8, "CS8", 2),
    (SampleFormat.CS16, "CS16", 4),
    (SampleFormat.CF32, "CF32", 8),
)
_BLOCK_S: Final = 0.02
_MOST_IN_BLOCK: Final = 1 << 18
#: How long a stream may take until its first samples come.
_BEGINS_S: Final = 0.5
_PATIENCE_S: Final = 0.05
#: How long samples of the old frequency may wait in a place that nobody sees.
_UNKNOWN_S: Final = 0.5
#: How often a server is asked which radios it has.
_ASK_AGAIN_S: Final = 30.0
#: How long a search waits for the answers. What comes later counts for the next one.
_ANSWERS_S: Final = 1.0
#: After this time a question will not be answered any more.
_STUCK_S: Final = 120.0
#: More radios than any real server has. One server must not take the place of all.
_MOST_BEHIND_ONE: Final = 8

#: What may wait in our end of the connection to a server, in bytes. More than that
#: the kernel does not give without being told to.
_WINDOW: Final = 1 << 21

_ENTRY: Final = re.compile(r"[a-z:_]+=[^=,;\s]+(,[a-z:_]+=[^=,;\s]+)*\Z")


def _plain(text: bytes | None) -> str:
    """A text of the library, or of a server behind it, that a record can hold."""
    return as_plain((text or b"").decode("utf-8", "replace"))


def listed(text: str) -> tuple[str, ...]:
    """The radios in ``SDR_SOAPY``, or ``ValueError``."""
    entries = tuple(dict.fromkeys(e.strip(" ") for e in text.split(";") if e.strip(" ")))
    for entry in entries:
        wanted = dict(pair.partition("=")[::2] for pair in entry.split(","))
        if (
            not _ENTRY.match(entry)
            or len(entry) > 80
            or "driver" not in wanted
            # Without an address, the module looks for servers in the whole network.
            or (wanted["driver"] == "remote") != ("remote" in wanted)
        ):
            raise ValueError(f"SDR_SOAPY: not understood: {entry}")
        if wanted["driver"] == "rtlsdr":
            raise ValueError("SDR_SOAPY: RTL-SDR sticks are found without being listed")
        if wanted["driver"] == _S31 and ("host" in wanted) == bool(wanted.keys() & _S31_BY_USB):
            # With neither, the module calls a name that anybody on the network can answer to.
            raise ValueError("SDR_SOAPY: driver=espsdr needs either usb=1 or host=ADDRESS")
    return entries


def create(environment: Mapping[str, str]) -> Driver:
    """The driver, or a :class:`RadioError` without its library."""
    entries = listed(environment.get("SDR_SOAPY", ""))
    return SoapyDriver(library(_LIBRARY, environment, FUNCTIONS), Usb(environment), entries)


class _Lines:
    """The log of the library. A server can write into it as well, and as much as it
    likes, so only some lines at a time are kept."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until = -math.inf
        self._count = 0

    def say(self, level: int, message: bytes) -> None:
        number = _LEVELS[level] if 0 <= level < len(_LEVELS) else logging.DEBUG
        if not log.isEnabledFor(number):
            return
        with self._lock:
            before, moment = 0, time.monotonic()
            if moment >= self._until:
                before, self._count = self._count, 0
                self._until = moment + _LINES_S
            self._count += 1
            count = self._count
        if before > _MOST_LINES:
            log.warning("SoapySDR: %d more lines were left out", before - _MOST_LINES)
        if count <= _MOST_LINES:
            log.log(number, "SoapySDR: %s", _plain(message))


#: Kept for ever, because the library keeps its address.
_HANDLER: Final = _SAY(_Lines().say)


class SoapyDriver(Driver):
    """Opens a radio with the arguments that name it."""

    name = NAME

    def __init__(self, soapy: Any, usb: Usb, entries: tuple[str, ...]) -> None:
        self._soapy = soapy
        self._usb = usb
        self._entries = entries
        version = _plain(soapy.SoapySDR_getABIVersion())
        if not version.startswith("0.9"):
            raise RadioError("driver_missing", f"SoapySDR has the interface {version}")
        soapy.SoapySDR_registerLogHandler(_HANDLER)
        count = _Size()
        modules = soapy.SoapySDR_listModules(ctypes.byref(count))
        self._with_sticks = any(b"rtlsdr" in modules[i] for i in range(count.value))
        soapy.SoapySDRStrings_clear(ctypes.byref(modules), count)
        self._questions = {entry: _Question(entry) for entry in entries}

    def find(self) -> list[FoundRadio]:
        found = []
        if self._with_sticks:
            found += [as_found(stick, NAME) for stick in self._usb.sticks(rtl2832u.USB_IDS)]
        until = time.monotonic() + _ANSWERS_S
        for entry, question in self._questions.items():
            if question.is_due():
                question.ask(functools.partial(self._ask, entry))
        for question in self._questions.values():
            found += question.answer(max(0.0, until - time.monotonic()))
        self.absent = tuple(e for e, question in self._questions.items() if not question.radios)
        return found

    def _ask(self, entry: str) -> _Answer:
        """The radios behind one entry of the list. Runs in a thread, so nothing here
        may touch what belongs to the whole process, such as the error output."""
        count = _Size()
        with self._pairs(self._wanted(entry)) as pairs:
            answers = self._soapy.SoapySDRDevice_enumerate(pairs, ctypes.byref(count))
        found, nameless = [], 0
        for index in range(count.value):
            answer = answers[index].read()
            remote = "remote" in answer
            # The streaming ESP32-S31 is reached directly, by USB or by its own address.
            direct = answer.get("driver") == _S31 and not remote
            if remote and not answer.get("remote:driver"):
                # The module gives this out when it has not understood the answer.
                nameless += 1
                continue
            found.append(
                FoundRadio(
                    transport=Transport.NETWORK
                    if remote or (direct and "host" in answer)
                    else Transport.USB,
                    product=answer.get("remote:driver" if remote else "driver", ""),
                    serial=answer.get("usb_serial" if direct else "serial", ""),
                    place=entry,
                    drivers=(NAME,),
                    # Its "label" is no name of a model, because it often has the
                    # serial number in it, which not everybody may see.
                    model=answer.get("product", ""),
                )
            )
        if count.value:
            self._soapy.SoapySDRKwargsList_clear(answers, count)
        remark = f"radios named without a driver: {nameless}" if nameless else ""
        if len(found) > _MOST_BEHIND_ONE:
            remark = f"only {_MOST_BEHIND_ONE} of {len(found)} radios are used"
        return _Answer(found[:_MOST_BEHIND_ONE], remark)

    @staticmethod
    def _wanted(entry: str) -> dict[str, str]:
        return dict(pair.partition("=")[::2] for pair in entry.split(","))

    def _pairs(self, wanted: Mapping[str, str]) -> _Filled:
        return _Filled(self._soapy, wanted)

    def open(self, radio: FoundRadio, device_id: str) -> OpenRadio:
        stick = None
        if radio.product in rtl2832u.USB_IDS:
            wanted = {"driver": "rtlsdr", "serial": radio.serial}
            stick = next(
                (s for s in self._usb.sticks(rtl2832u.USB_IDS) if s.place == radio.place), None
            )
            if stick is None or (stick.product, stick.serial) != (radio.product, radio.serial):
                raise RadioError("radio_lost", "there is no such stick in this socket")
        elif radio.place in self._entries:
            wanted = self._wanted(radio.place)
            served = "remote" in wanted
            if served:
                wanted["remote:driver"] = radio.product
            if radio.serial:
                wanted["usb_serial" if wanted["driver"] == _S31 else "serial"] = radio.serial
        else:
            raise RadioError("radio_lost", "it is not in SDR_SOAPY any more")
        before = open_here()
        with self._pairs(wanted) as pairs, overheard() as said:
            device = self._soapy.SoapySDRDevice_make(pairs)
            problem = "" if device else _plain(self._soapy.SoapySDRDevice_lastError())
        _note(said, problem)
        if not device:
            if stick is None:
                raise RadioError("radio_lost", "SoapySDR did not get it open")
            raise self._usb.trouble(stick, "SoapySDR did not get it open")
        try:
            if stick is not None:
                now_open = open_here() - before
                if not now_open:
                    raise _NothingOpen("radio_failed", "the library has opened nothing")
                if now_open != {(stick.bus, stick.address)}:
                    raise RadioError("radio_busy", "another stick has the same serial number")
            return SoapyRadio(self._soapy, device, radio, device_id)
        except BaseException as exc:
            self._soapy.SoapySDRDevice_unmake(device)
            if isinstance(exc, _NothingOpen) and stick is not None:
                # The module does not look at whether librtlsdr gave it a stick.
                raise self._usb.trouble(stick, str(exc)) from None
            if isinstance(exc, ValueError | OverflowError):
                # Such as a range that ends at infinity.
                raise RadioError("radio_failed", "it says of itself what cannot be") from None
            raise


def _note(said: list[str], problem: str) -> None:
    """What the library and its modules have said about a call goes to the log."""
    for line in said:
        log.info("SoapySDR: %s", line)
    if problem:
        log.warning("SoapySDR: %s", problem)


class _NothingOpen(RadioError):
    """The library says that a stick is open, and none is."""


class _Answer(NamedTuple):
    """What the library says to one entry of the list."""

    radios: list[FoundRadio]
    #: For the log.
    remark: str = ""


class _Question:
    """What one entry of the list was last found to mean."""

    def __init__(self, entry: str) -> None:
        self._entry = entry
        self._remark = ""
        self.radios: list[FoundRadio] = []
        self._thread: threading.Thread | None = None
        self._asked = -math.inf

    def is_due(self) -> bool:
        silent = time.monotonic() - self._asked
        if self._thread is not None and self._thread.is_alive():
            if silent > _STUCK_S:
                # A thread in a library cannot be stopped, but a process can. The agent
                # starts another one.
                raise RuntimeError("a question to a radio server is never answered")
            return False
        return silent >= _ASK_AGAIN_S

    def ask(self, work: Callable[[], _Answer]) -> None:
        def answer() -> None:
            self.radios, remark = work()
            if remark not in ("", self._remark):
                log.warning("SDR_SOAPY: %s: %s", self._entry, remark)
            self._remark = remark

        self._asked = time.monotonic()
        self._thread = threading.Thread(target=answer, daemon=True)
        self._thread.start()

    def answer(self, patience_s: float) -> list[FoundRadio]:
        """The newest answer, after a short wait for a newer one."""
        if self._thread is not None:
            self._thread.join(patience_s)
        return self.radios


class _Filled:
    """Arguments for the library. Made one by one, so that no value, such as a serial
    number from a server, can become another argument."""

    def __init__(self, soapy: Any, wanted: Mapping[str, str]) -> None:
        self._soapy = soapy
        self._pairs = _Pairs()
        for key, value in wanted.items():
            soapy.SoapySDRKwargs_set(ctypes.byref(self._pairs), key.encode(), value.encode())

    def __enter__(self) -> Any:
        return ctypes.byref(self._pairs)

    def __exit__(self, *_: object) -> None:
        self._soapy.SoapySDRKwargs_clear(ctypes.byref(self._pairs))


class SoapyRadio(OpenRadio):
    """An open radio of any kind that SoapySDR knows."""

    silence_s = 2.0

    def __init__(self, soapy: Any, device: Any, radio: FoundRadio, device_id: str) -> None:
        self._soapy, self._device = soapy, device
        self._stream: Any = None
        #: Whether the gain is a step of a tuner that we know, reached by whole decibels.
        self._whole = False
        if soapy.SoapySDRDevice_getNumChannels(device, _RECEIVE) < 1:
            raise RadioError("radio_failed", "it does not receive")
        self._remote = radio.transport is Transport.NETWORK
        #: Whether it counts itself what gets lost on the way.
        self._counts = False
        self.capabilities = self._ask(radio, device_id)
        (mode,) = self.capabilities.modes
        self._format, self._name, self._size = next(
            entry for entry in _FORMATS if entry[0] is mode.sample_format
        )
        self._rate = 0
        self._not_before = 0.0
        #: When the last samples came, and whether some were lost since.
        self._heard_until = 0.0
        self._hole = False
        #: Whether samples have come since the stream was started.
        self._flows = False

    # --- what it offers ---

    def _text(self, pointer: Any) -> str:
        """A text that the library has made for us."""
        if not pointer:
            return ""
        text = _plain(ctypes.string_at(pointer))
        self._soapy.SoapySDR_free(pointer)
        return text

    def _ranges(self, function: str) -> list[tuple[int, int]]:
        count = _Size()
        ranges = getattr(self._soapy, function)(
            self._device, _RECEIVE, _CHANNEL, ctypes.byref(count)
        )
        found = [(math.ceil(ranges[i].low), math.floor(ranges[i].high)) for i in range(count.value)]
        if count.value:
            self._soapy.SoapySDR_free(ranges)
        return sorted({(low, high) for low, high in found if 0 <= low <= high})

    def _formats(self) -> tuple[SampleFormat, float | None]:
        """The radio's own format if we read it, or else the one with the least work."""
        scale = _double()
        own = self._text(
            self._soapy.SoapySDRDevice_getNativeStreamFormat(
                self._device, _RECEIVE, _CHANNEL, ctypes.byref(scale)
            )
        )
        for known, name, _ in _FORMATS:
            if own == name:
                return known, scale.value if scale.value > 0 else None
        count = _Size()
        names = self._soapy.SoapySDRDevice_getStreamFormats(
            self._device, _RECEIVE, _CHANNEL, ctypes.byref(count)
        )
        offered = {_plain(names[i]) for i in range(count.value)}
        self._soapy.SoapySDRStrings_clear(ctypes.byref(names), count)
        for known, name, _ in reversed(_FORMATS):
            if name in offered:
                return known, None
        raise RadioError("radio_failed", "it has no format of samples that is known here")

    def _gains(self) -> tuple[float, ...]:
        values = self._soapy.SoapySDRDevice_getGainRange(self._device, _RECEIVE, _CHANNEL)
        # Without a step, any value goes. Some modules take whole decibels only.
        step = values.step if values.step > 0 else 1.0
        low = values.low if values.step > 0 else math.ceil(values.low)
        count = int((values.high - low) / step + 1e-6) + 1 if values.high >= low else 1
        while count > 256:
            step, count = step * 2, (count + 1) // 2
        return tuple(round(low + i * step, 2) for i in range(count))

    def _ask(self, radio: FoundRadio, device_id: str) -> DeviceCapabilities:
        """Ask the radio for everything. Nothing is assumed, except where the module for
        RTL-SDR sticks is known to promise too much."""
        soapy, device = self._soapy, self._device
        chip = self._text(soapy.SoapySDRDevice_getHardwareKey(device))
        if chip == _S31_KEY and radio.product == _S31:
            return self._ask_s31(radio, device_id)
        rates = self._ranges("SoapySDRDevice_getSampleRateRange")
        frequencies = self._ranges("SoapySDRDevice_getFrequencyRange")
        limitations = []
        is_stick = radio.product == "rtlsdr" or radio.product in rtl2832u.USB_IDS
        if is_stick:
            limitations.append("Above 2.4 MHz at once, samples may be lost.")
            tuner = next((t for t in rtl2832u.TUNERS.values() if t.name == chip), None)
            if tuner is None:
                raise RadioError("radio_failed", "its tuner is not known")
            self._whole = tuner.says_lock
            gains = rtl2832u.WHOLE_GAINS if self._whole else ()
            # The module promises frequencies that only other sticks receive.
            frequencies = [(low * 10**6, high * 10**6) for low, high in tuner.ranges]
            if not self._whole:
                # The module says how strong these amplify, and then sets another value.
                self._do("SoapySDRDevice_setGainMode", True)
                limitations.append("SoapySDR cannot set the gain of its tuner. It is automatic.")
        else:
            gains = self._gains()
        if not rates or not frequencies:
            raise RadioError("radio_failed", "it does not say what it receives")
        if self._remote:
            limitations.append("Its samples cross the network, and nothing encrypts them.")
        limitations.append("Does not say when its tuner fails to hold a frequency.")
        sample_format, scale = self._formats()
        operations = [Operation.CAPTURE, Operation.SET_FREQUENCY, Operation.SET_SAMPLE_RATE]
        if len(gains) > 1:
            operations.append(Operation.SET_GAIN)
        corrects = soapy.SoapySDRDevice_hasFrequencyCorrection(device, _RECEIVE, _CHANNEL)
        if corrects:
            operations.append(Operation.SET_CORRECTION)
        guard = rtl2832u.GUARD_S if is_stick and not self._remote else _UNKNOWN_S
        return DeviceCapabilities(
            device_id=device_id,
            reported_at=now(),
            transport=radio.transport,
            chip=chip,
            operations=tuple(operations),
            modes=(
                DeliveryMode(
                    delivery=Delivery.STREAM,
                    sample_format=sample_format,
                    full_scale=scale,
                    sample_rate=self._reliably(rates[:32], is_stick),
                    widest_span_hz=rates[-1][1],
                    continuous_capture=True,
                    complete=True,
                ),
            ),
            frequency=tuple(
                FrequencyRange(low_hz=low, high_hz=high) for low, high in frequencies[:32]
            ),
            gain=GainRange(
                unit=GainUnit.DB,
                values=gains,
                automatic=soapy.SoapySDRDevice_hasGainMode(device, _RECEIVE, _CHANNEL),
            )
            if len(gains) > 1
            else None,
            correction=CorrectionRange(low_ppm=-200, high_ppm=200) if corrects else None,
            lock_report=LockReport.UNKNOWN,
            retune_boundary=RetuneBoundary.UNKNOWN
            if guard == _UNKNOWN_S
            else RetuneBoundary.GUARD_TIME,
            retune_guard_s=guard,
            limitations=tuple(limitations),
        )

    def _ask_s31(self, radio: FoundRadio, device_id: str) -> DeviceCapabilities:
        """The streaming firmware of the ESP32-S31. What is known of it is written down, and
        it says itself which rates and gains it has."""
        self._counts = "driver=remote" not in radio.place
        known = esp32.s31_stream(radio.transport, device_id, now())
        rates = self._ranges("SoapySDRDevice_getSampleRateRange")
        gains = self._gains()
        (mode,) = known.modes
        offered = tuple(one for one in mode.sample_rate if (one.low_sps, one.high_sps) in rates)
        if not offered or len(gains) < 2:
            raise RadioError("radio_failed", "it does not say what it receives")
        return msgspec.structs.replace(
            known,
            modes=(
                msgspec.structs.replace(
                    mode,
                    sample_rate=offered,
                    widest_span_hz=offered[-1].high_sps,
                    full_scale=128.0,
                ),
            ),
            gain=GainRange(
                unit=GainUnit.INDEX,
                values=gains,
                automatic=self._soapy.SoapySDRDevice_hasGainMode(self._device, _RECEIVE, _CHANNEL),
            ),
            limitations=(
                *known.limitations,
                *(
                    ("Its samples cross the network, and nothing encrypts them.",)
                    if self._remote
                    else ()
                ),
            ),
        )

    @staticmethod
    def _reliably(rates: list[tuple[int, int]], is_stick: bool) -> tuple[RateRange, ...]:
        """The rates, and where samples get lost, those apart."""
        limit = rtl2832u.RELIABLE_SPS if is_stick else rates[-1][1]
        found = []
        for low, high in rates:
            if low <= limit:
                found.append(RateRange(low_sps=max(low, 1), high_sps=min(high, limit)))
            if high > limit:
                found.append(RateRange(low_sps=max(low, limit + 1), high_sps=high, reliable=False))
        return tuple(found)

    # --- settings ---

    def _do(self, function: str, *values: Any) -> None:
        with overheard() as said:
            result = getattr(self._soapy, function)(self._device, _RECEIVE, _CHANNEL, *values)
            problem = _plain(self._soapy.SoapySDRDevice_lastError()) if result != 0 else ""
        _note(said, problem)
        if result != 0:
            raise RadioError("radio_failed", f"{function}: {result}")

    def set_sample_rate(self, samples_per_s: int) -> None:
        running = self._stream is not None
        if running:
            self.stop()
        try:
            self._do("SoapySDRDevice_setSampleRate", float(samples_per_s))
            self._rate = samples_per_s
        finally:
            if running:
                self.start()

    def set_frequency(self, hertz: int) -> None:
        # SoapySDR hands what is left after tuning to the next part of a radio. For most
        # that is the correction in ppm, which would be set to 0 by this.
        with _Filled(self._soapy, {"CORR": "IGNORE"}) as pairs:
            self._do("SoapySDRDevice_setFrequency", float(hertz), pairs)

    def set_gain(self, value: float | None) -> None:
        gain = self.capabilities.gain
        if gain is not None and gain.automatic:
            self._do("SoapySDRDevice_setGainMode", value is None)
        if value is not None:
            self._do("SoapySDRDevice_setGain", float(math.floor(value)) if self._whole else value)

    def set_correction(self, ppm: float) -> None:
        self._do("SoapySDRDevice_setFrequencyCorrection", ppm)

    # --- samples ---

    def start(self) -> None:
        self._flows = self._hole = False
        self._lost = 0
        self._heard_until = time.monotonic()
        self._count = max(1024, min(_MOST_IN_BLOCK, int(self._rate * _BLOCK_S)))
        self._buffer = ctypes.create_string_buffer(self._count * self._size)
        # Over the network by TCP: this end calls, so no port is opened here, and
        # nothing is lost on the way.
        wanted = (
            {"remote:prot": "tcp", "remote:window": str(_WINDOW)}
            if self._remote
            else {"bufflen": str(self._transfer())}
        )
        channels = (_Size * 1)(_CHANNEL)
        with _Filled(self._soapy, wanted) as pairs, overheard() as said:
            self._stream = self._soapy.SoapySDRDevice_setupStream(
                self._device, _RECEIVE, self._name.encode(), channels, 1, pairs
            )
            result = (
                self._soapy.SoapySDRDevice_activateStream(self._device, self._stream, 0, 0, 0)
                if self._stream
                else -1
            )
            problem = _plain(self._soapy.SoapySDRDevice_lastError()) if result != 0 else ""
        _note(said, problem)
        if result != 0:
            raise RadioError("radio_failed", "the stream does not begin")

    def _transfer(self) -> int:
        """Bytes in one transfer from a stick, which other modules do not read."""
        return 16_384 * max(1, min(16, round(self._rate * 2 * _BLOCK_S / 16_384)))

    def _read(self, at: int, patience_s: float) -> int:
        """Read some samples to this place in the buffer. The result can be negative."""
        place = _Pointer(ctypes.addressof(self._buffer) + at * self._size)
        flags, moment = _int(), ctypes.c_longlong()
        result: int = self._soapy.SoapySDRDevice_readStream(
            self._device,
            self._stream,
            ctypes.byref(place),
            self._count - at,
            ctypes.byref(flags),
            ctypes.byref(moment),
            int(patience_s * 1_000_000),
        )
        self._flows |= result > 0
        return result

    def read(self, patience_s: float) -> Block | None:
        if not self._stream:
            # SoapyRemote reads from the address 0 then.
            raise RadioError("radio_failed", "it does not deliver")
        end = time.monotonic() + patience_s
        have = dropped = 0
        while have < self._count:
            got = self._read(have, max(0.0, end - time.monotonic()))
            moment = time.monotonic()
            if got > 0:
                if moment - got / self._rate >= self._not_before:
                    if self._hole:
                        dropped = self._missing(moment - got / self._rate)
                        self._hole = False
                    have += got
                    self._heard_until = moment
            elif got == _LOST_SOME:
                self._hole = True
                if have:
                    break  # what comes next belongs behind the hole
            elif got not in (0, _NOTHING_YET):
                raise RadioError("radio_lost", f"the stream has ended: {got}")
            if moment >= end:
                break
        if not have:
            return None
        data = self._buffer.raw[: have * self._size]
        return Block(
            data=data,
            samples=have,
            start_us=time.time_ns() // 1000 - have * 1_000_000 // self._rate,
            dropped=dropped,
            overload=self._format is SampleFormat.CS8
            and data.count(b"\x7f") + data.count(b"\x80") > rtl2832u.OVERLOAD * len(data),
        )

    def _missing(self, began: float) -> int:
        """How many samples got lost before those that began at this moment."""
        if self._counts:
            said = self._text(self._soapy.SoapySDRDevice_readSensor(self._device, _S31_LOST))
            if said.isdecimal():
                before, self._lost = self._lost, int(said)
                return max(1, self._lost - before)
        # Nobody says how many there were, so the clock has to.
        return max(1, round((began - self._heard_until) * self._rate))

    def discard(self) -> None:
        # What waits already is read without being looked at.
        until = time.monotonic() + self.capabilities.retune_guard_s
        while self._stream and time.monotonic() < until and self._read(0, 0.0) > 0:
            pass
        self._not_before, self._heard_until, self._hole = until, until, False

    def stop(self) -> None:
        end = time.monotonic() + _BEGINS_S
        while self._stream and not self._flows and time.monotonic() < end:
            # The module for sticks starts a thread. If that has not begun to read when it
            # is told to end, the module waits for it for ever. This holds for a server too.
            if self._read(0, _PATIENCE_S) not in (0, _NOTHING_YET, _LOST_SOME):
                break
        stream, self._stream = self._stream, None
        if stream:
            with overheard():
                self._soapy.SoapySDRDevice_deactivateStream(self._device, stream, 0, 0)
                self._soapy.SoapySDRDevice_closeStream(self._device, stream)

    def close(self) -> None:
        self.stop()
        device, self._device = self._device, None
        if device:
            with overheard():
                self._soapy.SoapySDRDevice_unmake(device)
