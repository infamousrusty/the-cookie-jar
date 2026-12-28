"""What the platform is for, from the first step to the last: the fourteen things that an
operator does (docs/sdr/TESTING.md), in the containers of the Compose files, over HTTPS, and
then a move to another machine.

The radios do not exist. What reads them does: librtlsdr under a stand-in for libusb, and
SoapyESPSDR with an ESP32-S31 that a program plays. The decoder is the real rtl_433 and the
broker the real Mosquitto. It needs what ``test_images.py`` needs, and root or ``sudo``
without a password, for the script that makes the certificate.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import wave

import aiohttp
import numpy as np
import pytest
import senders
from bench import run, until
from desk import Desk
from page import page
from playwright.async_api import async_playwright, expect
from s31board import S31
from test_browser import BROWSER, Person
from test_images import SDR, Running
from test_mqtt import PASSWORD, USER, Mosquitto, Reader
from test_recordings import Recorder
from test_sound import PLAN

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.controller.notices import NOTICES

pytestmark = pytest.mark.skipif(
    not os.environ.get("SDR_TEST_IMAGES"), reason="SDR_TEST_IMAGES is not set"
)

SITE = "radio.home.arpa"
#: The stick hears a station at 100.1 MHz that is always there, and a thermometer.
STATION_HZ, THERMOMETER_HZ = 100_100_000, 433_920_000
STEPS_PER_S = 20_000
RATE = 1_000_000


def sudo(*command):
    before = () if os.getuid() == 0 else ("sudo", "-n")
    done = subprocess.run([*before, *map(str, command)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


#: The address of this machine in the network of ``agent-net``, where the board is. The samples
#: come as packets, and Docker gives those of its own machine this sender. From RFC 5737, so
#: it is nobody's network.
BOARD, BOARDS = "198.51.100.1", "198.51.100.0/24"


def gateway():
    """The address of this machine that containers can reach, and no other machine."""
    shown = subprocess.run(
        [
            "docker",
            "network",
            "inspect",
            "bridge",
            "--format",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return shown.stdout.strip()


class Here(aiohttp.abc.AbstractResolver):
    """What the names of a home network would say."""

    async def resolve(self, host, port=0, family=socket.AF_INET):
        assert host == SITE
        return [
            {"hostname": host, "host": "127.0.0.1", "port": port}
            | {"family": family, "proto": 0, "flags": 0}
        ]

    async def close(self):
        pass


class Encrypted(Running):
    """The platform as its documents say how to set it up for other machines."""

    def __init__(self, folder, *overlays, **settings):
        super().__init__(folder, "compose.https.yaml", *overlays)
        network = {"ipam": {"config": [{"subnet": BOARDS, "gateway": BOARD}]}}
        (folder / "network.json").write_text(json.dumps({"networks": {"radios": network}}))
        self._command.append(f"--file={folder / 'network.json'}")
        # The script writes beside itself, and this is not the folder of a real platform.
        shutil.copytree(SDR / "host", folder / "sdr" / "host")
        self.tls = folder / "tls"
        script = folder / "sdr" / "host" / "certificate.sh"
        sudo("env", f"SDR_TLS_FOLDER={self.tls}", script, SITE)
        written = (folder / "sdr" / ".env").read_text().splitlines()
        self.settings |= dict(line.split("=", 1) for line in written)
        assert self.settings.pop("COMPOSE_FILE") == "compose.yaml:compose.https.yaml"
        self.https = self.settings["SDR_HTTPS_PORT"] = str(int(self.port) + 1)
        self.settings["SDR_HTTPS_ADDRESS"] = "127.0.0.1"
        self.settings |= settings
        self.address = f"https://{SITE}:{self.https}"
        # Nothing but the authority that the script has made.
        trust = ssl.create_default_context(cafile=self.tls / "authority" / "ca.pem")
        self.connector = aiohttp.TCPConnector(resolver=Here(), ssl=trust)

    async def __aexit__(self, *failed):
        await super().__aexit__(*failed)
        sudo("rm", "-r", self.tls)


async def accept(desk, *names):
    for name in names:
        desk.places["notice"] = name
        [version] = [notice.version for notice in NOTICES.values() if notice.name == name]
        assert (await desk.ask("notices.accept", {"version": version})).status == 200


async def found(p, admin, **wanted):
    """The radio of which this is so, once it is there."""

    async def there():
        radios = (await p.ask("devices.list", cookie=admin)).data["radios"]
        return next((r["device"] for r in radios if wanted.items() <= r["device"].items()), None)

    device = await until(there, 30)
    desk = Desk(p, admin, device["device_id"])
    assert (await desk.ask("devices.change", {"enabled": True})).status == 200
    return device, desk


async def in_a_browser(p, device_id):
    """Tasks 4, 5 and 6, as somebody does them who sits in front of the page."""
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch(
            executable_path=BROWSER,
            args=["--no-proxy-server", f"--host-resolver-rules=MAP {SITE} 127.0.0.1"],
        )
        # A browser asks its owner once whether to trust the authority. That it is the right
        # one is checked above, by everything else that calls here.
        context = await chromium.new_context(
            ignore_https_errors=True, viewport={"width": 1280, "height": 900}
        )
        person = Person(await context.new_page(), p.address)
        await person.open("alex", f"#/console/{device_id}")
        await person.button("Start").click()
        await expect(person.reading("Level in the channel")).to_contain_text("dBFS")
        # Where the page shows the station, in the spectrum and in the waterfall.
        await person.tuned_to("100.000")
        await person.click(await person.signal())
        await expect(person.field("Frequency (MHz)")).to_have_value(re.compile(r"100\.(09|10)"))
        shown = await person.page.locator(".live-spectrum").count()
        assert shown == 1
        assert person.complaints == []
        await chromium.close()


def test_the_fourteen_things_that_an_operator_does(tmp_path):
    async def check():
        at = gateway()
        broker = Mosquitto(tmp_path, at=at)
        broker.start()
        secrets = tmp_path / "mqtt"
        secrets.mkdir()
        (secrets / "password").write_text(PASSWORD)
        with S31(at=BOARD) as board:
            p = Encrypted(
                tmp_path / "one",
                "compose.mqtt.yaml",
                COMPOSE_PROFILES="network",
                SDR_AGENTS="agent,agent-net",
                SDR_NET_DRIVERS="soapy",
                SDR_SOAPY=board.entry,
                SDR_MQTT_HOST=at,
                SDR_MQTT_PORT=str(broker.port),
                SDR_MQTT_TLS="off",
                SDR_MQTT_USER=USER,
                SDR_MQTT_DIR=str(secrets),
            )
            reader = Reader(broker.port, at=at)
            try:
                async with p:
                    kept = await fourteen(p, board, reader)
            finally:
                reader.close()
                broker.stop()
        await moved(tmp_path / "two", *kept)

    run(check(), 600)


async def fourteen(p, board, reader):
    admin = await p.administrator()

    # 1. Connect a Nooelec NESDR SMArt v4.
    steps = np.abs(senders.thermometer(STEPS_PER_S)) > 0.5
    pause = np.zeros(STEPS_PER_S // 2, bool)
    carrier = "".join("1" if on else "0" for on in np.concatenate((steps, pause)))
    p.sockets.plug(
        "1-1.4",
        signals=f"{STATION_HZ} -40",
        keyed=f"{THERMOMETER_HZ} -30 {STEPS_PER_S}\n{carrier}",
    )
    [node] = p.sockets.folder.glob("dev/bus/usb/001/*")
    node.chmod(0o660)
    stick, desk = await found(p, admin, model="Nooelec NESDR SMArt v4")
    # 2. Discover and register ESP32 SDR nodes.
    esp, there = await found(p, admin, driver="soapy")

    # 4. Open a receiver in a browser. 5. Observe live spectrum and waterfall data.
    # 6. Tune frequencies and control receiver parameters.
    await in_a_browser(p, stick["device_id"])
    session = await desk.session()
    assert abs(session["configuration"]["centre_hz"] - STATION_HZ) < 1_300_000
    assert (await desk.take(take_over=True)).status == 200
    changed = await desk.change(centre_hz=100_000_000, gain=20.7)
    assert changed.status == 200, changed.data
    assert (await desk.session())["configuration"]["gain"] == 20.7

    # 7. Create bookmarks and band plans.
    bookmark = {"name": "Station", "frequency_hz": STATION_HZ, "mode": "am", "bandwidth_hz": 10_000}
    marked = await desk.ask("bookmarks.create", bookmark)
    assert marked.status == 200, marked.data
    plan = (await desk.ask("band_plans.create", PLAN)).data["plan_id"]
    assert (await desk.ask("settings.change", {"band_plan": plan})).status == 200

    # 13. Manage several receivers independently.
    await there.open(centre_hz=2_442_000_000, sample_rate_sps=4_000_000)
    async with page(p, admin) as both:
        await both.watch(stick["device_id"], 1, peaks=1)
        await both.watch(esp["device_id"], 2, peaks=1)
        for number, centre_hz in ((1, 100_000_000), (2, 2_442_000_000)):
            frame = await both.frame(
                number, lambda f, wanted=centre_hz: f.stamp.frequency_hz == wanted
            )
            assert not frame.stamp.flags & c.Flag.SIMULATED
    assert (await there.change(centre_hz=2_441_000_000)).status == 200
    assert (await desk.session())["configuration"]["centre_hz"] == 100_000_000
    assert board.state["frequency"] == 2_441_000_000

    # 3. View their capabilities. What a radio can do it says once it has been opened.
    of_stick, of_esp = [(await one.look())["capabilities"] for one in (desk, there)]
    assert "set_gain" in of_stick["operations"]
    assert of_esp["chip"] == "ESP32-S31"
    assert [mode["experimental"] for mode in of_esp["modes"]] == [True]

    # 12. Record permitted signal data.
    recorder = Recorder(p, desk)
    wanted = {"frequency_hz": STATION_HZ, "bandwidth_hz": 10_000, "mode": "am", "longest_s": 2}
    assert (await recorder.start(wanted)).code == "notice_needed"
    await accept(desk, "listening", "recording", "decoding")
    outside = {**wanted, "frequency_hz": 101_500_000}
    assert (await recorder.start(outside)).code == "not_for_everyone"
    recording_id = await recorder.begin(wanted)
    made = await recorder.until(recording_id, "complete", patience_s=20)
    status, _, data = await recorder.fetch(recording_id)
    assert (status, len(data)) == (200, made["size_bytes"])
    with wave.open(io.BytesIO(data)) as file:
        assert file.getnframes() == 2 * file.getframerate()

    # 8. Configure and run automatic scanners. 9. Detect signal activity.
    assert (await desk.ask("session.close")).status == 204
    assert (await desk.ask("lease.give")).status == 204
    profile = {
        **{"name": "Band", "mode": "activity"},
        "ranges": [{"low_hz": 99_500_000, "high_hz": 100_500_000}],
        "timing": {"resume": "time", "resume_after_s": 1},
    }
    profile_id = (await desk.ask("scan_profiles.create", profile)).data["profile_id"]
    order = {"profile_id": profile_id, "device_id": stick["device_id"], "sample_rate_sps": RATE}
    started = await desk.ask("scan_jobs.start", order)
    assert started.status == 200, started.data
    desk.places["job_id"] = started.data["job_id"]

    # 10. View signal history.
    async def heard():
        events = (await desk.ask("events.list")).data["events"]
        return [one for one in events if one["job_id"] == started.data["job_id"]]

    signal = (await until(heard, 30))[0]
    assert abs(signal["frequency_hz"] - STATION_HZ) < 2_000
    assert (await desk.ask("scan_jobs.control", {"action": "stop"})).status == 200

    # 11. Run compatible protocol decoders.
    decoder = {"kind": "rtl433", "name": "Garden", "device_id": stick["device_id"]}
    made = await desk.ask("decoders.create", {**decoder, "frequency_hz": THERMOMETER_HZ})
    assert made.status == 200, made.data

    async def understood():
        return (await desk.ask("decoder_results.list")).data["results"]

    result = (await until(understood, 40))[0]
    assert result["fields"]["temperature_c"] == pytest.approx(-4.2)

    # 14. Integrate events with external systems using documented APIs and MQTT.
    told = await until(lambda: reader.last("cookie-jar-sdr/readings"), 20)
    assert json.loads(told)["fields"]["temperature_c"] == pytest.approx(-4.2)
    [scan_told, *_] = reader.all("cookie-jar-sdr/signals")
    assert json.loads(scan_told)["job_id"] == started.data["job_id"]
    assert reader.last("cookie-jar-sdr/status") == b"online"
    token = await p.ask("tokens.create", {"name": "Program"}, cookie=admin)
    assert token.status == 200, token.data
    numbers = await p.raw(
        "GET", "/metrics", headers={"Authorization": f"Bearer {token.data['secret']}"}
    )
    assert "cookie_jar_sdr_radio_connected" in numbers.data

    # And every container says that it is well.
    for service in (await p.compose("ps", "--services")).split():
        state = (await p.inspect(service))["State"]
        assert (service, state["Health"]["Status"]) == (service, "healthy")
        assert (await p.inspect(service))["RestartCount"] == 0

    backup = await p.pipe("exec", "-T", "controller", "sdrctl", "backup", "-")
    assert backup.startswith(b"SQLite format 3\0")
    return backup, stick["device_id"], marked.data["bookmark_id"]


async def moved(folder, backup, device_id, bookmark_id):
    """The machine is gone. Another one takes its place, with nothing but the backup."""
    async with Encrypted(folder) as p:
        await p.compose("stop", "controller")
        put_back = ("run", "--rm", "-T", "controller", "sdrctl", "restore", "-")
        said = await p.pipe(*put_back, given=backup)
        assert b"restored" in said
        await p.up()
        admin = await p.sign_in("alex")
        marks = (await p.ask("bookmarks.list", cookie=admin)).data["bookmarks"]
        assert [one["bookmark_id"] for one in marks] == [bookmark_id]
        p.sockets.plug("1-1.2")
        [node] = p.sockets.folder.glob("dev/bus/usb/001/*")
        node.chmod(0o660)
        # The same stick at another machine, with the name and the settings that it had.
        device, _ = await found(p, admin, model="Nooelec NESDR SMArt v4", state="ready")
        # What was accepted has to be accepted again, and old keys open nothing.
        notices = (await p.ask("notices.list", cookie=admin)).data["notices"]
        assert not [one for one in notices if one.get("accepted")]
        assert device["device_id"] == device_id
