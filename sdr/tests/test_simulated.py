"""The simulated radio against what was asked of it, because others are compared with it."""

from __future__ import annotations

import itertools
import json

import numpy as np
import pytest

from cookie_jar_sdr.contracts import IdKind, ReceiverConfiguration, new_id
from cookie_jar_sdr.drivers import RadioError, load
from cookie_jar_sdr.drivers.simulated import Description, SimulatedRadio, create

DEVICE = new_id(IdKind.DEVICE)
RATE = 1_000_000
CENTRE = 100_000_000


def opened(tmp_path, *, centre=CENTRE, gain=0.0, ppm=0.0, **description):
    (tmp_path / "one.json").write_text(json.dumps(description), "utf-8")
    driver = load("simulated", {"SDR_SIMULATED": str(tmp_path)})
    radio = driver.open(driver.find()[0], DEVICE)
    radio.apply(
        ReceiverConfiguration(
            device_id=DEVICE,
            run=0,
            revision=0,
            centre_hz=centre,
            sample_rate_sps=RATE,
            gain=gain,
            correction_ppm=ppm,
        ),
        None,
    )
    radio.start()
    return radio


def spectrum(radio, blocks=5):
    """The offset of the strongest signal, its level, and the noise in the whole band."""
    parts = b"".join(bytes(_next(radio).data) for _ in range(blocks))
    pairs = (np.frombuffer(parts, np.uint8).astype(float) - 127.5) / 127.5
    samples = pairs[0::2] + 1j * pairs[1::2]
    window = np.hanning(len(samples))
    power = np.abs(np.fft.fftshift(np.fft.fft(samples * window) / window.sum())) ** 2
    peak = int(power.argmax())
    offset = (peak - len(samples) // 2) * RATE / len(samples)
    return offset, 10 * np.log10(power[peak]), 10 * np.log10(np.mean(np.abs(samples) ** 2))


def _next(radio):
    for _ in range(50):
        block = radio.read(0.05)
        if block is not None:
            return block
    raise AssertionError("no samples")


def test_a_signal_is_where_it_was_put_and_as_strong(tmp_path):
    radio = opened(tmp_path, signals=[{"hz": CENTRE + 200_000, "dbfs": -30}], noise_dbfs=-70)
    offset, level, _ = spectrum(radio)
    assert abs(offset - 200_000) <= 10
    assert abs(level + 30) < 0.5
    radio.set_gain(20.0)
    assert abs(spectrum(radio)[1] + 10) < 0.5
    # After a retune it is on the other side of the middle.
    radio.set_frequency(CENTRE + 300_000)
    radio.discard()
    assert abs(spectrum(radio)[0] + 100_000) <= 10


def test_a_crystal_that_is_off_is_put_right_by_the_correction(tmp_path):
    signal = {"hz": CENTRE, "dbfs": -30}
    off = opened(tmp_path, signals=[signal], crystal_ppm=50.0)
    assert abs(spectrum(off)[0] + 5000) <= 10
    right = opened(tmp_path, signals=[signal], crystal_ppm=50.0, ppm=50.0)
    assert abs(spectrum(right)[0]) <= 10


def test_the_noise_is_as_loud_as_it_says(tmp_path):
    radio = opened(tmp_path, noise_dbfs=-20)
    assert abs(spectrum(radio)[2] + 20) < 0.5
    assert not _next(radio).overload
    loud = opened(tmp_path, signals=[{"hz": CENTRE + 1000, "dbfs": 3}])
    assert _next(loud).overload


def test_the_times_of_the_blocks_follow_each_other(tmp_path):
    radio = opened(tmp_path)
    blocks = [_next(radio) for _ in range(5)]
    steps = {after.start_us - before.start_us for before, after in itertools.pairwise(blocks)}
    assert steps == {20_000}
    assert {block.samples for block in blocks} == {20_000}
    assert {len(block.data) for block in blocks} == {40_000}


def test_a_reader_that_is_too_slow_is_told_what_it_missed(tmp_path):
    radio = opened(tmp_path)
    _next(radio)
    radio._started -= 1.0  # as if a second had passed
    block = _next(radio)
    assert abs(block.dropped - 800_000) < 40_000
    assert _next(radio).dropped < 40_000


def test_files_that_describe_nothing_are_no_radios(tmp_path, caplog):
    for name, text in {
        "bad": "nonsense",
        "other": '{"signals": 3}',
        "good": "{}",
    }.items():
        (tmp_path / f"{name}.json").write_text(text, "utf-8")
    driver = create({"SDR_SIMULATED": str(tmp_path)})
    assert [radio.place for radio in driver.find()] == ["good"]
    assert "bad.json describes no radio" in caplog.text
    gone = driver.find()[0]
    (tmp_path / "good.json").unlink()
    with pytest.raises(RadioError) as refused:
        driver.open(gone, DEVICE)
    assert refused.value.code == "radio_lost"


def test_it_says_everywhere_that_it_does_not_exist(tmp_path):
    (tmp_path / "one.json").write_text("{}", "utf-8")
    found = create({"SDR_SIMULATED": str(tmp_path)}).find()[0]
    assert found.simulated
    assert "Simulated" in found.model
    offered = SimulatedRadio(tmp_path, Description(), DEVICE).capabilities
    assert offered.simulated
    assert "does not exist" in offered.limitations[0]
    with pytest.raises(ValueError, match="SDR_SIMULATED"):
        create({})


def test_an_error_has_a_code_that_is_known():
    with pytest.raises(ValueError, match="unknown error code"):
        RadioError("odd")
