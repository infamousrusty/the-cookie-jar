"""Sound with a known content, and what became of it."""

from __future__ import annotations

import numpy as np

from cookie_jar_sdr.contracts import ReceiveMode as M
from cookie_jar_sdr.contracts.streaming import AudioChannel
from cookie_jar_sdr.drivers.simulated import Signal
from cookie_jar_sdr.dsp.channel import Band, Channel
from cookie_jar_sdr.dsp.demod import demodulator, rate_for

CENTRE = 100_000_000
#: A width that fits each mode.
WIDTHS = {M.AM: 9_000, M.NFM: 12_500, M.WFM: 200_000, M.USB: 2_800, M.LSB: 2_800, M.CW: 500}


def channel(mode, frequency_hz=CENTRE + 300_000, width_hz=None, **more):
    return AudioChannel(
        frequency_hz=frequency_hz, mode=mode, bandwidth_hz=width_hz or WIDTHS[mode], **more
    )


def sent(mode, seconds, rate, *, offset_hz=300_000.0, dbfs=-20.0, tone_hz=1_000.0):
    """A station that sends a tone, as the radio hears it."""
    station = Signal(hz=0, dbfs=dbfs, mode=mode, tone_hz=tone_hz)
    times = np.arange(int(seconds * rate)) / rate
    return 10 ** (dbfs / 20) * station.wave(offset_hz, times)


def noise(count, dbfs, seed=1):
    """Noise of this power in all that is heard."""
    parts = np.random.default_rng(seed).normal(0, np.sqrt(0.5), (count, 2)) @ np.array([1, 1j])
    return 10 ** (dbfs / 20) * parts


def heard(samples, wanted, rate, centre_hz=CENTRE, block=48_000):
    """The sound of this channel, its rate, and what makes it."""
    band = Band(rate)
    low, high = wanted.band
    cut = Channel(
        band,
        offset_hz=(low + high) / 2 - centre_hz,
        width_hz=wanted.bandwidth_hz,
        rate_sps=rate_for(wanted, rate),
    )
    way, sound = demodulator(wanted, cut.rate_sps, cut.piece), []
    for first in range(0, len(samples), block):
        for piece in band.feed(samples[first : first + block].astype(np.complex64)):
            sound.append(way.feed(way.heard(cut.cut(piece))))
    return np.concatenate(sound), way.sound_sps, way


def tone_in(sound, rate, hertz):
    """How loud this tone is, and how far above everything else, in decibels."""
    times = np.arange(len(sound)) / rate
    turned = 2 * np.pi * hertz * times
    parts = np.stack([np.cos(turned), np.sin(turned)], axis=1)
    fit = parts @ np.linalg.lstsq(parts, sound, rcond=None)[0]
    rest = np.mean((sound - fit) ** 2)
    return np.sqrt(2 * np.mean(fit**2)), 10 * np.log10(np.mean(fit**2) / rest)
