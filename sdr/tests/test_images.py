"""The images and the Compose file, started, with a simulated stick under the real
libraries of the agent's image.

Needs Docker, the images (``docker compose -f sdr/compose.yaml build``) and
``SDR_TEST_IMAGES=1``. It starts a platform of its own beside one that may be running.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from bench import PASSWORD, Answered, Platform, run, until
from desk import Desk
from page import page
from rigs import free_port
from sticks import NAME, Sockets

from cookie_jar_sdr.api.console import OWN, SHARED
from cookie_jar_sdr.contracts import Flag
from cookie_jar_sdr.interface.stream import RadioStatus
from cookie_jar_sdr.kinds import KINDS

SDR = Path(__file__).resolve().parents[1]
TAG = os.environ.get("SDR_VERSION", "local")  # as in compose.yaml
LIBRARY = "/opt/sdr/lib/libusb-1.0.so.0.6.0"

pytestmark = pytest.mark.skipif(
    not os.environ.get("SDR_TEST_IMAGES"), reason="SDR_TEST_IMAGES is not set"
)


class Running(Platform):
    """The platform in its containers, seen from the machine that they are on."""

    def __init__(self, folder: Path, *overlays: str) -> None:
        self.port = free_port()
        self.address = f"http://localhost:{self.port}"
        self.connector: aiohttp.BaseConnector | None = None
        #: As in sdr/.env. The group is what sdr/host/install.sh would write.
        self.settings = {"SDR_PORT": str(self.port), "SDR_USB_GROUP": str(os.getgid())}
        self.settings["SDR_PULL"] = "never"  # the images that are tested are there
        self.sockets = Sockets(folder / "usb")
        self.in_house = False
        self._http = None
        extra = folder / "extra.json"
        extra.write_text(
            json.dumps(
                {
                    "services": {
                        "agent": {
                            "environment": {
                                "STAND_IN": "/stand-in",
                                "SDR_SYSFS_DIR": "/stand-in/sys",
                            },
                            "volumes": [
                                f"{self.sockets.library}:{LIBRARY}:ro",
                                f"{self.sockets.folder}:/stand-in",
                            ],
                        }
                    }
                }
            )
        )
        self._command = [
            *("docker", "compose", "--project-name", f"cookie-jar-sdr-test-{self.port}"),
            *(f"--file={SDR / name}" for name in ("compose.yaml", *overlays)),
            f"--file={extra}",
        ]

    async def compose(self, *arguments: str, given: str | None = None) -> str:
        return (await self.pipe(*arguments, given=(given or "").encode())).decode()

    async def pipe(self, *arguments: str, given: bytes = b"") -> bytes:
        def call() -> bytes:
            done = subprocess.run(
                [*self._command, *arguments],
                env={**os.environ, **self.settings},
                input=given,
                capture_output=True,
                timeout=100,
            )
            assert done.returncode == 0, done.stderr[-3000:].decode()
            return done.stdout

        return await asyncio.to_thread(call)

    async def __aenter__(self) -> Running:
        self._http = aiohttp.ClientSession(
            connector=self.connector, cookie_jar=aiohttp.DummyCookieJar()
        )
        try:
            await self.up()
        except BaseException as failed:
            await self.__aexit__(type(failed))
            raise
        return self

    async def __aexit__(self, failed: object, *_: object) -> None:
        if failed:
            print(await self.compose("logs", "--no-color", "--tail", "40"))
        await self.compose("down", "--volumes", "--timeout", "5")
        await self._http.close()

    async def raw(self, method: str, path: str, **options: Any) -> Answered:
        # Not faster than the api lets one address ask.
        await asyncio.sleep(0.2)
        return await super().raw(method, path, **options)

    async def up(self, *options: str) -> None:
        await self.compose("up", "--detach", "--no-build", "--pull", "never", "--wait", *options)

    async def inspect(self, service: str) -> dict:
        container = (await self.compose("ps", "--all", "--quiet", service)).strip()
        said = await asyncio.to_thread(
            subprocess.run, ["docker", "inspect", container], capture_output=True, check=True
        )
        return json.loads(said.stdout)[0]

    async def administrator(self, name: str = "alex", password: str = PASSWORD) -> str:
        await self.compose(
            *("exec", "-T", "controller", "sdrctl", "administrator", name), given=f"{password}\n"
        )
        return await self.sign_in(name, password)


def test_the_whole_platform_in_its_containers(tmp_path):
    async def check():
        async with Running(tmp_path) as p:
            # Any other name for this machine is not answered.
            with pytest.raises(aiohttp.ServerDisconnectedError):
                await p.raw("GET", "/health", headers={"Host": f"sdr.example:{p.port}"})
            # The console, whole and with its rules for the browser.
            for name in (*OWN, *SHARED):
                path = "/" if name == "index.html" else f"/assets/{name}"
                got = await p.http.get(p.address + path)
                assert got.status == 200, name
                assert "script-src 'self'" in got.headers["Content-Security-Policy"]
            admin = await p.administrator()

            # Both drivers with their libraries work in the image, and see the stick.
            async def ready():
                listed = (await p.ask("drivers.list", cookie=admin)).data["drivers"]
                return {d["name"]: d["nodes"][0].get("problem") for d in listed if d["nodes"]} == {
                    "rtlsdr": None,
                    "soapy": None,
                }

            assert await until(ready)
            p.sockets.plug("1-1.4")
            # As the kernel makes it. The rule for the host adds the group's right.
            (node,) = p.sockets.folder.glob("dev/bus/usb/001/*")
            node.chmod(0o644)

            async def found():
                radios = (await p.ask("devices.list", cookie=admin)).data["radios"]
                # Each driver finds it by itself.
                complete = radios and len(radios[0]["device"]["drivers"]) == 2
                return radios[0]["device"] if complete else None

            device = await until(found)
            assert (device["model"], device["driver"]) == (f"Nooelec {NAME}", "rtlsdr")
            desk = Desk(p, admin, device["device_id"])
            assert (await desk.ask("devices.change", {"enabled": True})).status == 200
            assert (await desk.take()).status == 200
            settings = {"centre_hz": 100_000_000, "sample_rate_sps": 2_400_000}
            assert (await desk.ask("session.open", settings)).code == "no_permission"
            node.chmod(0o660)
            opened = await desk.ask("session.open", settings)
            assert (opened.status, opened.data["state"]) == (200, "running")

            async def heard():
                return (await desk.session())["samples"] > 2_400_000

            await until(heard)
            seen = await desk.look()
            assert (seen["status"]["locked"], seen["session"]["missing_samples"]) == (True, 0)

            # Its spectrum comes through all of them, the web server included.
            async with page(p, admin) as one:
                await one.watch(device["device_id"], size=65_536, peaks=5)
                frame = await one.frame()
                assert (len(frame.levels), frame.span_hz) == (65_536, 2_400_000)
                assert not frame.stamp.flags & Flag.SIMULATED
                now = await one.told(RadioStatus, lambda m: m.status.level_dbfs is not None)
                assert 0 < now.status.load < 1

            # The scanner, which has no network and no rights, moves the stick until a person
            # wants it.
            await desk.ask("lease.give")
            band = {"low_hz": 100_000_000, "high_hz": 104_000_000}
            profile = {"name": "Band", "mode": "activity", "ranges": [band]}
            profile["timing"] = {"resume": "time", "resume_after_s": 0}
            made = await desk.ask("scan_profiles.create", profile)
            wanted = {"profile_id": made.data["profile_id"], "device_id": device["device_id"]}
            begun = await desk.ask("scan_jobs.start", {**wanted, "sample_rate_sps": 2_400_000})
            desk.places["job_id"] = begun.data["job_id"]

            async def rounds():
                job = (await desk.ask("scan_jobs.read")).data
                return job if job["rounds"] > 2 else None

            job = await until(rounds, 20)
            assert job["windows"] == 3
            assert 0 < job["heard_share"] < 0.5
            assert (await desk.take()).status == 200
            assert (await desk.ask("session.open", settings)).status == 200

            async def waits():
                return (await desk.ask("scan_jobs.read")).data["reason"] == "taken_by_person"

            await until(waits)
            assert (await desk.ask("scan_jobs.control", {"action": "stop"})).status == 200
            await desk.ask("session.close")
            await desk.ask("lease.give")

            # Every decoder of the image gets samples and takes them, one after the other.
            desk.places["notice"] = "decoding"
            assert (await desk.ask("notices.accept", {"version": 1})).status == 200
            for name, kind in KINDS.items():
                if kind.published.locked:
                    continue
                wanted = {"kind": name, "name": name, "device_id": device["device_id"]}
                wanted["frequency_hz"] = kind.published.places[0].frequency_hz
                made = await desk.ask("decoders.create", wanted)
                assert made.status == 200, made.data
                desk.places["decoder_id"] = made.data["decoder_id"]

                async def works():
                    (one,) = (await desk.ask("decoders.list")).data["decoders"]
                    assert (one["restarts"], one["error"]) == (0, None), one
                    return one if one["state"] == "running" else None

                seen = await until(works, 20)
                # From the list that the image was built from.
                assert seen["program_version"], name
                # It takes them for a while, and nobody takes noise for a message.
                await asyncio.sleep(3)
                assert await works(), name
                assert (await desk.ask("decoder_results.list")).data["results"] == []
                assert (await desk.ask("decoders.remove")).status == 204
            assert (await desk.take()).status == 200
            assert (await desk.ask("session.open", settings)).status == 200

            # The agent starts again. The console says so, and the radio can be opened.
            before = (await p.inspect("agent"))["State"]["StartedAt"]
            await p.compose("restart", "--timeout", "10", "agent")
            assert (await p.inspect("agent"))["State"]["StartedAt"] != before
            await desk.until("failed", "interrupted", patience_s=20)
            assert (await desk.ask("session.open", settings)).status == 200

            # New containers keep accounts and settings.
            await p.up("--force-recreate")
            desk = desk.of(await p.sign_in("alex"))
            await until(found)
            assert (await desk.open())["state"] == "running"
            async with page(p, desk.cookie) as one:
                await one.watch(device["device_id"])
                await one.frame()

            # The report about a radio, as the documents say how to get it.
            assert (await desk.ask("session.close")).status == 204
            report = await p.compose(
                *("exec", "-T", "agent", "sdrctl", "probe"),
                *("--minutes", "0.05", "--keep-plugged-in", "--rate", "1000000"),
            )
            assert "R820T" in report
            assert "\n| 20" in report

            # A stopped service ends by itself, and does not have to be killed.
            await p.compose("stop", "--timeout", "10")
            for service in ("controller", "api", "scanner", "dsp", "agent", "decoder-ais", "web"):
                assert (await p.inspect(service))["State"]["ExitCode"] == 0, service

    # Several dozen containers begin and end in this one, which takes a small machine a while.
    run(check(), 300)


def test_the_real_libusb_begins_without_any_rights():
    """The other test puts a stand-in into its place."""
    program = (
        "import ctypes, os\n"
        "from cookie_jar_sdr.drivers import load\n"
        "assert load('rtlsdr', os.environ).find() is not None\n"
        "usb = ctypes.CDLL('libusb-1.0.so.0')\n"
        "context, devices = ctypes.c_void_p(), ctypes.c_void_p()\n"
        "usb.libusb_get_device_list.restype = ctypes.c_ssize_t\n"
        "print(usb.libusb_init(ctypes.byref(context)),"
        " usb.libusb_get_device_list(context, ctypes.byref(devices)) >= 0)\n"
    )
    done = subprocess.run(
        [
            *("docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL"),
            *("--security-opt", "no-new-privileges:true", f"cookie-jar-sdr-agent:{TAG}"),
            *("python", "-c", program),
        ],
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert (done.stdout, done.returncode) == ("0 True\n", 0), done.stderr


def test_the_image_for_a_broker_has_all_that_it_needs():
    """It wants to know which broker, so everything that it imports is there."""
    done = subprocess.run(
        [
            *("docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL"),
            *("--security-opt", "no-new-privileges:true", f"cookie-jar-sdr-mqtt:{TAG}"),
        ],
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == 2, done.stderr
    assert done.stderr.startswith("mqtt: SDR_MQTT_HOST")


def _files_of(image: str) -> tarfile.TarFile:
    """What is in an image, also where nothing in it could tell."""
    made = subprocess.run(
        ["docker", "create", "--network", "none", f"{image}:{TAG}"],
        capture_output=True,
        check=True,
        text=True,
    ).stdout.strip()
    try:
        files = subprocess.run(["docker", "export", made], capture_output=True, check=True).stdout
    finally:
        subprocess.run(["docker", "rm", made], capture_output=True, check=True)
    return tarfile.open(fileobj=io.BytesIO(files))


def _text(files: tarfile.TarFile, name: str) -> str:
    member = files.extractfile(name)
    assert member is not None
    return member.read().decode()


@pytest.mark.parametrize("name", ["", "-agent", "-decoders", "-mqtt"])
def test_an_image_says_where_the_sources_of_debian_are(name):
    with _files_of(f"cookie-jar-sdr{name}") as files:
        rows = _text(files, "opt/sdr/share/sources/debian.txt").splitlines()
        assert len(rows) > 50
        assert any("glibc" in row for row in rows)
        if name in ("-agent", "-decoders"):
            # What is under the GPL there goes along as it is.
            archives = [n for n in files.getnames() if n.startswith("opt/sdr/share/sources/")]
            assert [n for n in archives if n.endswith((".tar.gz", ".tar.xz", ".tgz"))]


def test_the_web_server_is_alone_in_its_image():
    with _files_of("cookie-jar-sdr-web") as files:
        # Docker itself puts empty files there, where it mounts others.
        programs = [m.name for m in files if m.isfile() and m.mode & 0o111 and m.size]
        assert programs == ["usr/bin/caddy"]
        rows = _text(files, "opt/sdr/share/sources/go.txt").splitlines()
        assert rows[0].startswith("https://go.dev/dl/go1.")
        assert any("/github.com/caddyserver/caddy/v2/@v/v2." in row for row in rows)
        assert all(re.fullmatch(r"https://[!-~]+\.zip h1:[\w+/=]{44}", row) for row in rows[1:])
        texts = {n.split("/")[4] for n in files.getnames() if n.count("/") == 5}
        assert len(texts) == len(rows) - 1
