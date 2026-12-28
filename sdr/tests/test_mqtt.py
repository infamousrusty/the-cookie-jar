"""What leaves the platform for a broker, and how the service behaves with one that comes
and goes. The broker is Mosquitto, as people have it."""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time

import msgspec
import paho.mqtt.client as paho
import pytest
from bench import Certificates, FakeNode, platform, run, until
from rigs import free_port
from test_decoders import decoding
from test_recordings import IQ, asked, studio
from test_scans import scanning
from test_sound import FIRST

from cookie_jar_sdr.contracts import DeviceState, IdKind, RecordingState, ScanState, now
from cookie_jar_sdr.contracts import ids as c_ids
from cookie_jar_sdr.interface import facts
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.link.facts import FACTS_PATH
from cookie_jar_sdr.link.ways import Local, Unreachable
from cookie_jar_sdr.mqtt import broker as b
from cookie_jar_sdr.mqtt.service import publish
from cookie_jar_sdr.mqtt.settings import Settings
from cookie_jar_sdr.runtime import ConfigError

PROGRAM = shutil.which("mosquitto", path=f"{os.environ['PATH']}:/usr/sbin:/usr/local/sbin")
USER, PASSWORD = "sdr", "a password for the broker"


class FakeBroker(FakeNode):
    """What the service would hear, without one."""

    path, incoming = FACTS_PATH, facts.FACTS


# --- what the controller tells ---


def test_only_the_service_gets_to_its_socket(monkeypatch, caplog):
    from cookie_jar_sdr.controller import service as controller

    async def check():
        async with platform() as p:
            monkeypatch.setattr(controller, "connects_as", lambda _: 12345)
            async with Local(p.paths.facts_socket) as way:
                with pytest.raises(Unreachable, match="403"):
                    await way.connect(path=FACTS_PATH)

    run(check())
    assert "refused user 12345 at mqtt/controller.sock" in caplog.text


def test_a_scan_and_its_signals_are_told():
    async def check():
        async with scanning() as s, FakeBroker(s.p.paths.facts_socket) as there:
            state = (await until(lambda: there.got(facts.PlatformIs)))[-1]
            assert [one.connected for one in state.nodes] == [True]
            assert [(one.device_id, one.state) for one in state.radios] == [(s.device_id, "ready")]
            job_id = await s.begin()

            async def over():
                return [one for one in there.got(facts.SignalIs) if one.ended_at]

            ended = (await until(over, 15))[0]
            begun = [one for one in there.got(facts.SignalIs) if one.event_id == ended.event_id]
            assert [one.ended_at is None for one in begun] == [True, False]
            assert (ended.job_id, ended.device_id, ended.simulated) == (job_id, s.device_id, True)

            busy = there.got(facts.PlatformIs)[-1]
            assert (busy.scans, busy.recordings) == (1, 0)
            [radio] = busy.radios
            # Its place changes many times a second, which is of no use to anybody.
            assert (radio.state, radio.centre_hz) == ("in_use", None)
            assert (await s.act(job_id, "stop")).status == 200
            last = await until(lambda: [o for o in there.got(facts.ScanIs) if o.state.ended])
            assert (last[0].state, last[0].reason) == (ScanState.COMPLETED, "stopped")
            await until(lambda: there.got(facts.PlatformIs)[-1].scans == 0)
            # A state is told once, however long it lasts.
            for one, following in zip(there.heard, there.heard[1:], strict=False):
                assert one != following
            assert "alex" not in repr(there.heard)

    run(check())


def test_a_recording_is_told_and_not_who_made_it():
    async def check():
        async with studio() as (p, _, _desk, rec, _one):
            before = await rec.begin(asked(FIRST, longest_s=1))
            await rec.until(before, "complete")
            async with FakeBroker(p.paths.facts_socket) as there:
                [radio] = (await until(lambda: there.got(facts.PlatformIs)))[0].radios
                assert radio.centre_hz is not None
                recording_id = await rec.begin({**IQ, "longest_s": 1})
                await rec.until(recording_id, "complete")
                told = await until(
                    lambda: len(there.got(facts.RecordingIs)) >= 2 and there.got(facts.RecordingIs)
                )
                assert [(one.recording_id, one.state) for one in told] == [
                    (recording_id, RecordingState.WRITING),
                    (recording_id, RecordingState.COMPLETE),
                ]
                assert told[1].size_bytes > 0
                assert "alex" not in repr(there.heard)

    run(check())


def test_of_what_is_understood_only_measurements_leave(tmp_path, monkeypatch):
    async def check():
        async with (
            decoding(tmp_path, monkeypatch) as d,
            FakeBroker(d.p.paths.facts_socket) as there,
        ):
            ours = await d.begin()
            told = await until(lambda: there.got(facts.ReadingIs))
            assert told[0].fields == {"model": "Thermo", "temperature_c": 20.5}
            assert (told[0].decoder_id, told[0].decoder, told[0].kind) == (ours, "Garden", "rtl433")
            assert re.fullmatch("[0-9a-f]{16}", told[0].subject)

            async def tyre():
                return await d.results(subject_kind="device", limit=1)

            await until(tyre)
            await asyncio.sleep(0.2)
            # That a car went by is nobody's business but that of the platform.
            assert {one.subject_kind for one in there.got(facts.ReadingIs)} == {"sensor"}

    run(check())


def test_what_may_leave_is_a_measurement():
    """Whoever adds a kind has to think about this, and change it here too."""
    leaves = {name: kind.outside for name, kind in KINDS.items() if kind.outside}
    assert leaves == {"rtl433": ("sensor",), "lora": ("transmission",)}
    for name, sorts in leaves.items():
        subjects = {one.kind: one for one in KINDS[name].published.subjects}
        for sort in sorts:
            assert subjects[sort].id_mode != "plain"
            assert not {"latitude", "longitude", "name", "call_sign"} & set(subjects[sort].fields)


def test_no_topic_has_a_person_a_text_or_a_place_in_it():
    names = {
        field.name
        for kind in (*facts.FACTS.values(), facts.NodeIs, facts.RadioIs)
        for field in msgspec.structs.fields(kind)
    }
    assert not names & {
        *("started_by", "holder_name", "holder_id", "text", "serial", "locator", "actor"),
        *("latitude", "longitude", "address", "antenna", "text_length"),
    }
    for topic, kind in facts.FACTS.items():
        assert kind.__struct_config__.tag == topic


def test_a_service_that_talks_does_not_get_far(monkeypatch):
    from cookie_jar_sdr.controller import telling

    monkeypatch.setattr(telling, "_MESSAGES_PER_S", 2)

    async def check():
        async with platform() as p:
            async with (
                FakeBroker(p.paths.facts_socket) as first,
                FakeBroker(p.paths.facts_socket) as second,
            ):
                # There is one place.
                await until(lambda: first.cut_off)
                for _ in range(20):
                    await second.socket.send_str('{"type": "state", "v": 1}')
                await until(lambda: second.got(facts.PlatformIs))
                await second.socket.send_bytes(b"what is this")
                assert not second.cut_off
            assert (await p.ask("health.read")).status == 200

    run(check())


# --- the broker ---


class Mosquitto:
    """A broker, started and stopped at will."""

    def __init__(self, folder, certificate=None, at="127.0.0.1"):
        if PROGRAM is None:
            # The workflow installs it, so that it is never left out there.
            assert "CI" not in os.environ, "mosquitto is missing"
            pytest.skip("needs the broker mosquitto")
        self.at, self.port = at, free_port()
        self.process = None
        self.folder = folder
        passwords = folder / "passwords"
        subprocess.run(
            ["mosquitto_passwd", "-b", "-c", str(passwords), USER, PASSWORD],
            check=True,
            capture_output=True,
        )
        lines = [
            f"listener {self.port} {at}",
            "allow_anonymous false",
            f"password_file {passwords}",
            "persistence false",
            f"user {getpass.getuser()}",
        ]
        if certificate:
            lines += [f"certfile {certificate[0]}", f"keyfile {certificate[1]}"]
        (folder / "mosquitto.conf").write_text("\n".join(lines) + "\n")

    def start(self):
        assert self.process is None
        command = [PROGRAM, "-c", str(self.folder / "mosquitto.conf")]
        with (self.folder / "broker.log").open("ab") as out:
            self.process = subprocess.Popen(command, stdout=out, stderr=out)
        end = time.monotonic() + 10
        while True:
            assert self.process.poll() is None, (self.folder / "broker.log").read_text()
            assert time.monotonic() < end
            try:
                socket.create_connection((self.at, self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)

    def stop(self):
        process, self.process = self.process, None
        if process is not None:
            process.terminate()
            process.wait(10)


class Reader:
    """Somebody else at the broker."""

    def __init__(self, port, trust=None, at="localhost"):
        self.got = []
        self.client = paho.Client(paho.CallbackAPIVersion.VERSION2)
        self.client.username_pw_set(USER, PASSWORD)
        if trust:
            self.client.tls_set_context(trust)
        self.client.on_connect = lambda client, *_: client.subscribe("#", qos=1)
        self.client.on_message = lambda _, __, m: self.got.append((m.topic, m.payload, m.retain))
        self.client.connect(at, port)
        self.client.loop_start()

    def all(self, topic):
        return [payload for name, payload, _ in list(self.got) if name == topic]

    def last(self, topic):
        return (self.all(topic) or [None])[-1]

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


@pytest.fixture
def broker(tmp_path):
    folder = tmp_path / "broker"
    folder.mkdir()
    one = Mosquitto(folder)
    one.start()
    yield one
    one.stop()


@pytest.fixture
def files(tmp_path):
    folder = tmp_path / "mqtt"
    folder.mkdir()
    (folder / "password").write_text(PASSWORD + "\n")
    return folder


def settings(broker, files, **more):
    return {
        "SDR_MQTT_HOST": "localhost",
        "SDR_MQTT_PORT": str(broker.port),
        "SDR_MQTT_TLS": "off",
        "SDR_MQTT_USER": USER,
        "SDR_MQTT_DIR": str(files),
        "SDR_MQTT_PREFIX": "house/radio",
        **more,
    }


@contextlib.asynccontextmanager
async def passing_on(paths, environment):
    """The service, but for its process."""
    one = b.Broker(Settings.read(environment))
    talking = asyncio.create_task(asyncio.to_thread(one.run))
    following = asyncio.create_task(publish(paths, one))
    try:
        yield one
        assert not talking.done()
        assert not following.done()
    finally:
        following.cancel()
        await asyncio.gather(following, return_exceptions=True)
        await asyncio.to_thread(one.stop)
        await talking


def test_from_the_radio_to_the_broker(broker, files):
    async def check():
        async with scanning() as s, passing_on(s.p.paths, settings(broker, files)):
            reader = Reader(broker.port)
            try:
                await until(lambda: reader.last("house/radio/status") == b"online")
                await until(lambda: reader.last("house/radio/state"))
                job_id = await s.begin()
                await until(lambda: reader.all("house/radio/signals"), 15)
                event = json.loads(reader.all("house/radio/signals")[0])
                assert (event["v"], event["type"], event["job_id"]) == (1, "signals", job_id)
                [told, *_] = await until(lambda: reader.all("house/radio/scans"))
                assert json.loads(told)["job_id"] == job_id
                # Nothing but these topics, and whoever comes later finds the state.
                assert {name for name, *_ in reader.got} <= {
                    f"house/radio/{name}" for name in (*facts.FACTS, facts.STATUS_TOPIC)
                }
                late = Reader(broker.port)
                await until(lambda: late.last("house/radio/state"))
                kept = {name for name, _, retained in late.got if retained}
                assert kept == {"house/radio/state", "house/radio/status"}
                late.close()

                # Without the controller nothing is up to date, and it is said.
                await s.p.controller.stop()
                await until(lambda: reader.last("house/radio/status") == b"offline")
                s.p.controller = s.p._controller()
                await s.p.controller.start()
                await until(lambda: reader.last("house/radio/status") == b"online")
            finally:
                reader.close()

    run(check())


def test_a_broker_that_comes_and_goes(broker, files, caplog, monkeypatch):
    monkeypatch.setattr(b, "_WAITING", 30)
    broker.stop()
    signal_ = facts.SignalIs(
        event_id=c_ids.new_id(IdKind.EVENT),
        device_id=c_ids.new_id(IdKind.DEVICE),
        radio="one",
        started_at=now(),
        heard_s=1,
        frequency_hz=1,
        bandwidth_hz=1,
        peak_dbfs=-1,
        noise_dbfs=-2,
    )

    async def check():
        async with platform() as p, passing_on(p.paths, settings(broker, files)) as one:
            await until(lambda: "no connection to the broker" in caplog.text)
            await until(lambda: one._state is not None)
            for number in range(80):
                one.publish(msgspec.structs.replace(signal_, frequency_hz=number))
            await asyncio.to_thread(broker.start)
            reader = Reader(broker.port)
            try:
                topic = "house/radio/signals"
                await until(lambda: len(reader.all(topic)) >= 1, 20)
                await until(lambda: reader.last("house/radio/status") == b"online")
                assert reader.last("house/radio/state")
                got = [json.loads(raw)["frequency_hz"] for raw in reader.all(topic)]
                # The first ones have waited, and the others were too many.
                assert got == sorted(got)
                assert max(got) < 60
                assert "message(s) were lost" in caplog.text
            finally:
                reader.close()
            # And once more, in the middle of it.
            await asyncio.to_thread(broker.stop)
            await until(lambda: "has ended; tried again" in caplog.text)
            await asyncio.to_thread(broker.start)
            reader = Reader(broker.port)
            await until(lambda: reader.last("house/radio/status") == b"online", 20)
            await until(lambda: reader.last("house/radio/state"))
            reader.close()

    run(check())


def test_a_wrong_password_is_said_once(broker, files, caplog):
    (files / "password").write_text("wrong")

    async def check():
        async with platform() as p, passing_on(p.paths, settings(broker, files)):
            await until(lambda: "it refuses: Not authorized" in caplog.text)
            await asyncio.sleep(2.5)

    run(check())
    assert caplog.text.count("it refuses") == 1
    assert "without encryption" in caplog.text
    assert "wrong" not in caplog.text


# The library leaves the socket of a refused certificate to Python, which closes it at once.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.filterwarnings("ignore:unclosed:ResourceWarning")
def test_only_the_right_certificate_will_do(tmp_path, files, caplog):
    caplog.set_level("INFO")
    mine, other = Certificates(tmp_path / "a"), Certificates(tmp_path / "b")
    folder = tmp_path / "tls"
    folder.mkdir()
    broker = Mosquitto(folder, (mine.server, mine.key))
    broker.start()
    environment = settings(broker, files, SDR_MQTT_TLS="on")

    async def check():
        async with platform() as p:
            (files / "ca.pem").write_bytes(other.authority.read_bytes())
            async with passing_on(p.paths, environment):
                await until(lambda: "its certificate is refused" in caplog.text)
            (files / "ca.pem").write_bytes(mine.authority.read_bytes())
            async with passing_on(p.paths, environment):
                await until(lambda: "connected to the broker" in caplog.text)
                reader = Reader(broker.port, ssl.create_default_context(cafile=str(mine.authority)))
                await until(lambda: reader.last("house/radio/status") == b"online")
                reader.close()

    try:
        run(check())
    finally:
        broker.stop()
    # And to one that has no encryption at all nothing is sent.
    assert "without encryption" not in caplog.text


# --- the process ---


@pytest.mark.parametrize("ends", [signal.SIGTERM, signal.SIGKILL])
def test_the_broker_hears_of_every_end(broker, files, ends):
    async def check():
        async with platform() as p:
            process = await asyncio.create_subprocess_exec(
                *(sys.executable, "-m", "cookie_jar_sdr.mqtt"),
                env={
                    "PATH": os.environ["PATH"],
                    "PYTHONPATH": os.pathsep.join(sys.path),
                    "SDR_RUN_DIR": str(p.paths.run),
                    **settings(broker, files),
                },
                stderr=asyncio.subprocess.PIPE,
            )
            reader = Reader(broker.port)
            try:
                await until(lambda: reader.last("house/radio/status") == b"online", 20)
                process.send_signal(ends)
                async with asyncio.timeout(5):
                    code = await process.wait()
                assert code == (0 if ends is signal.SIGTERM else -signal.SIGKILL)
                await until(lambda: reader.last("house/radio/status") == b"offline")
            finally:
                reader.close()

    run(check())


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("SDR_MQTT_HOST", ""),
        ("SDR_MQTT_HOST", "mqtt://broker"),
        ("SDR_MQTT_HOST", "broker:1883"),
        ("SDR_MQTT_HOST", "a\nb"),
        ("SDR_MQTT_PORT", "0"),
        ("SDR_MQTT_PORT", "65536"),
        ("SDR_MQTT_PORT", "x"),
        ("SDR_MQTT_TLS", "no"),
        ("SDR_MQTT_PREFIX", "#"),
        ("SDR_MQTT_PREFIX", "$SYS"),
        ("SDR_MQTT_PREFIX", "/a"),
        ("SDR_MQTT_PREFIX", "a//b"),
        ("SDR_MQTT_DIR", "/nowhere"),
    ],
)
def test_wrong_settings_are_refused(files, setting, value):
    class Nobody:
        port = 1883

    with pytest.raises(ConfigError):
        Settings.read({**settings(Nobody, files), setting: value})


def test_what_is_set_when_nothing_is_said(files):
    least = {"SDR_MQTT_HOST": "192.0.2.7", "SDR_MQTT_DIR": str(files), "SDR_MQTT_PORT": ""}
    there = Settings.read(least)
    assert (there.port, there.prefix) == (8883, "cookie-jar-sdr")
    assert there.trust is not None
    assert there.trust.verify_mode is ssl.CERT_REQUIRED
    assert there.trust.check_hostname
    assert (there.user, there.password) == (None, None)
    assert Settings.read({**least, "SDR_MQTT_TLS": "off"}).port == 1883
    for word in ("", "\n", "x" * 2000):
        (files / "password").write_text(word)
        with pytest.raises(ConfigError):
            Settings.read({**least, "SDR_MQTT_USER": "sdr"})
    (files / "ca.pem").write_text("no certificate")
    with pytest.raises(ConfigError, match="certificate"):
        Settings.read(least)


# --- the library and its thread ---


class Slow:
    """A broker that reads slowly, and looks at every message that comes."""

    def __init__(self):
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.topics, self.problems = [], []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        with contextlib.suppress(OSError):
            while True:
                there, _ = self.socket.accept()
                with there, there.makefile("rb", buffering=2048) as file:
                    try:
                        self._talk(there, file)
                    except (OSError, EOFError):
                        pass
                    except ValueError as exc:
                        self.problems.append(str(exc))

    @staticmethod
    def _exactly(file, count):
        data = file.read(count)
        if len(data) < count:
            raise EOFError
        return data

    def _talk(self, there, file):
        while True:
            head, length, shift = self._exactly(file, 1)[0], 0, 0
            while True:
                part = self._exactly(file, 1)[0]
                length |= (part & 127) << shift
                shift += 7
                if part < 128:
                    break
                if shift > 21:
                    raise ValueError("a length that is none")
            body, kind = self._exactly(file, length), head >> 4
            if kind == 1:
                there.sendall(b"\x20\x02\x00\x00")
            elif kind == 3:
                end = 2 + int.from_bytes(body[:2])
                topic, rest = body[2:end].decode(), body[end:]
                if head & 6:
                    there.sendall(b"\x40\x02" + rest[:2])
                    rest = rest[2:]
                if topic != "t/status":
                    json.loads(rest)
                self.topics.append(topic)
            elif kind == 12:
                there.sendall(b"\xd0\x00")
            elif kind == 14:
                raise EOFError
            else:
                raise ValueError(f"a message of the kind {kind}")

    def close(self):
        # A blocked accept only ends if somebody comes.
        self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()
        self.thread.join(5)


@pytest.fixture
def slow():
    one = Slow()
    yield one
    one.close()


def _to(slow):
    return Settings.read(
        {
            "SDR_MQTT_HOST": "127.0.0.1",
            "SDR_MQTT_PORT": str(slow.port),
            "SDR_MQTT_TLS": "off",
            "SDR_MQTT_PREFIX": "t",
        }
    )


def test_only_the_thread_of_the_library_writes_to_the_broker(slow, monkeypatch):
    """If another one does too, two messages mix, and the broker throws the service out."""
    writers = set()
    write = b._Client._packet_write

    def noted(self):
        writers.add(threading.current_thread().name)
        return write(self)

    monkeypatch.setattr(b._Client, "_packet_write", noted)
    one = b.Broker(_to(slow))
    thread = threading.Thread(target=one.run)
    thread.start()
    state = facts.PlatformIs(
        version="1",
        nodes=(),
        radios=tuple(
            facts.RadioIs(
                device_id=c_ids.new_id(IdKind.DEVICE),
                name=f"radio {number}",
                node_id=c_ids.new_id(IdKind.NODE),
                state=DeviceState.READY,
            )
            for number in range(100)
        ),
        scans=0,
        recordings=0,
    )
    try:
        _wait(one._client.is_connected)
        one.platform_is(there=True)
        for number in range(300):
            one.publish(msgspec.structs.replace(state, scans=number))
        _wait(lambda: slow.topics.count("t/state") == 300)
    finally:
        one.stop()
        thread.join(10)
    assert not thread.is_alive()
    assert slow.problems == []
    assert len(writers) == 1
    assert next(iter(writers)).startswith("paho-mqtt-client-")


def test_a_stop_while_it_connects_is_not_forgotten(slow, monkeypatch):
    connecting = threading.Event()
    connect = b._Client._create_socket

    def slowly(self):
        connecting.set()
        time.sleep(0.5)
        return connect(self)

    monkeypatch.setattr(b._Client, "_create_socket", slowly)
    one = b.Broker(_to(slow))
    thread = threading.Thread(target=one.run)
    thread.start()
    connecting.wait(5)
    one.stop()
    thread.join(5)
    assert not thread.is_alive()


def test_a_connection_that_ends_before_the_last_word(slow, monkeypatch):
    one = b.Broker(_to(slow))
    thread = threading.Thread(target=one.run)
    thread.start()
    _wait(one._client.is_connected)

    def lost(*_):
        raise RuntimeError("Message publish failed: The client is not currently connected.")

    monkeypatch.setattr(paho.MQTTMessageInfo, "wait_for_publish", lost)
    one.stop()
    thread.join(5)
    assert not thread.is_alive()


def _wait(there, patience_s=10):
    end = time.monotonic() + patience_s
    while not there():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.02)
