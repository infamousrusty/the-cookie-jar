"""What a radio offers decides what may be asked of it."""

from __future__ import annotations

import msgspec
import pytest
from samples import DEVICE, START, configuration

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.hardware import esp32, rtl2832u

STICK = rtl2832u.r820t(DEVICE, START)


def _esp(chip: str, transport: c.Transport) -> c.DeviceCapabilities:
    return esp32.ordinary(esp32.CHIPS[chip], transport, DEVICE, START)


def _spectrum(size: int, **changes: object) -> c.ReceiverConfiguration:
    return configuration(
        **{
            "delivery": c.Delivery.SPECTRUM,
            "centre_hz": 2_440_000_000,
            "sample_rate_sps": 40_000_000,
            "gain": 30.0,
            "correction_ppm": 0.0,
            "spectrum_size": size,
            **changes,
        }
    )


def _refusal(caps: c.DeviceCapabilities, wanted: c.ReceiverConfiguration) -> tuple[str, str]:
    with pytest.raises(c.ContractError) as refusal:
        caps.check(wanted)
    return refusal.value.code, str(refusal.value)


def test_an_ordinary_setting_is_accepted():
    STICK.check(configuration())
    STICK.check(configuration(gain=None, automatic_gain=True))
    STICK.check(configuration(gain=None, correction_ppm=0.0))


@pytest.mark.parametrize(
    ("changes", "code", "field"),
    [
        ({"centre_hz": 24_999_999}, "out_of_range", "centre_hz"),
        ({"centre_hz": 1_750_000_001}, "out_of_range", "centre_hz"),
        ({"sample_rate_sps": 300_001}, "out_of_range", "sample_rate_sps"),
        ({"sample_rate_sps": 900_000}, "out_of_range", "sample_rate_sps"),
        ({"sample_rate_sps": 3_200_001}, "out_of_range", "sample_rate_sps"),
        ({"gain": 28.1}, "out_of_range", "gain"),
        ({"delivery": c.Delivery.BURST}, "not_offered", "delivery"),
        ({"delivery": c.Delivery.SPECTRUM, "spectrum_size": 256}, "not_offered", "delivery"),
    ],
)
def test_a_setting_outside_the_stick_is_refused(changes, code, field):
    assert _refusal(STICK, configuration(**changes)) == (code, field)


@pytest.mark.parametrize("hertz", [25_000_000, 1_750_000_000])
def test_the_ends_of_a_range_belong_to_it(hertz):
    STICK.check(configuration(centre_hz=hertz))


def test_a_radio_without_a_control_refuses_it():
    rest = set(c.Operation) - {c.Operation.SET_GAIN, c.Operation.SET_CORRECTION}
    bare = msgspec.structs.replace(
        STICK, operations=tuple(sorted(rest)), gain=None, correction=None
    )
    plain = configuration(gain=None, correction_ppm=0.0)
    bare.check(plain)
    assert _refusal(bare, configuration(correction_ppm=0.0)) == ("not_offered", "gain")
    by_itself = msgspec.structs.replace(plain, automatic_gain=True)
    assert _refusal(bare, by_itself) == ("not_offered", "gain")
    assert not bare.offers(c.Operation.SET_GAIN)
    assert STICK.offers(c.Operation.SET_GAIN)


def test_automatic_gain_is_an_offer_of_its_own():
    assert STICK.gain is not None
    manual = msgspec.structs.replace(
        STICK, gain=msgspec.structs.replace(STICK.gain, automatic=False)
    )
    wanted = configuration(gain=None, automatic_gain=True)
    assert _refusal(manual, wanted) == ("not_offered", "automatic_gain")


def test_one_delivery_can_have_two_ways_by_size():
    chip = _esp("ESP32-C6", c.Transport.USB)
    assert chip.mode(_spectrum(256)).continuous_capture
    assert not chip.mode(_spectrum(512)).continuous_capture
    chip.check(_spectrum(2048))
    assert _refusal(chip, _spectrum(4096)) == ("out_of_range", "spectrum_size")
    # By serial line the same board has snapshots only.
    assert not _esp("ESP32-C6", c.Transport.SERIAL).mode(_spectrum(256)).continuous_capture


def test_a_step_of_tuning_is_kept():
    chip = _esp("ESP32-C6", c.Transport.USB)
    wanted = _spectrum(256, centre_hz=2_440_000_001)
    assert _refusal(chip, wanted) == ("out_of_range", "centre_hz")


def test_a_radio_with_one_frequency_and_one_rate():
    fixed = c.RateRange(low_sps=2_400_000, high_sps=2_400_000)
    radio = msgspec.structs.replace(
        STICK,
        operations=(c.Operation.CAPTURE,),
        gain=None,
        correction=None,
        frequency=(c.FrequencyRange(low_hz=100_000_000, high_hz=100_000_000),),
        modes=(_mode(sample_rate=(fixed,)),),
    )
    plain = configuration(gain=None, correction_ppm=0.0)
    radio.check(plain)
    elsewhere = msgspec.structs.replace(plain, centre_hz=433_920_000)
    assert _refusal(radio, elsewhere) == ("out_of_range", "centre_hz")
    faster = msgspec.structs.replace(plain, sample_rate_sps=2_000_000)
    assert _refusal(radio, faster) == ("out_of_range", "sample_rate_sps")


def test_of_two_ways_the_one_without_loss_is_taken():
    fast = c.RateRange(low_sps=1_000, high_sps=2_000, reliable=False)
    slow = c.RateRange(low_sps=100, high_sps=2_000)
    lossy = _mode(sample_format=c.SampleFormat.CS16, sample_rate=(fast,))
    whole = _mode(sample_format=c.SampleFormat.CS8, sample_rate=(slow,))
    for modes in ((lossy, whole), (whole, lossy)):
        radio = msgspec.structs.replace(STICK, modes=modes)
        assert radio.mode(configuration(sample_rate_sps=1_500)) is whole
    radio = msgspec.structs.replace(STICK, modes=(lossy,))
    assert radio.mode(configuration(sample_rate_sps=1_500)) is lossy


@pytest.mark.parametrize(
    ("wanted", "own"),
    [(0.0, 0.0), (0.5, 0.5), (-1.5, -1.5), (0.7, 0.5), (0.8, 1.0), (10.3, 10.0), (-999.0, -10.0)],
)
def test_the_radio_corrects_what_it_can_and_no_correction_is_refused(wanted, own):
    radio = msgspec.structs.replace(
        STICK, correction=c.CorrectionRange(low_ppm=-10, high_ppm=10, step_ppm=0.5)
    )
    radio.check(configuration(correction_ppm=wanted))
    assert radio.own_correction(wanted) == own


def test_a_radio_without_a_correction_leaves_all_of_it_to_us():
    bare = msgspec.structs.replace(
        STICK,
        operations=tuple(sorted(set(c.Operation) - {c.Operation.SET_CORRECTION})),
        correction=None,
    )
    bare.check(configuration(correction_ppm=12.5))
    assert bare.own_correction(12.5) == 0.0


def _mode(**changes: object) -> c.DeliveryMode:
    return msgspec.structs.replace(STICK.modes[0], **changes)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"sample_format": None}, "exactly when samples are delivered"),
        ({"spectrum_sizes": (256,)}, "exactly for finished spectra"),
        ({"longest_burst": 100}, "exactly for bursts"),
        ({"continuous_capture": False}, "a stream is a continuous capture"),
        ({"delivery": c.Delivery.BURST}, "exactly for bursts"),
        (
            {"delivery": c.Delivery.BURST, "longest_burst": 100},
            "bursts are not a continuous capture",
        ),
        (
            {"delivery": c.Delivery.SPECTRUM, "sample_format": None},
            "exactly for finished spectra",
        ),
    ],
)
def test_a_mode_cannot_claim_what_it_is_not(changes, why):
    with pytest.raises(ValueError, match=why):
        _mode(**changes)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"operations": (c.Operation.CAPTURE,) * 2, "gain": None}, "named twice"),
        ({"operations": tuple(set(c.Operation) - {c.Operation.CAPTURE})}, "a receiver captures"),
        (
            {"operations": tuple(set(c.Operation) - {c.Operation.SET_FREQUENCY})},
            "cannot be tuned has one frequency",
        ),
        (
            {"operations": tuple(set(c.Operation) - {c.Operation.SET_SAMPLE_RATE})},
            "has one rate in each mode",
        ),
        ({"modes": STICK.modes * 2}, "described twice"),
        ({"gain": None}, "given together"),
        ({"correction": None}, "given together"),
        ({"retune_guard_s": 0.0}, "exactly when the boundary is not exact"),
        ({"retune_boundary": c.RetuneBoundary.EXACT}, "exactly when the boundary is not exact"),
    ],
)
def test_capabilities_do_not_contradict_themselves(changes, why):
    with pytest.raises(ValueError, match=why):
        msgspec.structs.replace(STICK, **changes)


@pytest.mark.parametrize(
    "build",
    [
        lambda: c.FrequencyRange(low_hz=2, high_hz=1),
        lambda: c.RateRange(low_sps=2, high_sps=1),
        lambda: c.GainRange(unit=c.GainUnit.DB, values=(1.0, 1.0), automatic=False),
    ],
)
def test_ranges_rise(build):
    with pytest.raises(ValueError):
        build()


def test_there_is_no_operation_that_transmits():
    assert {operation.value for operation in c.Operation} == {
        "capture",
        "set_frequency",
        "set_sample_rate",
        "set_gain",
        "set_correction",
    }
