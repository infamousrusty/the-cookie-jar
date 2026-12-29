"""One program at work, played by small ones that do what a real one should not."""

from __future__ import annotations

import asyncio
import os
import struct
import subprocess
import sys
import time

import pytest
from bench import run, until
from decoding import Way, program, work_of

from cookie_jar_sdr import __version__
from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.contracts import DecoderState as D
from cookie_jar_sdr.decoders import program as work_module
from cookie_jar_sdr.decoders import service, strays
from cookie_jar_sdr.decoders.readers import READERS
from cookie_jar_sdr.link.decoders import (
    Begin,
    Reading,
    Understood,
    read_piece,
    renumbered,
    written,
)
from cookie_jar_sdr.runtime import ConfigError

#: Samples of a frame for rtl_433, at 250,000 a second, and what they are as bytes.
SAMPLES = 15_000
SILENCE = bytes(SAMPLES * 4)
#: Says for each frame that it reads what it has read so far.
COUNTS = f"""
total = 0
while data := sys.stdin.buffer.read({len(SILENCE)}):
    total += len(data)
    print(json.dumps({{"model": "Thermo", "id": total // {len(SILENCE)}, "temperature_C": 20,
        "rssi": -9}}), flush=True)
"""


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    """Where the programs are, and nothing waits for long."""
    programs = tmp_path / "bin"
    programs.mkdir()
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(work_module, "_AGAIN_S", 0.05)
    return programs


def pieces(count, first=0, size=SAMPLES):
    return [written((first + n) * size, 10**12 + n * 60_000, bytes(size * 4)) for n in range(count)]


def ids(way):
    return [int(one.subject.split(":")[1]) for one in way.readings]


@pytest.mark.parametrize("version", ["", "3b4e086"])
def test_what_a_program_gets_and_says(tmp_path, folder, version):
    program(folder, "rtl_433", COUNTS)

    async def check():
        async with Way(tmp_path, "rtl433", version) as way:
            way.workers.begin(4, work_of("rtl433"))
            await until(lambda: way.state and way.state.reason is None)
            assert (way.state.state, way.state.version) == (D.PAUSED, version)
            await way.send(pieces(5), number=4)
            await until(lambda: len(way.readings) == 5)
            assert ids(way) == [1, 2, 3, 4, 5]
            assert {m.number for m in way.told} == {4}
            assert way.state.state is D.RUNNING
            assert way.readings[0].fields == {"model": "Thermo", "temperature_c": 20}
            assert 10**12 <= way.readings[0].heard_us <= 10**12 + 5 * 60_000
            # Nobody wants it any more, and a word that comes late reaches nobody.
            way.workers.end(4)
            told = len(way.told)
            await asyncio.sleep(0.4)
            assert len(way.told) == told

    run(check())


def test_a_program_that_is_not_needed_is_let_go_and_comes_back(tmp_path, folder, monkeypatch):
    monkeypatch.setattr(READERS["rtl433"], "idle_s", 0.2)
    program(folder, "rtl_433", COUNTS + "print(json.dumps({'model': 'Last'}), flush=True)")

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433"))
            await until(lambda: way.state and way.state.reason is None)
            for _ in range(2):
                del way.told[:]
                await way.send(pieces(2))
                await until(lambda: way.state and way.state.state is D.RUNNING)
                # It is told that this was all, and what it says then counts too.
                await until(lambda: way.state.state is D.PAUSED)
                await until(lambda: len(way.readings) == 3)
                assert way.readings[-1].fields["model"] == "Last"
            assert way.state.restarts == 0

    run(check())


@pytest.mark.parametrize(
    "ending",
    [
        "sys.exit(1)",
        "os.kill(os.getpid(), 9)",
        "os.close(1); time.sleep(60)",
        "sys.stdin.close(); os.close(1); time.sleep(60)",
    ],
)
def test_a_program_that_ends_is_started_again(tmp_path, folder, ending):
    program(folder, "rtl_433", f"sys.stdin.buffer.read(4)\n{ending}")

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433", restarts_per_hour=2))
            await until(lambda: way.state and way.state.reason is None)

            async def go_on():
                await way.send(pieces(1, first=len(way.told)))
                return way.state.state is D.FAILED

            await until(go_on, 20)
            assert (way.state.reason, way.state.error) == ("too_many_restarts", "decoder_ended")
            assert way.state.restarts == 2
            assert way.state.lost_samples >= 0
            # It takes what comes, or its samples would wait here for ever, and says nothing.
            told = len(way.told)
            await way.send(pieces(80))
            await asyncio.sleep(0.2)
            row = way.workers._wires["rtl433"].outbox._rows[1]
            assert not row.waiting and not row.on_the_way
            assert len(way.told) == told

    run(check())


def test_a_program_that_is_not_there(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))

    async def check():
        async with Way(tmp_path, "adsb") as way:
            way.workers.begin(1, work_of("adsb", restarts_per_hour=0))
            await until(lambda: way.state and way.state.reason is None)
            await way.send(pieces(1))
            await until(lambda: way.state.state is D.FAILED)
            assert way.state.error == "decoder_missing"

    run(check())


def test_a_program_that_hangs_is_ended(tmp_path, folder):
    pids = tmp_path / "pids"
    program(
        folder,
        "rtl_433",
        f"open({str(pids)!r}, 'a').write(f'{{os.getpid()}} ')\n"
        "os.spawnlp(os.P_NOWAIT, 'sleep', 'sleep', '77')\ntime.sleep(60)",
    )

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            # Five seconds are the least that somebody can choose.
            way.workers.begin(1, work_of("rtl433", restarts_per_hour=0, silence_s=5))
            await until(lambda: way.state and way.state.reason is None)

            async def go_on():
                await way.send(pieces(10))
                return way.state.state is D.FAILED

            await until(go_on, 20)
            assert way.state.error == "too_slow"
            assert not _is_there(int(pids.read_text().split()[0]))

    run(check())


def test_a_program_that_does_not_wait_for_samples_has_done_nothing_wrong(
    tmp_path, folder, monkeypatch
):
    monkeypatch.setattr(work_module, "_WAITED_S", 0.3)
    program(folder, "rtl_433", f"sys.stdin.buffer.read({len(SILENCE)}); time.sleep(0.5)")

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433", restarts_per_hour=0))
            await until(lambda: way.state and way.state.reason is None)
            for _ in range(2):
                await way.send(pieces(1))
                await until(lambda: way.state.state is D.RUNNING)
                await until(lambda: way.state.state is D.PAUSED)
            assert (way.state.restarts, way.state.error) == (0, None)

    run(check())


def test_a_program_that_cannot_be_limited_does_not_run(tmp_path, folder, monkeypatch):
    pids = tmp_path / "pids"
    program(folder, "rtl_433", f"open({str(pids)!r}, 'a').write(f'{{os.getpid()}} ')\n{COUNTS}")

    def refuse(pid, memory_mib):
        time.sleep(0.3)
        raise PermissionError(1, "no")

    monkeypatch.setattr(work_module, "_limit", refuse)

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433", restarts_per_hour=0))
            await until(lambda: way.state and way.state.reason is None)
            await way.send(pieces(1))
            await until(lambda: way.state.state is D.FAILED)
            assert way.state.error == "cannot_start"
            assert not any(_is_there(int(pid)) for pid in pids.read_text().split())

    run(check())


#: Starts many others, each out of its group and with its output, and one of these another.
BREEDS = """
sys.stdin.buffer.read(4)
for n in range(30):
    if os.fork() == 0:
        os.setsid()
        os.fork()
        with open(PIDS, "a") as file:
            file.write(f"{os.getpid()} ")
        time.sleep(60)
        os._exit(0)
time.sleep(60)
"""
#: The decoder as the process that it is, and what the rest of the platform does with it.
ALONE = """
import asyncio, os, sys
from pathlib import Path
from bench import until
from decoding import OTHERS, Way, work_of
from cookie_jar_sdr.decoders import strays
from cookie_jar_sdr.link.decoders import written

async def main():
    run = Path(sys.argv[1])
    async with Way(run, "rtl433", strays=strays.Strays()) as way:
        way.workers.begin(1, work_of("rtl433"))
        await until(lambda: way.state and way.state.reason is None)
        await way.send([written(0, 1, bytes(60_000))])
        pids = run / "pids"
        await until(lambda: pids.exists() and len(pids.read_text().split()) == 60)
        limits = Path(f"/proc/{pids.read_text().split()[0]}/limits").read_text()
        most = next(line.split()[2] for line in limits.splitlines() if "processes" in line)
        print(int(most) - OTHERS)
        print(Path(f"/proc/{pids.read_text().split()[0]}/oom_score_adj").read_text().strip())
        way.workers.end(1)
        await until(lambda: not strays._children())

asyncio.run(main())
"""


def test_nothing_outlives_a_program(tmp_path, folder):
    pids = tmp_path / "pids"
    program(folder, "rtl_433", BREEDS.replace("PIDS", repr(str(pids))))
    done = subprocess.run(  # our own words
        [sys.executable, "-c", ALONE, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["128", "1000"]
    numbers = [int(pid) for pid in pids.read_text().split()]
    assert len(numbers) == 60
    assert not any(_is_there(pid) for pid in numbers)


def test_only_the_user_of_a_decoder_ends_all_others(monkeypatch):
    ended = []
    monkeypatch.setattr(strays.os, "kill", lambda *what: ended.append(what))
    monkeypatch.setattr(strays.os, "getuid", lambda: 7110)
    strays.end_all_others(7111)
    monkeypatch.setattr(strays.os, "getuid", lambda: 0)
    strays.end_all_others(0)
    assert not ended
    monkeypatch.setattr(strays.os, "getuid", lambda: 7110)
    strays.end_all_others(7110)
    assert ended == [(-1, 9)]


def _is_there(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_samples_that_are_missing_are_silence(tmp_path, folder, monkeypatch):
    monkeypatch.setattr(READERS["rtl433"], "idle_s", 0.3)
    said = tmp_path / "said"
    program(folder, "rtl_433", f"open({str(said)!r}, 'wb').write(sys.stdin.buffer.read())")
    loud = struct.pack("<h", 99) * SAMPLES * 2

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433"))
            await until(lambda: way.state and way.state.reason is None)
            await way.send(
                [
                    written(0, 1, loud),
                    # Two frames are missing here, and then the radio is set anew.
                    written(3 * SAMPLES, 2, loud),
                    written(0, 3, loud),
                    # More than a second is missing.
                    written(100 * SAMPLES, 4, loud),
                ]
            )
            await until(lambda: way.state.lost_samples == (2 + 99) * SAMPLES)
            await until(lambda: way.state.state is D.PAUSED)

    run(check())
    # At most a second of silence is made up.
    second = bytes(250_000 * 4)
    assert said.read_bytes() == b"".join((loud, SILENCE * 2, loud, loud, second, loud))


def test_too_much_is_left_out_and_counted(tmp_path, folder):
    program(
        folder,
        "rtl_433",
        """
sys.stdin.buffer.read(4)
for n in range(3000):
    print(json.dumps({"model": "Flood", "id": n}))
print("x" * 70_000)
print("{" * 60_000)
print('{"model": "Deep", "id": ' + "[" * 30_000)
print(json.dumps({"model": "Long", "id": 5, "channel": "y" * 5000}))
sys.stdout.buffer.write(bytes(range(256)) + b"\\n")
print(json.dumps({"model": "After", "id": 1}), flush=True)
sys.stdin.buffer.read()
""",
    )

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433", results_per_s=20))
            await until(lambda: way.state and way.state.reason is None)
            await way.send(pieces(3))
            await until(lambda: way.state.refused >= 2980)
            await asyncio.sleep(0.6)
            assert 20 <= len(way.readings) <= 40
            assert way.state.state is D.RUNNING
            assert way.state.restarts == 0

    run(check())


def test_the_same_thing_is_told_once_in_a_while():
    moment = [0.0]
    sieve = work_module._Sieve(work_of("rtl433", every_s=10, results_per_s=50), lambda: moment[0])

    def told(subject="a", **fields):
        return sieve.lets_through(
            work_module.Fact(subject_kind="sensor", subject=subject, fields=fields)
        )

    assert told(model="T", temperature_c=1) is True
    assert told(model="T", temperature_c=2) is None
    # Another thing, and something else about the same thing.
    assert told("b", model="T", temperature_c=2) is True
    assert told(model="T", humidity_percent=2) is True
    # Without a name it is the model that counts.
    assert told("", model="T") is True
    assert told("", model="U") is True
    assert told("", model="T") is None
    moment[0] = 10
    assert told(model="T", temperature_c=3) is True
    # Of what tells all that it knows each time, other values are no news.
    sieve._tells_all = True
    assert told(model="T") is True
    assert told(model="T", humidity_percent=9) is None


def test_it_does_not_remember_everything(monkeypatch):
    monkeypatch.setattr(work_module, "_MOST_KNOWN", 3)
    work = work_of("rtl433", every_s=10, results_per_s=1000)
    sieve = work_module._Sieve(work, time.monotonic)
    for n in range(10):
        assert sieve.lets_through(
            work_module.Fact(subject_kind="sensor", subject=str(n), fields={})
        )
    assert len(sieve._told) == 3


@pytest.mark.parametrize(
    ("untouched_mib", "memory"),
    # What a program only sets aside does not count against it.
    [(0, "enough"), (200, "all")],
)
def test_what_a_program_may_have(tmp_path, folder, monkeypatch, untouched_mib, memory):
    monkeypatch.setattr(READERS["rtl433"], "untouched_mib", untouched_mib)
    program(
        folder,
        "rtl_433",
        """
import resource
sys.stdin.buffer.read(4)
time.sleep(0.2)
try:
    bytearray(200 << 20)
    memory = "all"
except MemoryError:
    memory = "enough"
r = resource
print(json.dumps({"model": memory, "temperature_C": 1, "id": "-".join(str(x) for x in (
    r.getrlimit(r.RLIMIT_CORE)[0], r.getrlimit(r.RLIMIT_NOFILE)[0], os.nice(0),
    len(os.environ), os.environ["HOME"] == os.getcwd(), len(os.listdir("/proc/self/fd"))))}))
sys.stdout.flush()
sys.stdin.buffer.read()
""",
    )

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433", memory_mib=100))
            await until(lambda: way.state and way.state.reason is None)
            await way.send(pieces(1))
            await until(lambda: way.readings)
            model, limits = way.readings[0].fields["model"], way.readings[0].subject
            assert model == memory
            # No core, few files, after all others; its folder, and no words of ours. The
            # three streams are open, and the folder that it looks into.
            assert limits.split(":")[1].split("-")[:6] == ["0", "64", "5", "3", "True", "4"]

    os.environ["SDR_SECRET"] = "x"
    try:
        run(check())
    finally:
        del os.environ["SDR_SECRET"]


# --- the connection ---


def test_a_decoder_goes_on_with_what_there_is_when_it_comes_back(tmp_path, folder):
    program(folder, "rtl_433", COUNTS)

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433"))
            way.workers.begin(2, work_of("rtl433", at=1))
            await until(lambda: way.state and way.state.reason is None)
            await way.go()
            await until(lambda: way.state.reason == "no_decoder")
            # Nobody is there, and nothing waits for them.
            await way.send(pieces(3))
            way.workers.end(2)
            del way.told[:]
            way.come()
            await until(lambda: way.state)
            assert {m.number for m in way.told} == {1}
            await way.send(pieces(2))
            await until(lambda: len(way.readings) == 2)

    run(check())


def test_a_decoder_does_what_it_is_there_for(tmp_path):
    async def check():
        async with Way(tmp_path, "rtl433") as way:
            await until(lambda: way.workers._wires["rtl433"])
            wire = way.workers._wires["rtl433"]
            wire.send(Begin(number=1, work=work_of("ais")))
            await until(lambda: wire.over)

    run(check())


def test_what_there_is_no_room_for_waits(tmp_path, folder, monkeypatch):
    monkeypatch.setattr(service, "MOST_JOBS", 1)
    program(folder, "rtl_433", COUNTS)

    async def check():
        async with Way(tmp_path, "rtl433") as way:
            await until(lambda: way.workers._wires["rtl433"])
            wire = way.workers._wires["rtl433"]

            def newest(number):
                return next((m for m in reversed(way.told) if m.number == number), None)

            for number in (1, 2, 3):
                way.workers.begin(number, work_of("rtl433"))
            await until(lambda: newest(3) and newest(3).reason == "no_room")
            assert (newest(1).reason, newest(2).reason) == (None, "no_room")
            # The others are not disturbed, and the first in the row comes next.
            await way.send(pieces(1), number=1)
            await until(lambda: newest(1).state is D.RUNNING)
            way.workers.end(1)
            await until(lambda: newest(2).reason is None)
            assert newest(3).reason == "no_room"
            way.workers.end(3)
            way.workers.end(2)
            await asyncio.sleep(0.2)
            assert newest(3).reason == "no_room"
            assert way.workers._wires["rtl433"] is wire

    run(check())


def test_a_decoder_that_says_too_much_is_cut_off(tmp_path):
    async def check():
        async with Way(tmp_path, "rtl433") as way:
            way.workers.begin(1, work_of("rtl433", results_per_s=3))
            await until(lambda: way.state and way.state.reason is None)
            wire = way.workers._wires["rtl433"]
            some = tuple(Reading(subject_kind="sensor", heard_us=1) for _ in range(3))
            fine = Understood(number=1, readings=some)
            for _ in range(5):
                way.workers._heard("rtl433", wire, fine)
            with pytest.raises(ContractError, match="messages"):
                for _ in range(200):
                    way.workers._heard("rtl433", wire, fine)
            with pytest.raises(ContractError, match="readings"):
                await asyncio.sleep(1.2)
                many = Understood(number=1, readings=some * 2)
                way.workers._heard("rtl433", wire, many)
            # What is over, and what is the work of another one, is not heard.
            told = len(way.told)
            for number in (1, 7):
                way.workers._heard("ais", wire, Understood(number=number, readings=some))
            assert len(way.told) == told

    run(check())


def test_frames_are_whole():
    raw = renumbered(written(7, 8, b"abcd"), 3, 4)
    piece = read_piece(raw)
    assert (*piece[:4], bytes(piece.data)) == (3, 4, 7, 8, b"abcd")
    for broken in (raw[:32], b"", b"XXXX" + raw[4:]):
        with pytest.raises(ContractError) as refused:
            read_piece(broken)
        assert refused.value.code == "bad_frame"


def test_the_settings_of_the_process(tmp_path):
    async def start(**environment):
        await service.serve({"SDR_RUN_DIR": str(tmp_path), **environment})

    for kind in ("", "radar"):
        with pytest.raises(ConfigError, match="SDR_DECODER"):
            asyncio.run(start(SDR_DECODER=kind))
    versions = tmp_path / "sources.txt"
    versions.write_text("# list\n\nrtl_433 abc123 url\n")
    assert service._version({"SDR_VERSIONS": str(versions)}, "rtl_433") == "abc123"
    assert service._version({"SDR_VERSIONS": str(versions)}, "readsb") == ""
    assert service._version({"SDR_VERSIONS": str(tmp_path / "none")}, "readsb") == ""
    assert service._version({}, "readsb") == ""
    # One of our own is as old as the platform.
    assert service._version({}, "") == __version__
