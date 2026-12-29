"""Spectra between dsp and the controller: who gets which, and what a slow reader misses."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import ClassVar

import msgspec
import pytest
from bench import PlayedSocket, run, until

from cookie_jar_sdr.contracts import (
    ContractError,
    Delivery,
    IdKind,
    ReceiveMode,
    ReceiverConfiguration,
    SessionState,
    SpectrumFrame,
    SpectrumView,
    Stamp,
    decode_frame,
    new_id,
)
from cookie_jar_sdr.contracts.streaming import AudioChannel, Peaks
from cookie_jar_sdr.dsp import listening as listening_module
from cookie_jar_sdr.dsp import service
from cookie_jar_sdr.dsp.listening import Listening
from cookie_jar_sdr.dsp.pipeline import Shown, Vitals
from cookie_jar_sdr.link.media import (
    MEDIA_DOWN,
    MEDIA_UP,
    FrameWire,
    Listen,
    Outbox,
    Strongest,
    Took,
    Unwatch,
    Watch,
)
from cookie_jar_sdr.link.nodes import Report, read
from cookie_jar_sdr.link.wire import Throttle
from cookie_jar_sdr.runtime import ConfigError, Paths

DEVICE, OTHER = new_id(IdKind.DEVICE), new_id(IdKind.DEVICE)


def frame(subscription=0, sequence=0):
    stamp = Stamp(
        subscription=subscription,
        sequence=sequence,
        time_us=1,
        frequency_hz=100_000_000,
        run=1,
        revision=1,
        interval_us=40_000,
    )
    return SpectrumFrame(
        stamp=stamp,
        span_hz=1_000_000,
        floor_dbfs=-100.0,
        step_db=0.5,
        noise_dbfs=-90.0,
        point_width_hz=100.0,
        levels=bytes(16),
    ).encode()


# --- what waits ---


def test_of_what_waits_only_the_newest_is_kept():
    box = Outbox()
    box.open(1, 4)
    assert [box.put(1, n, b"%d" % n) for n in range(3)] == [False, True, True]
    assert (box.take(), box.take()) == (b"2", None)


def test_no_more_goes_until_the_reader_has_caught_up():
    box = Outbox()
    box.open(1, 25)
    sent = []
    for n in range(30):
        box.put(1, n, b"%d" % n)
        sent.append(box.take())
    # Half a second of frames.
    assert [one for one in sent if one] == [b"%d" % n for n in range(12)]
    box.took(1, 99)
    assert box.take() is None, "it never had that one"
    box.took(1, 5)
    assert box.take() == b"29"
    # A reader says what it has seen last, and is done with everything before.
    assert [n for n in range(30, 60) if not box.put(1, n, b"") and box.take() is not None] == [
        *range(30, 35)
    ]


def test_every_subscription_has_its_turn():
    box = Outbox()
    for number in (1, 2, 3):
        box.open(number, 50)
    sent = []
    for n in range(4):
        for number in (1, 2, 3):
            box.put(number, n, b"%d" % number)
        sent += [box.take(), box.take()]
    assert sorted(sent) == [b"1", b"1", b"1", b"2", b"2", b"2", b"3", b"3"]


def test_what_nobody_subscribed_to_is_not_kept():
    box = Outbox()
    assert box.put(7, 0, b"x") is False
    box.took(7, 0)
    box.open(7, 1)
    box.put(7, 0, b"x")
    box.close(7)
    box.close(7)
    assert box.take() is None


def test_messages_go_before_frames_and_both_when_there_is_something():
    async def check():
        socket = PlayedSocket()
        socket.reads.clear()
        wire = FrameWire(socket, MEDIA_DOWN, "x")
        writer = asyncio.create_task(wire.write_until_over())
        wire.outbox.open(1, 2)
        assert wire.show(1, 0, b"first") is False
        await asyncio.sleep(0.01)
        # The first one is on its way already. Of the others the last one counts.
        assert [wire.show(1, n, b"%d" % n) for n in (1, 2)] == [False, True]
        wire.send(Unwatch(number=3))
        socket.reads.set()
        await until(lambda: len(socket.sent) == 3)
        assert socket.sent[0] == b"first"
        assert read(socket.sent[1], MEDIA_DOWN) == Unwatch(number=3)
        assert socket.sent[2] == b"2"
        wire.show(1, 3, b"3")
        await asyncio.sleep(0.01)
        assert len(socket.sent) == 3
        wire.took(1, 0)
        await until(lambda: socket.sent[3:] == [b"3"])
        wire.end()
        await writer

    run(check())


def test_a_frame_on_a_connection_for_messages_ends_it():
    async def check():
        socket = PlayedSocket()
        wire = FrameWire(socket, MEDIA_DOWN, "x")
        socket.hear(Unwatch(number=1), frame())
        assert await wire.receive() == Unwatch(number=1)
        assert await wire.receive() is None
        assert wire.over

    run(check())


def test_a_sender_that_is_too_fast_waits(monkeypatch):
    async def check():
        moment, slept = [0.0], []

        async def sleep(seconds):
            slept.append(seconds)
            moment[0] += seconds

        monkeypatch.setattr(asyncio, "sleep", sleep)
        throttle = Throttle(10, lambda: moment[0])
        for _ in range(35):
            await throttle.wait()
            throttle.add(1)
            moment[0] += 0.01
        assert slept == [pytest.approx(0.9)] * 3

    run(check())


# --- dsp ---


class PlayedPipeline:
    """Records what it is told."""

    made: ClassVar[list[PlayedPipeline]] = []

    def __init__(self, path, device_id, run, show):
        self.path, self.device_id, self.run, self.show = path, device_id, run, show
        self.watched, self.works, self.vitals = [], False, Vitals()
        self.made.append(self)

    def start(self):
        self.works = True

    def watch(self, number, view):
        self.watched.append((number, view))

    def stop(self):
        self.works = False

    def join(self, patience_s):
        pass


@pytest.fixture
def made(monkeypatch):
    monkeypatch.setattr(listening_module, "Pipeline", PlayedPipeline)
    monkeypatch.setattr(PlayedPipeline, "made", [])
    return PlayedPipeline.made


def report(run=1, state=SessionState.RUNNING, device_id=DEVICE, **more):
    settings = ReceiverConfiguration(
        **{
            "device_id": device_id,
            "run": run,
            "revision": 1,
            "centre_hz": 100_000_000,
            "sample_rate_sps": 1_000_000,
            **more,
        }
    )
    return Report(device_id=device_id, term=1, fence=1, state=state, configuration=settings)


class Dsp:
    """The part under test between a played agent and a played controller."""

    def __init__(self):
        self.now = 0.0
        paths = Paths(state=Path("/x"), run=Path("/x"))
        self.listening = Listening(paths, lambda: self.now)
        self.task = None

    def connect(self):
        self.socket = PlayedSocket()
        self.wire = FrameWire(self.socket, MEDIA_DOWN, "the controller")
        self.task = asyncio.create_task(self.listening.serve(self.wire))
        return self.socket

    async def leave(self):
        self.wire.end()
        await self.task


def test_a_thread_works_as_long_as_its_radio_is_open(made):
    async def check():
        dsp = Dsp()
        heard = dsp.listening.heard
        bare = Report(device_id=DEVICE, term=1, fence=1, state=SessionState.OPENING)
        for early in (bare, report(state=SessionState.RECOVERING)):
            assert heard("agent", early) == early
        assert made == []
        first = report()
        # Before the first second is over there is no level to tell of.
        assert heard("agent", first) == msgspec.structs.replace(first, load=0.0)
        assert [(one.path, one.run, one.works) for one in made] == [
            (Path("/x/agent/samples-1.sock"), 1, True)
        ]
        made[0].vitals = Vitals(level_dbfs=-20.0, load=0.1, busy=0.5)
        told = heard("agent", first)
        assert (told.level_dbfs, told.load) == (-20.0, 0.1)
        assert msgspec.structs.replace(told, level_dbfs=None, load=None) == first
        assert len(made) == 1
        # The radio was lost and came back as another process.
        heard("agent", report(run=2))
        assert [(one.run, one.works) for one in made] == [(1, False), (2, True)]
        heard("agent-net", report(run=2))
        assert made[-1].path == Path("/x/agent-net/samples-2.sock")
        assert [one.works for one in made] == [False, False, True]
        heard("agent-net", report(run=2, state=SessionState.CLOSED))
        assert not made[-1].works
        # One that works out its own spectra is looked after in the same way.
        spectra = report(run=3, delivery=Delivery.SPECTRUM, spectrum_size=256)
        assert heard("agent", spectra) == msgspec.structs.replace(spectra, load=0.0)
        assert (len(made), made[-1].works) == (4, True)

    run(check())


def test_a_channel_takes_the_place_of_another_one_of_the_same_radio_only(made):
    async def check():
        dsp = Dsp()
        socket = dsp.connect()
        dsp.listening.heard("agent", report())
        dsp.listening.heard("agent", report(device_id=OTHER))
        first, other = made
        speech = AudioChannel(frequency_hz=100_100_000, mode=ReceiveMode.AM, bandwidth_hz=9_000)
        music = AudioChannel(frequency_hz=100_200_000, mode=ReceiveMode.WFM, bandwidth_hz=200_000)
        socket.hear(
            Listen(number=1, device_id=DEVICE, channel=speech),
            Listen(number=1, device_id=DEVICE, channel=music),
        )
        await until(lambda: first.watched == [(1, speech), (1, music)])
        # Another radio under the same number: the first one is not listened to any more.
        socket.hear(Listen(number=1, device_id=OTHER, channel=music))
        await until(lambda: other.watched == [(1, music)])
        assert first.watched[2:] == [(1, None)]
        # And a picture is no sound.
        view = SpectrumView(size=256, frames_per_s=1)
        socket.hear(
            Watch(number=1, device_id=OTHER, view=view),
            Listen(number=1, device_id=OTHER, channel=speech),
        )
        await until(lambda: other.watched[-1] == (1, speech))
        assert other.watched[1:] == [(1, None), (1, view), (1, None), (1, speech)]
        await dsp.leave()

    run(check())


def test_everything_ends_with_the_agent_and_with_the_service(made):
    async def check():
        dsp = Dsp()
        dsp.listening.heard("agent", report())
        dsp.listening.heard("agent-net", report(device_id=OTHER))
        dsp.listening.agent_gone("agent")
        assert [one.works for one in made] == [False, True]
        await dsp.listening.stop()
        assert [one.works for one in made] == [False, False]

    run(check())


def test_a_thread_that_ended_begins_again_less_and_less_often(made):
    async def check():
        dsp = Dsp()
        begun = []
        for second in range(200):
            dsp.now = float(second)
            before = len(made)
            dsp.listening.heard("agent", report())
            if len(made) > before:
                begun.append(second)
            made[-1].works = False
        assert begun == [0, 1, 3, 7, 15, 31, 63, 123, 183]
        # As soon as it has shown something it counts as good again.
        made[-1].works = True
        dsp.listening._show(made[-1], [])
        made[-1].works = False
        dsp.now += 60
        dsp.listening.heard("agent", report())
        made[-1].works = False
        dsp.now += 1
        dsp.listening.heard("agent", report())
        assert len(made) == len(begun) + 2

    run(check())


def test_a_watch_outlives_the_radio_and_ends_with_the_connection(made):
    view, other = SpectrumView(), SpectrumView(size=256)

    async def check():
        dsp = Dsp()
        socket = dsp.connect()
        socket.hear(Watch(number=1, device_id=DEVICE, view=view))
        await until(lambda: dsp.listening._watched)
        dsp.listening.heard("agent", report())
        assert made[0].watched == [(1, view)]
        socket.hear(Watch(number=1, device_id=DEVICE, view=other), Unwatch(number=2))
        await until(lambda: made[0].watched[1:] == [(1, None), (1, other)])
        dsp.listening.heard("agent", report(run=2))
        assert made[1].watched == [(1, other)]
        await dsp.leave()
        assert made[1].watched[1:] == [(1, None)]
        dsp.listening.heard("agent", report(run=3))
        assert made[2].watched == []

    run(check())


def test_a_frame_gets_its_numbers_and_goes_to_whom_it_belongs(made):
    async def check():
        dsp = Dsp()
        socket = dsp.connect()
        for number, device_id in ((5, DEVICE), (6, OTHER)):
            socket.hear(Watch(number=number, device_id=device_id, view=SpectrumView()))
        await until(lambda: len(dsp.listening._watched) == 2)
        dsp.listening.heard("agent", report())
        peaks = Peaks(noise_dbfs=-90.0)
        old = made[0]
        # As it comes from the thread.
        await asyncio.to_thread(old.show, old, [Shown(5, frame(), None)])
        await until(lambda: len(socket.sent) == 1)
        await asyncio.to_thread(old.show, old, [Shown(5, frame(), peaks), Shown(6, frame(), None)])
        await until(lambda: len(socket.sent) == 3)
        assert read(socket.sent[1], MEDIA_UP) == Strongest(number=5, found=peaks)
        stamps = [decode_frame(raw).stamp for raw in (socket.sent[0], socket.sent[2])]
        assert [(s.subscription, s.sequence) for s in stamps] == [(5, 0), (5, 1)]
        # What a stopped thread still shows is of a radio that is not open any more.
        dsp.listening.heard("agent", report(run=2))
        old.show(old, [Shown(5, frame(), None)])
        await asyncio.sleep(0.02)
        assert len(socket.sent) == 3
        # The count goes on with the next thread, because it is that of the watch.
        made[1].show(made[1], [Shown(5, frame(), None)])
        await until(lambda: len(socket.sent) == 4)
        assert decode_frame(socket.sent[3]).stamp.sequence == 2
        await dsp.leave()
        made[1].show(made[1], [Shown(5, frame(), None)])
        await asyncio.sleep(0.02)
        assert len(socket.sent) == 4

    run(check())


def test_the_controller_says_how_fast_it_reads(made):
    async def check():
        dsp = Dsp()
        socket = dsp.connect()
        socket.hear(Watch(number=5, device_id=DEVICE, view=SpectrumView(frames_per_s=4)))
        await until(lambda: dsp.listening._watched)
        dsp.listening.heard("agent", report())
        for _ in range(5):
            made[0].show(made[0], [Shown(5, frame(), None)])
        await asyncio.sleep(0.02)
        assert len(socket.sent) <= 2
        last = decode_frame(socket.sent[-1]).stamp.sequence
        socket.hear(Took(number=5, sequence=last))
        await until(lambda: decode_frame(socket.sent[-1]).stamp.sequence == 4)
        await dsp.leave()

    run(check())


@pytest.mark.parametrize("wrong", ["many", "nonsense"])
def test_a_controller_that_asks_for_nonsense_is_cut_off(made, monkeypatch, caplog, wrong):
    monkeypatch.setattr(listening_module, "MOST_WATCHES", 2)

    async def check():
        dsp = Dsp()
        socket = dsp.connect()
        if wrong == "many":
            for number in range(3):
                socket.hear(Watch(number=number, device_id=DEVICE, view=SpectrumView()))
        else:
            socket.hear('{"type": "watch"}')
        await dsp.task
        assert socket.closed
        assert dsp.listening._watched == {}

    run(check())
    assert "cannot be understood" in caplog.text


def test_a_thread_that_does_not_work_says_nothing_of_the_radio(made):
    """Its last level would look like a radio that still plays."""

    async def check():
        listening = Dsp().listening
        listening.heard("agent", report())
        (one,) = made
        one.vitals = Vitals(level_dbfs=-20.0, load=0.1)
        assert listening.heard("agent", report()).level_dbfs == -20.0
        one.works = False
        said = listening.heard("agent", report())
        assert (said.level_dbfs, said.load) == (None, None)

    run(check())


def test_the_service_keeps_its_memory(monkeypatch):
    """Without that a long transform takes up to three times as long."""
    kept = []
    monkeypatch.setattr(service, "keep_memory", lambda: kept.append(True))

    async def check():
        with pytest.raises(ConfigError):
            await service.serve(
                {"SDR_AGENTS": "nobody", "SDR_STATE_DIR": "/x", "SDR_RUN_DIR": "/x"}
            )

    run(check())
    assert kept == [True]


def test_a_message_of_this_connection_is_none_of_the_other():
    text = msgspec.json.encode(Strongest(number=1, found=Peaks(noise_dbfs=-1.0))).decode()
    assert read(text, MEDIA_DOWN) is None
    with pytest.raises(ContractError):
        read('{"type": "took", "number": -1, "sequence": 0}', MEDIA_DOWN)
