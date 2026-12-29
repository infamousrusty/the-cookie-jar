"""How much of a processor core the signal processing takes on this machine.

``python -m cookie_jar_sdr.dsp.measure`` makes two seconds of samples and works them out
in several ways, each as fast as it can. The time that takes, in percent of the two
seconds, is what this part of the work costs. At the end the samples go the way that those
of a radio go, at the speed of a radio, and that is the load that one causes.
``docs/sdr/DSP_PIPELINE.md`` has the figures of our machines.
"""

from __future__ import annotations

import argparse
import platform
import socket
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

import numpy as np

from ..contracts import (
    IdKind,
    ReceiveMode,
    ReceiverConfiguration,
    SampleFormat,
    SpectrumView,
    Window,
    new_id,
)
from ..contracts.streaming import AudioChannel, Size
from ..link.samples import Tuned, samples_head, tuned_piece
from .channel import Band, Channel, Spectrum
from .convert import Samples, converter
from .demod import demodulator, rate_for
from .detect import noise_floor
from .memory import keep_memory
from .pipeline import Pipeline, encoded
from .spectrum import Spectrometer

_BLOCK_S: Final = 0.02
#: The middle one of so many counts, because the machine has other work as well.
_ATTEMPTS: Final = 5
_ALL: Final = "One radio in one console, 4,096 points, all of it"
_ALL_WITH_SOUND: Final = "The same, and somebody listens to a broadcasting station"
_CENTRE_HZ: Final = 100_000_000
#: What there is to listen to, with its usual width.
_HEARD: Final = {
    "a two-way radio": (ReceiveMode.NFM, 12_500),
    "a broadcasting station": (ReceiveMode.WFM, 200_000),
    "a sideband": (ReceiveMode.USB, 2_700),
    "an aircraft radio": (ReceiveMode.AM, 8_000),
}

Work = Callable[[], None]


def _made(rate: int, seconds: float) -> list[bytes]:
    """Noise with a carrier, as an RTL-SDR stick would give it, in blocks."""
    random = np.random.default_rng(1)
    block = int(rate * _BLOCK_S)
    count = round(seconds / _BLOCK_S) * block
    parts = random.normal(127.5, 8.0, 2 * count)
    turns = 2 * np.pi * 0.1 * np.arange(count)
    parts[0::2] += 40 * np.cos(turns)
    parts[1::2] += 40 * np.sin(turns)
    raw = np.clip(np.rint(parts), 0, 255).astype(np.uint8).tobytes()
    return [raw[i : i + 2 * block] for i in range(0, len(raw), 2 * block)]


def _spectrum(rate: int, blocks: list[Samples], size: Size, frames_per_s: int) -> Work:
    view = SpectrumView(size=size, window=Window.BLACKMAN_HARRIS, frames_per_s=frames_per_s)

    def work() -> None:
        meter = Spectrometer[int](rate)
        meter.watch(1, view)
        for block in blocks:
            for _, line in meter.feed(block):
                noise_floor(line.power, line.looks)
                encoded(line.power)

    return work


def _channel(rate: int, mode: ReceiveMode, width_hz: int) -> AudioChannel:
    return AudioChannel(
        frequency_hz=_CENTRE_HZ + rate // 10, mode=mode, bandwidth_hz=width_hz, squelch_dbfs=-100
    )


def _hearing(band: Band, spectra: list[Spectrum], wanted: AudioChannel) -> Work:
    channel = Channel(
        band,
        offset_hz=sum(wanted.band) / 2 - _CENTRE_HZ,
        width_hz=wanted.bandwidth_hz,
        rate_sps=rate_for(wanted, band.rate),
    )
    way = demodulator(wanted, channel.rate_sps, channel.piece)

    def work() -> None:
        for spectrum in spectra:
            way.feed(way.heard(channel.cut(spectrum)))

    return work


def _works(rate: int, raw: list[bytes]) -> dict[str, Work]:
    """What there is to do for a radio, each by itself."""
    convert = converter(SampleFormat.CU8)
    blocks = [convert(block) for block in raw]
    band = Band(rate)
    spectra = [spectrum for block in blocks for spectrum in band.feed(block)]
    narrow = Channel(band, offset_hz=rate / 10, width_hz=12_500, rate_sps=48_000)

    def convert_all() -> None:
        for block in raw:
            convert(block)

    def transform_all() -> None:
        band = Band(rate)
        for block in blocks:
            for _ in band.feed(block):
                pass

    def cut_all() -> None:
        for spectrum in spectra:
            narrow.cut(spectrum)

    return {
        "Conversion from 8-bit samples": convert_all,
        "Spectrum of every sample, 1,024 points, 25 lines a second": _spectrum(
            rate, blocks, 1024, 25
        ),
        "Spectrum of every sample, 4,096 points, 25 lines a second": _spectrum(
            rate, blocks, 4096, 25
        ),
        "Spectrum of every sample, 65,536 points, 25 lines a second": _spectrum(
            rate, blocks, 65_536, 25
        ),
        "The band for all channels, once": transform_all,
        "Each channel of 12.5 kHz": cut_all,
        **{
            f"Each one who listens to {what}": _hearing(band, spectra, _channel(rate, mode, width))
            for what, (mode, width) in _HEARD.items()
        },
    }


def measured(rate: int, seconds: float) -> dict[str, float]:
    """The share of a core that each of them takes."""
    found = {}
    for name, work in _works(rate, _made(rate, seconds)).items():
        work()
        times = []
        for _ in range(_ATTEMPTS):
            begin = time.process_time()
            work()
            times.append(time.process_time() - begin)
        found[name] = sorted(times)[_ATTEMPTS // 2] / seconds
    raw = _made(rate, seconds)
    found[_ALL] = _as_a_radio(rate, raw) / seconds
    station = _channel(rate, *_HEARD["a broadcasting station"])
    found[_ALL_WITH_SOUND] = _as_a_radio(rate, raw, station) / seconds
    return found


def _as_a_radio(rate: int, raw: list[bytes], heard: AudioChannel | None = None) -> float:
    """The seconds of work for one open radio and one console: the thread as it is in the
    service, from the socket to the finished frames."""
    settings = ReceiverConfiguration(
        device_id=new_id(IdKind.DEVICE),
        centre_hz=_CENTRE_HZ,
        sample_rate_sps=rate,
        run=1,
        revision=1,
    )
    with tempfile.TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
        path = Path(folder) / "samples.sock"
        listener.bind(str(path))
        listener.listen(1)
        thread = Pipeline(path, settings.device_id, settings.run, lambda *_: None)
        thread.watch(1, SpectrumView(peaks=10))
        if heard is not None:
            thread.watch(2, heard)
        thread.start()
        radio, _ = listener.accept()
        with radio:
            for part in tuned_piece(Tuned(configuration=settings, sample_format=SampleFormat.CU8)):
                radio.sendall(part)
            both, ours, due = time.process_time(), time.thread_time(), time.monotonic()
            for block in raw:
                time.sleep(max(0.0, due - time.monotonic()))
                due += _BLOCK_S
                radio.sendall(samples_head(len(block), start_us=0, lost=0, overload=False))
                radio.sendall(block)
        thread.join(5)
        return (time.process_time() - both) - (time.thread_time() - ours)


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="measure", description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--rate", type=int, default=2_400_000, help="samples per second")
    parser.add_argument("--seconds", type=float, default=2.0, help="how much to work out")
    parser.add_argument("--most", type=float, help="fail if a radio in a console takes more")
    chosen = parser.parse_args(arguments)
    keep_memory()
    print(f"{platform.machine()}, {chosen.rate:,} samples per second, share of one core:")
    shares = measured(chosen.rate, chosen.seconds)
    for name, share in shares.items():
        print(f"{100 * share:6.1f} %  {name}")
    if chosen.most is not None and 100 * shares[_ALL] > chosen.most:
        print(f"That is more than {chosen.most} %.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
