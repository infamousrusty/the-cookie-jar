"""ESP32 boards with ESP-SDR: the driver against boards that do not exist (``espboard``)."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import shutil
import stat
import time

import numpy as np
import pytest
from espboard import CHIPS, SIGNAL_DBFS, SIGNAL_HZ, Board
from rigs import DEVICE

from cookie_jar_sdr.agent import probe as p
from cookie_jar_sdr.contracts import ContractError, Delivery, ReceiverConfiguration, Transport
from cookie_jar_sdr.contracts.capabilities import RetuneBoundary, SampleFormat
from cookie_jar_sdr.drivers import RadioError, load
from cookie_jar_sdr.drivers.espsdr import ports
from cookie_jar_sdr.drivers.espsdr.capture import Clock, unpacked
from cookie_jar_sdr.hardware import esp32

WIFI_HZ = 2_442_000_000


@pytest.fixture
def bench(tmp_path):
    """Boards that are gone at the end, and what is open of them."""
    boards, radios = [], []

    class Bench:
        def board(self, *way, **faults):
            one = Board(*way, **faults)
            boards.append(one)
            one.plug(tmp_path, f"1-1.{len(boards)}")
            return one

        def driver(self, *listed):
            environment = {
                "SDR_SERIAL": "; ".join(
                    one if isinstance(one, str) else one.port for one in listed
                ),
                "SDR_SYSFS_DIR": str(tmp_path),
            }
            return load("espsdr", environment)

        def open(self, board):
            driver = self.driver(board)
            (found,) = driver.find()
            radios.append(driver.open(found, DEVICE))
            return radios[-1]

    yield Bench()
    for radio in radios:
        radio.close()
    for board in boards:
        board.pull()


def wanted(radio, delivery, **changes):
    mode = next(mode for mode in radio.capabilities.modes if mode.delivery is delivery)
    fields = {
        "device_id": DEVICE,
        "run": 0,
        "revision": 0,
        "centre_hz": WIFI_HZ,
        "sample_rate_sps": mode.sample_rate[-1].low_sps,
        "delivery": delivery,
        "spectrum_size": mode.spectrum_sizes[0] if mode.spectrum_sizes else None,
        "gain": 40.0,
    }
    return ReceiverConfiguration(**{**fields, **changes})


def begin(radio, settings):
    radio.apply(settings, None)
    radio.start()
    radio.discard()
    return settings


def blocks(radio, count, patience_s=10.0):
    found, end = [], time.monotonic() + patience_s
    while len(found) < count:
        assert time.monotonic() < end, "nothing comes"
        if (block := radio.read(0.05)) is not None:
            found.append(block)
    return found


def strongest(block, settings, radio):
    """Where the strongest signal is, and how strong."""
    rate, centre = settings.sample_rate_sps, settings.centre_hz
    if block.finished is not None:
        size = settings.spectrum_size
        assert len(block.data) == size
        levels = np.frombuffer(block.data, np.uint8) * block.finished.step_db
        power = 10 ** ((levels + block.finished.floor_dbfs) / 10)
    else:
        mode = radio.capabilities.mode(settings)
        kind = "<i2" if mode.sample_format is SampleFormat.CS16 else "i1"
        numbers = np.frombuffer(block.data, kind).astype(float) / (mode.full_scale or 128)
        assert len(numbers) == 2 * block.samples
        size = 1 << (block.samples.bit_length() - 1)
        samples = (numbers[0::2] + 1j * numbers[1::2])[:size]
        window = np.hanning(size)
        power = np.abs(np.fft.fftshift(np.fft.fft(samples * window) / window.sum())) ** 2
    peak = int(power.argmax())
    level = 10 * np.log10(power[max(0, peak - 3) : peak + 4].sum() / 1.5)
    return centre + (peak - size / 2) * rate / size, level


# --- what it finds ---


def test_only_listed_ports_are_radios_and_none_is_opened_by_that(bench, tmp_path):
    usb, uart = bench.board("ESP32-C6"), bench.board("ESP32", False)
    bench.board("ESP32-S3")
    driver = bench.driver(usb, uart, "/dev/nobody", "/dev/shm")
    first, second = driver.find()
    assert (first.transport, first.product, first.place) == (Transport.USB, "303a:1001", "1-1.1")
    assert (second.transport, second.product) == (Transport.SERIAL, "10c4:ea60")
    assert first.serial == "34:85:18:00:00:01"
    assert driver.absent == ("/dev/nobody", "/dev/shm")
    time.sleep(0.2)
    assert usb.orders == uart.orders == []


def test_a_port_with_two_names_is_one_radio_and_one_without_usb_is_one_as_well(bench, tmp_path):
    board = Board("ESP32", False)
    driver = bench.driver(board, f"/dev/fd/{board._slave}")
    # Both names lead to one device, and Linux knows no USB socket of it.
    (found,) = driver.find()
    assert (found.place, found.product, found.serial) == (os.path.basename(board.port), "", "")
    board.pull()


@pytest.mark.parametrize("text", ["ttyUSB0", "/etc/passwd", "/dev/../etc/passwd", "/dev/a b"])
def test_what_is_no_port_is_refused(text):
    with pytest.raises(ValueError, match="SDR_SERIAL"):
        ports(text)


def test_a_firmware_that_somebody_has_changed_says_so(bench):
    radio = bench.open(bench.board(changed="-dirty"))
    assert radio.capabilities.firmware == "ESP-SDR b1e65189a900-dirty 2026-10-17"


def test_an_empty_setting_is_no_radio():
    assert load("espsdr", {}).find() == []


# --- what it is ---


@pytest.mark.parametrize("chip", CHIPS)
@pytest.mark.parametrize("usb", [True, False])
def test_every_chip_offers_what_it_says(bench, chip, usb):
    if usb and not esp32.CHIPS[chip].native_usb:
        pytest.skip("this chip has no USB")
    radio = bench.open(bench.board(chip, usb, gain_max=33))
    offer = radio.capabilities
    transport = Transport.USB if usb else Transport.SERIAL
    usual = esp32.ordinary(esp32.CHIPS[chip], transport, DEVICE, offer.reported_at)
    assert offer.modes == usual.modes
    assert (offer.transport, offer.chip) == (transport, chip)
    assert offer.firmware == "ESP-SDR b1e65189a900 2026-10-17"
    # The table says what is possible, and the board what it has.
    assert offer.gain.values[-1] == 33
    assert offer.retune_boundary is RetuneBoundary.EXACT


@pytest.mark.parametrize("chip", CHIPS)
@pytest.mark.parametrize("usb", [True, False])
def test_every_way_of_every_chip_shows_a_signal_where_it_is(bench, chip, usb):
    if usb and not esp32.CHIPS[chip].native_usb:
        pytest.skip("this chip has no USB")
    radio = bench.open(bench.board(chip, usb))
    present = None
    for mode in radio.capabilities.modes:
        for size, rate in itertools.product(mode.sizes, mode.sample_rate[-2:]):
            sps = rate.low_sps
            # The stream is narrower than the distance of the signal from a whole megahertz.
            away = 100_000 if mode.delivery is not Delivery.STREAM else sps // 8000 * 1000
            centre = SIGNAL_HZ - away if chip == "ESP32-S3" else WIFI_HZ
            settings = wanted(
                radio, mode.delivery, sample_rate_sps=sps, spectrum_size=size, centre_hz=centre
            )
            radio.apply(settings, present)
            if present is None:
                radio.start()
            radio.discard()
            present = settings
            (block,) = blocks(radio, 1)
            hertz, level = strongest(block, settings, radio)
            points = size or 1 << (block.samples.bit_length() - 1)
            assert abs(hertz - SIGNAL_HZ) <= sps / points, settings
            assert level == pytest.approx(SIGNAL_DBFS, abs=0.5), settings
            # The clock is the soonest frame, and at the beginning there are not many.
            now_us = time.time_ns() / 1000
            assert -2e4 <= now_us - block.start_us - block.samples * 1e6 / sps < 1e6


def test_the_orders_that_a_board_gets(bench):
    board = bench.board("ESP32-S3")
    radio = bench.open(board)
    assert not any(order.startswith(("CAP2", "SPEC ", "IQS")) for order in board.orders)
    board.orders.clear()
    centre = 2_401_250_000
    first = begin(radio, wanted(radio, Delivery.STREAM, centre_hz=centre))
    blocks(radio, 2)
    # Another way to deliver needs another place, although the frequency stays.
    second = wanted(radio, Delivery.BURST, centre_hz=centre, sample_rate_sps=80_000_000)
    radio.apply(second, first)
    radio.discard()
    blocks(radio, 1)
    third = wanted(radio, Delivery.BURST, centre_hz=2_000_400_000, sample_rate_sps=80_000_000)
    radio.apply(third, second)
    automatic = wanted(
        radio, Delivery.BURST, centre_hz=2_000_400_000, sample_rate_sps=80_000_000, gain=None,
        automatic_gain=True,
    )  # fmt: skip
    radio.apply(automatic, third)
    radio.close()
    orders = [order for order in board.orders if not order.startswith("SYNC")]
    assert orders == [
        *("BANDWIDTH 16", "FOFS 250", "FREQ 2397", "GAIN MANUAL 40", "IQS 0 128 16 6 0 2"),
        *("BANDWIDTH 69", "FOFS 250", "FREQ 2401", "GAIN MANUAL 40"),
        # With each frequency, and once more because the gain is a setting of its own.
        *("GAIN MANUAL 40", "CAP20 16380 0"),
        *("FOFS 480", "FREQ 2000", "GAIN MANUAL 40", "GAIN HARDWARE", "RELEASE"),
    ]


def test_a_frequency_without_room_below_is_refused_for_the_stream(bench):
    radio = bench.open(bench.board("ESP32-S3"))
    with pytest.raises(RadioError) as refused:
        radio.apply(wanted(radio, Delivery.STREAM, centre_hz=101_000_000), None)
    assert refused.value.code == "out_of_range"
    with pytest.raises(ContractError):
        radio.apply(wanted(radio, Delivery.STREAM, centre_hz=99_000_000), None)


# --- what goes wrong when it is opened ---


def refused(bench, board):
    with pytest.raises(RadioError) as error:
        bench.open(board)
    return error.value.code, str(error.value)


def test_a_board_that_starts_again_when_its_port_is_opened(bench):
    radio = bench.open(bench.board("ESP32", False, boot_s=1.3))
    assert radio.capabilities.chip == "ESP32"


def test_a_board_that_somebody_uses_at_its_other_port(bench):
    code, text = refused(bench, bench.board(busy=True))
    assert (code, "other port" in text) == ("radio_busy", True)


def test_what_is_no_such_board(bench):
    assert refused(bench, bench.board(deaf=True))[0] == "no_answer"


@pytest.mark.parametrize(
    ("instead", "words"),
    [
        ({"INFO": "S3SDR 7 burst 16380"}, "version 7"),
        ({"INFO": "P4SDR 6 burst 16380"}, "not known"),
        ({"INFO": "ERR command"}, "refuses"),
        ({"INFO": "S3SDR 6 burst 100"}, "can do nothing"),
        ({"CAPS": "CAPS IQ8 GAIN"}, "too old"),
        ({"LIMITS?": "LIMITS {}"}, "unknown way"),
        ({"LIMITS?": 'LIMITS {"gain":[5,2,1],"rates":[80000000]}'}, "can do nothing"),
        ({"LIMITS?": 'LIMITS {"gain":[0,2,1],"rates":[1234]}'}, "can do nothing"),
        ({"SPECINFO?": "SPECINFO nonsense"}, "unknown way"),
        ({"VERSION?": "x" * 9000}, "something else than words"),
    ],
)
def test_a_board_that_says_something_strange(bench, instead, words):
    code, text = refused(bench, bench.board(instead=instead))
    assert code == "radio_failed"
    assert words in text


def test_strange_spectra_are_left_out_and_no_filter_is_no_fault(bench):
    good = [80_000_000, 0, 1024, 1, 6]
    strange = [[1, 2], [80_000_000, 1, 256, 1, 1, 1], [80_000_000, 0, 257, 1, 1, 0], [None] * 5]
    profiles = str([good, *strange]).replace("None", "null")
    radio = bench.open(
        bench.board(
            instead={
                "SPECINFO?": f'SPECINFO {{"continuous":true,"profiles":{profiles}}}',
                "LIMITS?": 'LIMITS {"gain":[0,9,3],"bandwidth":null,"rates":[80000000]}',
                "CAPS": "CAPS RXLIMITS UARTBAUD SPECCAPS",
            }
        )
    )
    offer = radio.capabilities
    (spectra,) = [mode for mode in offer.modes if mode.delivery is Delivery.SPECTRUM]
    assert (spectra.spectrum_sizes, spectra.continuous_capture) == ((1024,), True)
    assert (offer.gain.values, offer.firmware) == ((0, 3, 6, 9), "")
    begin(radio, wanted(radio, Delivery.BURST, gain=3.0))
    blocks(radio, 1)


def test_a_port_that_somebody_has_open(bench):
    board = bench.board()
    bench.open(board)
    assert refused(bench, board)[0] == "radio_busy"


def test_a_port_that_is_gone_or_is_none(bench, tmp_path, monkeypatch):
    board = bench.board()
    driver = bench.driver(board)
    (found,) = driver.find()
    board.pull()
    with pytest.raises(RadioError) as error:
        driver.open(found, DEVICE)
    assert error.value.code == "radio_lost"
    # A device that is no serial port.
    driver = bench.driver("/dev/null")
    (found,) = driver.find()
    with pytest.raises(RadioError) as error:
        driver.open(found, DEVICE)
    assert error.value.code == "wrong_setting"


# --- what goes wrong later ---


def test_a_damaged_burst_is_left_out(bench):
    board = bench.board("ESP32-C3", spoils=(2,), loses=(4,), fails=1)
    radio = bench.open(board)
    settings = begin(radio, wanted(radio, Delivery.BURST))
    for block in blocks(radio, 3):
        assert strongest(block, settings, radio)[1] == pytest.approx(SIGNAL_DBFS, abs=0.5)
    assert board.bursts == 6


@pytest.mark.parametrize("way", [("ESP32", False), ("ESP32-C3",)])
@pytest.mark.parametrize("fault", ["resets", "cuts"])
def test_a_board_that_starts_again_gets_its_settings_again(bench, way, fault):
    board = bench.board(*way, **{fault: 3})
    radio = bench.open(board)
    settings = begin(radio, wanted(radio, Delivery.BURST, centre_hz=2_440_000_000, gain=33.0))
    found = blocks(radio, 5)
    assert (board.mhz, board.gain) == (2440, 33)
    assert [block.dropped // block.samples for block in found] == [0, 0, 1, 0, 0]
    for block in found:
        hertz, level = strongest(block, settings, radio)
        assert hertz == pytest.approx(SIGNAL_HZ, abs=20_000)
        # One step of the gain is one decibel here.
        assert level == pytest.approx(SIGNAL_DBFS - 7, abs=0.6)


def test_a_running_capture_of_a_board_that_forgot_its_settings_is_lost(bench):
    board = bench.board("ESP32-S3", ends=1)
    radio = bench.open(board)
    begin(radio, wanted(radio, Delivery.SPECTRUM))
    blocks(radio, 1)
    board.mhz = 2412
    with pytest.raises(RadioError, match="forgotten") as error:
        blocks(radio, 9)
    assert error.value.code == "radio_lost"


def test_a_gain_that_the_board_has_not_everywhere_is_no_silent_change(bench):
    board = bench.board("ESP32-C5", gain_above=(5000, 50))
    radio = bench.open(board)
    present = begin(radio, wanted(radio, Delivery.BURST, gain=60.0))
    radio.apply(wanted(radio, Delivery.BURST, gain=60.0, centre_hz=2_450_000_000), present)
    assert board.orders[-2:] == ["FREQ 2450", "GAIN MANUAL 60"]
    with pytest.raises(RadioError) as error:
        radio.apply(wanted(radio, Delivery.BURST, gain=60.0, centre_hz=5_500_000_000), present)
    assert error.value.code == "radio_failed"


@pytest.mark.parametrize("delivery", [Delivery.SPECTRUM, Delivery.STREAM])
def test_damaged_frames_are_left_out_and_the_next_one_is_found(bench, delivery):
    radio = bench.open(bench.board("ESP32-S3", spoils=(3,), loses=(20, 21)))
    settings = begin(radio, wanted(radio, delivery, centre_hz=SIGNAL_HZ - 30_000))
    count = 30 if delivery is Delivery.SPECTRUM else 5
    found = blocks(radio, count)
    if delivery is Delivery.STREAM:
        # Three frames of 256 samples, and every one of those samples is missed.
        assert sum(block.dropped for block in found) == 3 * 256
        assert found[0].dropped == 0
        ends = [block.start_us + block.samples * 8 for block in found]
        for end, after in zip(ends, found[1:], strict=False):
            assert after.start_us - end == pytest.approx(after.dropped * 8, abs=1000)
    else:
        assert sum(block.dropped // block.finished.spanned for block in found) == 3
    for block in found:
        assert strongest(block, settings, radio)[1] == pytest.approx(SIGNAL_DBFS, abs=1)


def test_what_the_board_could_not_send_is_counted(bench):
    radio = bench.open(bench.board("ESP32-S3", gaps={7: 2}))
    begin(radio, wanted(radio, Delivery.STREAM))
    found = blocks(radio, 4)
    assert [block.dropped for block in found] == [0, 512, 0, 0]
    assert found[0].samples == 7 * 256, "a block has no hole"
    radio.close()
    radio = bench.open(bench.board("ESP32-S3", leaves_out=5))
    settings = begin(radio, wanted(radio, Delivery.SPECTRUM))
    found = blocks(radio, 4)
    assert [block.dropped // found[0].finished.spanned for block in found] == [0, 0, 5, 0]
    assert found[0].finished.transforms * settings.spectrum_size == found[0].samples
    assert found[0].samples < found[0].finished.spanned


@pytest.mark.parametrize("delivery", [Delivery.SPECTRUM, Delivery.STREAM])
def test_a_capture_that_ends_by_itself_is_begun_again(bench, delivery):
    board = bench.board("ESP32-S3", ends=2)
    radio = bench.open(board)
    begin(radio, wanted(radio, delivery))
    blocks(radio, 8 if delivery is Delivery.SPECTRUM else 1)
    assert board.runs == 3


@pytest.mark.parametrize(
    ("delivery", "faults"),
    [
        (Delivery.BURST, {"fails": 99}),
        (Delivery.STREAM, {"spoils": range(99)}),
        (Delivery.SPECTRUM, {"ends": 99, "loses": range(99)}),
    ],
)
def test_if_nothing_is_right_the_radio_has_failed(bench, delivery, faults):
    radio = bench.open(bench.board("ESP32-S3", **faults))
    begin(radio, wanted(radio, delivery))
    with pytest.raises(RadioError) as error:
        blocks(radio, 5)
    assert error.value.code == "radio_failed"


@pytest.mark.parametrize(
    ("delivery", "word"), [(Delivery.BURST, "CAP20"), (Delivery.STREAM, "IQS")]
)
def test_an_order_that_is_refused_says_so(bench, delivery, word):
    board = bench.board("ESP32-S3", instead={word: "ERR gain"})
    radio = bench.open(board)
    begin(radio, wanted(radio, delivery))
    with pytest.raises(RadioError, match="gain"):
        blocks(radio, 1)


@pytest.mark.parametrize("delivery", list(Delivery))
def test_a_board_that_is_pulled_out_is_lost(bench, delivery):
    board = bench.board("ESP32-S3")
    radio = bench.open(board)
    begin(radio, wanted(radio, delivery))
    blocks(radio, 1)
    board.pull()
    with pytest.raises(RadioError) as error:
        blocks(radio, 99)
    assert error.value.code == "radio_lost"
    radio.close()


def test_a_radio_that_is_stopped_gives_nothing_until_it_starts(bench):
    radio = bench.open(bench.board("ESP32-C6"))
    settings = begin(radio, wanted(radio, Delivery.SPECTRUM))
    blocks(radio, 1)
    radio.stop()
    assert radio.read(0.05) is None
    radio.start()
    blocks(radio, 1)
    with contextlib.suppress(RadioError):
        radio.set_correction(1.0)
    assert radio.locked() is None
    assert settings


# --- the parts ---


@pytest.mark.parametrize("samples", [1, 2, 3, 256, 257])
def test_ten_bits_are_unpacked_as_they_were_packed(samples):
    numbers = np.random.default_rng(samples).integers(-512, 512, (samples, 2))
    whole = 0
    for place, (i, q) in enumerate(numbers):
        whole |= (int(i) & 1023 | (int(q) & 1023) << 10) << 20 * place
    data = whole.to_bytes((20 * samples + 7) // 8, "little")
    got = unpacked(data, samples).reshape(-1, 2)
    assert (got == numbers * [1, -1]).all()


def test_the_soonest_block_says_the_time(monkeypatch):
    from cookie_jar_sdr.drivers.espsdr import capture

    clock, late = Clock(1_000), [5, 3, 9, 400, 3]
    times = []
    for number, delay_ms in enumerate(late):
        arrived_ms = 1_000_000 + 100 * (number + 1) + delay_ms
        monkeypatch.setattr(capture.time, "time_ns", lambda at=arrived_ms: at * 1_000_000)
        times.append(clock.time_us(100 * number, 100 * (number + 1)) / 1000)
    behind = [at - 1_000_000 - 100 * number for number, at in enumerate(times)]
    assert behind == pytest.approx([5, 3, 3, 3.4, 3], abs=0.05)
    # Somebody has set the clock.
    monkeypatch.setattr(capture.time, "time_ns", lambda: 5_000_000 * 1_000_000)
    assert clock.time_us(500, 600) / 1000 == 5_000_000 - 100


def test_a_port_with_another_name_is_still_known(bench, tmp_path):
    """As in a container, that has the port under a name of its own."""
    board = bench.board("ESP32-C6")
    renamed = tmp_path / "ttySDR0"
    try:
        os.mknod(renamed, stat.S_IFCHR | 0o600, os.stat(board.port).st_rdev)
    except PermissionError:
        pytest.skip("only root can make a device")
    driver = bench.driver(board)
    driver._listed = (str(renamed),)
    (found,) = driver.find()
    assert (found.place, found.product) == ("1-1.1", "303a:1001")
    # Without anything that Linux says about it, it is called by its own name.
    shutil.rmtree(tmp_path / "dev")
    (found,) = driver.find()
    assert (found.place, found.product) == ("ttySDR0", "")


# --- as the agent uses it ---


def probed(board, tmp_path, **wishes):
    """Whether ``sdrctl probe`` was content with it, and what it said."""
    said = []
    environment = {
        **os.environ,
        "SDR_SERIAL": board.port,
        "SDR_SYSFS_DIR": str(tmp_path),
    }
    wished = p.Wishes(**{"driver": "espsdr", "minutes": 0.04, "unplug": False, **wishes})
    content = asyncio.run(p.Probe(environment, wished, p.Report(said.append)).run())
    return content, "\n".join(said)


@pytest.mark.parametrize(
    ("way", "wishes", "shown"),
    [
        (("ESP32", False), {}, "at 40 MS/s"),
        # It has no such rate, so its own fastest one is taken.
        (("ESP32-H2",), {}, "at 32 MS/s"),
        (("ESP32-C6",), {"delivery": Delivery.SPECTRUM, "spectrum_size": 256}, "at 40 MS/s"),
        (("ESP32-S3",), {"delivery": Delivery.STREAM}, "ppm against this machine"),
    ],
)
def test_the_probe_tries_such_a_board(bench, tmp_path, way, wishes, shown):
    # It is loud at one place alone, and what is heard there comes at once.
    board = bench.board(*way, signals=[(2_434_000_000, -10.0)])
    content, said = probed(board, tmp_path, **wishes)
    assert content, said
    assert shown in said
    assert "ok     change of " in said
    assert f"{board.chip.name} | espsdr |" in said
    assert "34:85:18" not in said


def test_the_probe_says_what_is_wrong_with_a_board(bench, tmp_path):
    content, said = probed(bench.board(busy=True), tmp_path)
    assert not content
    assert "FAILED opened: Another program has the radio open." in said
    content, said = probed(bench.board("ESP32-H2"), tmp_path, sample_rate_sps=80_000_000)
    assert not content
    assert "sample_rate_sps" in said
