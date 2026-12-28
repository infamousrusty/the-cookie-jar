"""The streaming ESP32-S31, through SoapySDR and the real module for it."""

from __future__ import annotations

import pytest
from rigs import DEVICE, begin, hear, next_block
from s31board import S31, SIGNAL_HZ
from sticks import native

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.drivers import RadioError, load
from cookie_jar_sdr.drivers.soapy import listed

CENTRE_HZ = 2_442_000_000


def driver_for(board):
    environment = {"SDR_NATIVE_DIR": str(native() / "lib"), "SDR_SYSFS_DIR": "/nonexistent"}
    return load("soapy", {**environment, "SDR_SOAPY": board.entry})


def opened(board):
    driver = driver_for(board)
    [found] = driver.find()
    return found, driver.open(found, DEVICE)


def test_it_says_what_it_is_and_hears_a_signal():
    with S31() as board:
        found, radio = opened(board)
        try:
            assert (found.transport, found.product) == (c.Transport.NETWORK, "espsdr")
            about = radio.capabilities
            [mode] = about.modes
            assert (about.chip, mode.experimental, mode.delivery) == (
                *("ESP32-S31", True, c.Delivery.STREAM),
            )
            assert mode.full_scale == 128
            assert [rate.high_sps for rate in mode.sample_rate] == [
                *(4_000_000, 8_000_000, 16_000_000, 20_000_000, 40_000_000),
            ]
            assert (about.gain.unit, about.gain.values[-1]) == (c.GainUnit.INDEX, 69)
            assert about.gain.automatic
            assert about.retune_boundary is c.RetuneBoundary.EXACT
            assert any("nothing encrypts" in one for one in about.limitations)

            wanted = begin(radio, centre_hz=CENTRE_HZ, sample_rate_sps=4_000_000, gain=30.0)
            where, level = hear(radio, wanted)
            assert where == pytest.approx(SIGNAL_HZ, abs=200)
            assert level == pytest.approx(-20, abs=1)
            # Another frequency, while it delivers. Nothing of the old one comes any more.
            radio.set_frequency(CENTRE_HZ - 1_000_000)
            radio.discard()
            wanted = begin_nothing(wanted, CENTRE_HZ - 1_000_000)
            assert hear(radio, wanted)[0] == pytest.approx(SIGNAL_HZ, abs=200)
            radio.set_gain(24.0)
            radio.discard()
            assert hear(radio, wanted)[1] == pytest.approx(-26, abs=1)
        finally:
            radio.close()
        assert board.state["transport"] == "idle"
        assert {one["op"] for one in board.asked} == {"status", "configure", "start", "stop"}


def begin_nothing(before, centre_hz):
    """The same settings but for the frequency, for :func:`rigs.hear`."""
    return c.ReceiverConfiguration(
        device_id=before.device_id,
        run=before.run,
        revision=before.revision,
        centre_hz=centre_hz,
        sample_rate_sps=before.sample_rate_sps,
    )


def test_what_gets_lost_is_counted_exactly():
    with S31(loses=(500, 37)) as board:
        _, radio = opened(board)
        try:
            begin(radio, centre_hz=CENTRE_HZ, sample_rate_sps=4_000_000, gain=30.0)
            dropped = 0
            for _ in range(100):
                dropped += next_block(radio).dropped
                if dropped:
                    break
            assert dropped == 37 * 672
        finally:
            radio.close()


def test_packets_that_nobody_understands_end_it():
    with S31(damages=True) as board:
        _, radio = opened(board)
        try:
            with pytest.raises(RadioError) as lost:
                begin(radio, centre_hz=CENTRE_HZ, sample_rate_sps=4_000_000, gain=30.0)
                for _ in range(20):
                    radio.read(0.2)
            assert lost.value.code == "radio_lost"
        finally:
            radio.close()


def test_another_firmware_or_nobody_is_no_radio():
    with S31(other_protocol=True) as board:
        driver = driver_for(board)
        [found] = driver.find()
        with pytest.raises(RadioError) as refused:
            driver.open(found, DEVICE)
        assert refused.value.code == "radio_lost"
    # Now nobody answers there.
    with pytest.raises(RadioError):
        driver.open(found, DEVICE)


def test_it_is_only_there_if_somebody_has_said_where():
    assert listed("driver=espsdr,usb=1") == ("driver=espsdr,usb=1",)
    assert listed("driver=espsdr,usb_serial=0123456789ab")
    assert listed("driver=espsdr,host=192.0.2.7,http_port=8080")
    for wrong in ("driver=espsdr", "driver=espsdr,host=192.0.2.7,usb=1"):
        with pytest.raises(ValueError, match="espsdr"):
            listed(wrong)
