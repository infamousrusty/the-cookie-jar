"""The command loop: nothing that goes wrong with one command stops the next.

The next one can be a Stop, so this is what the whole bridge leans on. The
messages a broker delivers are the subject of ``test_mqtt_broker.py``; here the
faults are inside: each step of handling a command is made to fail in turn, and
a Stop sent behind it still has to reach the Biscuit. Then the loop itself is
made to end, which must be seen, put right once, and otherwise stop the bridge.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge import __main__ as entry
from biscuit_bridge import loops as loops_module
from biscuit_bridge import runner as runner_module
from biscuit_bridge.ble_transport import NO_ADAPTER, BluetoothError
from biscuit_bridge.commands import CommandError
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.loops import EXIT_LOOP_ENDED, LOOP_ENDED, Loops
from biscuit_bridge.mqtt_publisher import _nests_deeper, read_command
from biscuit_bridge.runner import FROM_INTERFACE, OVER_MQTT, Runner, _command_name

STOP = {"command": "run", "key": "stopscan"}
STOP_FRAME = "CMD:stopscan:"
ADDRESS = "AA:BB:CC:DD:EE:01"


class Publisher:
    """Stands in for the broker connection: records what is answered."""

    findings = ()

    def __init__(self) -> None:
        self.results: list[dict] = []

    def publish_command_result(self, result: dict) -> None:
        self.results.append(result)

    def __getattr__(self, name):
        return lambda *_args, **_kwargs: None


class Link:
    """Stands in for the Bluetooth link: records the frames a Biscuit would get."""

    is_connected = True

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, frame: str) -> None:
        self.sent.append(frame)

    async def disconnect(self) -> None:
        self.is_connected = False


@pytest.fixture
def cfg(tmp_path) -> BridgeConfig:
    cfg = BridgeConfig()
    cfg.transport = "uart"  # no search for Biscuits runs by itself
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
    return cfg


@pytest.fixture
def runner(cfg) -> Runner:
    return Runner(cfg, Publisher())  # type: ignore[arg-type]


async def _until(condition, message: str) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if condition():
            return
        await asyncio.sleep(0.001)
    raise AssertionError(f"timed out waiting for {message}")


def _then_stop(runner: Runner, *before: tuple[object, str]) -> list[dict]:
    """Queue what is given and a Stop behind it. Returns every answer."""
    link = Link()

    async def go():
        runner._ble = link  # type: ignore[assignment]
        running = asyncio.create_task(runner.run())
        await asyncio.sleep(0)
        for payload, source in before:
            if source == OVER_MQTT:
                runner.enqueue_threadsafe(payload)  # type: ignore[arg-type]
            else:
                await runner.submit_command(payload)  # type: ignore[arg-type]
        await asyncio.sleep(0)
        await runner.submit_command(STOP)
        await _until(lambda: STOP_FRAME in link.sent, "the Stop to reach the Biscuit")
        runner.stop()
        assert await asyncio.wait_for(running, 5) == 0

    asyncio.run(go())
    return runner.pub.results  # type: ignore[attr-defined]


# -- one command goes wrong ---------------------------------------------------


@pytest.mark.parametrize("payload", [1, 1.5, True, None, "x", [], [{}]])
@pytest.mark.parametrize("source", [OVER_MQTT, FROM_INTERFACE])
def test_the_loop_itself_survives_what_is_not_a_command(runner, payload, source):
    """The second layer: neither door lets these in, and the loop does not rely on it."""
    refused, stopped = _then_stop(runner, (payload, source))
    assert refused == {"ok": False, "command": None, "error": "payload_not_object"}
    assert stopped["sent"] == STOP_FRAME


@pytest.mark.parametrize(
    ("payload", "name"),
    [
        ({"command": " PING "}, "ping"),
        ({"command": "a line\nof its own"}, "a"),
        ({"command": "x" * 33}, "a"),
        ({"command": ["ping"]}, "a"),
        ({}, "a"),
        ([], "a"),
        (None, "a"),
    ],
)
def test_a_command_is_named_in_the_log_only_by_a_plain_word(payload, name):
    assert _command_name(payload) == name


def _fail_once(monkeypatch, owner, name: str, exc: BaseException, *, times: int = 1):
    """Make ``owner.name`` raise the first ``times`` times it is called."""
    real = getattr(owner, name)
    raised = []

    def wrapper(*args, **kwargs):
        if len(raised) < times:
            raised.append(exc)
            raise exc
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, wrapper)
    return raised


ATTACK = {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}


@pytest.mark.parametrize("exc", [RuntimeError("fault"), RecursionError("fault"), OSError("fault")])
@pytest.mark.parametrize(
    ("step", "command", "times"),
    [
        ("_execute", {"command": "ping"}, 1),
        # Also when the answer that says so cannot be made either.
        ("_reply", {"command": "ping"}, 1),
        ("_reply", {"command": "ping"}, 2),
        # Refused, and the refusal cannot be put on record.
        ("_note_refused", ATTACK, 1),
        ("state_snapshot", {"command": "ping"}, 1),
        ("_refusal_over_mqtt", {"command": "ping"}, 1),
    ],
)
def test_a_fault_at_any_step_leaves_the_stop_behind_it_working(
    runner, monkeypatch, caplog, step, command, times, exc
):
    raised = _fail_once(monkeypatch, runner, step, exc, times=times)
    answers = _then_stop(runner, (command, OVER_MQTT))
    assert len(raised) == times
    assert answers[-1]["sent"] == STOP_FRAME
    # The fault is in the log with its traceback; the answer has a code only.
    assert any(r.exc_info and r.exc_info[1] is exc for r in caplog.records)
    assert "fault" not in json.dumps(answers)
    if times == 1:
        assert answers[0] == {
            "ok": False,
            "command": command["command"],
            "error": "internal_error",
        }
    # Contained in the one command: the loop never ended.
    assert runner.state_snapshot()["setup"] == []


def test_a_publisher_that_fails_does_not_reach_the_loop(runner, monkeypatch):
    raised = _fail_once(
        monkeypatch, runner.pub, "publish_command_result", ValueError("fault"), times=1
    )
    (stopped,) = _then_stop(runner, ({"command": "ping"}, FROM_INTERFACE))
    assert len(raised) == 1 and stopped["sent"] == STOP_FRAME


def test_a_command_whose_wait_was_cancelled_is_answered_as_a_failure(runner, monkeypatch):
    """Something a command waits for is cancelled under it: not a request to end."""

    async def cancelled(*_args):
        waiting = asyncio.get_running_loop().create_future()
        waiting.cancel()
        await waiting

    real = runner._execute
    pending = [cancelled]
    monkeypatch.setattr(
        runner,
        "_execute",
        lambda *args: (pending.pop() if pending else real)(*args),
    )
    failed, stopped = _then_stop(runner, ({"command": "ping"}, OVER_MQTT))
    assert failed == {"ok": False, "command": "ping", "error": "internal_error"}
    assert stopped["sent"] == STOP_FRAME


def test_a_search_that_is_cancelled_does_not_take_the_connect_behind_it_along(
    runner, cfg, monkeypatch
):
    cfg.transport = "ble"
    cfg.ble.discover_interval = 3600

    async def discover(_timeout):
        await asyncio.sleep(0.01)
        raise asyncio.CancelledError

    monkeypatch.setattr(runner_module, "discover", discover)
    connected = []

    async def connect(address):
        connected.append(address)

    monkeypatch.setattr(runner, "_connect", connect)
    answers = _then_stop(
        runner,
        ({"command": "discover"}, FROM_INTERFACE),
        ({"command": "connect", "address": ADDRESS}, FROM_INTERFACE),
    )
    assert connected == [ADDRESS]
    assert answers[0] == {"ok": False, "command": "discover", "error": "internal_error"}


def test_the_failure_of_a_failure_report_is_contained(runner, monkeypatch, caplog):
    async def fails(*_args):
        raise BluetoothError(NO_ADAPTER, "No Bluetooth adapters found.")

    real = runner._execute
    pending = [fails]
    monkeypatch.setattr(
        runner,
        "_execute",
        lambda *args: (pending.pop() if pending else real)(*args),
    )
    _fail_once(monkeypatch, runner, "_bluetooth_failed", RuntimeError("fault"))
    (stopped,) = _then_stop(runner, ({"command": "discover"}, FROM_INTERFACE))
    assert stopped["sent"] == STOP_FRAME
    assert "going on with the next one" in caplog.text


@pytest.mark.parametrize("report_fails", [False, True])
def test_whoever_waits_for_a_command_is_answered_when_it_goes_wrong(
    runner, monkeypatch, report_fails
):
    """A page that waits for the outcome must not wait for ever."""

    async def fails(*_args):
        raise asyncio.CancelledError

    monkeypatch.setattr(runner, "_execute", fails)
    if report_fails:
        _fail_once(monkeypatch, runner, "_reply", RuntimeError("fault"))

    async def go():
        running = asyncio.create_task(runner.run())
        async with asyncio.timeout(5):
            assert await runner.carry_out({"command": "ping"}) == "internal_error"
            runner.stop()
            assert await running == 0

    asyncio.run(go())


# -- the loop itself ends -----------------------------------------------------


@pytest.fixture
def quick(monkeypatch):
    """No waiting between restarts. The real figures are not what is tested."""
    monkeypatch.setattr(loops_module, "RESTART_DELAY", 0.001)


def test_a_command_loop_that_ends_is_started_again_and_reported(runner, quick, monkeypatch, caplog):
    _fail_once(monkeypatch, runner._queue, "get", RuntimeError("fault"))
    (stopped,) = _then_stop(runner)
    assert stopped["sent"] == STOP_FRAME
    (finding,) = runner.state_snapshot()["setup"]
    assert finding["code"] == LOOP_ENDED == "APP-01"
    assert "carrying out commands" in finding["problem"] and finding["rechecked"] is True
    # The log has the cause; the finding, which the interface shows, does not.
    ended = [r for r in caplog.records if "ended unexpectedly" in r.getMessage()]
    assert len(ended) == 1 and ended[0].exc_info
    assert "fault" not in finding["problem"].replace("a fault in the app", "")


def test_a_command_loop_that_ends_twice_stops_the_bridge(runner, quick, monkeypatch, caplog):
    _fail_once(monkeypatch, runner._queue, "get", RuntimeError("fault"), times=2)
    link = Link()
    runner._ble = link  # type: ignore[assignment]
    assert asyncio.run(asyncio.wait_for(runner.run(), 5)) == EXIT_LOOP_ENDED == 70
    # It let go of the Biscuit, and the last word in the log says what to do.
    assert link.is_connected is False
    last = caplog.records[-1]
    assert last.levelno == logging.CRITICAL and last.exc_info
    assert "Start the app again" in last.getMessage() and "Watchdog" in last.getMessage()


class Stuck(Link):
    """A link that does not come back from the host's Bluetooth service."""

    async def disconnect(self) -> None:
        await asyncio.Event().wait()


class Refused(Link):
    async def disconnect(self) -> None:
        raise OSError("org.bluez.Error.Failed")


@pytest.mark.parametrize("link", [Stuck(), Refused()], ids=["never answers", "fails"])
def test_a_biscuit_that_cannot_be_released_does_not_hold_up_the_end(
    runner, quick, monkeypatch, caplog, link
):
    monkeypatch.setattr(runner_module, "RELEASE_TIMEOUT", 0.05)
    _fail_once(monkeypatch, runner._queue, "get", RuntimeError("fault"), times=2)
    let_go = []
    monkeypatch.setattr(runner.pub, "disconnect", lambda: let_go.append(True), raising=False)
    runner._ble = link
    assert asyncio.run(asyncio.wait_for(runner.run(), 5)) == EXIT_LOOP_ENDED
    assert let_go == [True]
    assert "not released cleanly" in caplog.text


def test_the_time_for_the_release_fits_the_container():
    """Each limit is within the next: the app's, the image's init's, the Supervisor's."""
    addon = Path(__file__).parents[2] / "addon"
    set_there = re.search(
        r"^ENV S6_KILL_GRACETIME=(\d+)$", (addon / "Dockerfile").read_text(encoding="utf-8"), re.M
    )
    assert set_there is not None
    init = int(set_there[1]) / 1000
    assert runner_module.RELEASE_TIMEOUT > 2.0  # BlueZ's ordinary release
    assert init >= runner_module.STOP_LIMIT + runner_module.RELEASE_TIMEOUT + 1.0
    # The init may wait for the upload receiver first, which finishes its uploads.
    receiver = Path(__file__).parents[2] / "receiver/wardrive_receiver/service/server.py"
    uploads = re.search(r"^SHUTDOWN_GRACE = ([\d.]+)$", receiver.read_text(encoding="utf-8"), re.M)
    assert uploads is not None
    manifest = yaml.safe_load((addon / "config.yaml").read_text(encoding="utf-8"))
    assert float(uploads[1]) + init + 10 <= manifest["timeout"] <= 120


def test_the_process_exits_with_the_code_that_says_so(tmp_path, quick, monkeypatch):
    async def ends(_self):
        raise RuntimeError("fault")

    monkeypatch.setattr(Runner, "_command_loop", ends)
    monkeypatch.setattr(entry, "MqttPublisher", lambda _cfg, **_: Publisher())
    monkeypatch.setenv("MAC_HASH_KEY", "ab" * 32)
    toml = tmp_path / "bridge.toml"
    toml.write_text(
        'transport = "ble"\n[mqtt]\nhost = "127.0.0.1"\ntls = false\n[webui]\nenabled = false\n'
        f'[legal]\nacceptance_log = "{tmp_path / "acceptance.jsonl"}"\n',
        encoding="utf-8",
    )

    async def nothing_found(_timeout):
        return []

    monkeypatch.setattr(runner_module, "discover", nothing_found)
    assert entry.main(["--config", str(toml)]) == EXIT_LOOP_ENDED


def test_a_supporting_loop_is_started_again_and_never_stops_the_bridge(
    runner, cfg, quick, monkeypatch
):
    """A search that is cancelled ends the discovery loop; the commands go on."""
    cfg.transport = "ble"
    cfg.ble.discover_interval = 0.001
    rounds = []

    async def discover(_timeout):
        rounds.append(None)
        if len(rounds) <= 5:
            raise asyncio.CancelledError
        return []

    monkeypatch.setattr(runner_module, "discover", discover)
    link = Link()

    async def go():
        runner._ble = link  # type: ignore[assignment]
        running = asyncio.create_task(runner.run())
        await _until(lambda: len(rounds) > 6, "the discovery loop to go on")
        await runner.submit_command(STOP)
        await _until(lambda: link.sent == [STOP_FRAME], "the Stop")
        (finding,) = runner.state_snapshot()["setup"]
        assert "looking for Biscuits in range" in finding["problem"]
        runner.stop()
        assert await running == 0

    asyncio.run(go())


@pytest.mark.parametrize("part", ["_forget_loop", "receiver", "another part"])
def test_each_other_loop_is_kept_running_too(runner, quick, monkeypatch, part):
    starts = []

    async def loop():
        starts.append(None)
        if len(starts) > 1:
            await asyncio.Event().wait()

    if part == "receiver":
        runner._receiver = SimpleNamespace(run=loop, restate=lambda: None, findings=())
    elif part == "another part":
        runner.look_after(part, loop)
    else:
        monkeypatch.setattr(runner, part, loop)

    async def go():
        running = asyncio.create_task(runner.run())
        await _until(lambda: len(starts) == 2, "the second start")
        (finding,) = runner.state_snapshot()["setup"]
        assert finding["code"] == LOOP_ENDED
        runner.stop()
        assert await running == 0

    asyncio.run(go())


def test_stopping_the_bridge_is_not_a_loop_that_ended(runner, caplog):
    async def go():
        running = asyncio.create_task(runner.run())
        await asyncio.sleep(0.01)
        runner.stop()
        assert await asyncio.wait_for(running, 5) == 0
        await asyncio.sleep(0)
        assert not asyncio.all_tasks() - {asyncio.current_task()}

    asyncio.run(go())
    assert runner.state_snapshot()["setup"] == []
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_kept_loop_that_is_cancelled_ends(caplog):
    """Whoever ends the event loop cancels what is left, asked to stop or not."""

    async def go():
        loops = Loops(asyncio.Event())
        kept = asyncio.create_task(loops.keep("a part", asyncio.Event().wait))
        await asyncio.sleep(0)
        kept.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(kept, 5)
        assert loops.finding() is None

    asyncio.run(go())
    assert not caplog.records


class Clock:
    """Time that passes only when somebody sleeps, and while a loop runs."""

    def __init__(self, monkeypatch) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        monkeypatch.setattr(loops_module.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(loops_module.asyncio, "sleep", self.sleep)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _keep(monkeypatch, runs: list[float], *, essential: bool) -> tuple[Loops, Clock]:
    """Keep a loop that runs for each of ``runs`` seconds and ends each time."""
    clock = Clock(monkeypatch)
    stop = asyncio.Event()
    loops = Loops(stop)
    pending = list(runs)

    async def loop():
        if not pending:
            stop.set()
            return
        clock.now += pending.pop(0)

    asyncio.run(loops.keep("a part", loop, essential=essential))
    assert not pending or essential
    return loops, clock


def test_the_wait_doubles_up_to_the_maximum_and_starts_over_after_a_sound_run(monkeypatch):
    _, clock = _keep(monkeypatch, [0.0] * 11 + [901.0, 0.0], essential=False)
    assert clock.slept == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300, 300, 1, 2]


def test_a_loop_that_ends_for_days_is_still_started_again(monkeypatch):
    # 2 ** 1024 is more than a float holds.
    _, clock = _keep(monkeypatch, [0.0] * 1100, essential=False)
    assert clock.slept[-1] == 300


def test_an_essential_loop_gets_one_new_start_in_fifteen_minutes(monkeypatch):
    loops, clock = _keep(monkeypatch, [0.0, 901.0, 901.0, 0.0, 0.0], essential=True)
    assert clock.slept == [1, 1, 1]
    assert loops.exit_code == EXIT_LOOP_ENDED


def test_an_essential_loop_that_ends_again_just_before_that_stops_the_bridge(monkeypatch):
    loops, clock = _keep(monkeypatch, [0.0, 898.0], essential=True)
    assert clock.slept == [1]
    assert loops.exit_code == EXIT_LOOP_ENDED


def test_the_finding_goes_away_once_the_loop_has_run_for_a_while(monkeypatch):
    loops, clock = _keep(monkeypatch, [0.0], essential=False)
    finding = loops.finding()
    assert finding is not None and "a part" in finding.problem
    clock.now += 900
    assert loops.finding() is None


# -- reading a message --------------------------------------------------------


@given(st.binary(max_size=5000) | st.text(max_size=200).map(lambda text: text.encode()))
def test_any_bytes_are_a_command_or_a_refusal(message):
    try:
        command = read_command(message)
    except CommandError as refusal:
        assert str(refusal) in {"invalid_json", "payload_not_object", "command_too_long"}
    else:
        assert isinstance(command, dict)


JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=20) | st.sampled_from('[]{}"\\'),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner),
    max_leaves=20,
)


def _depth(value) -> int:
    if isinstance(value, dict):
        return 1 + max(map(_depth, value.values()), default=0)
    if isinstance(value, list):
        return 1 + max(map(_depth, value), default=0)
    return 0


@given(JSON_VALUES, st.booleans(), st.integers(0, 6))
def test_the_depth_is_counted_as_the_decoder_nests(value, ascii_only, limit):
    text = json.dumps(value, ensure_ascii=ascii_only)
    assert _nests_deeper(text, limit) is (_depth(value) > limit)


@given(st.dictionaries(st.text(max_size=10), st.text(max_size=20) | st.integers(), max_size=5))
def test_a_flat_object_is_read_as_it_is(command):
    assert read_command(json.dumps(command).encode()) == command


def test_a_message_is_judged_the_same_on_a_small_thread():
    """Read on a thread as small as those of the app's image, in a process of its own."""
    script = (
        "import threading\n"
        "from biscuit_bridge.commands import CommandError\n"
        "from biscuit_bridge.mqtt_publisher import read_command\n"
        "said = []\n"
        "def read():\n"
        "    for message in (b'[' * 100_000, b'[' * 4096, b'{\"a\":' * 600 + b'1' + b'}' * 600):\n"
        "        try:\n"
        "            read_command(message)\n"
        "        except CommandError as refusal:\n"
        "            said.append(str(refusal))\n"
        "threading.stack_size(1 << 20)\n"
        "thread = threading.Thread(target=read)\n"
        "thread.start()\n"
        "thread.join()\n"
        "print(*said)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert (done.returncode, done.stdout.split()) == (
        0,
        ["command_too_long", "invalid_json", "invalid_json"],
    ), done.stderr
