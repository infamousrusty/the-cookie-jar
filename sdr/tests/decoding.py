"""Decoders without a platform: a channel out of a band, and the way to a program and back."""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
import sys
import time
from pathlib import Path

import numpy as np
from signals import as_bytes

from cookie_jar_sdr.contracts import DecoderLimits, ReceiverConfiguration, SampleFormat
from cookie_jar_sdr.decoders import program as program_module
from cookie_jar_sdr.decoders.service import decode_as
from cookie_jar_sdr.dsp.pipeline import _Setting
from cookie_jar_sdr.dsp.tap import Tap
from cookie_jar_sdr.dsp.workers import Workers
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.link.decoders import DecoderChannel, DecoderWork, WorkerIs
from cookie_jar_sdr.link.samples import Heard, Tuned
from cookie_jar_sdr.runtime import Paths

RADIO = "d_" + "0" * 26
#: Where the real programs are, if they are there.
PROGRAMS = os.environ.get("SDR_TEST_DECODERS")


def _others():
    """How much is at work here that has nothing to do with a decoder.

    Each decoder has a user of its own, and the kernel counts all that a user has. In a test
    that is also the test itself, and whatever else is at work on the machine."""
    count = 0
    for one in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            if one.stat().st_uid == os.getuid():
                count += len(os.listdir(one / "task"))
    return count


#: Room for them, and for what they still begin.
OTHERS = _others() + 1000
program_module._PROCESSES += OTHERS


def channel_of(kind, at=0):
    """The channel that the decoder of this kind wants."""
    known = KINDS[kind]
    place = known.published.places[at]
    return DecoderChannel(
        frequency_hz=place.frequency_hz,
        bandwidth_hz=place.bandwidth_hz,
        sample_rate_sps=place.sample_rate_sps,
        sound=known.wants_sound,
    )


def work_of(kind, at=0, every_s=0.0, **limits):
    return DecoderWork(
        kind=kind, channel=channel_of(kind, at), limits=DecoderLimits(**limits), every_s=every_s
    )


def tuned(rate, centre_hz, **more):
    return Tuned(
        configuration=ReceiverConfiguration(
            device_id=RADIO, run=1, revision=1, centre_hz=centre_hz, sample_rate_sps=rate, **more
        ),
        sample_format=SampleFormat.CS16,
    )


def frames(samples, wanted, rate, centre_hz, *, block=None, start_us=0, holes=()):
    """What a decoder gets of these samples. Before the pieces in ``holes`` so many samples
    are lost."""
    setting, tap = _Setting(tuned(rate, centre_hz), {}), Tap(wanted)
    tap.enter(setting)
    if tap.problem is not None:
        raise tap.problem
    out, step, passed = [], block or rate // 50, 0
    for at, first in enumerate(range(0, len(samples), step)):
        lost = dict(holes).get(at, 0)
        passed += lost
        data = memoryview(as_bytes(samples[first : first + step], "<i2", 0, 32_767))
        moment = start_us + (first + passed) * 1_000_000 // rate
        heard = Heard(data, moment, lost, overload=False)
        piece = setting.hear(heard)
        for spectrum in setting.band.feed(piece, lost):
            out.append(tap.feed(spectrum))
        list(setting.spectrometer.feed(piece, lost, overload=False))
    return [frame for frame in out if frame is not None]


def program(folder: Path, name: str, text: str) -> None:
    """A program that stands in for a real one. It is written in Python."""
    file = folder / name
    file.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n{text}\n", encoding="utf-8")
    file.chmod(file.stat().st_mode | stat.S_IXUSR)


class Way:
    """``dsp`` and one decoder, with everything that the controller would hear."""

    def __init__(self, run: Path, kind: str, version: str = "", strays=None) -> None:
        self.kind = kind
        self.told = []
        self.paths = Paths(state=run, run=run)
        self.paths.decoder_socket(kind).parent.mkdir()
        self.workers = Workers(self.paths, (kind,), time.monotonic, self.told.append)
        self._version = version
        self._strays = strays
        self._decoder: asyncio.Task[None] | None = None

    async def __aenter__(self):
        await self.workers.start()
        self.come()
        return self

    async def __aexit__(self, *_):
        await self.go()
        await self.workers.stop()

    def come(self):
        self._decoder = asyncio.create_task(
            decode_as(self.paths, self.kind, self._version, self._strays)
        )

    async def go(self):
        if self._decoder is not None:
            self._decoder.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._decoder
            self._decoder = None

    async def send(self, pieces, number=1, faster=20.0):
        """These frames, faster than they were heard, and not so fast that some are lost."""
        for piece in pieces:
            self.workers.show(number, piece)
            await asyncio.sleep(0.06 / faster)

    @property
    def readings(self):
        return [one for m in self.told if not isinstance(m, WorkerIs) for one in m.readings]

    @property
    def state(self):
        return next((m for m in reversed(self.told) if isinstance(m, WorkerIs)), None)


def nothing(seconds, rate, level_dbfs=-60, seed=5):
    """What a radio hears where nobody sends."""
    parts = np.random.default_rng(seed).normal(0, np.sqrt(0.5), (round(seconds * rate), 2))
    return (10 ** (level_dbfs / 20) * (parts @ np.array([1, 1j]))).astype(np.complex64)
