"""The sniffer's firmware for the ESP32-C6, C5 and H2, compiled for this computer.

What it prints and understands (``firmware/sniffer802154/main/sniffer.c``) has no chip in
it, so the adapter can be tried against the real thing and not against a stand-in. The
radio and the ports are in ``main.c`` and need a board.
"""

from __future__ import annotations

import importlib.util
import os
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from biscuit_bridge.adapters.sniffer802154 import Sniffer802154Adapter
from biscuit_bridge.ieee802154 import sender
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware" / "sniffer802154"
COMPILER = shutil.which("cc")

# The app's image, on whose interpreter these tests run too, has no compiler. ci.yml sets
# this, so that they cannot be left out there without anybody noticing.
if COMPILER is None and os.environ.get("BRIDGE_REQUIRE_CC") != "1":
    pytest.skip("no C compiler here", allow_module_level=True)

# A data frame from the short address 0x0001 to the coordinator of network 0x1A62.
FRAME = bytes.fromhex("6188 2a 621a 0000 0100".replace(" ", ""))
CTX = DecodeContext(
    rx_ts="2026-12-27T12:00:00.000Z",
    device_id=ids.new_device_id(),
    adapter="sniffer802154",
    transport="serial",
)


@pytest.fixture(scope="module")
def program(tmp_path_factory) -> Path:
    built = tmp_path_factory.mktemp("sniffer") / "sniffer"
    sources = [FIRMWARE / "host_test" / "host.c", FIRMWARE / "main" / "sniffer.c"]
    strict = ["-std=gnu17", "-Wall", "-Wextra", "-Werror", "-g"]
    # A read or a write outside of its place ends the program.
    strict += ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    command = [str(COMPILER), *strict, f"-I{FIRMWARE / 'main'}", *map(str, sources)]
    subprocess.run([*command, "-o", str(built)], check=True, timeout=60)
    return built


@pytest.fixture
def run(program):
    def _run(*steps: bytes | tuple[bytes, int]) -> tuple[list[str], list[str]]:
        """Bytes are typed, a pair is a frame and its signal. What is said, and done."""
        lines = [
            f"> {step.hex()}"
            if isinstance(step, bytes)
            else f"! {step[1]} 200 1234 {step[0].hex()}"
            for step in steps
        ]
        done = subprocess.run(
            [str(program)],
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.splitlines(), done.stderr.splitlines()

    return _run


def test_the_adapter_recognises_it(run) -> None:
    adapter = Sniffer802154Adapter()
    said, _ = run(adapter.identify_request())
    info = adapter.parse_identity(said)
    assert info is not None
    assert (info.firmware, info.version, info.board) == (
        "Cookie Jar 802.15.4 sniffer",
        "1.2.3",
        "esp32c6",
    )


def test_a_frame_becomes_an_observation(run) -> None:
    adapter = Sniffer802154Adapter()
    said, done = run(adapter.encode("ieee802154.scan", {"channel": "15"}), (FRAME + b"secret", -61))
    assert done == ["sleep", "channel 15", "receive"]
    seen = [event.payload for line in said for event in adapter.decode(line, CTX)]
    assert seen[-1]["id"] == "1A62/0001"
    assert (seen[-1]["rssi"], seen[-1]["channel"], seen[-1]["frequency_mhz"]) == (-61, 15, 2425)
    assert seen[-1]["detail"]["link_quality"] == 200


def test_what_a_frame_carries_does_not_reach_the_cable(run) -> None:
    said, _ = run(b"receive\n", (FRAME + b"secret", -61))
    assert said == [f"received: {FRAME.hex()}0000 power: -61 lqi: 200 time: 1234"]


def test_a_stop_ends_it(run) -> None:
    said, done = run(b"receive\r\n", Sniffer802154Adapter().encode_stop(), (FRAME, -61))
    assert said == []
    assert done == ["receive", "sleep"]


@pytest.mark.parametrize(
    "typed",
    [
        b"channel 10",
        b"channel 27",
        b"channel 111",
        b"channel +11",
        b"channel  11",
        b"channel ",
        b"transmit 00",
        b"receive now",
        b"receive\x00",
        b"Receive",
        b"receive" + b" " * 60,
        b"\xff" * 500,
    ],
)
def test_nothing_else_is_done(run, typed) -> None:
    said, done = run(typed + b"\n", b"channel\n")
    assert done == []
    assert said[0] in {"failed", "unknown command"}
    # A line that was too long does not swallow the next one.
    assert said[1:] == ["11"]


def test_it_cuts_every_frame_where_the_app_stops_reading(run) -> None:
    """Whatever the app can read from a frame, it can read from what is printed of it."""
    rng = random.Random(154)
    frames = [rng.randbytes(rng.randint(0, 125)) for _ in range(4000)]
    # Most random frames are of a kind that is not known. These are of one that is.
    for _ in range(4000):
        control = rng.randrange(4) | rng.randrange(256) << 4 & 0x3F8 | rng.randrange(3) << 12
        control |= rng.choice([0, 2, 3]) << 10 | rng.choice([0, 2, 3]) << 14
        frames.append(control.to_bytes(2, "little") + rng.randbytes(rng.randint(0, 30)))
    printed = 0
    for start in range(0, len(frames), 1000):
        part = frames[start : start + 1000]
        steps = [step for frame in part for step in ((frame, -50), b"channel\n")]
        said, _ = run(b"receive\n", *steps)
        lines = iter(said)
        for frame in part:
            line = next(lines)
            if line == "11":
                assert sender(frame) is None
                continue
            assert next(lines) == "11"
            header = bytes.fromhex(line.split()[1])[:-2]
            assert frame.startswith(header)
            assert sender(header) == sender(frame)
            assert sender(header[:-1]) is None
            printed += 1
    assert printed > 1000


def test_an_image_that_could_transmit_is_refused() -> None:
    spec = importlib.util.spec_from_file_location("check_image", FIRMWARE / "check_image.py")
    assert spec is not None
    assert spec.loader is not None
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    program = [("U", name) for name in check.ALLOWED]
    image = [("T", "esp_ieee802154_receive_done"), ("W", "esp_ieee802154_transmit_done")]
    assert check.faults(program, image) == []
    assert check.faults([*program, ("U", "esp_ieee802154_transmit")], image)
    assert check.faults(program[1:], image)
    assert check.faults(program, [*image, ("T", "ieee802154_transmit")])
    assert check.faults(program, [("W", "esp_ieee802154_receive_done")])
