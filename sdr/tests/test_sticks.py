"""What goes wrong with sticks, libraries and servers, one driver after the other."""

from __future__ import annotations

import ctypes
import math
import shutil
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable, Iterator

import msgspec
import pytest
from rigs import DEVICE, SIGNAL_HZ, begin, free_port, hear, next_block, settings
from sticks import Sockets, native

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.drivers import RadioError, load, soapy
from cookie_jar_sdr.drivers.rtltcp import addresses
from cookie_jar_sdr.drivers.soapy import listed

LOCAL = ("rtlsdr", "soapy")


@pytest.fixture
def sockets(tmp_path, monkeypatch) -> Iterator[Sockets]:
    """SoapySDR gives out a radio that is still open in this process a second time, so
    a test that fails must not leave one behind."""
    monkeypatch.setenv("STAND_IN", str(tmp_path))
    made = Sockets(tmp_path)
    made.open = []
    yield made
    for radio in made.open:
        radio.close()


def opened(name, sockets, place="1-1", *, found=None):
    driver = load(name, sockets.environment)
    if found is None:
        (found,) = (radio for radio in driver.find() if radio.place == place)
    sockets.open.append(driver.open(found, DEVICE))
    return sockets.open[-1]


# --- opening ---


@pytest.mark.parametrize("name", LOCAL)
@pytest.mark.parametrize(
    ("fault", "code"),
    [("no_permission", "no_permission"), ("deaf", "radio_failed"), ("stuck", "held_by_system")],
)
def test_why_a_stick_does_not_open(name, fault, code, sockets):
    sockets.plug("1-1")
    if fault == "stuck":
        sockets.hold("1-1", "dvb_usb_rtl28xxu")
    else:
        sockets.fault("1-1", fault)
    with pytest.raises(RadioError) as refused:
        opened(name, sockets)
    assert refused.value.code == code
    if fault == "stuck":
        assert "dvb_usb_rtl28xxu" in str(refused.value)
    # It is not in use afterwards: with the fault gone it opens.
    sockets.fault("1-1", "")
    opened(name, sockets).close()


@pytest.mark.parametrize("name", LOCAL)
def test_the_television_driver_is_asked_to_let_go(name, sockets):
    sockets.plug("1-1")
    sockets.fault("1-1", "television")
    radio = opened(name, sockets)
    begin(radio)
    assert next_block(radio).samples
    radio.close()


@pytest.mark.parametrize(
    ("name", "other"), [("rtlsdr", "rtlsdr"), ("rtlsdr", "soapy"), ("soapy", "rtlsdr")]
)
def test_a_stick_that_is_open_is_busy(name, other, sockets):
    sockets.plug("1-1")
    radio = opened(other, sockets)
    try:
        with pytest.raises(RadioError) as refused:
            opened(name, sockets)
        assert refused.value.code == "radio_busy"
        begin(radio)
        assert next_block(radio).samples
    finally:
        radio.close()


@pytest.mark.parametrize("name", LOCAL)
def test_the_agent_for_the_network_finds_no_sticks(name, sockets):
    """Linux shows them in its container as well."""
    sockets.plug("1-1")
    assert load(name, sockets.environment).find()
    assert load(name, {**sockets.environment, "SDR_AGENT": "agent-net"}).find() == []


@pytest.mark.parametrize("name", LOCAL)
def test_a_stick_that_the_system_blocks_is_found_once_it_is_let_in(name, sockets):
    stick = sockets.plug("1-1", authorized="0")
    driver = load(name, sockets.environment)
    assert driver.find() == []
    (stick / "authorized").write_text("1\n", encoding="utf-8")
    assert [radio.place for radio in driver.find()] == ["1-1"]


@pytest.mark.parametrize("name", LOCAL)
def test_an_agent_that_is_given_one_socket_finds_the_stick_in_it_only(name, sockets):
    """A container may be allowed one stick, and it sees them all."""
    for place in ("1-1", "1-1.4", "2-1"):
        sockets.plug(place, serial=place)
    number = (sockets.folder / "sys/bus/usb/devices/1-1.4/devnum").read_text("utf-8")
    node = f"/dev/bus/usb/001/{int(number):03}"
    for wish in ("1-1.4", "/sys/devices/pci0000:00/0000:00:14.0/usb1/1-1/1-1.4", node):
        only = load(name, {**sockets.environment, "SDR_USB_PLACE": wish})
        assert [radio.place for radio in only.find()] == ["1-1.4"], wish
    sockets.pull("1-1.4")
    assert only.find() == []
    # Another stick in that socket has other numbers, and the node meant the first one.
    sockets.plug("1-1.4", serial="another")
    assert only.find() == []
    assert len(load(name, {**sockets.environment, "SDR_USB_PLACE": ""}).find()) == 3


@pytest.mark.parametrize(
    "place",
    [
        *("1", "usb1", "1-1:1.0", "../1-1", "1-1 ", "1-1\n", "*"),
        *("/sys/devices/usb1/1-1:1.0", "/sys/devices/usb1", "/sys/", "/data/1-1"),
        *("/dev/bus/usb/1/7", "/dev/bus/usb/001/0007", "/dev/bus/usb/001/007/", "/dev/ttyUSB0"),
    ],
)
def test_a_socket_that_is_none(place, sockets):
    with pytest.raises(ValueError, match="SDR_USB_PLACE"):
        load("rtlsdr", {**sockets.environment, "SDR_USB_PLACE": place})


@pytest.mark.parametrize("name", LOCAL)
def test_each_of_several_sticks_is_itself(name, sockets):
    """The library knows them by numbers that change whenever one is plugged in."""
    signals = {"1-1": 100_100_000, "1-2": 100_200_000, "2-1.3": 100_300_000}
    for number, (place, hertz) in enumerate(signals.items()):
        sockets.plug(place, serial=f"0000000{number}", signals=f"{hertz} -30")
    driver = load(name, sockets.environment)
    found = {radio.place: radio for radio in driver.find()}
    assert list(found) == list(signals)
    sockets.pull("1-1")
    sockets.plug("1-1", serial="00000000", signals=f"{signals['1-1']} -30")
    for place, hertz in signals.items():
        radio = opened(name, sockets, found=found[place])
        assert abs(hear(radio, begin(radio))[0] - hertz) < 100
        radio.close()


def test_two_sticks_with_one_serial_number(sockets):
    """Many are sold with 00000001. librtlsdr can still tell them apart, and SoapySDR
    cannot. A wrong one is never taken for the right one."""
    signals = {"1-1": 100_100_000, "1-2": 100_200_000}
    for place, hertz in signals.items():
        sockets.plug(place, signals=f"{hertz} -30")
    codes = []
    for place, hertz in signals.items():
        radio = opened("rtlsdr", sockets, place)
        assert abs(hear(radio, begin(radio))[0] - hertz) < 100
        radio.close()
        try:
            radio = opened("soapy", sockets, place)
        except RadioError as exc:
            codes.append(exc.code)
        else:
            assert abs(hear(radio, begin(radio))[0] - hertz) < 100
            radio.close()
    assert codes == ["radio_busy"]


@pytest.mark.parametrize("name", LOCAL)
def test_another_stick_in_the_same_socket_is_not_opened(name, sockets):
    sockets.plug("1-1", serial="1")
    driver = load(name, sockets.environment)
    (radio,) = driver.find()
    sockets.pull("1-1")
    sockets.plug("1-1", serial="2")
    with pytest.raises(RadioError) as refused:
        driver.open(radio, DEVICE)
    assert refused.value.code == "radio_lost"


@pytest.mark.parametrize("name", LOCAL)
def test_what_is_no_receiver_and_what_is_half_gone_is_not_found(name, sockets):
    sockets.plug("1-1", idVendor="1d6b")
    sockets.plug("1-2", devnum="")
    assert load(name, sockets.environment).find() == []
    shutil.rmtree(sockets.folder / "sys")
    assert load(name, sockets.environment).find() == []


@pytest.mark.parametrize("name", LOCAL)
def test_what_a_stick_says_about_itself_is_only_a_text(name, sockets):
    sockets.plug("1-1", serial="a\u202eb,driver=null", product="x" * 300, manufacturer="\x1b[2J")
    (radio,) = load(name, sockets.environment).find()
    assert c.checked(radio) == radio
    assert radio.serial == "a?b,driver=null"
    assert radio.model.startswith("?[2J xxx")
    assert len(radio.model) == 80


# --- while it runs ---


def test_a_tuner_that_does_not_hold_is_reported(sockets):
    """The library says that all is well, and writes the truth to the error output."""
    sockets.plug("1-1", signals="1200300000 -30")
    sockets.fault("1-1", "unlocked")
    radio = opened("rtlsdr", sockets)
    try:
        wanted = begin(radio)
        assert radio.locked() is True
        radio.set_frequency(1_200_000_000)
        assert radio.locked() is False
        # What does not tune says nothing about it.
        radio.set_gain(radio.capabilities.gain.values[3])
        assert radio.locked() is False
        radio.set_sample_rate(1_000_000)
        assert radio.locked() is False
        radio.set_frequency(wanted.centre_hz)
        assert radio.locked() is True
    finally:
        radio.close()


@pytest.mark.parametrize("name", LOCAL)
def test_a_stick_that_stops_is_noticed(name, sockets):
    """As lost, or by its silence, but never as if it still ran."""
    for fault in ("errors", "silent"):
        sockets.plug("1-1")
        radio = opened(name, sockets)
        begin(radio)
        next_block(radio)
        sockets.fault("1-1", fault)
        end = time.monotonic() + radio.silence_s + 1.5
        quiet = time.monotonic()
        try:
            while time.monotonic() - quiet < radio.silence_s:
                assert time.monotonic() < end, "it still delivers"
                if radio.read(0.05) is not None:
                    quiet = time.monotonic()
        except RadioError as exc:
            assert exc.code == "radio_lost"
        radio.close()
        sockets.pull("1-1")


@pytest.mark.parametrize("name", LOCAL)
def test_a_command_that_fails_is_reported(name, sockets):
    sockets.plug("1-1")
    radio = opened(name, sockets)
    begin(radio)
    sockets.fault("1-1", "deaf")
    with pytest.raises(RadioError) as refused:
        radio.set_frequency(99_000_000)
    assert refused.value.code == "radio_failed"
    sockets.pull("1-1")
    if name == "rtlsdr":
        with pytest.raises(RadioError) as refused:
            radio.set_frequency(98_000_000)
        assert refused.value.code == "radio_lost"
    radio.close()


# --- libraries ---


@pytest.mark.parametrize(
    ("name", "file"), [("rtlsdr", "librtlsdr.so.0"), ("soapy", "libSoapySDR.so.0.9")]
)
def test_a_library_that_is_missing_or_another_one(name, file, sockets, tmp_path):
    folder = tmp_path / "libraries"
    folder.mkdir()
    environment = {**sockets.environment, "SDR_NATIVE_DIR": str(folder)}
    with pytest.raises(RadioError) as refused:
        load(name, environment)
    assert refused.value.code == "driver_missing"
    # Something that can be loaded, but is something else.
    other = {"rtlsdr": "libSoapySDR.so.0.9", "soapy": "librtlsdr.so.0"}[name]
    shutil.copy(native() / "lib" / other, folder / file)
    with pytest.raises(RadioError) as refused:
        load(name, environment)
    assert refused.value.code == "driver_missing"
    assert f"{file} has no " in str(refused.value)


def test_a_driver_whose_python_library_is_not_in_the_image(monkeypatch):
    monkeypatch.setitem(sys.modules, "numpy", None)
    monkeypatch.delitem(sys.modules, "cookie_jar_sdr.drivers.simulated", raising=False)
    with pytest.raises(RadioError, match="numpy") as refused:
        load("simulated", {"SDR_SIMULATED": "/nonexistent"})
    assert refused.value.code == "driver_missing"


# --- settings ---


@pytest.mark.parametrize(
    "text",
    [
        *("192.0.2.5", "192.0.2.5:0", "192.0.2.5:65536", "http://192.0.2.5:1234", "a b:1"),
        *("[2001:db8::5]", "a:1,b:2", "a:1\n", f"{'a' * 80}:1", "[::1%eth0]:1"),
    ],
)
def test_addresses_that_are_none(text):
    with pytest.raises(ValueError, match="SDR_RTLTCP"):
        addresses(text + ";")


def test_addresses():
    assert addresses("") == ()
    text = " 192.0.2.5:1234; [2001:db8::5]:1;attic.example:65535; ;192.0.2.5:1234"
    assert addresses(text) == ("192.0.2.5:1234", "[2001:db8::5]:1", "attic.example:65535")


@pytest.mark.parametrize(
    "text",
    [
        "airspy",
        "driver",
        "driver=",
        "driver=a b",
        "serial=1",
        "driver=airspy,",
        "driver=airspy,serial",
        # This one would call every server in the network.
        "driver=remote",
        "driver=airspy,remote=tcp://192.0.2.5",
        "driver=rtlsdr",
        f"driver=airspy,serial={'1' * 80}",
    ],
)
def test_radios_for_soapy_that_are_none(text):
    with pytest.raises(ValueError, match="SDR_SOAPY"):
        listed(text)


def test_radios_for_soapy():
    remote = "driver=remote,remote=tcp://[2001:db8::5]:55132"
    assert listed(f"{remote}; driver=airspy;;{remote}") == (remote, "driver=airspy")


# --- servers that are none ---


Behaviour = Callable[[socket.socket], None]


@pytest.fixture
def server() -> Iterator[Callable[[Behaviour], int]]:
    """Does this with everybody who calls, and says at which port."""
    waiting = []

    def serve(behaviour: Behaviour) -> int:
        door = socket.create_server(("127.0.0.1", 0))
        waiting.append(door)

        def one(connection: socket.socket) -> None:
            with connection:
                connection.settimeout(10)
                try:
                    behaviour(connection)
                except OSError:
                    pass

        def listen() -> None:
            while True:
                try:
                    connection, _ = door.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=(connection,), daemon=True).start()

        threading.Thread(target=listen, daemon=True).start()
        return int(door.getsockname()[1])

    yield serve
    for door in waiting:
        # Closing alone does not wake the thread that waits.
        door.shutdown(socket.SHUT_RDWR)
        door.close()


def says(data: bytes, then: float = 0.0) -> Behaviour:
    def behave(connection: socket.socket) -> None:
        connection.sendall(data)
        time.sleep(then)

    return behave


def tcp(port: int):
    driver = load("rtltcp", {"SDR_RTLTCP": f"127.0.0.1:{port}"})
    (radio,) = driver.find()
    return driver.open(radio, DEVICE)


GREETING = struct.pack(">4sII", b"RTL0", 5, 29)


@pytest.mark.parametrize(
    ("said", "code"),
    [
        (b"", "radio_lost"),
        (GREETING[:11], "radio_lost"),
        (b"HTTP/1.1 400 Bad Request\r\n\r\n", "radio_failed"),
        (struct.pack(">4sII", b"RTL1", 5, 29), "radio_failed"),
        (struct.pack(">4sII", b"RTL0", 99, 29), "radio_failed"),
        (struct.pack(">4sII", b"RTL0", 5, 2**32 - 1), "radio_failed"),
    ],
)
def test_somebody_else_answers_instead_of_rtl_tcp(server, said, code):
    with pytest.raises(RadioError) as refused:
        tcp(server(says(said)))
    assert refused.value.code == code


def test_an_rtl_tcp_server_that_does_not_greet_is_busy(server, monkeypatch):
    monkeypatch.setattr("cookie_jar_sdr.drivers.rtltcp._GREETING_S", 0.4)

    def trickle(connection):
        for byte in GREETING:
            connection.sendall(bytes([byte]))
            time.sleep(0.1)

    for behaviour in (says(b"", 2), trickle):
        began = time.monotonic()
        with pytest.raises(RadioError) as refused:
            tcp(server(behaviour))
        assert refused.value.code == "radio_busy"
        assert time.monotonic() - began < 0.8


def test_an_rtl_tcp_server_that_ends_or_falls_silent(server):
    radio = tcp(server(says(GREETING + b"\x80" * 200_000)))
    try:
        with pytest.raises(RadioError) as lost:
            begin(radio)
            while True:
                radio.read(0.1)
        assert lost.value.code == "radio_lost"
        with pytest.raises(RadioError) as lost:
            for _ in range(9):
                radio.set_frequency(100_000_000)
        assert lost.value.code == "radio_lost"
    finally:
        radio.close()
    radio = tcp(server(says(GREETING, 2)))
    begin(radio)
    assert radio.read(0.1) is None
    radio.close()


def test_an_rtl_tcp_server_with_a_tuner_whose_gains_are_not_known(server):
    """Then a gain is a place in the list, and no decibels are claimed."""
    orders = []

    def listen(connection):
        connection.sendall(struct.pack(">4sII", b"RTL0", 1, 14) + b"\x80" * 4096)
        while order := connection.recv(5, socket.MSG_WAITALL):
            orders.append(struct.unpack(">BI", order))

    radio = tcp(server(listen))
    try:
        gain = radio.capabilities.gain
        assert (gain.unit, gain.values) == (c.GainUnit.INDEX, tuple(float(i) for i in range(14)))
        wanted = settings(radio, gain=5.0, correction_ppm=-3.0, centre_hz=1_300_000_000)
        radio.apply(wanted, None)
        end = time.monotonic() + 2
        while len(orders) < 6 and time.monotonic() < end:
            time.sleep(0.01)
        expected = [(8, 0), (2, 2_400_000), (5, 2**32 - 3), (1, 1_300_000_000), (3, 1), (13, 5)]
        assert orders == expected
    finally:
        radio.close()


# --- SoapyRemote ---

_INT, _STRING, _KWARGS, _LIST, _EXCEPTION, _VOID = 2, 6, 11, 12, 13, 14


def number(value: int) -> bytes:
    return struct.pack(">Bi", _INT, value)


def string(text: bytes, claimed: int | None = None) -> bytes:
    return bytes([_STRING]) + number(len(text) if claimed is None else claimed) + text


def answer(payload: bytes, length: int | None = None) -> bytes:
    """A message of SoapyRemote."""
    whole = 12 + len(payload) + 4 if length is None else length
    return b"SRPC" + struct.pack(">II", 0x000400, whole) + payload + b"CPRS"


def radios(*descriptions: dict[bytes, bytes]) -> bytes:
    payload = bytes([_LIST]) + number(len(descriptions))
    for pairs in descriptions:
        payload += bytes([_KWARGS]) + number(len(pairs))
        payload += b"".join(string(key) + string(value) for key, value in pairs.items())
    return payload


def remote(port: int, *, more: str = ""):
    entry = f"driver=remote,remote=tcp://127.0.0.1:{port}"
    environment = {"SDR_NATIVE_DIR": str(native() / "lib"), "SDR_SYSFS_DIR": "/nonexistent"}
    return load("soapy", {**environment, "SDR_SOAPY": entry + more}), entry


@pytest.mark.parametrize(
    "said",
    [
        b"",
        b"SSH-2.0-OpenSSH_10.0\r\n",
        b"\x00" * 100_000,
        answer(b"\xff"),
        answer(radios({b"driver": b"x"})[:-1]),
        answer(radios({b"driver": b"x"}) + b"more"),
        answer(bytes([_LIST]) + number(-1)),
        answer(bytes([_LIST]) + number(2**31 - 1)),
        answer(bytes([_LIST]) + number(1) + bytes([_KWARGS]) + number(2**31 - 1)),
        answer(bytes([_LIST]) + number(1) + bytes([_KWARGS]) + number(1) + string(b"x", 2**31 - 1)),
        answer(bytes([_LIST]) + number(1) + bytes([_KWARGS]) + number(1) + string(b"x", -5)),
        answer(bytes([_EXCEPTION]) + string(b"\x1b]0;owned\x07%s%n")),
    ],
    ids=range(12),
)
def test_somebody_else_answers_instead_of_soapy_remote(server, said, caplog):
    def behave(connection):
        connection.recv(1000)
        connection.sendall(said)

    driver, _ = remote(server(behave))
    began = time.monotonic()
    for radio in driver.find():
        assert c.checked(radio) == radio
        with pytest.raises(RadioError) as refused:
            driver.open(radio, DEVICE)
        assert refused.value.code == "radio_lost"
    assert time.monotonic() - began < 3
    assert "\x1b" not in caplog.text
    # What went wrong there does not stop the search.
    driver.find()


def test_a_soapy_remote_server_that_says_nothing_holds_nobody_up(server, sockets):
    sockets.plug("1-1")
    port = server(says(b"", 9))
    environment = {
        **sockets.environment,
        "SDR_SOAPY": f"driver=remote,remote=tcp://127.0.0.1:{port}",
    }
    driver = load("soapy", environment)
    began = time.monotonic()
    assert [radio.place for radio in driver.find()] == ["1-1"]
    assert driver.absent == (environment["SDR_SOAPY"],)
    assert [radio.place for radio in driver.find()] == ["1-1"]
    assert time.monotonic() - began < 2.5


def test_what_a_soapy_remote_server_says_is_only_a_text(server):
    """Whatever it says about a radio, no other radio is opened by it."""
    seen = []

    def behave(connection):
        seen.append(connection.recv(65536))
        connection.sendall(
            answer(
                radios(
                    {
                        b"driver": b"rtlsdr",
                        b"serial": b"1,driver=null,remote=tcp://192.0.2.9\x1b[2J",
                        b"product": "a\u202eb".encode() + b"\xff" * 200,
                        b"type": b"null",
                    }
                )
            )
        )
        # The other one says goodbye, and waits for the same.
        seen.append(connection.recv(65536))
        connection.sendall(answer(bytes([_VOID])))

    driver, entry = remote(server(behave))
    (radio,) = driver.find()
    assert c.checked(radio) == radio
    assert (radio.transport, radio.product, radio.place) == ("network", "rtlsdr", entry)
    assert radio.serial == "1,driver=null,remote=tcp://192.0.2.9?[2J"
    assert radio.model == "a?b" + "\ufffd" * 77
    with pytest.raises(RadioError) as refused:
        driver.open(radio, DEVICE)
    assert refused.value.code == "radio_lost"
    # One argument with this whole text, and not several.
    assert string(radio.serial.encode()) in b"".join(seen)


def test_whole_numbers_of_decibels_reach_these_steps():
    """What SoapySDR's module makes of a gain, and librtlsdr of that."""
    from cookie_jar_sdr.hardware.rtl2832u import R820T_GAINS, WHOLE_GAINS

    for step in WHOLE_GAINS:
        asked = math.floor(step)
        assert next(gain for gain in R820T_GAINS if gain >= asked) == step
    lost = set(R820T_GAINS) - set(WHOLE_GAINS)
    reached = {next((g for g in R820T_GAINS if g >= whole), 49.6) for whole in range(51)}
    assert not lost & reached
    assert SIGNAL_HZ


# --- what only the calls of the library show ---


class Calls:
    """The library, with a list of what was called."""

    def __init__(self, library):
        self._library = library
        self.made: list[tuple[object, ...]] = []

    def __getattr__(self, name):
        function = getattr(self._library, name)

        def call(*arguments):
            self.made.append((name, *arguments[1:]))
            return function(*arguments)

        return call


def test_the_second_gain_control_is_off(sockets):
    sockets.plug("1-1")
    driver = load("rtlsdr", sockets.environment)
    driver._rtl = calls = Calls(driver._rtl)
    sockets.open.append(driver.open(driver.find()[0], DEVICE))
    assert ("rtlsdr_set_agc_mode", 0) in calls.made


def test_whole_decibels_are_what_the_module_is_given(sockets):
    """Whatever a later version of it makes of a fraction, the step stays the same."""
    sockets.plug("1-1")
    radio = opened("soapy", sockets)
    radio._soapy = calls = Calls(radio._soapy)
    radio.set_gain(20.7)
    assert [call[-1] for call in calls.made if call[0] == "SoapySDRDevice_setGain"] == [20.0]


class OtherTuner(Calls):
    """The library with a stick that has another tuner."""

    def __getattr__(self, name):
        if name == "SoapySDRDevice_getHardwareKey":
            copy = ctypes.CDLL(None).strdup
            copy.restype = ctypes.c_void_p
            return lambda _: copy(b"FC0013")
        return super().__getattr__(name)


def test_the_gain_of_other_tuners_is_left_to_them_by_soapysdr(sockets):
    """The module says how strong they amplify, and then sets another value."""
    sockets.plug("1-1")
    driver = load("soapy", sockets.environment)
    driver._soapy = calls = OtherTuner(driver._soapy)
    radio = driver.open(driver.find()[0], DEVICE)
    sockets.open.append(radio)
    offered = radio.capabilities
    assert (offered.chip, offered.gain) == ("FC0013", None)
    assert not offered.offers(c.Operation.SET_GAIN)
    assert any("gain" in text for text in offered.limitations)
    assert ("SoapySDRDevice_setGainMode", 1, 0, True) in calls.made


@pytest.mark.parametrize("name", LOCAL)
def test_a_stream_can_be_stopped_as_soon_as_it_is_started(name, sockets):
    """Both libraries wait for ever if they are told to stop before they have begun."""
    sockets.plug("1-1")
    radio = opened(name, sockets)
    radio.apply(settings(radio), None)
    began = time.monotonic()
    for _ in range(40):
        radio.start()
        radio.stop()
    assert time.monotonic() - began < 8
    # A stick that has stopped working does not hold it up for long either.
    sockets.fault("1-1", "silent")
    radio.start()
    began = time.monotonic()
    radio.stop()
    assert time.monotonic() - began < 1.5


def test_nothing_is_read_from_a_stream_that_is_not_there(sockets):
    """SoapyRemote reads from the address 0 then."""
    sockets.plug("1-1")
    radio = opened("soapy", sockets)
    radio._soapy = calls = Calls(radio._soapy)
    radio.discard()
    with pytest.raises(RadioError, match="does not deliver"):
        radio.read(0.1)
    assert calls.made == []


def test_a_stick_that_answers_in_the_place_of_another_is_closed_again(sockets, monkeypatch):
    sockets.plug("1-1")
    driver = load("rtlsdr", sockets.environment)
    driver._rtl = calls = Calls(driver._rtl)
    monkeypatch.setattr("cookie_jar_sdr.drivers.rtlsdr.open_here", set)
    with pytest.raises(RadioError, match="another stick") as refused:
        driver.open(driver.find()[0], DEVICE)
    assert refused.value.code == "radio_lost"
    assert [call[0] for call in calls.made][-1] == "rtlsdr_close"


def test_every_sample_is_delivered_or_counted(sockets):
    """However often the oldest had to go."""
    sockets.plug("1-1")
    radio = opened("rtlsdr", sockets)
    radio.set_sample_rate(2_400_000)
    length = radio._length()
    data = (ctypes.c_ubyte * length)()
    for _ in range(100):
        radio._take(data, length, None)
    blocks = []
    while (block := radio.read(0)) is not None:
        blocks.append(block)
    assert 1 < len(blocks) < 20
    assert all(block.dropped == 0 for block in blocks[1:])
    assert sum(block.samples + block.dropped for block in blocks) == 100 * length // 2


def test_a_stream_that_has_ended_is_said_at_once(sockets):
    sockets.plug("1-1")
    radio = opened("rtlsdr", sockets)
    begin(radio)
    next_block(radio)
    sockets.fault("1-1", "errors")
    began = time.monotonic()
    with pytest.raises(RadioError, match="has stopped"):
        while time.monotonic() - began < 1.0:
            radio.read(0.05)


def test_an_address_that_is_no_longer_in_the_settings_is_not_called(server):
    called = []
    port = server(called.append)
    driver = load("rtltcp", {"SDR_RTLTCP": "127.0.0.1:1"})
    (radio,) = driver.find()
    with pytest.raises(RadioError, match="not in SDR_RTLTCP"):
        driver.open(msgspec.structs.replace(radio, place=f"127.0.0.1:{port}"), DEVICE)
    assert called == []


def test_samples_that_arrive_in_halves_stay_in_step(server):
    """The two numbers of a sample must not change places."""

    def behave(connection):
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        connection.sendall(GREETING)
        connection.recv(5 * 5, socket.MSG_WAITALL)
        while True:
            connection.sendall(b"\x10\xf0" * 700 + b"\x10")
            time.sleep(0.002)
            connection.sendall(b"\xf0" + b"\x10\xf0" * 300)
            time.sleep(0.002)

    radio = tcp(server(behave))
    try:
        begin(radio)
        for _ in range(20):
            data = next_block(radio).data
            assert set(data[0::2]) == {0x10}
            assert set(data[1::2]) == {0xF0}
    finally:
        radio.close()


def test_what_can_name_an_address_or_a_number_is_not_for_everybody(server, caplog):
    label = {b"driver": b"x", b"label": b"x :: 1234", b"serial": b"1234"}

    def behave(connection):
        connection.recv(65536)
        connection.sendall(answer(radios(label)))
        connection.recv(65536)
        connection.sendall(answer(bytes([_VOID])))

    driver, _ = remote(server(behave))
    (radio,) = driver.find()
    # Everybody can see the model, and the serial number is for administrators.
    assert (radio.model, radio.serial) == ("", "1234")
    # Nobody listens at this one.
    driver, entry = remote(free_port())
    with pytest.raises(RadioError) as refused:
        driver.open(msgspec.structs.replace(radio, place=entry), DEVICE)
    assert "127.0.0.1" not in str(refused.value)
    assert entry.partition("//")[2] in caplog.text


def test_one_server_does_not_fill_the_list(server, caplog):
    many = [{b"driver": b"x", b"serial": str(n).encode()} for n in range(100)]

    def behave(connection):
        connection.recv(65536)
        connection.sendall(answer(radios(*many)))
        connection.recv(65536)
        connection.sendall(answer(bytes([_VOID])))

    driver, entry = remote(server(behave))
    for _ in range(2):
        assert [radio.serial for radio in driver.find()] == [str(n) for n in range(8)]
        driver._questions[entry]._asked = -math.inf
    assert caplog.text.count("only 8 of 100 radios are used") == 1


def test_a_library_cannot_fill_the_log(monkeypatch, caplog):
    moment = [100.0]
    monkeypatch.setattr(soapy.time, "monotonic", lambda: moment[0])
    lines = soapy._Lines()
    for number in range(500):
        lines.say(1, b"line %d" % number)
    lines.say(7, b"nobody wants to know")
    assert caplog.messages == [f"SoapySDR: line {number}" for number in range(20)]
    # What is fatal for a server is not so for us.
    assert {record.levelname for record in caplog.records} == {"WARNING"}
    moment[0] += 10
    lines.say(3, b"later")
    lines.say(99, b"a level that does not exist")
    assert caplog.messages[20:] == ["SoapySDR: 480 more lines were left out", "SoapySDR: later"]
    moment[0] += 10
    lines.say(3, b"much later")
    assert caplog.messages[22:] == ["SoapySDR: much later"]


def test_a_radio_without_its_driver_is_left_out(server, caplog):
    def behave(connection):
        connection.recv(65536)
        connection.sendall(answer(radios({b"serial": b"1"}, {b"driver": b"x", b"serial": b"2"})))
        connection.recv(65536)
        connection.sendall(answer(bytes([_VOID])))

    driver, _ = remote(server(behave))
    assert [(radio.product, radio.serial) for radio in driver.find()] == [("x", "2")]
    assert "radios named without a driver: 1" in caplog.text


def test_a_server_is_asked_now_and_then_and_a_question_ends_some_time(monkeypatch):
    moment = [100.0]
    monkeypatch.setattr(soapy.time, "monotonic", lambda: moment[0])
    answered = threading.Event()
    question = soapy._Question("driver=x")
    assert question.is_due()
    question.ask(lambda: soapy._Answer([]) if answered.wait(5) else None)
    moment[0] += soapy._STUCK_S
    assert not question.is_due()
    moment[0] += 1
    with pytest.raises(RuntimeError, match="never answered"):
        question.is_due()
    answered.set()
    question.answer(5)
    question.ask(lambda: soapy._Answer([]))
    question.answer(5)
    assert not question.is_due()
    moment[0] += soapy._ASK_AGAIN_S - 1
    assert not question.is_due()
    moment[0] += 1
    assert question.is_due()
