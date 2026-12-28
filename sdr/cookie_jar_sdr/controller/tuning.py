"""How to set a radio so that as many decoders as possible hear something. Numbers only."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from typing import Final, NamedTuple

from ..contracts import Delivery, DeviceCapabilities
from ..link.decoders import DecoderChannel

#: So much of the band is good for a channel. Towards the edges a radio gets deaf, and what is
#: beyond them shows up there.
_USABLE: Final = 0.8
#: Many radios make a signal of their own in the middle. A channel that is narrow beside the
#: whole band is kept this far away from it. A wide one hardly notices.
_ASIDE_HZ: Final = 10_000
_NARROW: Final = 1 / 4
#: Rates that are tried besides the ends of what a radio has, in samples per second.
_RATES: Final = (
    *(250_000, 300_000, 480_000, 960_000, 1_024_000, 1_200_000, 1_536_000),
    *(1_920_000, 2_048_000, 2_400_000),
)


class Tuning(NamedTuple):
    centre_hz: int
    sample_rate_sps: int


def tune(
    channels: Sequence[DecoderChannel], offer: DeviceCapabilities | None
) -> tuple[Tuning | None, frozenset[int]]:
    """The setting, and which of the channels are heard with it, by their place in the list.

    Whoever comes first is heard for certain if the radio can hear it at all. The others are
    heard if they fit in beside those before them.
    """
    best, heard = None, list[int]()
    for place, channel in enumerate(channels):
        found = _fit([*(channels[i] for i in heard), channel], offer)
        if found is not None:
            best = found
            heard.append(place)
    return best, frozenset(heard)


def _fit(channels: Sequence[DecoderChannel], offer: DeviceCapabilities | None) -> Tuning | None:
    """The lowest rate at which all of these are heard. Less is less work, and less of what is
    strong beside them."""
    slowest = max(channel.sample_rate_sps for channel in channels)
    rates = [rate for rate in _rates(offer) if rate >= slowest]
    for rate in rates:
        centre = _centre(channels, rate, offer)
        if centre is not None:
            return Tuning(centre, rate)
    if len(channels) == 1:
        # It needs so much that it gets everything, edges and all.
        whole = channels[0]
        middle = _nearest(whole.frequency_hz, offer)
        for rate in rates:
            if rate >= whole.bandwidth_hz and _tunes(offer, middle):
                return Tuning(middle, rate)
    return None


def _rates(offer: DeviceCapabilities | None) -> list[int]:
    if offer is None:
        return list(_RATES)
    streams = [mode for mode in offer.modes if mode.delivery is Delivery.STREAM]
    ends = {
        end
        for mode in streams
        for one in mode.sample_rate
        for end in (one.low_sps, one.high_sps)
        if one.reliable
    }
    return sorted(
        rate
        for rate in {*_RATES, *ends}
        if any(mode.has_rate(rate, reliably=True) for mode in streams)
    )


def _centre(
    channels: Sequence[DecoderChannel], rate: int, offer: DeviceCapabilities | None
) -> int | None:
    low = min(channel.frequency_hz - channel.bandwidth_hz // 2 for channel in channels)
    high = max(channel.frequency_hz + channel.bandwidth_hz // 2 for channel in channels)
    middle = (low + high) // 2
    room = int(rate * _USABLE)
    if high - low > room:
        return None
    first, last = high - room // 2, low + room // 2
    for wanted in sorted(_gaps(channels), key=lambda hertz: abs(hertz - middle)):
        near = _nearest(wanted, offer)
        if first <= near <= last and _tunes(offer, near) and _is_free(near, channels, room):
            return near
    return None


def _gaps(channels: Iterable[DecoderChannel]) -> Iterator[int]:
    """Where the middle of the radio could be."""
    aside = 2 * _ASIDE_HZ
    lows, highs = [], []
    for channel in channels:
        half = channel.bandwidth_hz // 2
        lows.append(channel.frequency_hz - half)
        highs.append(channel.frequency_hz + half)
        yield lows[-1] - aside
        yield highs[-1] + aside
    yield (min(lows) + max(highs)) // 2


def _is_free(hertz: int, channels: Iterable[DecoderChannel], room: int) -> bool:
    return all(
        channel.bandwidth_hz > room * _NARROW
        or abs(hertz - channel.frequency_hz) >= channel.bandwidth_hz / 2 + _ASIDE_HZ
        for channel in channels
    )


def _nearest(hertz: int, offer: DeviceCapabilities | None) -> int:
    step = 1 if offer is None else offer.tuning_step_hz
    return round(hertz / step) * step


def _tunes(offer: DeviceCapabilities | None, hertz: int) -> bool:
    return hertz >= 0 and (offer is None or offer.tunes(hertz))
