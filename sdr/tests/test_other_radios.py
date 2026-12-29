"""A radio through SoapySDR that is no RTL-SDR stick: nothing is known of it here but
what it says itself. The radio is ``native/other.cpp``."""

from __future__ import annotations

import ctypes
import functools

import pytest
from rigs import DEVICE, SIGNAL_DBFS, SIGNAL_HZ, begin, hear, next_block, settings
from sticks import native, other_module, stand_in

from cookie_jar_sdr.contracts import ContractError, Operation, Transport
from cookie_jar_sdr.contracts.capabilities import LockReport, RetuneBoundary, SampleFormat
from cookie_jar_sdr.drivers import RadioError, load, soapy


@functools.cache
def known() -> None:
    """Make the module known to SoapySDR, once for the whole process."""
    # The module for sticks is loaded with it, and must not get the real libusb: the
    # tests after these would have no sticks.
    ctypes.CDLL(str(stand_in() / "libusb-1.0.so.0"))
    library = ctypes.CDLL(str(native() / "lib" / "libSoapySDR.so.0.9"))
    # Whoever loads one by name gets none of the others by themselves.
    library.SoapySDR_loadModules()
    library.SoapySDR_loadModule.restype = ctypes.c_char_p
    assert library.SoapySDR_loadModule(str(other_module()).encode()) == b""


def opened(name):
    environment = {"SDR_NATIVE_DIR": str(native() / "lib"), "SDR_SOAPY": f"driver={name}"}
    known()
    driver = load("soapy", environment)
    found = [one for one in driver.find() if one.place == f"driver={name}"]
    assert [(r.transport, r.product, r.serial, r.model) for r in found] == [
        (Transport.USB, name, "A1", "Other One")
    ]
    return driver.open(found[0], DEVICE)


@pytest.fixture
def radio():
    radio = opened("other")
    yield radio
    radio.close()


def test_it_offers_what_it_says_of_itself_and_nothing_else(radio):
    offer = radio.capabilities
    assert offer.chip == "Other One"
    assert [(r.low_hz, r.high_hz) for r in offer.frequency] == [
        (9_000, 31_000_000),
        (64_000_000, 108_000_000),
    ]
    (mode,) = offer.modes
    assert [(r.low_sps, r.high_sps, r.reliable) for r in mode.sample_rate] == [
        (1_000_000, 1_000_000, True),
        (2_500_000, 2_500_000, True),
        (10_000_000, 10_000_000, True),
    ]
    assert mode.widest_span_hz == 10_000_000
    # Its own format is none that is read here, so SoapySDR converts.
    assert (mode.sample_format, mode.full_scale) == (SampleFormat.CS16, None)
    # Any value goes, so whole decibels are offered.
    assert offer.gain.values == tuple(float(db) for db in range(41))
    assert offer.gain.automatic
    assert not offer.offers(Operation.SET_CORRECTION)
    assert offer.correction is None
    assert (offer.lock_report, offer.retune_boundary) == (
        LockReport.UNKNOWN,
        RetuneBoundary.UNKNOWN,
    )
    for wrong in ({"centre_hz": 50_000_000}, {"sample_rate_sps": 2_000_000}):
        with pytest.raises(ContractError):
            radio.apply(settings(radio, **{"sample_rate_sps": 2_500_000, **wrong}), None)


def test_it_is_tuned_and_heard(radio):
    wanted = begin(radio, sample_rate_sps=2_500_000, gain=20.0)
    hertz, level = hear(radio, wanted)
    assert abs(hertz - SIGNAL_HZ) < 100
    assert abs(level - (SIGNAL_DBFS + 20)) < 0.5
    other = settings(radio, sample_rate_sps=1_000_000, gain=30.0, centre_hz=100_400_000)
    radio.apply(other, wanted)
    radio.discard()
    hertz, level = hear(radio, other)
    assert abs(hertz - SIGNAL_HZ) < 100
    assert abs(level - (SIGNAL_DBFS + 30)) < 0.5


def test_a_loss_that_the_library_reports_is_never_bridged(radio, monkeypatch):
    """It does not say how many samples there were, so that is worked out from the clock."""
    begin(radio, sample_rate_sps=1_000_000)
    now = [100.0]
    monkeypatch.setattr(soapy.time, "monotonic", lambda: now[0])
    events = [(0.0, 0)]

    def reads(at, _):
        passed, got = events.pop(0)
        now[0] += passed
        return min(got, radio._count - at)

    monkeypatch.setattr(radio, "_read", reads)
    radio.discard()
    lost = soapy._LOST_SOME
    whole = radio._count
    now[0] += 1.0
    events[:] = [(0.001, 1000), (0.0, lost), (0.007, 2000), (0.02, whole)]
    first = radio.read(0.05)
    # The block ends at the hole.
    assert (first.samples, first.dropped) == (1000, 0)
    second = radio.read(0.05)
    assert (second.samples, second.dropped) == (whole, 5000)
    # At the beginning of a block, and with a clock that says there was no time for it.
    events[:] = [(0.0, lost), (0.0, whole), (0.02, whole)]
    assert [radio.read(0.05).dropped for _ in range(2)] == [1, 0]
    # What was thrown away on purpose is no loss.
    events[:] = [(0.0, lost)]
    assert radio.read(0.0) is None
    events[:] = [(0.0, 0)]
    radio.discard()
    now[0] += 1.0
    events[:] = [(0.02, whole)]
    assert radio.read(0.05).dropped == 0


def test_what_it_refuses_is_said_and_it_goes_on(radio, caplog):
    begin(radio, sample_rate_sps=1_000_000)
    with pytest.raises(RadioError) as refused:
        radio.set_frequency(99_000_000)
    assert refused.value.code == "radio_failed"
    assert next_block(radio).samples
    # The words of a library can name what not everybody may see.
    assert "does not like" not in str(refused.value)
    assert "this one it does not like" in caplog.text
    with pytest.raises(RadioError):
        radio.set_sample_rate(10_000_000)
    assert next_block(radio).samples


def test_the_most_exact_format_is_taken_and_a_long_list_of_gains_is_cut():
    radio = opened("several")
    try:
        assert radio.capabilities.modes[0].sample_format is SampleFormat.CF32
        gains = radio.capabilities.gain.values
        # 1,001 steps of 0.1 dB are more than a record holds.
        assert (len(gains), gains[:3], gains[-1]) == (251, (0.0, 0.4, 0.8), 100.0)
    finally:
        radio.close()
