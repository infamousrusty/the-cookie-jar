"""Samples from the process with the radio to the thread that works them out."""

from __future__ import annotations

import itertools
import os
import socket
import struct
import threading
import time

import msgspec
import numpy as np
import pytest
from signals import as_bytes, carrier
from sound import channel, sent, tone_in

from cookie_jar_sdr.agent.outlet import _WAITING, Outlet
from cookie_jar_sdr.contracts import (
    AudioChannel,
    ContractError,
    Delivery,
    Flag,
    IdKind,
    ReceiveMode,
    ReceiverConfiguration,
    SampleFormat,
    SpectrumView,
    Window,
    decode_frame,
    new_id,
)
from cookie_jar_sdr.drivers.base import Block
from cookie_jar_sdr.dsp import pipeline as pipeline_module
from cookie_jar_sdr.dsp.pipeline import Pipeline, Silence, Vitals
from cookie_jar_sdr.dsp.spectrum import Line
from cookie_jar_sdr.link import UnixListener
from cookie_jar_sdr.link.samples import (
    LONGEST_PIECE,
    Heard,
    SamplesReader,
    Tuned,
    samples_head,
    tuned_piece,
)

DEVICE = new_id(IdKind.DEVICE)
RATE = 1_000_000
CENTRE = 100_000_000
BLOCK = 20_000


def tuned(**changes):
    fields = {"centre_hz": CENTRE, "sample_rate_sps": RATE, "run": 7, "revision": 1}
    more = {name: changes.pop(name) for name in list(changes) if name in Tuned.__struct_fields__}
    return Tuned(
        configuration=ReceiverConfiguration(device_id=DEVICE, **{**fields, **changes}),
        **{"sample_format": SampleFormat.CU8, "simulated": True, **more},
    )


def block(number, hertz=100_237.0, **more):
    data = as_bytes(carrier(hertz, RATE, BLOCK, dbfs=-20, first=number * BLOCK))
    fields = {"samples": BLOCK, "start_us": 1_000_000 + number * 20_000, **more}
    return Block(data=data, **fields)


class Side:
    """The process with the radio: a socket and an outlet."""

    def __init__(self, folder, user=None):
        self.path = folder / "samples.sock"
        self.listener = UnixListener(self.path).open()
        self.outlet = Outlet(self.listener, os.getuid() if user is None else user)

    def fetch(self):
        end = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        end.settimeout(5)
        end.connect(str(self.path))
        return end

    def listened(self, wanted=True):
        """Wait until somebody listens, or nobody."""
        until(lambda: (self.outlet._waiting is not None) is wanted)

    def close(self):
        # Closing alone does not wake the thread that waits for a listener.
        self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()


def until(true, patience_s=5.0):
    end = time.monotonic() + patience_s
    while not (found := true()):
        assert time.monotonic() < end, "it does not happen"
        time.sleep(0.005)
    return found


@pytest.fixture
def side(tmp_path):
    one = Side(tmp_path)
    yield one
    one.close()


# --- the way ---


def test_a_listener_hears_the_setting_first_and_then_every_sample(side):
    assert side.outlet.send(block(0)) == 0, "nobody listens, and nothing is lost by that"
    side.outlet.tune(tuned())
    with side.fetch() as end:
        reader = SamplesReader(end)
        assert reader.read() == tuned()
        side.listened()
        for number in range(3):
            assert side.outlet.send(block(number, dropped=number, overload=number == 1)) == 0
            piece = reader.read()
            assert bytes(piece.data) == block(number).data
            assert piece[1:] == (1_000_000 + number * 20_000, number, number == 1)
    side.outlet.send(block(4))
    side.listened(False)
    # Whoever comes next begins with the setting that holds then.
    side.outlet.tune(tuned(revision=2))
    with side.fetch() as end:
        assert SamplesReader(end).read() == tuned(revision=2)


def test_a_slow_listener_misses_the_oldest_and_is_told_how_much(side):
    side.outlet.tune(tuned())
    with side.fetch() as end:
        side.listened()
        thrown_away = [side.outlet.send(block(number)) for number in range(60)]
        assert set(thrown_away) == {0, BLOCK}
        reader = SamplesReader(end)
        assert reader.read() == tuned()
        heard = [reader.read()]
        first = heard[0].start_us
        lost, number = heard[0].lost, 1
        while heard[-1].start_us < 1_000_000 + 59 * 20_000:
            piece = reader.read()
            # What is missing is exactly what the times leave out.
            step = (piece.start_us - heard[-1].start_us) // 20_000
            assert piece.lost == (step - 1) * BLOCK
            heard.append(Heard(memoryview(b""), *piece[1:]))
            lost, number = lost + piece.lost, number + 1
        assert (first, lost) == (1_000_000, sum(thrown_away))
        assert number + lost // BLOCK == 60
        assert number >= _WAITING


def test_many_short_pieces_may_wait_as_long_as_a_few_long_ones(side):
    """A chip sends the spectra that it works out as fast as the line takes them."""

    def spectrum(number, every_us=330):
        return block(number)._replace(data=bytes(256), start_us=1_000_000 + number * every_us)

    side.outlet.tune(tuned())
    with side.fetch() as end:
        side.listened()
        while side.outlet._waiting:
            time.sleep(0.01)
        # Nobody reads yet, and what the socket takes meanwhile is no part of this.
        end.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1)
        assert {side.outlet.send(spectrum(number)) for number in range(400)} == {0}
        thrown_away = [side.outlet.send(spectrum(number)) for number in range(400, 9_000)]
        assert sum(thrown_away) > 0
        assert len(side.outlet._waiting) <= 150_000 // 330 + 2
        side.outlet.tune(tuned(revision=2))
        # Also if the clock of the board stands still there is an end.
        for _ in range(5_000):
            side.outlet.send(spectrum(1, 0))
        assert len(side.outlet._waiting) <= 2_049


def test_a_new_setting_does_not_wait_behind_samples_of_the_old_one(side):
    side.outlet.tune(tuned())
    with side.fetch() as end:
        side.listened()
        for number in range(60):
            side.outlet.send(block(number))
        side.outlet.tune(tuned(revision=2))
        side.outlet.send(block(60))
        reader, pieces = SamplesReader(end), []
        while not pieces or pieces[-1] != tuned(revision=2):
            pieces.append(reader.read())
        assert len(pieces) < 60
        assert reader.read().start_us == 1_000_000 + 60 * 20_000


def test_another_user_gets_no_samples(tmp_path, caplog):
    one = Side(tmp_path, user=os.getuid() + 1)
    one.outlet.tune(tuned())
    with one.fetch() as end:
        assert SamplesReader(end).read() is None
    assert f"refused user {os.getuid()}" in caplog.text
    one.close()


@pytest.mark.parametrize(
    "raw",
    [
        b"X" * 28,
        struct.pack("<4sBB2xIQQ", b"CJSQ", 9, 0, 0, 0, 0),
        samples_head(LONGEST_PIECE + 1, start_us=0, lost=0, overload=False),
        struct.pack("<4sBB2xIQQ", b"CJSQ", 1, 0, 2, 0, 0) + b"{}",
    ],
)
def test_damaged_pieces_are_refused(raw):
    ours, theirs = socket.socketpair()
    with ours, theirs:
        theirs.sendall(raw)
        with pytest.raises(ContractError):
            SamplesReader(ours).read()


def test_an_end_in_the_middle_of_a_piece_is_an_end():
    for cut in (10, 30):
        ours, theirs = socket.socketpair()
        with ours:
            theirs.sendall((b"".join(tuned_piece(tuned())))[:cut])
            theirs.close()
            assert SamplesReader(ours).read() is None


# --- the thread ---


class Listened:
    """A pipeline, and everything that it has shown."""

    def __init__(self, path, run=7, device_id=DEVICE):
        self.shown, self.peaks, self.silent = {}, {}, {}
        self.pipeline = Pipeline(path, device_id, run, self._show)

    def _show(self, pipeline, shown):
        assert pipeline is self.pipeline
        for one in shown:
            if one.frame is not None:
                self.shown.setdefault(one.watch, []).append(decode_frame(one.frame))
            if isinstance(one.note, Silence):
                self.silent.setdefault(one.watch, []).append(one.note)
            elif one.note is not None:
                self.peaks.setdefault(one.watch, []).append(one.note)

    def end(self):
        self.pipeline.stop()
        self.pipeline.join(5)
        assert not self.pipeline.works


@pytest.fixture
def listened(side):
    one = Listened(side.path)
    one.pipeline.watch(1, SpectrumView(size=1024, peaks=2))
    side.outlet.tune(tuned())
    one.pipeline.start()
    side.listened()
    yield one
    one.end()


def feed(side, *numbers, **more):
    for number in numbers:
        side.outlet.send(block(number, **more))
        time.sleep(0.002)


def place(frame):
    points = len(frame.levels)
    strongest = max(range(points), key=frame.levels.__getitem__)
    return frame.stamp.frequency_hz + (strongest - points / 2) * frame.span_hz / points


def test_a_frame_says_everything_about_itself(side, listened):
    feed(side, *range(3))
    feed(side, 5, dropped=2 * BLOCK, overload=True)
    feed(side, 6)
    frames = until(lambda: len(listened.shown.get(1, ())) == 3 and listened.shown[1])
    stamps = [frame.stamp for frame in frames]
    assert {(s.run, s.revision, s.frequency_hz) for s in stamps} == {(7, 1, CENTRE)}
    assert [s.lost_samples for s in stamps] == [0, 2 * BLOCK, 0]
    plain = Flag.UNCALIBRATED | Flag.SIMULATED
    assert [s.flags for s in stamps] == [
        plain,
        plain | Flag.GAP | Flag.OVERLOAD,
        plain | Flag.OVERLOAD,
    ]
    assert stamps[0].time_us == 1_000_000
    for before, after in itertools.pairwise(stamps):
        assert after.time_us - before.time_us == pytest.approx(before.interval_us, abs=2)
    assert stamps[0].interval_us == pytest.approx(40_000, abs=1_100)
    # Half of the second line and a bit more is missing, and it is longer by that.
    assert (stamps[0].analysed, stamps[1].analysed) == (1.0, pytest.approx(0.33, abs=0.02))
    for frame in frames:
        assert abs(place(frame) - CENTRE - 100_237) <= RATE / 1024
        assert frame.point_width_hz == pytest.approx(2.0 * RATE / 1024, rel=0.01)
        assert frame.floor_dbfs + frame.step_db * max(frame.levels) == pytest.approx(-20, abs=1)
    (peaks,) = listened.peaks[1]
    assert peaks.peaks[0].frequency_hz == pytest.approx(CENTRE + 100_237, abs=RATE / 1024)
    assert peaks.peaks[0].level_dbfs == pytest.approx(-20, abs=0.5)


def test_after_a_change_no_line_mixes_the_old_and_the_new(side, listened):
    """The signal is at another place of the band once the radio is tuned elsewhere."""
    feed(side, *range(5))
    until(lambda: len(listened.shown.get(1, ())) == 2)
    side.outlet.tune(tuned(revision=2, centre_hz=CENTRE + 50_000))
    feed(side, *range(5, 10), hertz=50_237.0)
    until(lambda: len(listened.shown[1]) == 4)
    for frame in listened.shown[1]:
        centre = {1: CENTRE, 2: CENTRE + 50_000}[frame.stamp.revision]
        assert frame.stamp.frequency_hz == centre
        assert abs(place(frame) - CENTRE - 100_237) <= RATE / 1024
        beside = [level for level in frame.levels if level > max(frame.levels) - 80]
        assert len(beside) < 12
    assert listened.shown[1][2].stamp.time_us == 1_000_000 + 5 * 20_000


@pytest.mark.parametrize(
    ("wanted_ppm", "applied_ppm"), [(0.0, 0.0), (40.0, 40.0), (40.0, 0.0), (-37.5, -38.0)]
)
def test_what_the_radio_does_not_correct_is_corrected_here(side, wanted_ppm, applied_ppm):
    """The crystal is off by the wanted correction, and the radio has made up for some."""
    centre = 1_000_000_000
    heard = centre * (1 + wanted_ppm * 1e-6) / (1 + applied_ppm * 1e-6)
    one = Listened(side.path)
    one.pipeline.watch(1, SpectrumView(size=4096))
    side.outlet.tune(tuned(centre_hz=centre, correction_ppm=wanted_ppm, applied_ppm=applied_ppm))
    one.pipeline.start()
    side.listened()
    feed(side, *range(3), hertz=1_000_100_000 - heard)
    (frame,) = until(lambda: one.shown.get(1))
    assert abs(place(frame) - 1_000_100_000) <= RATE / 4096
    # The clock that is off is the one that samples, so the band is as much wider.
    assert frame.span_hz == round(RATE * heard / centre)
    one.end()


def test_watchers_come_go_and_change_their_minds(side, listened):
    feed(side, *range(5))
    until(lambda: len(listened.shown.get(1, ())) == 2)
    listened.pipeline.watch(2, SpectrumView(size=256, frames_per_s=50))
    listened.pipeline.watch(1, None)
    feed(side, *range(5, 10))
    until(lambda: len(listened.shown.get(2, ())) >= 4)
    assert len(listened.shown[1]) == 2
    assert {len(frame.levels) for frame in listened.shown[2]} == {256}


def test_another_view_gets_its_first_list_at_once(side, listened):
    feed(side, *range(5))
    until(lambda: listened.peaks.get(1))
    listened.pipeline.watch(1, SpectrumView(size=256, peaks=1))
    feed(side, *range(5, 10))
    until(lambda: len(listened.shown[1][-1].levels) == 256)
    assert len(listened.peaks[1]) == 2


AM, NFM = ReceiveMode.AM, ReceiveMode.NFM
#: Two stations of one band, and the tones that they send.
FIRST = channel(AM, CENTRE + 300_000)
SECOND = channel(NFM, CENTRE - 200_000)


def on_air(seconds, moved_hz=0):
    """Both stations, in blocks as the radio delivers them."""
    samples = sent(AM, seconds, RATE, offset_hz=300_000 - moved_hz, tone_hz=700) + sent(
        NFM, seconds, RATE, offset_hz=-200_000 - moved_hz, tone_hz=1_200
    )
    for number in range(len(samples) // BLOCK):
        part = samples[number * BLOCK : (number + 1) * BLOCK]
        yield Block(data=as_bytes(part), samples=BLOCK, start_us=1_000_000 + number * 20_000)


def send(side, blocks):
    for one in blocks:
        side.outlet.send(one)
        time.sleep(0.004)


def tone_of(frames, hertz):
    """How far this tone stands out in the last frames."""
    sound = np.concatenate([np.frombuffer(one.samples, "<i2") for one in frames]) / 32_767
    return tone_in(sound, frames[0].rate_sps, hertz)[1]


def test_two_listeners_hear_two_channels_of_one_radio(side, listened):
    """And who looks sees all of it."""
    listened.pipeline.watch(2, FIRST)
    listened.pipeline.watch(3, SECOND)
    send(side, on_air(1.0))
    until(lambda: len(listened.shown.get(3, ())) >= 14)
    first, second = listened.shown[2], listened.shown[3]
    assert tone_of(first[-8:], 700) > 30
    assert tone_of(second[-8:], 1_200) > 30
    assert {one.stamp.frequency_hz for one in first} == {CENTRE + 300_000}
    assert {(one.stamp.run, one.stamp.revision) for one in first + second} == {(7, 1)}
    assert {one.stamp.flags for one in first} == {Flag.UNCALIBRATED | Flag.SIMULATED}
    assert listened.silent == {2: [Silence(None, "")], 3: [Silence(None, "")]}
    # Both come from the same samples, the one 23 ms later than the other.
    apart = second[0].stamp.time_us - first[0].stamp.time_us
    assert apart == pytest.approx(36_667 - 14_417, abs=5)
    assert len(listened.shown[1]) >= 24


def test_a_listener_is_told_when_the_radio_goes_elsewhere_and_comes_back(side, listened):
    listened.pipeline.watch(2, FIRST)
    send(side, on_air(0.4))
    until(lambda: listened.shown.get(2))
    side.outlet.tune(tuned(revision=2, centre_hz=CENTRE + 5_000_000))
    send(side, on_air(0.2))
    until(lambda: len(listened.silent[2]) == 2)
    side.outlet.tune(tuned(revision=3, centre_hz=CENTRE + 200_000))
    send(side, on_air(0.8, moved_hz=200_000))
    until(lambda: sum(one.stamp.revision == 3 for one in listened.shown[2]) >= 10)
    assert listened.silent[2] == [
        Silence(None, ""),
        Silence("out_of_range", "frequency_hz"),
        Silence(None, ""),
    ]
    assert {one.stamp.revision for one in listened.shown[2]} == {1, 3}
    assert tone_of(listened.shown[2][-6:], 700) > 30
    # Beside the middle of the picture, and still the time of the samples.
    assert listened.shown[2][-1].stamp.frequency_hz == CENTRE + 300_000


def test_another_channel_in_the_place_of_one_is_heard_at_once(side, listened):
    listened.pipeline.watch(2, FIRST)
    send(side, on_air(0.4))
    until(lambda: listened.shown.get(2))
    listened.pipeline.watch(2, SECOND)
    send(side, on_air(0.8))
    until(lambda: len(listened.shown[2]) >= 15)
    assert tone_of(listened.shown[2][-6:], 1_200) > 30
    assert listened.silent[2] == [Silence(None, "")]
    listened.pipeline.watch(2, msgspec.structs.replace(SECOND, frequency_hz=CENTRE + 499_999))
    send(side, on_air(0.1))
    until(lambda: listened.silent[2][1:] == [Silence("out_of_range", "frequency_hz")])


def test_whoever_has_left_is_told_nothing_more(side, listened):
    listened.pipeline.watch(2, FIRST)
    send(side, on_air(0.4))
    until(lambda: listened.shown.get(2))
    listened.pipeline.watch(2, None)
    send(side, on_air(0.2))
    before = until(lambda: listened.shown[1][-1].stamp.time_us > 1_100_000 and len(listened.shown))
    count = len(listened.shown[2])
    send(side, on_air(0.4))
    assert (len(listened.shown[2]), len(listened.shown)) == (count, before)
    # Whoever listens again begins with what is heard then.
    late = [one._replace(start_us=one.start_us + 60_000_000) for one in on_air(0.4)]
    listened.pipeline.watch(3, FIRST)
    send(side, late)
    until(lambda: listened.shown.get(3))
    assert listened.shown[3][0].stamp.time_us == pytest.approx(61_000_000, abs=60_000)
    # Under a number that somebody else had, they are told how it is as well.
    assert listened.silent == {2: [Silence(None, "")], 3: [Silence(None, "")]}
    listened.pipeline.watch(2, FIRST)
    send(side, late)
    until(lambda: listened.silent[2] == [Silence(None, "")] * 2)


def test_the_sound_says_what_was_lost(side, listened):
    listened.pipeline.watch(2, FIRST)
    blocks = list(on_air(1.0))
    del blocks[20:23]
    blocks[20] = blocks[20]._replace(dropped=3 * BLOCK)
    send(side, blocks)
    until(lambda: len(listened.shown.get(2, ())) >= 14)
    told = [one.stamp.lost_samples for one in listened.shown[2]]
    assert (sum(told), len(told) - told.count(0)) == (3 * BLOCK, 1)
    times = [one.stamp.time_us for one in listened.shown[2]]
    assert np.diff(times).tolist() == pytest.approx([60_000] * (len(times) - 1), abs=2)


def test_a_radio_whose_clock_is_off_is_heard_at_the_right_place(side):
    """With 40 ppm a channel at 1 GHz lies 40 kHz beside the place where the radio finds
    it."""
    centre, wanted = 1_000_000_000, channel(NFM, 1_000_200_000)
    off = centre * (1 + 40e-6)
    one = Listened(side.path)
    one.pipeline.watch(1, wanted)
    side.outlet.tune(tuned(centre_hz=centre, correction_ppm=40.0))
    one.pipeline.start()
    side.listened()
    samples = sent(NFM, 0.8, RATE, offset_hz=wanted.frequency_hz - off)
    for number in range(40):
        part = as_bytes(samples[number * BLOCK : (number + 1) * BLOCK])
        side.outlet.send(Block(data=part, samples=BLOCK, start_us=number * 20_000))
        time.sleep(0.004)
    until(lambda: len(one.shown.get(1, ())) >= 11)
    assert tone_of(one.shown[1][-6:], 1_000) > 30
    assert one.shown[1][-1].stamp.frequency_hz == wanted.frequency_hz
    one.end()


def test_far_from_the_middle_the_clock_counts_as_well(side):
    """With 200 ppm a place 450 kHz beside the middle is off by 90 Hz."""
    true, wanted = 1 + 200e-6, channel(ReceiveMode.USB, CENTRE + 450_000)
    one = Listened(side.path)
    one.pipeline.watch(1, wanted)
    side.outlet.tune(tuned(correction_ppm=200.0))
    one.pipeline.start()
    side.listened()
    place = (wanted.frequency_hz - CENTRE * true) / true
    samples = sent(ReceiveMode.USB, 0.8, RATE, offset_hz=place)
    for number in range(40):
        part = as_bytes(samples[number * BLOCK : (number + 1) * BLOCK])
        side.outlet.send(Block(data=part, samples=BLOCK, start_us=number * 20_000))
        time.sleep(0.004)
    until(lambda: len(one.shown.get(1, ())) >= 11)
    # The channel is 2.8 kHz wide by one clock and by the other, which is a quarter of a hertz.
    assert tone_of(one.shown[1][-6:], 1_000.28) > 30
    one.end()


def test_the_samples_of_another_radio_are_not_taken(side, caplog):
    for one in (Listened(side.path, run=8), Listened(side.path, device_id=new_id(IdKind.DEVICE))):
        side.outlet.tune(tuned())
        one.pipeline.start()
        until(lambda: not one.pipeline.works)  # noqa: B023
        assert "the samples of another radio" in caplog.text
        caplog.clear()
        # The radio goes on, and notices with the next samples that nobody is there.
        side.outlet.send(block(0))
        side.listened(False)


@pytest.mark.parametrize("delivery", [Delivery.STREAM, Delivery.BURST])
def test_samples_of_no_known_format_are_not_worked_out(side, caplog, delivery):
    side.outlet.tune(tuned(delivery=delivery, sample_format=None))
    one = Listened(side.path)
    one.pipeline.start()
    until(lambda: not one.pipeline.works)
    assert "cannot be understood: samples without a format" in caplog.text


def test_it_can_be_stopped_at_any_time(side, tmp_path):
    nobody = Listened(tmp_path / "nothing.sock")
    nobody.pipeline.stop()
    nobody.pipeline.start()
    nobody.end()
    early = Listened(side.path)
    early.pipeline.stop()
    early.pipeline.start()
    early.end()
    side.outlet.send(block(0))
    side.listened(False)
    waits = Listened(side.path)
    waits.pipeline.start()
    side.listened()
    began = time.monotonic()
    waits.end()
    assert time.monotonic() - began < 1


def test_the_level_and_the_load_are_known_once_a_second(side, listened, monkeypatch):
    monkeypatch.setattr(pipeline_module, "_VITALS_S", 0.05)
    assert listened.pipeline.vitals == Vitals()
    for number in range(100):
        feed(side, number)
        if listened.pipeline.vitals.level_dbfs is not None:
            break
    vitals = listened.pipeline.vitals
    assert vitals.level_dbfs == pytest.approx(-20, abs=0.1)
    assert 0 < vitals.load <= 1
    assert 0 < vitals.busy <= 1


CUT = (1024, Window.BLACKMAN_HARRIS, 1024)


def test_a_thread_that_is_too_busy_does_less(side, monkeypatch, caplog):
    """And more again once it has the time."""
    caplog.set_level("INFO")
    one = Pipeline(side.path, DEVICE, 7, lambda *_: None)
    setting = pipeline_module._Setting(tuned(), {})
    meter = setting.spectrometer
    one._keep_up(setting, 0.99)
    assert meter.slowed == {}, "without a watcher there is nothing to leave out"
    one.watch(1, SpectrumView(size=1024))
    one._take_changes(setting, 0.02)
    for busy, one_of in ((0.99, 2), (0.8, 4), (0.5, 4), (0.2, 2), (0.2, 1), (0.1, 1)):
        meter._cuts[CUT].cost = busy
        one._keep_up(setting, busy)
        assert meter.slowed.get(CUT, 1) == one_of
        assert meter._cuts[CUT].cost == 0
    assert "one of 4 for 1024 points with blackman_harris" in caplog.text
    assert "pieces worked out: all" in caplog.text
    one._end.close()


def test_whoever_turns_a_knob_all_the_time_takes_the_sound_from_nobody(side, monkeypatch):
    """Every change costs some milliseconds, and somebody can ask for hundreds in a second."""
    one = Pipeline(side.path, DEVICE, 7, lambda *_: None)
    setting = pipeline_module._Setting(tuned(), {})
    clock, changed = [0.0], []

    def change(ear, wanted):
        changed.append((ear.wanted.squelch_dbfs, wanted.frequency_hz))
        clock[0] += 0.02

    monkeypatch.setattr(pipeline_module.time, "thread_time", lambda: clock[0])
    for number in (1, 2, 3):
        one.watch(number, channel(ReceiveMode.NFM, squelch_dbfs=-float(number)))
    one._take_changes(setting, 0.02)
    monkeypatch.setattr(pipeline_module.Ear, "change", change)
    # Only what is wanted in the end is done, and little of it at once.
    for frequency_hz in range(100_000_000, 100_100_000, 100):
        for number in (1, 2, 3):
            one.watch(number, channel(ReceiveMode.NFM, frequency_hz))
    assert len(one._changes) == 3
    taken = []
    for _ in range(20):
        before = len(changed)
        one._take_changes(setting, 0.02)
        taken.append(len(changed) - before)
    assert changed == [(-1.0, 100_099_900), (-2.0, 100_099_900), (-3.0, 100_099_900)]
    # What was saved up is enough for the first three. From then on it is a fifth of the time.
    assert taken[0] == 3
    for _ in range(100):
        one.watch(1, channel(ReceiveMode.NFM))
        one._take_changes(setting, 0.02)
    assert (len(changed) - 3) * 0.02 == pytest.approx(0.2 * 120 * 0.02, abs=0.03)
    one._end.close()


def test_time_that_nobody_used_is_not_saved_up_for_ever(side, monkeypatch):
    """Or a hundred listeners that come at once after an hour would stop everything."""
    one = Pipeline(side.path, DEVICE, 7, lambda *_: None)
    setting = pipeline_module._Setting(tuned(), {})
    clock, changed = [0.0], []

    def change(_, number, wanted):
        changed.append(number)
        clock[0] += 0.02

    monkeypatch.setattr(pipeline_module.time, "thread_time", lambda: clock[0])
    monkeypatch.setattr(one, "_change", change)
    for _ in range(1_000):
        one._take_changes(setting, 0.02)
    for number in range(10):
        one.watch(number, SpectrumView())
    one._take_changes(setting, 0.02)
    assert changed == [0, 1, 2]
    one._end.close()


def test_a_number_can_stand_for_something_else(side):
    one = Pipeline(side.path, DEVICE, 7, lambda *_: None)
    setting = pipeline_module._Setting(tuned(), {})
    for wanted in (SpectrumView(size=1024), channel(ReceiveMode.AM), SpectrumView(size=512), None):
        one.watch(1, wanted)
        one._take_changes(setting, 0.02)
        assert (1 in one._ears) is isinstance(wanted, AudioChannel)
        assert (1 in one._views) is isinstance(wanted, SpectrumView)
        assert bool(setting.spectrometer._cuts) is isinstance(wanted, SpectrumView)
    one._end.close()


def test_what_is_left_out_stays_so_after_a_change(side, monkeypatch):
    """The machine is no faster because the radio was tuned."""
    monkeypatch.setattr(pipeline_module, "_VITALS_S", 0.0)
    busy = [0.99]
    look = pipeline_module._Gauge.look
    monkeypatch.setattr(
        pipeline_module._Gauge, "look", lambda self: look(self)._replace(busy=busy[0])
    )
    one = Listened(side.path)
    one.pipeline.watch(1, SpectrumView(size=1024))
    side.outlet.tune(tuned())
    one.pipeline.start()
    side.listened()
    feed(side, *range(12))
    until(lambda: any(frame.stamp.analysed < 0.05 for frame in one.shown.get(1, ())))
    # Neither more nor less from now on.
    busy[0] = 0.5
    side.outlet.tune(tuned(revision=2))
    feed(side, *range(12, 24))
    until(lambda: one.shown[1][-1].stamp.revision == 2)
    assert next(f for f in one.shown[1] if f.stamp.revision == 2).stamp.analysed < 0.05
    one.end()


def test_signals_are_told_once_a_second_also_with_one_line_a_second(monkeypatch):
    """Which seldom ends when the second does."""
    setting = pipeline_module._Setting(tuned(), {})

    def told(frames_per_s, seconds):
        found = []
        meter = setting.spectrometer
        meter.watch(1, SpectrumView(size=65_536, frames_per_s=frames_per_s))
        setting.begin_list(1)
        for _ in range(seconds * 50):
            for _, line in meter.feed(np.zeros(20_000, np.complex64)):
                if setting.is_list_due(1, line):
                    found.append(line.start + line.length)
        return found

    for frames_per_s in (1, 2, 3, 25):
        ends = told(frames_per_s, 10)
        assert len(ends) in (9, 10)
        assert np.diff(ends).min() > 0.6 * RATE
        assert np.mean(np.diff(ends)) == pytest.approx(RATE, rel=0.05)
    # On a slow machine a line can be longer. Even then there are no more of them.
    lines = [
        Line(np.empty(0), i * 700_000, 700_000, 1, 0, False, 1.0, Window.HANN) for i in range(100)
    ]
    assert sum(setting.is_list_due(2, line) for line in lines) == 70
    # After a break the next one is told, and not all that were missed.
    list(setting.spectrometer.feed(np.zeros(20_000, np.complex64), lost=5 * RATE))
    assert len(told(25, 2)) == 2


def test_the_level_after_a_change_is_that_of_the_new_place(side, monkeypatch):
    levels = []
    one = Listened(side.path)
    gauge = pipeline_module._Gauge
    monkeypatch.setattr(
        gauge, "look", lambda self: levels.append((self._samples, self._power)) and None
    )
    side.outlet.tune(tuned())
    one.pipeline.start()
    side.listened()
    feed(side, 0, 1)
    until(lambda: len(levels) == 2)
    side.outlet.tune(tuned(revision=2))
    feed(side, 2)
    until(lambda: len(levels) == 3)
    assert [samples for samples, _ in levels] == [BLOCK, 2 * BLOCK, BLOCK]
    assert levels[2][1] == pytest.approx(levels[0][1], rel=0.01)
    one.end()


def test_waiting_is_no_work():
    gauge = pipeline_module._Gauge()
    began = threading.Event()
    gauge.idle(lambda: began.wait(0.3))
    gauge.add(np.zeros(100, np.complex64))
    pipeline_vitals_s, pipeline_module._VITALS_S = pipeline_module._VITALS_S, 0.3
    try:
        vitals = gauge.look()
    finally:
        pipeline_module._VITALS_S = pipeline_vitals_s
    assert vitals.busy < 0.2
    assert vitals.load < 0.2
    assert vitals.level_dbfs == -200
    # What was measured is told, and the next level begins anew.
    gauge.add(np.ones(100, np.complex64))
    gauge._since -= 1
    assert gauge.look().level_dbfs == pytest.approx(0)
    gauge._since -= 1
    assert gauge.look().level_dbfs is None


def test_a_mistake_of_ours_ends_the_thread_and_nothing_else(side, listened, monkeypatch, caplog):
    def fails(*_):
        raise ZeroDivisionError

    monkeypatch.setattr(listened.pipeline, "_hand_over", fails)
    feed(side, 0)
    until(lambda: not listened.pipeline.works)
    assert "has failed" in caplog.text


def test_records_hold_what_they_promise():
    assert msgspec.json.decode(tuned_piece(tuned())[1])["sample_format"] == "cu8"
