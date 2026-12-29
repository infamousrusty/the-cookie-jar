"""The programs as they are started: controller, api, dsp, agent, scanner and sdrctl."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import resource
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from cookie_jar_sdr import runtime, sdrctl
from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.runtime import ConfigError, Paths

PASSWORD = "correct horse battery staple"
ROOT = Path(__file__).resolve().parents[1]


class Machine:
    """A machine with folders of its own."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        for name in ("controller", "local", "api", "node", "agent", "scanner", "gate", "mqtt"):
            (folder / "run" / name).mkdir(parents=True)
        self.environment = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT),
            "SDR_STATE_DIR": str(folder / "state"),
            "SDR_RUN_DIR": str(folder / "run"),
        }

    def sdrctl(self, *arguments: str, text: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "cookie_jar_sdr.sdrctl", *arguments],
            input=text,
            capture_output=True,
            text=True,
            timeout=30,
            env=self.environment,
            check=False,
        )

    def piped(self, *arguments: str, given: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-m", "cookie_jar_sdr.sdrctl", *arguments],
            input=given,
            capture_output=True,
            timeout=30,
            env=self.environment,
            check=False,
        )

    @contextlib.contextmanager
    def service(self, name: str, **settings: str) -> Iterator[subprocess.Popen[str]]:
        process = subprocess.Popen(
            [sys.executable, "-m", f"cookie_jar_sdr.{name}"],
            stderr=subprocess.PIPE,
            text=True,
            env={**self.environment, **settings},
        )
        try:
            assert process.stderr
            for line in process.stderr:
                if "ready" in line:
                    break
            else:
                pytest.fail(f"{name} did not start")
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(10)
            assert process.stderr
            process.stderr.close()


@pytest.fixture
def machine() -> Iterator[Machine]:
    with tempfile.TemporaryDirectory(prefix="sdr-") as name:
        yield Machine(Path(name))


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_from_the_first_start_to_a_restored_backup(machine):
    with machine.service("controller") as controller:
        assert "0 administrator(s)" in machine.sdrctl("status").stdout
        weak = machine.sdrctl("administrator", "alex", text="alex\n")
        assert weak.returncode == 1
        assert "too short" in weak.stderr
        made = machine.sdrctl("administrator", "alex", text=PASSWORD + "\n")
        assert made.returncode == 0, made.stderr
        assert PASSWORD not in made.stdout + made.stderr

        port = _free_port()
        with machine.service("api", SDR_API_LISTEN=f"127.0.0.1:{port}") as api:
            address = f"http://127.0.0.1:{port}"
            request = urllib.request.Request(
                f"{address}/api/v1/login",
                json.dumps({"name": "alex", "password": PASSWORD}).encode(),
                {"Content-Type": "application/json", "Origin": address},
            )
            with urllib.request.urlopen(request, timeout=20) as answer:
                cookie = answer.headers["Set-Cookie"].split(";")[0]
                assert json.load(answer)["role"] == "administrator"
            api.send_signal(signal.SIGTERM)
            assert api.wait(10) == 0

        backup = machine.sdrctl("backup").stdout.strip()
        assert Path(backup).exists()
        running = machine.sdrctl("restore", backup)
        assert running.returncode == 1
        assert "another process has the database open" in running.stderr
        second = subprocess.run(
            [sys.executable, "-m", "cookie_jar_sdr.controller"],
            capture_output=True,
            text=True,
            timeout=30,
            env=machine.environment,
            check=False,
        )
        assert second.returncode == 1
        controller.send_signal(signal.SIGTERM)
        assert controller.wait(10) == 0

    absent = machine.sdrctl("status")
    assert (absent.returncode, absent.stderr) == (1, "sdrctl: The service is not ready.\n")
    # The pipe out of one container and into another carries the same.
    with machine.service("controller"):
        piped = machine.piped("backup", "-")
        assert piped.returncode == 0, piped.stderr
        assert piped.stdout.startswith(b"SQLite format 3\0")
        # Nothing of it is left behind.
        assert [*(machine.folder / "state").rglob("*.db")].count(Path(backup)) == 1
        left = {one.name for one in (machine.folder / "state").rglob("*")}
    broken = machine.piped("restore", "-", given=piped.stdout[:5_000])
    assert broken.returncode == 1
    fetched = machine.piped("restore", "-", given=piped.stdout)
    assert fetched.returncode == 0, fetched.stderr
    now = {one.name for one in (machine.folder / "state").rglob("*")}
    assert not [name for name in now if name.startswith("given-")]
    assert not [name for name in left if name.startswith("given-")]
    restored = machine.sdrctl("restore", backup)
    assert restored.returncode == 0, restored.stderr

    with (
        machine.service("controller"),
        machine.service("api", SDR_API_LISTEN=f"127.0.0.1:{port}"),
    ):
        assert "1 account(s), 1 administrator(s)" in machine.sdrctl("status").stdout
        request = urllib.request.Request(f"{address}/api/v1/me", headers={"Cookie": cookie})
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=20)
        with refused.value as answer:
            assert answer.status == 401


def test_what_does_not_get_there_leaves_nothing_behind(machine):
    state = machine.folder / "state"
    state.mkdir(mode=0o700, exist_ok=True)
    (state / "given-killed.db").touch()
    with machine.service("controller"):
        # What a restore has left that somebody killed.
        assert not [*state.glob("given-*")]
        ours = Path(machine.sdrctl("backup").stdout.strip())
        both = machine.sdrctl("backup", "--keep", "1", str(machine.folder / "mine.db"))
        assert both.returncode == 1
        assert "without a file" in both.stderr
        with open("/dev/full", "wb") as full:
            command = [sys.executable, "-m", "cookie_jar_sdr.sdrctl", "backup"]
            lost = subprocess.run(
                [*command, "-"], stdout=full, stderr=subprocess.PIPE, env=machine.environment
            )
            assert lost.returncode != 0
            there = machine.folder / "there.db"
            small = subprocess.run(
                [*command, str(there)],
                stderr=subprocess.PIPE,
                env=machine.environment,
                preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096)),
            )
            assert small.returncode != 0
        assert not there.exists()
        assert [*(state / "backups").glob("manual-*")] == [ours]
    cut = subprocess.run(
        [sys.executable, "-m", "cookie_jar_sdr.sdrctl", "restore", "-"],
        input=bytes(100_000),
        capture_output=True,
        env=machine.environment,
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096)),
    )
    assert cut.returncode != 0
    assert not [*state.glob("given-*")]


class Console:
    """Somebody in front of the api."""

    def __init__(self, port: int) -> None:
        self.address = f"http://127.0.0.1:{port}"
        self.cookie = ""

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        request = urllib.request.Request(
            f"{self.address}/api/v1{path}",
            None if body is None else json.dumps(body).encode(),
            {
                "Content-Type": "application/json",
                "Origin": self.address,
                "Cookie": self.cookie,
            },
            method=method,
        )
        with urllib.request.urlopen(request, timeout=20) as answer:
            if "Set-Cookie" in answer.headers:
                self.cookie = answer.headers["Set-Cookie"].split(";")[0]
            raw = answer.read()
            return json.loads(raw) if raw else None

    def until(self, what: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        """The first radio, once this is true of it."""
        end = time.monotonic() + 15
        while time.monotonic() < end:
            radios = self.ask("GET", "/devices")["radios"]
            if radios and what(radios[0]):
                found: dict[str, Any] = radios[0]
                return found
            time.sleep(0.05)
        pytest.fail("it did not happen in time")


def _children(pid: int) -> list[int]:
    return [int(n) for n in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]


def _runs(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_all_programs_together(machine):
    """A radio is used, its agent is killed in the middle of it, and all of it ends."""
    folder = machine.folder / "radios"
    folder.mkdir()
    (folder / "one.json").write_text("{}")
    simulated = {"SDR_DRIVERS": "simulated", "SDR_SIMULATED": str(folder)}
    port = _free_port()
    with (
        machine.service("controller") as controller,
        machine.service("api", SDR_API_LISTEN=f"127.0.0.1:{port}") as api,
        machine.service("dsp") as dsp,
    ):
        machine.sdrctl("administrator", "alex", text=PASSWORD + "\n")
        console = Console(port)
        console.ask("POST", "/login", {"name": "alex", "password": PASSWORD})
        with machine.service("agent", **simulated) as agent:
            radio = console.until(lambda r: r["device"]["state"] == "found")
            place = f"/devices/{radio['device']['device_id']}"
            console.ask("PATCH", place, {"enabled": True})
            console.ask("POST", f"{place}/lease", {})
            settings = {"centre_hz": 100_000_000, "sample_rate_sps": 1_000_000}
            console.ask("POST", f"{place}/session", settings)
            console.until(lambda r: r["session"]["samples"] > 0)
            children = _children(agent.pid)
            assert len(children) == 2
            agent.kill()
            agent.wait(10)
        console.until(lambda r: r["session"]["error"] == "radio_lost")
        # They end by themselves, or the radio would stay taken.
        end = time.monotonic() + 5
        while any(_runs(pid) for pid in children):
            assert time.monotonic() < end
            time.sleep(0.05)
        with machine.service("agent", **simulated) as agent:
            console.until(lambda r: r["session"]["error"] == "interrupted")
            console.ask("POST", f"{place}/session", settings)
            console.until(lambda r: r["session"]["samples"] > 0)
            children = _children(agent.pid)
            for service in (agent, dsp, api, controller):
                service.send_signal(signal.SIGTERM)
                assert service.wait(10) == 0
            assert not any(_runs(pid) for pid in children)


def test_a_scan_goes_on_after_its_program_was_killed(machine):
    folder = machine.folder / "radios"
    folder.mkdir()
    (folder / "one.json").write_text("{}")
    port = _free_port()
    with (
        machine.service("controller"),
        machine.service("api", SDR_API_LISTEN=f"127.0.0.1:{port}"),
        machine.service("dsp"),
        machine.service("agent", SDR_DRIVERS="simulated", SDR_SIMULATED=str(folder)),
    ):
        machine.sdrctl("administrator", "alex", text=PASSWORD + "\n")
        console = Console(port)
        console.ask("POST", "/login", {"name": "alex", "password": PASSWORD})
        radio = console.until(lambda r: r["device"]["state"] == "found")
        device_id = radio["device"]["device_id"]
        console.ask("PATCH", f"/devices/{device_id}", {"enabled": True})
        band = {"low_hz": 100_000_000, "high_hz": 103_000_000}
        profile = {"name": "Band", "mode": "activity", "ranges": [band]}
        profile_id = console.ask("POST", "/scan-profiles", profile)["profile_id"]
        wanted = {"profile_id": profile_id, "device_id": device_id, "sample_rate_sps": 1_000_000}
        job_id = console.ask("POST", "/scan-jobs", wanted)["job_id"]

        def until(what):
            end = time.monotonic() + 15
            while not what(job := console.ask("GET", f"/scan-jobs/{job_id}")):
                assert time.monotonic() < end, job
                time.sleep(0.05)
            return job

        until(lambda job: job["reason"] == "no_scanner")
        with machine.service("scanner") as scanner:
            until(lambda job: job["rounds"] > 0)
            scanner.kill()
            scanner.wait(10)
            before = until(lambda job: job["reason"] == "no_scanner")["rounds"]
        with machine.service("scanner") as scanner:
            until(lambda job: job["rounds"] > before)
            scanner.send_signal(signal.SIGTERM)
            assert scanner.wait(10) == 0


def test_a_killed_controller_starts_again(machine):
    with machine.service("controller") as controller:
        machine.sdrctl("administrator", "alex", text=PASSWORD + "\n")
        controller.kill()
        controller.wait(10)
    started = time.monotonic()
    with machine.service("controller"):
        assert time.monotonic() - started < 10
        assert "1 administrator(s)" in machine.sdrctl("status").stdout


@pytest.mark.parametrize(
    ("name", "settings"),
    [
        ("controller", {"SDR_STATE_DIR": "relative"}),
        ("controller", {"SDR_LOG_LEVEL": "loud"}),
        ("api", {"SDR_API_LISTEN": "0.0.0.0:80"}),
        ("agent", {"SDR_AGENT": "other", "SDR_DRIVERS": "simulated"}),
        ("agent", {"SDR_DRIVERS": ""}),
        ("agent", {"SDR_DRIVERS": "simulated,other"}),
        ("agent", {"SDR_DRIVERS": "simulated", "SDR_USB_PLACE": "1-1:1.0"}),
        ("scanner", {"SDR_RUN_DIR": "relative"}),
        ("dsp", {"SDR_AGENTS": "agent,other"}),
        ("uplink", {}),
        ("uplink", {"SDR_NODE_FILE": "/nowhere/node.json"}),
        ("uplink", {"SDR_NODE_FILE": __file__}),
        ("gate", {}),
        ("gate", {"SDR_GATE_LISTEN": "everywhere:8444"}),
        ("gate", {"SDR_GATE_LISTEN": "0.0.0.0:99999"}),
        ("gate", {"SDR_GATE_LISTEN": "127.0.0.1:0"}),
        (
            "gate",
            {
                "SDR_GATE_LISTEN": "127.0.0.1:0",
                "SDR_GATE_CERTIFICATE": __file__,
                "SDR_GATE_KEY": __file__,
            },
        ),
    ],
)
def test_a_wrong_setting_stops_the_start_and_is_named(machine, name, settings):
    done = subprocess.run(
        [sys.executable, "-m", f"cookie_jar_sdr.{name}"],
        capture_output=True,
        text=True,
        timeout=30,
        env={**machine.environment, **settings},
        check=False,
    )
    assert done.returncode == 2
    assert done.stderr.startswith(f"{name}: ")
    assert "Traceback" not in done.stderr


def test_a_program_that_hangs_does_not_say_that_it_is_well(machine):
    """And one that works does. The name of the socket belongs to the network of a container,
    so there is one of them here."""
    ask = [sys.executable, "-m", "cookie_jar_sdr.alive"]

    def asked() -> int:
        return subprocess.run(ask, env=machine.environment, timeout=20, check=False).returncode

    assert asked() == 1
    with machine.service("controller", SDR_HEALTH="on") as controller:
        assert asked() == 0
        controller.send_signal(signal.SIGSTOP)
        try:
            assert asked() == 1
        finally:
            controller.send_signal(signal.SIGCONT)
        assert asked() == 0
        controller.send_signal(signal.SIGTERM)
        assert controller.wait(10) == 0
    with machine.service("controller"):
        # Nobody has asked for it.
        assert asked() == 1


def test_a_log_for_programs_has_one_object_in_each_line(machine):
    code = """
import logging, os
from cookie_jar_sdr.runtime import configure_log
configure_log(os.environ)
log = logging.getLogger("radio")
log.warning("a name with a\\nsecond line and a \\u00fc")
try:
    1 / 0
except ZeroDivisionError:
    log.exception("it failed")
"""
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**machine.environment, "SDR_LOG_FORMAT": "json"},
        check=True,
    )
    named, failed = map(json.loads, done.stderr.splitlines())
    assert dt.datetime.fromisoformat(named.pop("time")).utcoffset() == dt.timedelta(0)
    message = "a name with a\nsecond line and a \u00fc"
    assert named == {"level": "warning", "logger": "radio", "message": message}
    assert "ZeroDivisionError" in failed["failure"]


def test_the_folders_without_any_setting():
    paths = Paths.read({})
    assert paths == (Path("/var/lib/sdr"), Path("/run/sdr"))
    # One folder for each socket, because the folder decides who comes near.
    sockets = {
        *(paths.controller_socket, paths.local_socket, paths.api_socket, paths.node_socket),
        paths.scanner_socket,
        *(paths.agent_socket("agent"), paths.agent_socket("agent-net")),
    }
    folders = {path.parent for path in sockets}
    assert len(folders) == len(sockets)


def test_the_password_is_asked_for_twice_on_a_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", type("Terminal", (), {"isatty": lambda self: True})())
    typed = iter(["one", "one", "one", "two"])
    monkeypatch.setattr(sdrctl.getpass, "getpass", lambda _: next(typed))
    assert sdrctl._password() == "one"
    with pytest.raises(ContractError):
        sdrctl._password()


def test_a_service_that_fails_says_so_and_is_not_a_success(caplog, monkeypatch):
    async def broken(_):
        raise RuntimeError("the reason")

    async def misconfigured(_):
        raise ConfigError("the setting")

    async def interrupted(_):
        raise KeyboardInterrupt

    async def good(_):
        return None

    monkeypatch.setattr(runtime, "configure_log", lambda _: None)
    monkeypatch.setattr(os, "umask", lambda _: 0)
    # The real one cannot be taken off again, and every later test in here needs a network.
    kinds = []
    monkeypatch.setattr(runtime, "only_sockets", lambda *families: kinds.append(families))
    assert runtime.run("x", broken) == 1
    assert "the reason" in caplog.text
    assert runtime.run("x", misconfigured) == 2
    assert runtime.run("x", interrupted) == 0
    assert runtime.run("x", good) == 0
    assert runtime.run("x", good, others=lambda _: [socket.AF_INET]) == 0
    assert kinds == [(socket.AF_UNIX,)] * 4 + [(socket.AF_UNIX, socket.AF_INET)]
