"""The facts about each radio, and what must never be claimed of one."""

from __future__ import annotations

import pytest
from samples import DEVICE, START

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.hardware import esp32, rtl2832u

#: The families of the specification.
FAMILIES = {
    "ESP32",
    *("ESP32-C2", "ESP32-C3", "ESP32-C5", "ESP32-C6", "ESP32-C61"),
    *("ESP32-H2", "ESP32-S2", "ESP32-S3", "ESP32-S31"),
}


def _ways() -> list[tuple[esp32.Chip, c.Transport]]:
    return [
        (chip, transport)
        for chip in esp32.CHIPS.values()
        for transport in (c.Transport.USB, c.Transport.SERIAL)
        if chip.native_usb or transport is c.Transport.SERIAL
    ]


def _deliveries(chip: str, transport: c.Transport) -> set[c.Delivery]:
    caps = esp32.ordinary(esp32.CHIPS[chip], transport, DEVICE, START)
    return {mode.delivery for mode in caps.modes}


#: Once more, copied from the sources and not from the code: a table in
#: ``docs/rx-controls.md`` of ESP-SDR (filter width, gain index, ranges with a tick)
#: and ``docs/commands.md`` (rates in MS/s, longest burst).
FROM_THE_SOURCE = {
    "ESP32": (67, (0, 79), ((1850, 2850),), (16, 40, 80), 16_380),
    "ESP32-C2": (20, (0, 79), ((1850, 2950),), (16, 40, 80), 8_190),
    "ESP32-C3": (62, (0, 79), ((1850, 2750),), (16, 40, 80), 16_380),
    "ESP32-C5": (48, (0, 89), ((2200, 2650), (5180, 5800)), (4, 8, 10, 20, 40, 80), 16_380),
    "ESP32-C6": (54, (0, 79), ((1950, 2850),), (16, 40, 80), 16_380),
    "ESP32-C61": (54, (0, 79), ((2200, 2850),), (4, 8, 10, 20, 40, 80), 16_380),
    "ESP32-H2": (11, (2, 56), ((2300, 2650),), (6.4, 10.666667, 16, 32), 16_380),
    "ESP32-S2": (60, (0, 82), ((1850, 2750),), (16, 40, 80), 12_284),
    "ESP32-S3": (69, (0, 82), ((1850, 2750),), (16, 40, 80), 16_380),
    "ESP32-S31": (54, (0, 79), ((2150, 2850),), (4, 8, 10, 20, 40, 80), 16_380),
}


@pytest.mark.parametrize("name", sorted(FROM_THE_SOURCE))
def test_the_figures_of_each_chip_are_those_of_the_source(name):
    chip = esp32.CHIPS[name]
    assert FROM_THE_SOURCE[name] == (
        chip.widest,
        (chip.gain_min, chip.gain_max),
        chip.received,
        chip.rates,
        chip.longest_burst,
    )


def test_the_figures_of_the_stick_are_those_of_librtlsdr():
    # librtlsdr.c, r82xx_gains in tenths of a decibel, and rtlsdr_set_sample_rate.
    tenths = [
        *(0, 9, 14, 27, 37, 77, 87, 125, 144, 157, 166, 197, 207, 229, 254, 280, 297),
        *(328, 338, 364, 372, 386, 402, 421, 434, 439, 445, 480, 496),
    ]
    assert [round(gain * 10) for gain in rtl2832u.R820T_GAINS] == tenths
    (mode,) = rtl2832u.r820t(DEVICE, START).modes
    for rate, accepted in (
        *((225_000, False), (225_001, True), (300_000, True), (300_001, False)),
        *((900_000, False), (900_001, True), (3_200_000, True), (3_200_001, False)),
    ):
        assert mode.has_rate(rate) is accepted, rate


@pytest.mark.parametrize("number", sorted(rtl2832u.TUNERS))
def test_every_tuner_of_a_stick_gives_a_sound_record(number):
    tuner = rtl2832u.TUNERS[number]
    for gains in ((0.0,), (-1.0, 1.5, 42.0)):
        caps = rtl2832u.stick(tuner, gains, DEVICE, START)
        assert c.checked(caps) == caps
        assert caps.offers(c.Operation.SET_GAIN) is (len(gains) > 1)
        assert tuner.name in caps.chip
        assert (caps.lock_report is c.LockReport.REPORTED) is (number in (5, 6))
        assert any("fails to hold" in text for text in caps.limitations) is (number < 5)


def test_every_family_is_known():
    assert set(esp32.CHIPS) == FAMILIES


@pytest.mark.parametrize(("chip", "transport"), _ways(), ids=lambda v: getattr(v, "name", v))
def test_every_chip_has_a_valid_record_for_every_connection(chip, transport):
    caps = esp32.ordinary(chip, transport, DEVICE, START)
    assert c.checked(caps) == caps
    assert caps.transport is transport
    # What the authors of the firmware say cannot be known is not claimed.
    assert caps.lock_report is c.LockReport.UNKNOWN
    assert caps.gain is not None and caps.gain.unit is c.GainUnit.INDEX
    assert caps.correction is None
    # Accepted is not received.
    assert caps.tunes(433_000_000)
    assert not any(r.low_hz <= 433_000_000 <= r.high_hz for r in caps.frequency if r.verified)
    # A spectrum from the chip never covers all that it hears.
    assert not any(m.complete for m in caps.modes if m.delivery is c.Delivery.SPECTRUM)


def test_a_chip_without_native_usb_has_no_usb_record():
    for name in ("ESP32", "ESP32-C2"):
        with pytest.raises(ValueError, match="no such connection"):
            esp32.ordinary(esp32.CHIPS[name], c.Transport.USB, DEVICE, START)
    with pytest.raises(ValueError, match="no such connection"):
        esp32.ordinary(esp32.CHIPS["ESP32-C5"], c.Transport.NETWORK, DEVICE, START)


def test_only_the_s3_streams_samples_and_only_by_usb():
    streaming = {
        (chip.name, transport)
        for chip, transport in _ways()
        if c.Delivery.STREAM in _deliveries(chip.name, transport)
    }
    assert streaming == {("ESP32-S3", c.Transport.USB)}


def test_only_four_chips_listen_without_a_break_and_only_by_usb():
    listening = {
        (chip.name, transport)
        for chip, transport in _ways()
        if any(
            mode.continuous_capture
            for mode in esp32.ordinary(chip, transport, DEVICE, START).modes
            if mode.delivery is c.Delivery.SPECTRUM
        )
    }
    assert listening == {
        (name, c.Transport.USB) for name in ("ESP32-C6", "ESP32-C61", "ESP32-S3", "ESP32-S31")
    }


def test_the_fastest_stream_of_the_s3_is_in_eight_bits():
    caps = esp32.ordinary(esp32.CHIPS["ESP32-S3"], c.Transport.USB, DEVICE, START)
    ways = {
        rate.low_sps: mode.sample_format
        for mode in caps.modes
        if mode.delivery is c.Delivery.STREAM
        for rate in mode.sample_rate
    }
    assert ways == {
        **dict.fromkeys((15_625, 31_250, 62_500, 125_000), c.SampleFormat.CS16),
        250_000: c.SampleFormat.CS8,
    }


def test_only_the_s3_has_a_step_below_a_megahertz():
    steps = {
        chip.name: esp32.ordinary(chip, c.Transport.SERIAL, DEVICE, START).tuning_step_hz
        for chip in esp32.CHIPS.values()
    }
    assert steps.pop("ESP32-S3") == 1_000
    assert set(steps.values()) == {1_000_000}


def test_the_s3_has_no_spectrum_by_serial_line():
    assert _deliveries("ESP32-S3", c.Transport.SERIAL) == {c.Delivery.BURST}


@pytest.mark.parametrize("transport", [c.Transport.USB, c.Transport.NETWORK])
def test_the_streaming_firmware_of_the_s31_is_experimental_and_apart(transport):
    caps = esp32.s31_stream(transport, DEVICE, START)
    assert c.checked(caps) == caps
    assert [mode.delivery for mode in caps.modes] == [c.Delivery.STREAM]
    assert all(mode.experimental for mode in caps.modes)
    fastest = max(rate.high_sps for mode in caps.modes for rate in mode.sample_rate)
    assert fastest == (20_000_000 if transport is c.Transport.USB else 40_000_000)
    warned = any("Anyone on its network" in text for text in caps.limitations)
    assert warned == (transport is c.Transport.NETWORK)


def test_the_streaming_firmware_has_no_serial_line():
    with pytest.raises(ValueError, match="no such connection"):
        esp32.s31_stream(c.Transport.SERIAL, DEVICE, START)


def test_an_rtl_sdr_stick_claims_only_what_all_of_them_have():
    caps = rtl2832u.r820t(DEVICE, START)
    assert c.checked(caps) == caps
    said = c.encode(caps).decode().lower()
    assert "bias" not in said
    assert caps.lock_report is c.LockReport.REPORTED
    assert len(rtl2832u.R820T_GAINS) == 29
    fast = [rate for rate in caps.modes[0].sample_rate if not rate.reliable]
    assert [rate.low_sps for rate in fast] == [2_400_001]
    assert caps.modes[0].widest_span_hz == 3_200_000
