"""The radio in the app's image: its launcher, its services, and what they are given (ADR-0060).

``addon/radio.sh`` is run here as it is, with stand-ins for what only the image has. That the
processes work together in the image is checked on the built one (``scripts/addon_smoke.sh``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ADDON = REPO / "addon"
RADIO_SH = ADDON / "radio.sh"
THIS_COPY_SH = ADDON / "this-copy.sh"
BACKUP_SH = ADDON / "backup.sh"
S6 = ADDON / "s6-overlay"
DOCKERFILE = (ADDON / "Dockerfile").read_text(encoding="utf-8")
MANIFEST = yaml.safe_load((ADDON / "config.yaml").read_text(encoding="utf-8"))
PLATFORM = yaml.safe_load((REPO / "sdr" / "compose.yaml").read_text(encoding="utf-8"))
STICK = "/sys/devices/pci0000:00/0000:00:14.0/usb1/1-1/1-1.4"

#: Every process with its user, and the other group that it is in.
PROCESSES = {
    "controller": ("7102", "7102"),
    "api": ("7101", "7101"),
    "gate": ("7107", "7107"),
    "scanner": ("7106", "7106"),
    "dsp": ("7103", "7103"),
    "agent": ("7104", "0"),
    "decoder-rtl433": ("7110", "7110"),
    "decoder-adsb": ("7111", "7111"),
    "decoder-ais": ("7112", "7112"),
    "decoder-aprs": ("7113", "7113"),
    "decoder-lora": ("7115", "7115"),
}
DECODERS = [name.removeprefix("decoder-") for name in PROCESSES if name.startswith("decoder-")]
#: The decoders are one program, and a setting says which of them it is.
PROGRAMS = {name.partition("-")[0] for name in PROCESSES} | {"sdrctl"}
COMMON = {"HOME": "/", "SDR_RUN_DIR": "/srv/radio/run"}


class Launcher:
    """The launcher in a folder of its own. The stand-ins write down how they were called."""

    def __init__(self, folder: Path) -> None:
        self.data = folder / "data"
        self.run_dir = folder / "run"
        self.programs = folder / "programs"
        for made in (self.data, self.run_dir, self.programs):
            made.mkdir()
        self.run_dir.chmod(0o755)
        self.calls = folder / "calls"
        self.script = folder / "radio.sh"
        shutil.copy(RADIO_SH, self.script)
        shutil.copy(THIS_COPY_SH, folder)
        # s6 keeps the container's environment here, one file for each variable.
        kept = self.run_dir / "s6" / "container_environment"
        kept.mkdir(parents=True)
        (kept / "SUPERVISOR_TOKEN").write_text("the-supervisors-token", encoding="utf-8")
        self.zone = kept / "TZ"
        self.bin = folder / "bin"
        self.bin.mkdir()
        self._stub("chown", 'echo "chown $*" >>"$CALLS"')
        self._stub(
            "s6-applyuidgid",
            'echo "user $2 group $4 others $6" >>"$CALLS"',
            'shift 6\nexec "$@"',
        )
        self._stub("s6-permafailon", 'echo "s6-permafailon $*" >>"$CALLS"')
        for name in PROGRAMS:
            self.answers(name, 0)

    @staticmethod
    def _program(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def _stub(self, name: str, *lines: str) -> None:
        self._program(self.bin / name, "\n".join(("#!/bin/sh", *lines, "")))

    def answers(self, name: str, code: int, *lines: str) -> None:
        """What the program of a process does. Its environment is empty but for its settings."""
        text = "\n".join(
            (
                "#!/bin/sh",
                f'echo "{name} $*" >>"{self.calls}"',
                f'/usr/bin/env | /usr/bin/sort >"{self.calls}.{name}"',
                *lines,
                f"exit {code}",
                "",
            )
        )
        self._program(self.programs / f"radio-{name}", text)

    def options(self, **options: object) -> None:
        (self.data / "options.json").write_text(json.dumps(options), encoding="utf-8")

    def __call__(self, *arguments: str, **environment: str) -> subprocess.CompletedProcess[str]:
        self.calls.write_text("", encoding="utf-8")
        for old in self.calls.parent.glob("calls.*"):
            old.unlink()
        return subprocess.run(
            [str(self.script), *arguments],
            env={
                "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                "CALLS": str(self.calls),
                "COOKIE_JAR_DATA_DIR": str(self.data),
                "COOKIE_JAR_SYSTEM_RUN_DIR": str(self.run_dir),
                "COOKIE_JAR_PROGRAMS": str(self.programs),
                "SUPERVISOR_TOKEN": "the-supervisors-token",
                "MQTT_PASSWORD": "a-password",
                **environment,
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    @property
    def called(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines()

    def given(self, name: str) -> dict[str, str]:
        lines = Path(f"{self.calls}.{name}").read_text(encoding="utf-8").splitlines()
        found = dict(line.split("=", 1) for line in lines)
        return {key: value for key, value in found.items() if key not in ("PWD", "_", "SHLVL")}


@pytest.fixture
def launcher(tmp_path):
    for tool in ("bash", "jq"):
        assert shutil.which(tool), f"{tool} is required to test addon/radio.sh"
    return Launcher(tmp_path)


# -- what is started, and with what --------------------------------------------


@pytest.mark.parametrize("name", PROCESSES)
@pytest.mark.parametrize("value", [False, None, "true", 1, [True]])
def test_nothing_starts_unless_the_radio_is_on(launcher, name, value):
    launcher.options(radio_enabled=value, radio_stick=STICK, radio_machines=True)
    done = launcher("run", name)
    assert (done.returncode, launcher.called) == (0, []), done.stderr
    # One process says so, and not each of them.
    assert ("the radio is off" in done.stderr) is (name == "controller")
    assert launcher.run_dir.stat().st_mode & 0o777 == 0o755, "nothing is changed for others"


def test_options_from_before_the_radio_leave_it_off(launcher):
    launcher.options(transport="ble")
    done = launcher("run", "agent")
    assert (done.returncode, launcher.called) == (0, [])


@pytest.mark.parametrize("name", PROCESSES)
def test_each_process_has_a_user_of_its_own_and_no_secret(launcher, name):
    launcher.options(
        radio_enabled=True, radio_stick=STICK, radio_machines=True, mqtt_password="another"
    )
    launcher.zone.write_text("Europe/London", encoding="utf-8")
    done = launcher("run", name)
    assert done.returncode == 0, done.stderr
    user, others = PROCESSES[name]
    program, _, kind = name.partition("-")
    assert launcher.called[-2:] == [f"user {user} group {user} others {others}", f"{program} "]
    settings = {
        "controller": {
            "SDR_STATE_DIR": f"{launcher.data}/radio",
            "SDR_SIGN_IN": "home-assistant",
            "SDR_CA_FILE": f"{launcher.data}/radio-gate/certificate.pem",
        },
        "api": {"SDR_SIGN_IN": "home-assistant"},
        "gate": {
            "SDR_GATE_LISTEN": "0.0.0.0:8444",
            "SDR_GATE_CERTIFICATE": f"{launcher.data}/radio-gate/certificate.pem",
            "SDR_GATE_KEY": f"{launcher.data}/radio-gate/key.pem",
        },
        "scanner": {},
        "dsp": {"OPENBLAS_NUM_THREADS": "1", "SDR_DECODERS": ",".join(DECODERS)},
        "decoder": {
            "SDR_DECODER": kind,
            "SDR_VERSIONS": "/usr/local/lib/radio/decoders.txt",
            "TMPDIR": "/dev/shm",
            "PATH": "/usr/local/lib/radio/bin",
            "PYTHONPATH": "/app",
        },
        "agent": {
            "SDR_DRIVERS": "rtlsdr",
            "SDR_USB_PLACE": STICK,
            "SDR_NATIVE_DIR": "/usr/local/lib/radio",
            "PYTHONPATH": "/app",
        },
    }[program]
    assert launcher.given(program) == {**COMMON, "TZ": "Europe/London", **settings}
    # The Supervisor's socket and the host's system bus are in /run, and these are not root.
    assert launcher.run_dir.stat().st_mode & 0o777 == 0o700


def test_no_two_processes_share_a_user():
    users = [user for user, _ in PROCESSES.values()]
    assert len(set(users)) == len(users) and "0" not in users


def test_the_state_is_for_the_controller_alone(launcher):
    launcher.options(radio_enabled=True)
    assert launcher("run", "controller").returncode == 0
    state = launcher.data / "radio"
    assert state.stat().st_mode & 0o777 == 0o700
    assert launcher.called[0] == f"chown 7102:7102 {state}"


def test_without_a_stick_the_agent_does_not_start_and_says_why(launcher):
    for options in ({}, {"radio_stick": ""}, {"radio_stick": None}):
        launcher.options(radio_enabled=True, **options)
        done = launcher("run", "agent")
        assert (done.returncode, launcher.called) == (0, [])
        assert "has no stick" in done.stderr
        assert launcher("run", "dsp").returncode == 0
        assert launcher.called[-1] == "dsp "


def test_the_decoders_can_be_left_out(launcher):
    launcher.options(radio_enabled=True, radio_decoders=False)
    for kind in DECODERS:
        done = launcher("run", f"decoder-{kind}")
        assert (done.returncode, launcher.called) == (0, []), done.stderr
    # What they would connect to is not there either, and the pages say that none runs.
    assert launcher("run", "dsp").returncode == 0
    assert "SDR_DECODERS" not in launcher.given("dsp")
    # Options that were saved before there were decoders do not name them.
    launcher.options(radio_enabled=True)
    assert launcher("run", "decoder-ais").returncode == 0
    assert launcher.called[-1] == "decoder "
    assert MANIFEST["options"]["radio_decoders"] is True


def test_the_decoders_are_those_of_the_platform_with_the_same_users():
    services = {
        name.removeprefix("decoder-"): service["user"].partition(":")[0]
        for name, service in PLATFORM["services"].items()
        if name.startswith("decoder-")
    }
    assert services == {kind: PROCESSES[f"decoder-{kind}"][0] for kind in DECODERS}


@pytest.mark.parametrize("value", [False, None, "true", 1])
def test_the_gate_is_closed_unless_somebody_has_opened_it(launcher, value):
    launcher.options(radio_enabled=True, radio_machines=value)
    done = launcher("run", "gate")
    assert (done.returncode, launcher.called, done.stderr) == (0, [], "")
    assert not (launcher.data / "radio-gate").exists()
    # Then there is no certificate for a new machine either, and so no text for one.
    assert launcher("run", "controller").returncode == 0
    assert "SDR_CA_FILE" not in launcher.given("controller")


def test_the_gate_makes_its_certificate_once(launcher):
    launcher.options(radio_enabled=True, radio_machines=True)
    files = launcher.data / "radio-gate"
    # What an attempt has left that was cut short is made anew.
    files.mkdir()
    (files / "key.pem").touch()
    (launcher.data / "radio-gate.new").mkdir()
    done = launcher("run", "gate")
    assert done.returncode == 0, done.stderr
    key, certificate = files / "key.pem", files / "certificate.pem"
    assert launcher.called[0] == f"chown 7107:7107 {launcher.data}/radio-gate.new/key.pem"
    assert [path.stat().st_mode & 0o777 for path in (files, key, certificate)] == [
        0o755,
        0o400,
        0o444,
    ]
    assert not (launcher.data / "radio-gate.new").exists()
    shown = subprocess.run(
        ["openssl", "x509", "-noout", "-text", "-in", str(certificate)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for said in ("CN = The Cookie Jar", "CA:FALSE", "prime256v1", "TLS Web Server Authentication"):
        assert said in shown.replace("CN=", "CN = ")
    ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(certificate, key)

    before = key.read_bytes(), certificate.read_bytes()
    assert launcher("run", "gate").returncode == 0
    assert (key.read_bytes(), certificate.read_bytes()) == before


def test_a_certificate_that_cannot_be_made_is_said_and_tried_again(launcher):
    launcher.options(radio_enabled=True, radio_machines=True)
    launcher._stub("openssl", "exit 1")
    done = launcher("run", "gate")
    assert (done.returncode, launcher.called) == (1, [])
    assert "could not be made" in done.stderr
    assert not (launcher.data / "radio-gate").exists()


def test_the_port_of_the_gate_is_the_one_in_the_manifest():
    assert "SDR_GATE_LISTEN=0.0.0.0:8444 " in RADIO_SH.read_text(encoding="utf-8")
    assert MANIFEST["ports"]["8444/tcp"] is None
    assert MANIFEST["options"]["radio_machines"] is False


def test_a_stick_with_a_strange_name_is_one_setting_and_no_more(launcher):
    strange = "/dev/x y; $(id) SDR_DRIVERS=soapy --\nHOME=/data"
    launcher.options(radio_enabled=True, radio_stick=strange)
    assert launcher("run", "agent").returncode == 0
    assert launcher.called == ["user 7104 group 7104 others 0", "agent "]
    text = Path(f"{launcher.calls}.agent").read_text(encoding="utf-8")
    assert f"SDR_USB_PLACE={strange.splitlines()[0]}\n" in text
    assert "SDR_DRIVERS=rtlsdr\n" in text


def test_missing_options_and_unknown_processes_are_refused(launcher):
    assert launcher("run", "controller").returncode == 2
    launcher.options(radio_enabled=True)
    for arguments in (("run", "sdrctl"), ("run", "decoder-acars"), ("run",), ("other",), ()):
        done = launcher(*arguments)
        assert (done.returncode, launcher.called) == (2, []), arguments
        assert "error" in done.stderr


# -- backups -------------------------------------------------------------------


def test_the_radio_looks_at_its_settings_before_each_start(launcher):
    """Whether they are back from a backup, and whether they are damaged."""
    launcher.options(radio_enabled=True)
    copies = launcher.data / "radio" / "backups"
    copies.mkdir(parents=True)
    for name in ("manual-20261226T010000Z-1.db", "manual-20261227T010000Z-1.db", "before-3.db"):
        (copies / name).touch()
    assert launcher("run", "controller").returncode == 0
    newest = copies / "manual-20261227T010000Z-1.db"
    mark = (launcher.data / "this-copy").read_text(encoding="ascii").strip()
    assert launcher.called[1:] == [
        "user 7102 group 7102 others 7102",
        f"sdrctl settle --mark {mark} --copy {newest}",
        "user 7102 group 7102 others 7102",
        "controller ",
    ]
    shutil.rmtree(copies)
    assert launcher("run", "controller").returncode == 0
    assert launcher.called[2] == f"sdrctl settle --mark {mark}"
    # Somebody who was shut out could be in the settings again, so nothing starts.
    launcher.answers("sdrctl", 1)
    done = launcher("run", "controller")
    assert (done.returncode, launcher.called[-1]) == (1, f"sdrctl settle --mark {mark}")
    assert "the radio does not start" in done.stderr


def _marks(data: Path, times: int) -> list[subprocess.CompletedProcess[str]]:
    """As services that start at the same moment."""
    with ThreadPoolExecutor(times) as threads:
        return list(
            threads.map(
                lambda _: subprocess.run(
                    [str(THIS_COPY_SH)],
                    env={"PATH": os.environ["PATH"], "COOKIE_JAR_DATA_DIR": str(data)},
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                ),
                range(times),
            )
        )


@pytest.mark.parametrize("damaged", [None, b"", b"\x00" * 33, b"a" * 31, b"a" * 32 + b"\nb"])
def test_every_service_gets_the_same_mark_and_a_new_copy_another_one(tmp_path, damaged):
    file = tmp_path / "this-copy"
    if damaged is not None:
        file.write_bytes(damaged)
    done = _marks(tmp_path, 12)
    assert {(one.returncode, one.stderr) for one in done} == {(0, "")}
    (mark,) = {one.stdout for one in done}
    assert re.fullmatch(r"[0-9a-f]{32}\n", mark)
    assert file.read_text(encoding="ascii") == mark
    assert os.listdir(tmp_path) == ["this-copy"]
    # The next start of the app, and an update of it.
    assert _marks(tmp_path, 1)[0].stdout == mark
    file.unlink()
    assert _marks(tmp_path, 1)[0].stdout != mark


def test_without_a_place_for_the_mark_there_is_none(tmp_path):
    (done,) = _marks(tmp_path / "missing", 1)
    assert (done.returncode != 0, done.stdout) == (True, "")


def test_the_launcher_works_from_outside_as_well():
    """The Supervisor runs the backup's command with ``docker exec``. s6's with-contenv and
    bashio end with 127 there, and the Supervisor would give up the backup."""
    text = RADIO_SH.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert '\nPATH="${PATH}:/command"\n' in text
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "bashio" not in code and "with-contenv" not in code


def test_a_backup_gets_a_whole_copy_and_is_never_held_up(launcher):
    launcher.options(radio_enabled=True)
    assert launcher("backup").returncode == 0
    assert launcher.called == ["user 7102 group 7102 others 7102", "sdrctl backup --keep 1"]
    assert launcher.given("sdrctl") == {**COMMON, "SDR_STATE_DIR": f"{launcher.data}/radio"}

    launcher.answers("sdrctl", 1)
    done = launcher("backup")
    assert done.returncode == 0, "or the Supervisor gives up the backup"
    assert "as they lie" in done.stderr

    text = launcher.script.read_text(encoding="utf-8")
    launcher.script.write_text(text.replace("patience=30", "patience=1"), encoding="utf-8")
    launcher.answers("sdrctl", 0, "exec sleep 30")
    done = launcher("backup")
    assert done.returncode == 0 and "as they lie" in done.stderr

    launcher.options(radio_enabled=False)
    assert (launcher("backup").returncode, launcher.called) == (0, [])


def test_a_backup_asks_every_part_and_never_fails(launcher):
    """One command stands for the app's parts; one that fails does not stop the next."""
    shutil.copy(BACKUP_SH, launcher.script.parent)
    receiver = launcher.programs / "wardrive-receiver"

    def hook(*arguments: str) -> tuple[list[str], str]:
        script, launcher.script = launcher.script, launcher.script.with_name("backup.sh")
        try:
            done = launcher(*arguments)
        finally:
            launcher.script = script
        assert (done.returncode, done.stdout) == (0, ""), "or the Supervisor gives up the backup"
        return [line for line in launcher.called if not line.startswith("user")], done.stderr

    launcher._program(receiver, '#!/bin/sh\necho "receiver $*" >>"$CALLS"\n')
    launcher.options(radio_enabled=True)
    launcher.answers("sdrctl", 0, "echo the-name-of-the-copy.db")
    # Uploads are refused from the second line on, so the radio's copy comes first.
    assert hook("begin") == (["sdrctl backup --keep 1", "receiver backup-begin"], "")
    assert hook("end") == (["receiver backup-end"], "")

    launcher._program(launcher.script, "#!/bin/sh\nexit 3\n")
    launcher._program(receiver, '#!/bin/sh\necho "receiver $*" >>"$CALLS"\nexit 4\n')
    called, said = hook("begin")
    assert called == ["receiver backup-begin"]
    assert "the radio did not get ready (code 3)" in said
    assert "the upload receiver did not get ready (code 4)" in said
    assert hook() == ([], "backup.sh: warning: begin or end is needed, not ''\n")


def test_the_supervisor_asks_for_the_copy_and_leaves_the_other_files_out():
    assert (MANIFEST["backup_pre"], MANIFEST["backup_post"]) == (
        "/backup.sh begin",
        "/backup.sh end",
    )
    # The Supervisor compares with the whole path on its side, which ends the same way.
    history, mark, recordings = MANIFEST["backup_exclude"]
    slug = Path("/data/addons/data/abc_the_cookie_jar")
    for name in ("history.db", "history.db-wal", "history.db-shm"):
        assert (slug / "radio" / name).match(history), name
    assert (slug / "this-copy").match(mark)
    # They can be gigabytes, and what somebody has recorded shall not outlast its time there.
    assert recordings == "radio/recordings"
    assert (slug / "radio" / "recordings").match(recordings)
    for name in ("radio/sdr.db", "radio/settled", "radio/backups/manual-1.db", "options.json"):
        for pattern in (history, mark, recordings):
            assert not (slug / name).match(pattern), name


# -- the services --------------------------------------------------------------


@pytest.mark.parametrize("code", ["0", "2"])
def test_what_was_stopped_or_refused_is_not_started_again(launcher, code):
    done = launcher("finish", "dsp", code, "0")
    assert (done.returncode, launcher.called) == (125, [])


@pytest.mark.parametrize(("code", "signal"), [("1", "0"), ("255", "0"), ("256", "9")])
def test_what_has_crashed_is_started_again_until_it_is_a_crash_loop(launcher, code, signal):
    done = launcher("finish", "dsp", code, signal)
    assert done.returncode == 0
    assert f"dsp exited unexpectedly (code {code}, signal {signal})" in done.stderr
    [asked] = launcher.called
    assert asked.startswith("s6-permafailon 60 5 1-255,") and "SIGKILL" in asked


def test_every_process_has_a_service_and_nothing_else_has():
    services = S6 / "s6-rc.d"
    assert {path.name for path in services.glob("radio-*")} == {f"radio-{n}" for n in PROCESSES}
    assert os.access(RADIO_SH, os.X_OK)
    for name in PROCESSES:
        service = services / f"radio-{name}"
        assert (service / "type").read_text(encoding="utf-8") == "longrun\n"
        assert (service / "dependencies.d" / "base").exists()
        assert (S6 / "user-bundles.d" / "user" / "contents.d" / f"radio-{name}").exists()
        run = (service / "run").read_text(encoding="utf-8")
        assert run.endswith(f"\nexec /radio.sh run {name}\n")
        finish = (service / "finish").read_text(encoding="utf-8")
        assert finish.endswith(f'\nexec /radio.sh finish {name} "$1" "$2"\n')
        for script in ("run", "finish"):
            assert os.access(service / script, os.X_OK)


# -- the image -----------------------------------------------------------------


def test_the_image_has_a_program_for_every_process():
    assert "COPY run.sh receiver.sh radio.sh backup.sh this-copy.sh /" in DOCKERFILE
    assert "COPY start_radio.py /usr/local/bin/radio-controller\n" in DOCKERFILE
    copies = re.search(r"for name in ([\w ]+); do \\\n +cp /usr/local/bin/radio-c", DOCKERFILE)
    assert copies is not None
    assert {"controller", *copies[1].split()} == PROGRAMS
    text = (ADDON / "start_radio.py").read_text(encoding="utf-8")
    named = re.search(r"^PROCESSES = \(([^)]+)\)", text, flags=re.MULTILINE)
    assert named is not None and set(re.findall(r"\w+", named[1])) == PROGRAMS
    for program in PROGRAMS:
        module = {"decoder": "decoders"}.get(program, program)
        assert f'"{program}": "{module}"' in text or module == program
        package = REPO / "sdr" / "cookie_jar_sdr"
        assert (package / module / "__main__.py").exists() or (package / f"{module}.py").exists()


def test_the_program_is_the_package_and_nothing_the_caller_names(tmp_path):
    """Neither the current folder nor PYTHONPATH can put another module in its place."""
    text = (ADDON / "start_radio.py").read_text(encoding="utf-8")
    assert text.startswith("#!/usr/local/bin/python3 -I\n")
    program = tmp_path / "radio-dsp"
    program.write_text(text.replace('"/app"', repr(str(tmp_path / "app"))), encoding="utf-8")
    ours, theirs = tmp_path / "app", tmp_path / "theirs"
    for folder, word in ((ours, "ours"), (theirs, "theirs")):
        package = folder / "cookie_jar_sdr" / "dsp"
        package.mkdir(parents=True)
        (package / "__main__.py").write_text(f"print({word!r}, __name__)\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-I", str(program)],
        cwd=theirs,
        env={"PYTHONPATH": str(theirs)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stdout) == (0, "ours __main__\n"), done.stderr
    other = tmp_path / "radio-other"
    shutil.copy(program, other)
    done = subprocess.run(
        [sys.executable, "-I", str(other)], capture_output=True, text=True, timeout=30, check=False
    )
    assert done.returncode == 1 and "is none of" in done.stderr


def test_the_meeting_places_are_those_of_the_platform():
    """The app is root and takes the place of the platform's web server; the rest is the same."""
    places = re.search(r"for place in ((?:[\w: -]|\\\n)+); do", DOCKERFILE)
    assert places is not None and "chmod 2750" in DOCKERFILE
    found = {}
    for place in places[1].replace("\\", " ").split():
        name, user, group = place.split(":")
        found[name] = (user, group)
    assert found.pop("local") == ("7102", "7102")
    assert found.pop("api") == ("7101", "0")
    # The platform by itself has no gate: machines come in where people do.
    assert found.pop("gate") == ("7102", "7107")
    # Nor has it a bridge, which listens there as root for the controller.
    assert found.pop("serial") == ("0", "7102")
    volumes = {}
    for name, volume in PLATFORM["volumes"].items():
        options = dict(
            part.split("=", 1)
            for part in ((volume or {}).get("driver_opts") or {}).get("o", "").split(",")
            if "=" in part
        )
        if options:
            assert options["mode"] == "2750", name
            volumes[name.removeprefix("run-")] = (options["uid"], options["gid"])
    assert found == {name: volumes[name] for name in found}
    decoders = {f"decoder-{kind}" for kind in DECODERS}
    assert set(found) == {"controller", "node", "scanner", "agent", *decoders}


def test_the_launchers_agree_on_where_the_radio_answers():
    text = (ADDON / "run.sh").read_text(encoding="utf-8")
    assert 'radio_socket="/srv/radio/run/api/web.sock"' in text
    assert "meeting_place=/srv/radio/run\n" in RADIO_SH.read_text(encoding="utf-8")
    assert "  /srv/radio/run/api/web.sock rw,\n" in (ADDON / "apparmor.txt").read_text("utf-8")


def test_the_bridge_waits_for_gateways_where_the_controller_calls():
    """It listens, and only the controller's user may come near."""
    runtime = (REPO / "sdr" / "cookie_jar_sdr" / "runtime.py").read_text(encoding="utf-8")
    assert 'return self.run / "serial" / "bridge.sock"' in runtime
    text = (ADDON / "run.sh").read_text(encoding="utf-8")
    assert 'gateway_socket="/srv/radio/run/serial/bridge.sock"\n' in text
    profile = (ADDON / "apparmor.txt").read_text(encoding="utf-8")
    assert "  /srv/radio/run/serial/bridge.sock rw,\n" in profile
    assert " serial:0:7102 " in DOCKERFILE


def test_the_libraries_and_programs_are_the_commits_of_the_platform():
    native = REPO / "sdr" / "native"
    decoders = (native / "decoders.txt").read_text(encoding="utf-8").splitlines()
    lines = (native / "sources.txt").read_text(encoding="utf-8").splitlines() + decoders
    platform = {}
    for line in lines:
        if line and not line.startswith("#"):
            name, _, commit, _, address = line.split()
            platform[name] = (address, commit)
    fetched = {
        name: (address, commit)
        for address, commit, name in re.findall(
            r"^ADD (\S+)\.git#([0-9a-f]{40}) /src/(\S+)$", DOCKERFILE, flags=re.MULTILINE
        )
    }
    # Two libraries for one of the programs, which the platform's image has from Debian.
    assert {fetched.pop(name)[0] for name in ("zlib", "zstd")} == {
        "https://github.com/madler/zlib",
        "https://github.com/facebook/zstd",
    }
    programs = [line.split()[0] for line in decoders if line and not line.startswith("#")]
    assert fetched == {name: platform[name] for name in ("libusb", "rtl-sdr", *programs)}
    # Everything that is fetched from elsewhere is named by a commit, and built.
    assert len(re.findall(r"^ADD ", DOCKERFILE, flags=re.MULTILINE)) == len(fetched) + 2
    text = (ADDON / "radio" / "build-decoders.sh").read_text(encoding="utf-8")
    for name in programs:
        assert re.search(rf'^with_cmake {name} |bin/{name}"', text, flags=re.MULTILINE), name


def test_what_builds_is_pinned_for_both_machines_that_build():
    text = (ADDON / "radio" / "compiler.txt").read_text(encoding="utf-8")
    pinned = re.findall(r"^\S+==\S+", text, flags=re.MULTILINE)
    assert pinned == ["ziglang==0.17.1", "cmake==4.5.2", "ninja==1.13.2"]
    assert len(set(re.findall(r"--hash=sha256:([0-9a-f]{64})", text))) == 2 * len(pinned)


# -- the options ---------------------------------------------------------------


def test_the_radio_is_off_by_default_and_gets_one_stick_at_most():
    assert MANIFEST["options"]["radio_enabled"] is False
    assert MANIFEST["schema"]["radio_enabled"] == "bool"
    # One device, chosen by the person: the container cannot open any other.
    assert MANIFEST["schema"]["radio_stick"] == "device(subsystem=usb)?"
    assert "radio_stick" not in MANIFEST["options"]
    for key in ("usb", "devices", "uart", "udev"):
        assert key not in MANIFEST, key
    assert {name for name in MANIFEST["schema"] if name.startswith("radio_")} == {
        "radio_decoders",
        "radio_enabled",
        "radio_machines",
        "radio_stick",
    }
