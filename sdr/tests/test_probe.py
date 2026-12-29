"""``sdrctl probe`` with sticks that do not exist, and with everything that can fail."""

from __future__ import annotations

import asyncio
import contextlib
import re

import msgspec
import pytest
from bench import run
from rigs import rig
from sticks import Sockets

from cookie_jar_sdr import sdrctl
from cookie_jar_sdr.agent import probe as p
from cookie_jar_sdr.contracts import ContractError

SERIAL = "44405198"


@pytest.fixture
def sockets(tmp_path, monkeypatch) -> Sockets:
    monkeypatch.setenv("STAND_IN", str(tmp_path))
    return Sockets(tmp_path)


def probed(sockets, hands=None, **wishes):
    """Whether it was content, and what it said. ``hands`` does what it asks for."""
    said, asked = [], asyncio.Event()

    def say(text):
        said.append(text)
        if text.startswith("\n>>> "):
            asked.set()

    async def work():
        report = p.Report(say)
        one = p.Probe(sockets.environment, p.Wishes(**{"minutes": 0.03, **wishes}), report)
        helper = asyncio.create_task(hands(asked)) if hands else None
        try:
            said.append(await one.run())
        finally:
            if helper is not None:
                helper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await helper

    run(work())
    return said.pop(), {
        match[2]: (match[1].strip(), match[3])
        for match in (re.match(r"(\S+ *) ([^:]+): (.*)", line) for line in said)
        if match
    } | {"end": said[-1]}


@pytest.mark.parametrize("driver", ["rtlsdr", "soapy"])
def test_a_radio_with_which_everything_works(driver, sockets):
    sockets.plug("1-1", serial=SERIAL)

    async def hands(asked):
        await asked.wait()
        asked.clear()
        sockets.pull("1-1")
        await asked.wait()
        sockets.plug("1-1", serial=SERIAL)

    content, said = probed(sockets, hands, driver=driver)
    assert content, said
    steps = ["found", "opened", "played", "clock", "pulled out", "put back", "change of frequency"]
    assert [step for step in said if step != "end"] == steps
    assert {mark for step, (mark, _) in list(said.items())[:-1]} == {"ok"}
    assert said["pulled out"][1].startswith("radio_lost after ")
    assert "60 ms are thrown away" in said["change of frequency"][1]
    assert said["end"].endswith("| works |")
    assert "| Nooelec NESDR SMArt v4, " in said["end"]
    assert SERIAL not in str(said)


def test_nobody_is_asked_to_pull_it_out(sockets):
    sockets.plug("1-1", signals="1 -99")
    content, said = probed(sockets, unplug=False)
    assert content
    # Nothing is to be heard in the band, so the noise has to do.
    assert "change of gain" in said
    assert said["end"].endswith("| not tested: pulled out and put back |")


def test_a_radio_behind_a_server(tmp_path, monkeypatch):
    """Nobody can pull it out here, and its address is nobody's business."""
    monkeypatch.setenv("STAND_IN", str(tmp_path))
    with rig("soapy-remote", tmp_path) as way:
        place = way.found().place
        content, said = probed(way, driver="soapy", place=place)
    assert content, said
    assert said["found"][1] == "NESDR SMArt v4 by soapy"
    assert said["pulled out and put back"] == ("-", "not tested")
    assert said["change of frequency"][0] == "ok"
    assert way.port
    for private in (SERIAL, "127.0.0.1", str(way.port)):
        assert private not in str(said)


def test_a_radio_that_does_not_name_its_chip_is_measured_as_well(sockets, monkeypatch):
    begin = p._Run.begin

    async def nameless(self, *arguments):
        answer = await begin(self, *arguments)
        offered = msgspec.structs.replace(answer.capabilities, chip="")
        return msgspec.structs.replace(answer, capabilities=offered)

    monkeypatch.setattr(p._Run, "begin", nameless)
    sockets.plug("1-1")
    content, said = probed(sockets, unplug=False)
    assert content
    assert said["change of frequency"][0] == "ok"
    assert "| Nooelec NESDR SMArt v4 | rtlsdr |" in said["end"]


def test_which_radio_is_meant(sockets, capsys):
    with pytest.raises(ContractError, match="0 radios"):
        probed(sockets)
    sockets.plug("1-1")
    sockets.plug("1-2")
    with pytest.raises(ContractError, match="2 radios"):
        probed(sockets)
    one = p.Probe(sockets.environment, p.Wishes(place="1-2"), p.Report(print))
    assert one.choose().place == "1-2"


@pytest.mark.parametrize(
    ("fault", "step", "text"),
    [
        ("no_permission", "opened", "The service may not open the radio. (the rule for USB"),
        ("deaf", "opened", "The radio does not work."),
        ("silent", "played", "The radio is gone. (no samples come any more)"),
        ("crash", "played", "The radio does not work. The log of the agent says why. (its"),
    ],
)
def test_a_radio_that_does_not_play(fault, step, text, sockets):
    sockets.plug("1-1")
    sockets.fault("1-1", fault)
    content, said = probed(sockets, unplug=False)
    assert not content
    assert said[step][0] == "FAILED"
    assert said[step][1].startswith(text)
    assert f"failed: {step}" in said["end"]
    assert ("change of frequency" in said) is (step == "played")


def test_a_tuner_that_does_not_hold(sockets):
    sockets.plug("1-1")
    sockets.fault("1-1", "unlocked")
    content, said = probed(sockets, unplug=False, centre_hz=1_200_000_000)
    assert not content
    assert said["tuner"] == ("FAILED", "did not hold the frequency")


def test_somebody_who_does_nothing(sockets, monkeypatch):
    monkeypatch.setattr(p, "_WAIT_S", 0.2)
    sockets.plug("1-1")
    content, said = probed(sockets)
    assert content
    assert said["pulled out and put back"] == ("-", "nobody pulled it")

    async def hands(asked):
        await asked.wait()
        sockets.pull("1-1")

    content, said = probed(sockets, hands)
    assert not content
    assert said["put back"] == ("FAILED", "it did not come back")
    assert said["change of frequency"][1] == "The radio is gone."


def test_a_radio_that_loses_samples_or_goes_wrong_by_the_clock(sockets, monkeypatch):
    lines = []
    report = p.Report(lines.append)
    one = p.Probe(sockets.environment, p.Wishes(minutes=0.0005), report)

    class Played(p._Run):
        """Ten minutes of samples, by the clock of whoever counts them. How long it takes to
        say so is no matter."""

        def __init__(self, came, dropped):
            super().__init__()
            self.last = p.Status(counted_ms=5_000)
            after = p.Status(counted_ms=605_000, samples=came, dropped=dropped)
            asyncio.get_running_loop().call_later(0.05, setattr, self, "last", after)

    async def check():
        await one._play(Played(1_430_000_000, 10_000_000))
        assert lines[-2].startswith("FAILED played")
        assert "10000000 of 1440000000 samples lost" in lines[-2]
        assert lines[-1].startswith("ok     clock: +0 ppm")
        await one._play(Played(1_441_440_000, 0))
        assert lines[-2].startswith("ok     played: 10.0 minutes at 2.4 MS/s")
        assert lines[-1].startswith("FAILED clock: +1000 ppm")
        nothing = p._Run()
        monkeypatch.setattr(p, "_until", lambda *_: asyncio.sleep(0))
        await one._play(nothing)
        assert lines[-1] == "FAILED played: no samples"
        strong = Played(1_440_000_000, 0)
        strong.overloads = 3
        await one._play(strong)
        assert lines[-1] == "note   the signal was too strong in 3 seconds"
        assert report.skipped == []

    run(check())


def test_the_command(sockets, monkeypatch, capfd):
    sockets.plug("1-1", serial=SERIAL)
    for name, value in sockets.environment.items():
        monkeypatch.setenv(name, value)
    # What the library writes then has the serial number in it.
    monkeypatch.setenv("SDR_LOG_LEVEL", "DEBUG")
    fast = ["probe", "--minutes", "0.03", "--keep-plugged-in"]
    assert sdrctl.main(fast) == 0
    shown = capfd.readouterr()
    assert "| not tested: pulled out and put back |" in shown.out
    assert SERIAL not in shown.out + shown.err
    assert sdrctl.main([*fast, "--place", "9-9"]) == 1
    assert "0 radios to choose from" in capfd.readouterr().err
    sockets.fault("1-1", "no_permission")
    assert sdrctl.main(fast) == 1
    assert "not everything works" in capfd.readouterr().err
    for name, value, driver, text in (
        ("SDR_SOAPY", "nonsense", "soapy", "SDR_SOAPY: not understood: nonsense"),
        ("SDR_NATIVE_DIR", "/nonexistent", "rtlsdr", "librtlsdr.so.0 cannot be loaded"),
        ("SDR_DRIVERS", "nonsense", "", "choose from rtlsdr, "),
    ):
        with monkeypatch.context() as wrong:
            wrong.setenv(name, value)
            assert sdrctl.main([*fast, "--driver", driver]) == 1
        said = capfd.readouterr().err
        assert text in said
        assert "Traceback" not in said
