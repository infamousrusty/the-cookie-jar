"""The firmware that only listens (``firmware/listener``), its parts without a chip.

They are compiled for this computer and tried against the receiver's own reader of device
lines, and the reading of 802.15.4 frames against the bridge's. Radios, ports and network
need a board.
"""

from __future__ import annotations

import importlib.util
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from biscuit_bridge.adapters.listener import ListenerAdapter
from biscuit_bridge.ieee802154 import sender
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext

ROOT = Path(__file__).resolve().parents[2]
FIRMWARE = ROOT / "firmware" / "listener"
COMPILER = shutil.which("cc")

if COMPILER is None and os.environ.get("BRIDGE_REQUIRE_CC") != "1":
    pytest.skip("no C compiler here", allow_module_level=True)


def _by_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Standard library only, so it can be read without the receiver being installed.
lines = _by_path("listener_test_lines", ROOT / "receiver" / "wardrive_receiver" / "lines.py")

ADDRESS = "021122334455"
OTHER = "021122334456"
CERTIFICATE = f"-----BEGIN CERTIFICATE-----\n{'QUJD' * 16}\n-----END CERTIFICATE-----\n"
TOKEN = "made-up-token-for-this-test-0123456789"


@pytest.fixture(scope="module")
def program(tmp_path_factory) -> Path:
    built = tmp_path_factory.mktemp("listener") / "listener"
    parts = ["heard", "line", "seen", "waiting", "live", "answer", "gps", "console"]
    sources = [FIRMWARE / "host_test" / "host.c"]
    sources += [FIRMWARE / "main" / f"{part}.c" for part in parts]
    strict = ["-std=gnu17", "-Wall", "-Wextra", "-Werror", "-g"]
    # A read or a write outside of its place ends the program.
    strict += ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    command = [str(COMPILER), *strict, f"-I{FIRMWARE / 'main'}", *map(str, sources), "-lm"]
    subprocess.run([*command, "-o", str(built)], check=True, timeout=120)
    return built


@pytest.fixture
def run(program):
    def _run(*steps: str, arguments: tuple[str, ...] = ()) -> list[str]:
        done = subprocess.run(
            [str(program), *arguments],
            input="\n".join(steps) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={"ASAN_OPTIONS": "detect_leaks=0"},
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.splitlines()

    return _run


def _hex(text: str) -> str:
    return text.encode().hex()


def _nmea(body: str) -> str:
    total = 0
    for char in body:
        total ^= ord(char)
    return _hex(f"${body}*{total:02X}\r\n")


PLACE = "GPGGA,120000.00,5130.0000,N,00007.5000,W,1,08,1.2,50.0,M,47.0,M,,"
TIME = "GNRMC,120000.00,A,5130.0000,N,00007.5000,W,0.0,,290726,,,A"


# -- lines --------------------------------------------------------------------


def test_the_first_line_is_a_right_one(run) -> None:
    (said,) = run("hello")
    first = lines.load(said)
    # How far it has counted, for a receiver that has a clock.
    assert first.pop("ms") == 1500
    assert lines.hello(first) == {
        "schema": "cookiejar.lines",
        "v": 1,
        "t": "hello",
        "fw": "cookiejar-listener",
        "ver": "1.2.3",
        "board": "esp32c6",
        "session": "0123456789abcdef01234567",
    }


def test_a_network(run) -> None:
    name = '"}\nCafé'
    (said,) = run(f"wifi 1500 -61 36 {ADDRESS} {_hex(name)} WPA2")
    assert lines.heard(lines.load(said)) == {
        "t": "wifi",
        "ms": 1500,
        "mac": "02:11:22:33:44:55",
        "rssi": -61,
        "ch": 36,
        "ssid_hex": name.encode().hex().upper(),
        "auth": "WPA2",
    }


def test_a_hidden_network_has_no_name(run) -> None:
    (said,) = run(f"wifi 1500 127 6 {ADDRESS} - OPEN")
    assert lines.heard(lines.load(said)) == {
        "t": "wifi",
        "ms": 1500,
        "mac": "02:11:22:33:44:55",
        "ch": 6,
        "auth": "OPEN",
    }


def test_a_bluetooth_device(run) -> None:
    parts = [
        "020106",  # flags, which nobody asked for
        "05030f180a18",  # two services
        "0408" + _hex("Lam"),
        "0509" + _hex("Lamp"),
        "0b16" + "9ffe" + "0011223344556677",  # what a service says: only which one
        "05ff4c000215",
        "1107" + "9ecadc240ee5a9e093f3a3b50100406e",
    ]
    (said,) = run(f"ble 7 -70 {ADDRESS} {''.join(parts)}")
    assert lines.heard(lines.load(said)) == {
        "t": "ble",
        "ms": 7,
        "mac": "02:11:22:33:44:55",
        "rssi": -70,
        "name_hex": b"Lamp".hex().upper(),
        "addr_type": "random",
        "company": 0x4C,
        "uuids": "180F,180A,FE9F,6E400001-B5A3-F393-E0A9-E50E24DCCA9E",
        "data_hex": "0215",
    }


def test_a_short_service_is_not_taken_for_a_piece_of_a_long_one(run) -> None:
    (said,) = run(f"ble 7 -70 {ADDRESS} 11079ecadc240ee5a9e093f3a3b50100406e0303a3b5")
    assert lines.load(said)["uuids"] == "6E400001-B5A3-F393-E0A9-E50E24DCCA9E,B5A3"


def test_any_advertisement_gives_a_line_that_is_taken(run) -> None:
    rng = random.Random(1)
    steps = []
    for number in range(3000):
        data = bytearray()
        while len(data) < rng.randrange(0, 250):
            size = rng.randrange(1, 60)
            data += bytes([size, rng.choice([2, 3, 5, 6, 7, 8, 9, 0x16, 0x20, 0x21, 0xFF, 0x2A])])
            data += rng.randbytes(size - 1)
        sent = bytes(data[: rng.randrange(0, 251)]) or b"\x00"
        steps.append(f"ble {number} -70 02{number:010x} {sent.hex()}")
    for said in run(*steps):
        assert lines.heard(lines.load(said))["t"] == "ble"


def test_frames_have_the_senders_that_the_app_reads(run) -> None:
    rng = random.Random(2)
    frames = []
    for _ in range(6000):
        control = rng.getrandbits(16) & ~0x4 if rng.random() < 0.9 else rng.getrandbits(16)
        rest = rng.randbytes(rng.randrange(0, 40))
        if rng.random() < 0.2:
            rest = rest.replace(rest[4:8], rng.choice([b"\xff", b"\x00"]) * 4)
        frames.append((control.to_bytes(2, "little") + rest)[: rng.randrange(1, 60)])
    said = run(*(f"frame {60_000 * n} -40 15 {frame.hex()}" for n, frame in enumerate(frames)))
    named = 0
    for frame, line in zip(frames, said, strict=True):
        who = sender(frame)
        if who is None:
            assert line == "nobody", frame.hex()
            continue
        named += 1
        heard = lines.heard(lines.load(line))
        assert heard.get("mac", heard.get("id")) == who.id, frame.hex()
        assert heard.get("net") == who.pan_id, frame.hex()
        assert heard["encrypted"] is who.secured
        assert lines.load(line)["frame"] == who.frame_type
        assert heard["ch"] == 15
    assert named > 500


def test_the_app_reads_the_same_lines_from_a_cable(run) -> None:
    said = run(
        "hello",
        f"gps 0 {_nmea(PLACE)}",
        f"wifi 1 -61 36 {ADDRESS} {_hex('Cafe')} WPA2/WPA3",
        f"ble 2 -70 {ADDRESS} 0509{_hex('Lamp')}03ff4c00",
        "frame 3 -80 15 61882a621a00000100",
        "frame 4 -80 15 41c807621a000001000000004b1200aabbcc",
    )
    adapter = ListenerAdapter()
    info = adapter.parse_identity(said[:1])
    assert info is not None
    assert (info.version, info.board) == ("1.2.3", "esp32c6")
    adapter.encode("radio.scan.all", {})
    ctx = DecodeContext("2026-12-29T12:00:00.000Z", ids.new_device_id(), "listener", "serial")
    heard = [event.payload for line in said[1:] for event in adapter.decode(line, ctx)]
    assert [(one["kind"], one["id"], one["ssid"] or one["name"], one["lat"]) for one in heard] == [
        ("wifi_ap", "02:11:22:33:44:55", "Cafe", 51.5),
        ("ble", "02:11:22:33:44:55", "Lamp", 51.5),
        ("ieee802154", "1A62/0001", None, 51.5),
        ("ieee802154", "00:12:4B:00:00:00:00:01", None, 51.5),
    ]


# -- what was told already ----------------------------------------------------


def test_a_device_is_told_again_when_something_is_new(run) -> None:
    def wifi(ms: int, rssi: int = -70, name: str = "-") -> str:
        return f"wifi {ms} {rssi} 6 {ADDRESS} {name} WPA2"

    said = run(
        wifi(0),
        wifi(1000),
        wifi(2000, -61),
        wifi(3000, -60),  # 10 dB more than what was told
        wifi(4000, -60, _hex("Cafe")),
        wifi(5000, -60),  # says no name, which is not another name
        wifi(6000, -60, _hex("Cafe")),
        wifi(23_999, -90),
        wifi(24_000, -90),
    )
    told = [None if line == "nothing" else json.loads(line).get("n", 1) for line in said]
    assert told == [1, None, None, 3, 1, None, None, None, 4]


def test_the_device_that_was_silent_longest_makes_room(run) -> None:
    steps = [f"wifi {n} -70 6 02{n:010x} - WPA2" for n in range(640)]
    steps += ["wifi 700 -70 6 03aaaaaaaaaa - WPA2"]  # in the place of the first
    steps += ["wifi 701 -70 6 020000000001 - WPA2", "wifi 702 -70 6 020000000000 - WPA2"]
    assert [line == "nothing" for line in run(*steps)[-3:]] == [False, True, False]


def test_a_board_that_moved_tells_again(run) -> None:
    there = PLACE.replace("5130.0000", "5130.0200")  # 37 metres north
    near = PLACE.replace("5130.0000", "5130.0050")
    heard = f"wifi {{}} -70 6 {ADDRESS} - WPA2"
    said = run(
        heard.format(0),
        f"gps 100 {_nmea(PLACE)}",
        heard.format(200),
        f"gps 1000 {_nmea(near)}",
        heard.format(1100),
        f"gps 2000 {_nmea(there)}",
        heard.format(2100),
    )
    assert [line == "nothing" for line in said] == [False, False, True, False]


# -- GPS ----------------------------------------------------------------------


def test_place_and_time(run) -> None:
    heard = "wifi {} -70 6 {} - WPA2"
    said = run(
        f"gps 5000 {_nmea(PLACE)}{_nmea(TIME)}",
        heard.format(6000, ADDRESS),
        heard.format(10_001, OTHER),  # the place is too old, the time is not
        "hello",
    )
    first, second = (lines.heard(lines.load(line)) for line in said[:2])
    noon = 1_785_326_400_000  # 29 July 2026
    assert first["ts"] == noon + 1000
    assert "ms" not in first
    assert (first["lat"], first["lon"], first["acc"]) == (51.5, -0.125, 6.0)
    assert second["ts"] == noon + 5001
    assert "lat" not in second
    assert lines.hello(lines.load(said[2]))["ts"] == noon - 5000


@pytest.mark.parametrize(
    "said",
    [
        PLACE.replace(",1,08", ",0,00"),  # has no place yet
        PLACE.replace(",1.2,", ",,"),  # does not say how good it is
        PLACE.replace(",1.2,", ",99.9,"),
        PLACE.replace("5130.0000,N", "9130.0000,N"),
        PLACE.replace("5130.0000,N", "5160.0000,N"),
        PLACE.replace("5130.0000,N", "nan,N"),
        PLACE.replace(",N,", ",Q,"),
        PLACE.replace("GPGGA", "PGGA"),
        TIME.replace(",A,5130", ",V,5130"),
        TIME.replace("290726", "290780").replace("GNRMC", "GNRMX"),
        TIME.replace("290726", "060180"),
        TIME.replace("290726", "290799").replace("120000.00", "1200"),
        TIME.replace("290726", "291326"),
        TIME.replace("120000.00", "250000.00"),
    ],
)
def test_what_a_gps_receiver_does_not_know_is_not_told(run, said) -> None:
    (line,) = run(f"gps 0 {_nmea(said)}", f"wifi 1 -70 6 {ADDRESS} - WPA2")
    assert set(json.loads(line)) == {"t", "ms", "mac", "rssi", "ch", "auth"}


def test_a_gps_line_with_a_wrong_sum_is_not_read(run) -> None:
    wrong = _hex(f"${PLACE}*00\r\n")
    (line,) = run(f"gps 0 {wrong}", f"wifi 1 -70 6 {ADDRESS} - WPA2")
    assert "lat" not in json.loads(line)


def test_noise_at_the_gps_pin(run) -> None:
    rng = random.Random(3)
    alphabet = b"$GPGGA,RMC0123456789.,,NSEW*\r\n\x00\xff"
    steps = [f"gps 0 {bytes(rng.choices(alphabet, k=400)).hex()}" for _ in range(200)]
    steps += [
        f"gps 0 {_nmea(''.join(rng.choices('GPGGA,,RMC,0159.NW', k=60)))}" for _ in range(500)
    ]
    said = run(*steps, f"gps 0 {_nmea(PLACE)}", f"wifi 1 -70 6 {ADDRESS} - WPA2")
    assert json.loads(said[-1])["lat"] == 51.5


# -- the live link ------------------------------------------------------------


def _answer(**said) -> str:
    return f"answer {_hex(json.dumps(said))}"


WELCOME = _answer(t="welcome", next=1, max_lines=500, max_bytes=262144)
HEARD = f"wifi 0 -70 6 {ADDRESS} - WPA2"


def test_batches_are_sent_until_they_are_confirmed(run) -> None:
    said = run(
        HEARD,
        f"wifi 0 -70 6 {OTHER} - WPA2",
        "opened",
        WELCOME,
        "batch",
        "opened",
        WELCOME,
        "batch",
        _answer(t="stored", n=1, lines=2),
        "batch",
    )
    assert said[2] == "send number=1 after=0 confirmed=0 lost=0"
    batch = json.loads(said[3])
    assert batch["t"] == "lines"
    assert batch["n"] == 1
    assert [line["mac"][-2:] for line in batch["lines"]] == ["55", "56"]
    assert said[5] == said[3]
    assert said[6] == "send number=2 after=0 confirmed=2 lost=0"
    assert said[7] == ""


def test_a_batch_whose_answer_was_lost_is_not_sent_again(run) -> None:
    said = run(HEARD, "opened", WELCOME, "batch", "opened", _answer(t="welcome", next=2), "batch")
    assert said[-2:] == ["send number=2 after=0 confirmed=1 lost=0", ""]


def test_a_receiver_that_knows_nothing_of_this_session_gets_the_same_lines(run) -> None:
    # It was restarted, and begins to count again.
    said = run(HEARD, "opened", _answer(t="welcome", next=7), "batch", "opened", WELCOME, "batch")
    before, after = json.loads(said[2]), json.loads(said[4])
    assert (before["n"], after["n"]) == (7, 1)
    assert before["lines"] == after["lines"]


@pytest.mark.parametrize(
    ("answer", "does"),
    [
        (_answer(t="refused", code="rate_limited", after=5), "later number=1 after=5 confirmed=0"),
        (_answer(t="refused", code="busy", after=10**9), "later number=1 after=3600 confirmed=0"),
        (_answer(t="refused", code="busy", after=0), "later number=1 after=1 confirmed=0"),
        (_answer(t="refused", code="not_the_next_batch", next=4), "send number=4 after=0"),
        (_answer(t="refused", code="not_the_next_batch", next=1), "reconnect number=1 after=0"),
        (_answer(t="refused", code="invalid_batch"), "reconnect number=1 after=0"),
        (_answer(t="stored", n=2), "reconnect number=1 after=0 confirmed=0"),
        (_answer(t="stored", n="1"), "reconnect number=1 after=0 confirmed=0"),
        (_answer(inside={"t": "stored", "n": 1}), "reconnect number=1 after=0 confirmed=0"),
        (f"answer {_hex('{')}", "reconnect"),
        (f"answer {_hex('[1]')}", "reconnect"),
    ],
)
def test_other_answers(run, answer, does) -> None:
    said = run(HEARD, "opened", WELCOME, "batch", answer)
    assert said[-1].startswith(does)


def test_a_batch_that_is_refused_for_good_is_given_up(run) -> None:
    said = run(HEARD, "opened", WELCOME, "batch", _answer(t="refused", code="invalid"), "batch")
    assert said[-2:] == ["reconnect number=1 after=0 confirmed=0 lost=1", ""]


def test_a_refusal_before_the_welcome(run) -> None:
    said = run(HEARD, "opened", _answer(t="refused", code="unsupported_lines_version"), "opened")
    assert said[-1].startswith("refused ")


def test_when_nobody_takes_them_the_oldest_lines_go(run) -> None:
    steps = [f"wifi {n} -70 6 02{n:010x} - WPA2" for n in range(500)]
    said = run(*steps, "opened", WELCOME, "batch", arguments=("4096",))
    batch = json.loads(said[-1])
    kept = [line["ms"] for line in batch["lines"]]
    assert kept == list(range(500 - len(kept), 500))
    assert said[-2].endswith(f"lost={500 - len(kept)}")
    assert 30 < len(kept) < 60


def test_a_batch_fits_into_its_room_whatever_the_lines_are(run) -> None:
    name, data = "41" * 60, "ff" * 63
    service = "11079ecadc240ee5a9e093f3a3b50100406e"
    heard = [f"ble {n} -70 02{n:010x} 3d09{name}42ff4c00{data}{service}" for n in range(60)]
    steps = [*heard, "opened", WELCOME]
    for number in range(1, 8):
        steps += ["batch", _answer(t="stored", n=number)]
    said = run(*steps)
    batches = [json.loads(line) for line in said if line.startswith('{"t":"lines"')]
    assert [line["ms"] for batch in batches for line in batch["lines"]] == list(range(60))
    assert len(batches) > 1


def test_any_answer_is_survived(run) -> None:
    rng = random.Random(4)
    right = [
        '{"t":"stored","n":1}',
        '{"t":"refused","code":"x","after":3}',
        '{"t":"welcome","next":2}',
    ]
    steps = [HEARD, "opened"]
    for _ in range(3000):
        text = list(rng.choice(right))
        for _ in range(rng.randrange(1, 5)):
            text[rng.randrange(len(text))] = rng.choice('{}[]",:\\tn19 \x00')
        cut = "".join(text)[: rng.randrange(1, 40)]
        steps += ["batch", f"answer {_hex(cut)}"]
    run(*steps)


# -- the serial port ----------------------------------------------------------


def _type(*commands: str) -> str:
    return f"type {_hex(''.join(f'{command}{chr(13)}{chr(10)}' for command in commands))}"


def test_commands(run) -> None:
    typed = ("version", "", "status", "lines on", "lines off", "restart", "forget everything")
    assert run(_type(*typed)) == [
        "version",
        "status",
        "lines on",
        "lines off",
        "restart",
        "forget",
        ".",
    ]


def test_settings_are_kept_and_secrets_not_shown(run) -> None:
    said = run(
        _type(
            "set wifi-name My network",
            "set wifi-password twelve letters",
            "set receiver https://192.0.2.1:8443",
            f"set token {TOKEN}",
            "set country GB",
            "set hear ble,802154",
            "set gps 4 38400",
            "set certificate",
            *CERTIFICATE.splitlines(),
            "show",
        )
    )
    assert said == [
        *["save"] * 7,
        'paste the certificate now, or "none"',
        "save",
        "wifi-name My network",
        "wifi-password (set)",
        "receiver https://192.0.2.1:8443",
        "token (set)",
        "certificate (set)",
        "country GB",
        "hear ble 802154",
        "gps 4 38400",
        ".",
    ]


def test_what_a_new_board_has(run) -> None:
    assert run(_type("show")) == [
        "wifi-name (none)",
        "wifi-password (none)",
        "receiver (none)",
        "token (none)",
        "certificate (none, a public one is expected)",
        "country 01",
        "hear wifi ble 802154",
        "gps off",
        ".",
    ]


@pytest.mark.parametrize(
    "wrong",
    [
        "set wifi-name",
        f"set wifi-name {'x' * 33}",
        "set wifi-name \x1b[2J",
        "set wifi-password short",
        f"set wifi-password {'x' * 64}",
        "set receiver http://192.0.2.1:8443",
        "set receiver https://192.0.2.1",
        "set receiver https://192.0.2.1:0",
        "set receiver https://192.0.2.1:65536",
        "set receiver https://192.0.2.1:84x3",
        "set receiver https://:8443",
        "set receiver https://somebody@192.0.2.1:8443",
        "set receiver https://192.0.2.1/path:8443",
        "set token short",
        f"set token {'x' * 513}",
        f"set token {'x' * 40}\x01",
        "set country gb",
        "set country GBR",
        "set hear",
        "set hear everything",
        "set gps 1",
        "set gps -4",
        "set gps 4 1",
        "set gps 4 38400 1",
        "set colour red",
        "wipe",
        "x" * 3000,
        "version\x00",
    ],
)
def test_what_cannot_be_is_not_taken(run, wrong) -> None:
    said = run(_type(wrong, "show"))
    assert said[0].startswith("error: ")
    assert said[1:] == run(_type("show"))


@pytest.mark.parametrize(
    "pasted",
    [
        ["version"],
        ["-----BEGIN PRIVATE KEY-----"],
        ["-----BEGIN CERTIFICATE-----", "-----BEGIN CERTIFICATE-----"],
        ["-----BEGIN CERTIFICATE-----", "not a certificate"],
        ["-----BEGIN CERTIFICATE-----", *["QUJD" * 16] * 32],
    ],
)
def test_what_is_no_certificate(run, pasted) -> None:
    said = run(_type("set certificate", *pasted, "show"))
    assert said[1].startswith("error: ")
    assert "certificate (none, a public one is expected)" in said


def test_a_certificate_can_be_taken_away(run) -> None:
    said = run(
        _type("set certificate", *CERTIFICATE.splitlines(), "set certificate", "none", "show")
    )
    assert said.count("save") == 2
    assert "certificate (none, a public one is expected)" in said


def test_a_chip_without_802154_does_not_offer_it(run) -> None:
    said = run(_type("set hear 802154", "show"), arguments=("4096", "without"))
    assert said[0].startswith("error: ")
    assert "hear wifi ble" in said


def test_noise_at_the_serial_port(run) -> None:
    rng = random.Random(5)
    words = ["set ", "certificate", "gps ", "hear ", "token ", "receiver ", ",", ":", "\n", "\x00"]
    words += ["\xff", "-----BEGIN CERTIFICATE-----\n", "QUJD\n", "4", "https://", "x" * 100]
    steps = [f"type {_hex(''.join(rng.choices(words, k=60)))}" for _ in range(500)]
    said = run(*steps, _type("", "set certificate", "none", "version"))
    assert said[-2:] == ["version", "."]


# -- the finished image -------------------------------------------------------


def test_the_check_of_an_image() -> None:
    check = _by_path("listener_check_image", FIRMWARE / "check_image.py")
    program = [("U", name) for name in sorted(check.ALLOWED)]
    with_802154 = [*program, *(("U", name) for name in sorted(check.ALLOWED_802154))]
    image = [
        ("T", "ble_gap_rx_adv_report"),
        ("T", "ble_gap_ext_disc"),
        ("W", "esp_ieee802154_transmit_done"),
    ]
    takes_frames = ("T", "esp_ieee802154_receive_done")
    assert check.faults(program, image) == []
    assert check.faults(with_802154, [*image, takes_frames]) == []
    assert check.faults(with_802154, image)
    assert check.faults(with_802154, [*image, ("W", "esp_ieee802154_receive_done")])
    assert check.faults([], [])
    without = [row for row in with_802154 if row[1] != "esp_ieee802154_set_promiscuous"]
    assert check.faults(without, [*image, takes_frames])
    for name in ("esp_wifi_80211_tx", "esp_wifi_set_promiscuous", "ble_gap_adv_start"):
        assert check.faults([*program, ("U", name)], image) == [f"the program calls {name}"]
    for name in (
        "esp_wifi_80211_tx",
        "esp_now_send",
        "ieee802154_transmit",
        "ble_gap_adv_start",
        "ble_gap_ext_adv_configure",
        "ble_gap_connect",
        "ble_gap_ext_connect",
        "ble_gattc_write_flat",
    ):
        assert check.faults(program, [*image, ("T", name)]) == [f"the image has {name}"]
