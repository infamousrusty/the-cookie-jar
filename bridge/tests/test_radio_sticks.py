"""The radio's stick: which ones are plugged in, and the option that gives the app one."""

from __future__ import annotations

import json
import logging
import socket

import pytest
from radio_bench import Supervisor, plug, sticks, unplug
from test_supervisor_access import TOKEN, hassio  # noqa: F401  (the fixture)

from biscuit_bridge import radio_sticks, supervisor
from biscuit_bridge.config import load
from biscuit_bridge.radio_sticks import (
    ENABLED_OPTION,
    MACHINES_OPTION,
    STICK_OPTION,
    place_of,
    plugged_in,
)
from biscuit_bridge.supervisor import Access, ServiceUnavailable

OTHERS = {"log_level": "info", "mqtt_password": "!secret mqtt"}


def test_only_sticks_that_the_radio_can_use_are_found(tmp_path):
    usb = tmp_path / "usb"
    plug(usb, "1-1.4")
    plug(usb, "1-2", idVendor="0BDA", idProduct="2832", manufacturer="", product="", serial="")
    plug(usb, "1-3", idVendor="10c4", idProduct="ea60")  # a serial adapter
    plug(usb, "1-1.4:1.0")  # a part of a device
    plug(usb, "usb1")  # a bus
    (usb / "1-9").mkdir()  # gone while it was looked at
    found = plugged_in(usb)
    assert [stick.place for stick in found] == ["1-1.4", "1-2"]
    assert found[0].view() == {
        "place": "1-1.4",
        "name": "Realtek RTL2838UHIDIR",
        "serial": "00000001",
    }
    assert found[0].path == str((usb / "1-1.4").resolve())
    assert found[1].view() == {"place": "1-2", "name": "RTL2832U", "serial": ""}
    assert plugged_in(tmp_path / "nothing") == []


def test_what_a_stick_says_about_itself_is_text_of_a_sensible_length(tmp_path):
    usb = tmp_path / "usb"
    plug(usb, "1-1", product="A\x1b[31m\x00B" + "c" * 200, serial="\u202e12\n34")
    (usb / "1-1" / "manufacturer").write_bytes(b"\xff\xfeReal")
    [stick] = plugged_in(usb)
    assert stick.name.startswith("\ufffd\ufffdReal A[31mBccc")
    assert len(stick.name) <= 121
    assert "\x1b" not in stick.name and "\x00" not in stick.name
    assert stick.serial == "1234"


def test_an_option_names_a_socket(tmp_path):
    usb = tmp_path / "usb"
    path = plug(usb, "1-1.4", number=7)
    root = str(usb.resolve())
    assert place_of(path, usb, root) == "1-1.4"
    # One that is not plugged in has a socket all the same.
    assert place_of(root + "/2-1", usb, root) == "2-1"
    # What Home Assistant's own list offers: the number on the bus, which is new each time.
    assert place_of("/dev/bus/usb/001/007", usb, root) == "1-1.4"
    assert place_of("/dev/bus/usb/001/008", usb, root) == ""
    for other in ("", "/dev/ttyUSB0", "/somewhere/else/1-1.4", root + "/usb1", root + "/1-1.4:1.0"):
        assert place_of(other, usb, root) == ""
    assert place_of("/sys/devices/pci0000:00/0000:00:14.0/usb1/1-1/1-1.4") == "1-1.4"


def test_choosing_a_stick_writes_two_options_and_leaves_the_others(tmp_path):
    hassio_ = Supervisor(**OTHERS, **{ENABLED_OPTION: False})
    mine = sticks(tmp_path, hassio_)
    path = plug(tmp_path / "usb", "1-1.4")
    assert mine.place == ""
    assert mine.view() == {
        "sticks": [{"place": "1-1.4", "name": "Realtek RTL2838UHIDIR", "serial": "00000001"}],
        "place": "",
        "given": "",
    }
    mine.use("1-1.4")
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: True, STICK_OPTION: path}
    assert hassio_.restarts == 0, "that is asked for apart"
    mine.restart()
    assert hassio_.restarts == 1

    with pytest.raises(LookupError):
        mine.use("1-2")
    with pytest.raises(LookupError):
        mine.use("../1-1.4")
    assert hassio_.options[STICK_OPTION] == path

    mine.stop_using()
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: False}


@pytest.mark.parametrize(
    "instead",
    [
        {("GET", "/addons/self/info"): 403},
        {("GET", "/addons/self/info"): b"not json"},
        {("GET", "/addons/self/info"): b'{"data": {"options": []}}'},
        {("GET", "/addons/self/info"): b'{"data": {"options": {}}}'},
        {("GET", "/addons/self/info"): b'{"data": null}'},
        {("POST", "/addons/self/options"): 400},
        {("GET", "/addons/self/info"): ServiceUnavailable("unreachable", "OSError")},
    ],
)
def test_options_that_cannot_be_read_or_written_are_left_alone(tmp_path, instead):
    hassio_ = Supervisor(**OTHERS)
    hassio_.instead = instead
    mine = sticks(tmp_path, hassio_)
    plug(tmp_path / "usb", "1-1.4")
    with pytest.raises(ServiceUnavailable):
        mine.use("1-1.4")
    with pytest.raises(ServiceUnavailable):
        mine.stop_using()
    assert hassio_.options == OTHERS
    # Options that cannot be read are never written: all of them would be replaced.
    if ("GET", "/addons/self/info") in instead:
        assert ("POST", "/addons/self/options") not in hassio_.asked


def test_a_port_that_somebody_has_chosen_stays(tmp_path):
    """And nobody is asked whether it is free: it is ours."""
    hassio_ = Supervisor(**OTHERS)
    hassio_.ports = {"8443/tcp": 8443, "8444/tcp": 9443}
    mine = sticks(tmp_path, hassio_, answers=lambda _: True)
    mine.open_gate(8444)
    assert hassio_.ports == {"8443/tcp": 8443, "8444/tcp": 9443}
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: True, MACHINES_OPTION: True}
    assert mine.gate_port() == 9443


@pytest.mark.parametrize("network", [None, [], {}, {"8444/tcp": "x"}])
def test_an_app_without_ports_has_none(tmp_path, network):
    hassio_ = Supervisor(**OTHERS)
    hassio_.ports = network
    assert sticks(tmp_path, hassio_).gate_port() is None


def test_whether_a_port_is_taken_is_asked_at_the_machine_itself(tmp_path, monkeypatch):
    """Seen from inside, that is the way out of the container."""
    table = tmp_path / "route"
    head = "Iface\tDestination\tGateway \tFlags\n"
    table.write_text(head + "eth0\t001E1FAC\t00000000\t0001\neth0\t00000000\t01201EAC\t0003\n")
    assert radio_sticks._host(table) == "172.30.32.1"
    table.write_text(head)
    with pytest.raises(OSError, match="no way out"):
        radio_sticks._host(table)

    monkeypatch.setattr(radio_sticks, "_host", lambda: "127.0.0.1")
    with socket.create_server(("127.0.0.1", 0)) as somebody:
        port = somebody.getsockname()[1]
        assert radio_sticks._answers(port)
    assert not radio_sticks._answers(port)


def test_a_restart_that_is_not_answered_is_no_failure(tmp_path, caplog):
    hassio_ = Supervisor()
    hassio_.instead = {("POST", "/addons/self/restart"): ServiceUnavailable("unreachable", "x")}
    with caplog.at_level(logging.INFO):
        sticks(tmp_path, hassio_).restart()
    assert "asked for a restart" in caplog.text


def test_a_number_on_the_bus_becomes_the_socket_at_the_start(tmp_path, caplog):
    path = plug(tmp_path / "usb", "1-1.4", number=7)
    chosen = "/dev/bus/usb/001/007"
    hassio_ = Supervisor(**OTHERS, **{ENABLED_OPTION: True, STICK_OPTION: chosen})
    mine = sticks(tmp_path, hassio_, chosen)
    assert mine.place == "1-1.4"
    with caplog.at_level(logging.INFO):
        assert mine.begin() is False, "the app has this stick already"
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: True, STICK_OPTION: path}
    assert "1-1.4" in caplog.text

    # With the socket in the option there is nothing to do.
    hassio_.asked.clear()
    assert sticks(tmp_path, hassio_, path).begin() is False
    assert hassio_.asked == []


def test_a_stick_that_is_gone_at_the_end_is_waited_for(tmp_path, caplog):
    usb = tmp_path / "usb"
    path = plug(usb, "1-1.4")
    hassio_ = Supervisor(**OTHERS, **{ENABLED_OPTION: True, STICK_OPTION: path})
    mine = sticks(tmp_path, hassio_, path)

    mine.end()
    assert hassio_.asked == [("GET", "/addons/self/info")], "it is there: nothing to do"

    unplug(usb, "1-1.4")
    assert mine.view() == {"sticks": [], "place": "1-1.4", "given": "1-1.4"}
    with caplog.at_level(logging.INFO):
        mine.end()
    # Without the option the Supervisor starts the app, and the radio stays switched on.
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: True}
    assert (tmp_path / "radio-stick").read_text("utf-8") == "1-1.4\n"

    # The next start has no stick, and says which one it waits for.
    waiting = sticks(tmp_path, hassio_)
    assert (waiting.place, waiting.given) == ("1-1.4", "")
    assert waiting.begin() is False
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: True}

    # It is back: the option is set again, and the app has to start once more to get it.
    plug(usb, "1-1.4", number=9)
    back = sticks(tmp_path, hassio_)
    assert back.begin() is True
    assert hassio_.options == {**OTHERS, ENABLED_OPTION: True, STICK_OPTION: path}
    assert not (tmp_path / "radio-stick").exists()
    # After that start there is nothing more to do.
    assert sticks(tmp_path, hassio_, path).begin() is False


def test_a_choice_ends_the_wait_for_another_stick(tmp_path):
    usb = tmp_path / "usb"
    plug(usb, "1-2")
    (tmp_path / "radio-stick").write_text("1-1.4\n", "utf-8")
    hassio_ = Supervisor(**{ENABLED_OPTION: True})
    mine = sticks(tmp_path, hassio_)
    assert mine.place == "1-1.4"
    mine.use("1-2")
    assert not (tmp_path / "radio-stick").exists()

    (tmp_path / "radio-stick").write_text("1-1.4\n", "utf-8")
    mine.stop_using()
    assert not (tmp_path / "radio-stick").exists()


@pytest.mark.parametrize("kept", ["../../etc\n", "\xff\xfe", "", "usb1\n", "1-1.4:1.0\n"])
def test_what_is_remembered_is_a_socket_or_nothing(tmp_path, kept):
    (tmp_path / "radio-stick").write_bytes(kept.encode("latin-1"))
    mine = sticks(tmp_path, Supervisor())
    assert mine.place == ""
    assert mine.begin() is False


def test_trouble_at_the_start_and_at_the_end_is_logged_and_stops_nothing(tmp_path, caplog):
    usb = tmp_path / "usb"
    plug(usb, "1-1.4")
    hassio_ = Supervisor()
    hassio_.instead = {("GET", "/addons/self/info"): 500}
    (tmp_path / "radio-stick").write_text("1-1.4\n", "utf-8")
    assert sticks(tmp_path, hassio_).begin() is False
    assert "was not put right" in caplog.text
    assert (tmp_path / "radio-stick").exists(), "it is tried again at the next start"

    gone = str((usb / "2-1").resolve())
    sticks(tmp_path, hassio_, gone).end()
    assert "is not known" in caplog.text


def test_what_counts_at_the_end_is_the_option_as_it_is_then(tmp_path):
    usb = tmp_path / "usb"
    old = plug(usb, "1-1.4")
    new = plug(usb, "1-2")
    on = {ENABLED_OPTION: True}
    kept = tmp_path / "radio-stick"

    # The stick was moved to another socket and chosen there: that choice stays.
    hassio_ = Supervisor(**on, **{STICK_OPTION: old})
    mine = sticks(tmp_path, hassio_, old)
    unplug(usb, "1-1.4")
    mine.use("1-2")
    assert (mine.place, mine.given) == ("1-2", "1-1.4"), "it is opened at the next start"
    mine.end()
    assert hassio_.options == {**on, STICK_OPTION: new} and not kept.exists()

    # Somebody has written it into the options in Home Assistant.
    hassio_.options = {**on, STICK_OPTION: new}
    sticks(tmp_path, hassio_, old).end()
    assert hassio_.options == {**on, STICK_OPTION: new} and not kept.exists()

    # The radio was switched off: nothing is remembered.
    off = sticks(tmp_path, hassio_, new)
    off.stop_using()
    unplug(usb, "1-2")
    off.end()
    assert hassio_.options == {ENABLED_OPTION: False} and not kept.exists()

    # The app started without a stick, one was chosen, and is gone before the restart.
    path = plug(usb, "1-3")
    late = sticks(tmp_path, hassio_)
    late.use("1-3")
    unplug(usb, "1-3")
    late.end()
    assert hassio_.options == on and kept.read_text("utf-8") == "1-3\n"
    assert path not in str(hassio_.options)


def test_a_stick_chosen_by_its_number_is_remembered_by_its_socket(tmp_path):
    usb = tmp_path / "usb"
    path = plug(usb, "1-1.4", number=7)
    node = "/dev/bus/usb/001/007"
    for refused in (False, True):
        if refused:
            plug(usb, "1-1.4", number=7)
        hassio_ = Supervisor(**{ENABLED_OPTION: True, STICK_OPTION: node})
        hassio_.instead = {("POST", "/addons/self/options"): 400} if refused else {}
        mine = sticks(tmp_path, hassio_, node)
        assert mine.begin() is False
        assert hassio_.options[STICK_OPTION] == (node if refused else path)
        hassio_.instead = {}
        unplug(usb, "1-1.4")
        mine.end()
        assert hassio_.options == {ENABLED_OPTION: True}
        assert (tmp_path / "radio-stick").read_text("utf-8") == "1-1.4\n"


def test_an_option_that_names_no_socket_stays_if_there_is_such_a_device(tmp_path):
    there = tmp_path / "device"
    there.touch()
    for option, stays in ((str(there), True), (str(tmp_path / "none"), False)):
        hassio_ = Supervisor(**{STICK_OPTION: option})
        sticks(tmp_path, hassio_, option).end()
        assert (STICK_OPTION in hassio_.options) is stays
        assert not (tmp_path / "radio-stick").exists()


def test_a_stick_that_stays_away_is_let_go_while_the_app_runs(tmp_path):
    """Whoever pulls the plug of the machine then has an app that starts again."""
    usb = tmp_path / "usb"
    path = plug(usb, "1-1.4")
    hassio_ = Supervisor(**{ENABLED_OPTION: True, STICK_OPTION: path})
    now = [0.0]
    mine = sticks(tmp_path, hassio_, path, clock=lambda: now[0])

    def looked_at(moment: float) -> bool:
        now[0] = moment
        mine.look()
        return STICK_OPTION in hassio_.options

    assert looked_at(0)
    unplug(usb, "1-1.4")
    assert looked_at(10) and looked_at(65)
    plug(usb, "1-1.4", number=9)  # out for less than a minute
    assert looked_at(75)
    assert mine.given == "1-1.4"
    unplug(usb, "1-1.4")
    assert looked_at(80) and looked_at(130)
    assert hassio_.asked == [], "nobody is asked while there is nothing to do"
    hassio_.instead = {("GET", "/addons/self/info"): 500}
    assert looked_at(141) and looked_at(150) and len(hassio_.asked) == 1
    hassio_.instead = {}
    assert looked_at(209)
    assert not looked_at(211)
    assert (mine.place, mine.given) == ("1-1.4", "")
    # It is there again, and this container cannot open it any more.
    plug(usb, "1-1.4", number=10)
    assert not looked_at(300)
    assert (mine.place, mine.given) == ("1-1.4", "")
    mine.use("1-1.4")
    assert hassio_.options[STICK_OPTION] == path


def test_the_radio_is_offered_only_with_a_place_to_remember_its_stick(tmp_path, monkeypatch):
    monkeypatch.setenv("MAC_HASH_KEY", "a key for this test only")
    settings = tmp_path / "bridge.toml"
    settings.write_text("[radio]\noffered = true\n", "utf-8")
    with pytest.raises(ValueError, match=r"needs radio\.remembered"):
        load(settings)
    settings.write_text('[radio]\noffered = true\nremembered = "/data/radio-stick"\n', "utf-8")
    assert load(settings).radio.remembered == "/data/radio-stick"


def test_a_restart_that_is_refused_is_said(tmp_path, caplog):
    hassio_ = Supervisor()
    hassio_.instead = {("POST", "/addons/self/restart"): 400}
    sticks(tmp_path, hassio_).restart()
    assert "did not start the app again (HTTP 400)" in caplog.text


def test_the_supervisor_is_asked_over_the_ways_that_the_app_has(hassio, tmp_path):  # noqa: F811
    """The same exchange as for everything else that the app asks of the Supervisor, with
    room for the long answer that holds the options."""
    status, raw = supervisor.ask(Access(hassio.over_socket), "GET", "/services/mqtt", 5.0)
    assert status == 200 and json.loads(raw)["data"]["port"] == 1883
    status, raw = supervisor.ask(
        Access(hassio.over_network), "GET", "/services/mqtt", 5.0, limit=10
    )
    assert status == 200 and len(raw) == 11, "one more than the limit, so that it shows"
    assert hassio.asked[-1] == ("tcp", "/services/mqtt", [TOKEN])
    assert radio_sticks._LONGEST_INFO > 20 * supervisor.MAX_RESPONSE_BYTES
