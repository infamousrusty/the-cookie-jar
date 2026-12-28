"""Every driver is asked the same questions here."""

from __future__ import annotations

import itertools
import os
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import msgspec
import pytest
from rigs import DEVICE, SIGNAL_DBFS, SIGNAL_HZ, WAYS, Rig, begin, gain, hear, next_block, rig

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.agent.meter import Meter
from cookie_jar_sdr.drivers import DRIVERS, TITLES, RadioError, usb

#: What one line of the spectrum is wide, and what a tuner is off by its own steps.
NEAR_HZ = 100
NEAR_DB = 0.6


@pytest.fixture(params=WAYS)
def way(request, monkeypatch) -> Iterator[Rig]:
    with tempfile.TemporaryDirectory(prefix="sdr-") as folder:
        monkeypatch.setenv("STAND_IN", folder)
        with rig(request.param, Path(folder)) as made:
            yield made


def test_every_driver_is_among_those_that_are_asked():
    # An ESP32 hears neither at these frequencies nor without a break. ``test_espsdr`` asks it.
    asked = {way.partition("-")[0] for way in WAYS} | {"espsdr"}
    assert asked == set(DRIVERS) == set(TITLES)


def test_a_search_finds_the_radio_and_opens_nothing(way):
    first = way.found()
    assert c.checked(first) == first
    assert first.drivers == (way.driver.name,)
    assert first.model
    assert first.simulated is (way.way == "simulated")
    assert way.found() == first
    assert usb.open_here() == set()


def test_what_it_offers_is_sound_and_receives_only(way):
    radio = way.open()
    try:
        offered = radio.capabilities
        assert c.checked(offered) == offered
        assert offered.device_id == DEVICE
        assert offered.transport is way.found().transport
        assert "transmit" not in c.encode(offered).decode().lower()
        assert offered.limitations
        assert 0 < radio.silence_s <= 5
    finally:
        radio.close()


def test_a_signal_is_where_and_as_strong_as_it_should_be_after_every_change(way):
    radio = way.open()
    try:
        wanted = begin(radio)

        def check():
            heard, level = hear(radio, wanted)
            assert abs(heard - SIGNAL_HZ) < NEAR_HZ
            assert abs(level - SIGNAL_DBFS - wanted.gain) < NEAR_DB

        def change(**changes):
            nonlocal wanted
            present, wanted = wanted, msgspec.structs.replace(wanted, **changes)
            radio.apply(wanted, present)
            radio.discard()

        check()
        change(centre_hz=100_700_000)
        check()
        change(gain=gain(radio, 8.0))
        check()
        change(sample_rate_sps=1_000_000, centre_hz=100_100_000)
        check()
        # A pause, and the settings are still there.
        radio.stop()
        radio.stop()
        radio.start()
        radio.discard()
        check()
    finally:
        radio.close()
        radio.close()


def test_the_correction_puts_a_crystal_right(way):
    way.describe(crystal_ppm=40.0)
    radio = way.open()
    try:
        wanted = begin(radio)
        # The radio is 4 kHz too high, so the signal seems to be 4 kHz too low.
        assert abs(hear(radio, wanted)[0] - SIGNAL_HZ + 4_000) < 2 * NEAR_HZ
        right = msgspec.structs.replace(wanted, correction_ppm=40.0)
        radio.apply(right, wanted)
        radio.discard()
        assert abs(hear(radio, right)[0] - SIGNAL_HZ) < 2 * NEAR_HZ
    finally:
        radio.close()


def test_the_correction_stays_when_the_frequency_changes(way):
    way.describe(crystal_ppm=40.0)
    radio = way.open()
    try:
        present = begin(radio, correction_ppm=40.0)
        for hertz in (100_100_000, 100_700_000):
            wanted = msgspec.structs.replace(present, centre_hz=hertz)
            radio.apply(wanted, present)
            radio.discard()
            assert abs(hear(radio, wanted)[0] - SIGNAL_HZ) < 2 * NEAR_HZ
            present = wanted
    finally:
        radio.close()


def test_a_rate_that_the_library_refuses_leaves_everything_as_it_was(way):
    if way.way in ("simulated", "rtltcp"):
        pytest.skip("nobody refuses one there")
    radio = way.open()
    try:
        wanted = begin(radio)
        with pytest.raises(RadioError) as refused:
            radio.set_sample_rate(500_000)
        assert refused.value.code == "radio_failed"
        radio.discard()
        assert abs(hear(radio, wanted)[0] - SIGNAL_HZ) < NEAR_HZ
    finally:
        radio.close()


def test_blocks_are_short_whole_and_dated(way):
    radio = way.open()
    try:
        wanted = begin(radio, sample_rate_sps=1_000_000)
        size = {"cu8": 2, "cs8": 2, "cs16": 4, "cf32": 8}[
            radio.capabilities.modes[0].sample_format.value
        ]
        blocks = [next_block(radio) for _ in range(20)]
        now_us = time.time_ns() // 1000
        assert all(len(block.data) == block.samples * size for block in blocks)
        # A change of frequency waits for the end of a block.
        assert max(block.samples for block in blocks) <= wanted.sample_rate_sps * 0.05
        ends = [b.start_us + b.samples * 1_000_000 // wanted.sample_rate_sps for b in blocks]
        assert abs(now_us - ends[-1]) < 300_000
        assert all(after > before for before, after in itertools.pairwise(ends))
    finally:
        radio.close()


def test_a_level_above_the_scale_is_reported(way):
    if way.way == "simulated":
        pytest.skip("its own test looks at this")
    radio = way.open()
    try:
        begin(radio, gain=gain(radio, 45.0))
        assert any(next_block(radio).overload for _ in range(5))
        radio.set_gain(gain(radio, 0.0))
        radio.discard()
        assert not any(next_block(radio).overload for _ in range(5))
    finally:
        radio.close()


def test_a_radio_that_is_pulled_out_is_noticed(way):
    radio = way.open()
    try:
        begin(radio)
        next_block(radio)
        way.lose()
        since = time.monotonic()
        code = None
        while time.monotonic() - since < radio.silence_s:
            try:
                if radio.read(0.1) is not None:
                    since = time.monotonic()
            except RadioError as lost:
                code = lost.code
                break
        # Either it says so, or it is silent, and then the agent draws the conclusion.
        assert code in (None, "radio_lost")
    finally:
        began = time.monotonic()
        radio.close()
        assert time.monotonic() - began < 3


def test_what_is_not_there_cannot_be_opened(way):
    found = way.found()
    if way.server is None:
        way.lose()
    else:
        way.end()
    with pytest.raises(RadioError) as refused:
        way.driver.open(found, DEVICE)
    assert refused.value.code == "radio_lost"
    other = msgspec.structs.replace(found, place="9-9")
    with pytest.raises(RadioError) as refused:
        way.driver.open(other, DEVICE)
    assert refused.value.code == "radio_lost"


def test_a_radio_that_was_closed_can_be_opened_again(way):
    files = len(os.listdir("/proc/self/fd"))
    # An rtl_tcp server needs five seconds after each client.
    for _ in range(2 if way.way == "rtltcp" else 3):
        radio = way.open()
        wanted = begin(radio)
        assert abs(hear(radio, wanted)[0] - SIGNAL_HZ) < NEAR_HZ
        radio.close()
    assert len(os.listdir("/proc/self/fd")) <= files


def test_a_setting_that_it_does_not_have_is_refused(way):
    radio = way.open()
    try:
        present = begin(radio)
        for changes in ({"centre_hz": 1_000}, {"sample_rate_sps": 50_000}, {"gain": 0.35}):
            with pytest.raises(c.ContractError):
                radio.apply(msgspec.structs.replace(present, **changes), present)
        assert abs(hear(radio, present)[0] - SIGNAL_HZ) < NEAR_HZ
    finally:
        radio.close()


def test_what_a_slow_reader_misses_is_counted(way):
    """By the driver, or by the clock. A simulated radio waits for its reader."""
    if way.way == "simulated":
        pytest.skip("its own test looks at this")
    radio = way.open()
    try:
        rate = begin(radio, sample_rate_sps=2_400_000).sample_rate_sps
        meter = Meter()
        meter.begin(rate)

        def listen(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                block = radio.read(0.05)
                if block is not None:
                    meter.add(block.samples, block.dropped, time.monotonic())
            meter.look(time.monotonic())

        listen(1.0)
        assert meter.dropped + meter.missing < 0.1 * rate
        time.sleep(3.0)
        for _ in range(3):
            listen(0.7)
        lost = (meter.dropped + meter.missing) / rate
        if way.way == "rtltcp":
            # The server keeps everything for half a minute, and it comes late.
            assert lost < 0.2
        else:
            # What waits in the libraries and in the network is not lost: up to a second.
            assert 1.5 < lost < 3.2
    finally:
        radio.close()
