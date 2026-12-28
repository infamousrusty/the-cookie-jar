"""How a radio is set for several decoders at once."""

from __future__ import annotations

import itertools

import pytest
from air import offer as capabilities
from decoding import channel_of

from cookie_jar_sdr.controller.tuning import tune
from cookie_jar_sdr.link.decoders import DecoderChannel

SENSORS, SHIPS, AIRCRAFT = (channel_of(kind) for kind in ("rtl433", "ais", "adsb"))
BEACONS = channel_of("aprs")


def a_channel(frequency_hz, bandwidth_hz=12_000, sample_rate_sps=48_000):
    return DecoderChannel(
        frequency_hz=frequency_hz, bandwidth_hz=bandwidth_hz, sample_rate_sps=sample_rate_sps
    )


def is_heard(channel, tuning):
    """With room to the edges, and nothing of the radio's own in the middle of it."""
    aside = abs(channel.frequency_hz - tuning.centre_hz)
    half = channel.bandwidth_hz / 2
    whole = aside + half <= 0.4 * tuning.sample_rate_sps
    return whole and (aside > half or channel.bandwidth_hz > 0.2 * tuning.sample_rate_sps)


@pytest.mark.parametrize("offer", [None, capabilities()])
def test_one_that_needs_the_whole_band_gets_it(offer):
    tuning, heard = tune([AIRCRAFT], offer)
    assert tuning == (1_090_000_000, 2_400_000)
    assert heard == {0}


@pytest.mark.parametrize("offer", [None, capabilities()])
@pytest.mark.parametrize("one", [SENSORS, SHIPS, BEACONS, channel_of("rtl433", 1)])
def test_a_channel_lies_beside_the_middle(offer, one):
    tuning, heard = tune([one], offer)
    assert heard == {0}
    assert is_heard(one, tuning)


def test_those_that_fit_together_are_heard_together():
    some = [a_channel(100_000_000 + n * 300_000) for n in range(5)]
    tuning, heard = tune(some, None)
    assert heard == {0, 1, 2, 3, 4}
    assert all(is_heard(one, tuning) for one in some)
    # Not faster than is needed.
    assert tuning.sample_rate_sps <= 1_920_000


def test_who_comes_first_is_heard_for_certain():
    for some in itertools.permutations([SENSORS, SHIPS, AIRCRAFT, BEACONS]):
        tuning, heard = tune(some, None)
        assert heard == {0}
        assert tuning == tune(some[:1], None)[0]
    near = a_channel(SENSORS.frequency_hz + 700_000)
    assert tune([SENSORS, AIRCRAFT, near], None)[1] == {0, 2}


def test_what_the_radio_does_not_hear_is_left_out():
    offer = capabilities()
    high = max(one.high_hz for one in offer.frequency)
    beyond = a_channel(high + 10_000_000)
    assert tune([beyond], offer) == (None, frozenset())
    tuning, heard = tune([beyond, SHIPS], offer)
    assert heard == {1}
    assert is_heard(SHIPS, tuning)
    assert tune([], offer) == (None, frozenset())
