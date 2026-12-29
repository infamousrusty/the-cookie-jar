"""What is put on record about commands, and when it cannot be (docs/audit-log.md)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import tempfile
import threading
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from biscuit_bridge import accept_terms, audit
from biscuit_bridge.__main__ import main
from biscuit_bridge.audit import AuditLog, Caller
from biscuit_bridge.ble_transport import BluetoothError
from biscuit_bridge.catalogue import INDEX
from biscuit_bridge.commands import CommandError
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.runner import FROM_INTERFACE, OVER_MQTT, Runner
from biscuit_bridge.scan_rota import LocalLine, ScanError
from biscuit_bridge.scans import Scan

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "audit-log.md"
USER = "0123456789abcdef" * 2
SOMEBODY = Caller(audit.INTERFACE, USER)
LOG = logging.getLogger("a test of the audit log")


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def file(tmp_path) -> Path:
    return tmp_path / "logs" / "audit.log"


def lines(file: Path) -> list[dict]:
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]


def of(key: str, event: str = audit.SENT, caller: Caller = SOMEBODY, **about: str) -> dict:
    return audit.of_command(event, INDEX[key], caller, **about)


# -- the record ----------------------------------------------------------------


def test_the_page_describes_every_field_and_every_word():
    text = PAGE.read_text(encoding="utf-8")
    named = {
        section: re.findall(r"^\| `([a-z_]+)` \|", body, re.M)
        for section, _, body in (part.partition("\n") for part in text.split("\n## "))
    }
    assert named["The fields"] == [*of("wardrive"), "repeats"]
    assert named["What became of it"] == [
        audit.REFUSED,
        audit.ATTEMPT,
        audit.SENT,
        audit.FAILED,
        audit.DONE,
        audit.TERMS_ACCEPTED,
    ]
    code = (REPO / "bridge/biscuit_bridge/runner.py").read_text(encoding="utf-8")
    for name in ("__init__.py", "boards.py", "coordinator.py"):
        code += (REPO / "custom_components/the_cookie_jar" / name).read_text(encoding="utf-8")
    code += (REPO / "bridge/biscuit_bridge/webui_app/server.py").read_text(encoding="utf-8")
    code += (REPO / "bridge/biscuit_bridge/commands.py").read_text(encoding="utf-8")
    assert named["Why it was not sent"] and all(
        f'"{word}"' in code for word in named["Why it was not sent"]
    )
    assert named["Who asked"] == [
        audit.INTERFACE,
        audit.PROXIED,
        audit.ACTION,
        audit.BUTTON,
        audit.MQTT,
    ]


def test_an_outcome_can_be_told_to_belong_to_its_attempt():
    first, second = (of("wardrive", audit.ATTEMPT, frame="CMD:wardrive:") for _ in range(2))
    failed = audit.outcome(first, audit.FAILED, "link_lost")
    assert failed["id"] == first["id"] != second["id"]
    assert (failed["event"], failed["detail"]) == ("failed", "link_lost")
    same = ("v", "node", "device", "command", "class", "source", "user", "frame")
    assert [failed[name] for name in same] == [first[name] for name in same]


@pytest.mark.parametrize("text", [None, "", "A Person", USER.upper(), USER + "\n", USER * 2, 5])
def test_only_an_id_of_home_assistant_is_a_user(text):
    assert audit.user_id(USER) == USER
    assert audit.user_id(text) is None


# -- the file ------------------------------------------------------------------


def test_a_new_file_is_its_owners_only_and_an_old_one_keeps_its_lines(file):
    before = os.umask(0)
    try:
        assert AuditLog(file, LOG).write(of("wardrive"))
    finally:
        os.umask(before)
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    old = '{"ts": "2026-12-01T00:00:00.000+00:00", "command": "atk_rickroll", "ok": true}\n'
    file.write_text(old, encoding="utf-8")
    assert AuditLog(file, LOG).write(of("wardrive"))
    assert file.read_text(encoding="utf-8").startswith(old) and len(lines(file)) == 2


def test_a_line_that_a_full_disk_cut_short_does_not_spoil_the_next(file, monkeypatch):
    log = AuditLog(file, LOG)
    assert log.write(of("atk_rickroll"))
    write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: write(fd, data[:20]))
    assert not log.write(of("atk_beacon_random"))
    monkeypatch.setattr(os, "write", write)
    assert log.write(of("atk_rickroll"))
    whole, cut, after = file.read_text(encoding="utf-8").splitlines()
    assert json.loads(whole)["command"] == json.loads(after)["command"] == "atk_rickroll"
    assert len(cut) == 20


def test_what_cannot_be_written_is_said_and_is_in_the_log_of_the_process(file, caplog):
    file.mkdir(parents=True)  # a folder where the file should be
    with caplog.at_level(logging.INFO):
        assert not AuditLog(file, LOG).write(of("atk_rickroll", audit.REFUSED))
    failure, line = caplog.records
    assert failure.levelname == "ERROR" and "audit write failed" in failure.getMessage()
    assert line.levelname == "WARNING" and '"atk_rickroll"' in line.getMessage()


def test_only_an_attack_is_a_warning_in_the_log_of_the_process(file, caplog):
    log = AuditLog(file, LOG)
    with caplog.at_level(logging.INFO):
        for key in ("wardrive", "portal_list", "sniff_pmkid", "atk_rickroll"):
            log.write(of(key))
    assert [r.levelname for r in caplog.records] == ["INFO", "INFO", "INFO", "WARNING"]


# -- a slow disk ---------------------------------------------------------------


class Disk:
    """Forces lines to disk only when it is told to."""

    def __init__(self, monkeypatch) -> None:
        self.asked, self.goes_on = threading.Event(), threading.Event()
        self.forced = 0
        monkeypatch.setattr(os, "fsync", self._fsync)

    def _fsync(self, _fd: int) -> None:
        self.forced += 1
        self.asked.set()
        assert self.goes_on.wait(10)


@pytest.fixture
def disk(monkeypatch):
    disk = Disk(monkeypatch)
    yield disk
    disk.goes_on.set()


def test_only_the_attempt_of_an_attack_is_forced_to_disk(file, disk):
    """Whether that is there decides whether it is sent. Nothing waits for the others."""
    disk.goes_on.set()
    log = AuditLog(file, LOG)
    for key in ("wardrive", "portal_list", "sniff_pmkid", "atk_rickroll"):
        attempt = of(key, audit.ATTEMPT)
        for entry in (attempt, audit.outcome(attempt, audit.SENT), of(key, audit.REFUSED)):
            assert log.write(entry)
    assert disk.forced == 1


def test_a_record_is_taken_while_another_is_being_written(file, disk):
    log = AuditLog(file, LOG)
    first = log.put(of("atk_rickroll", audit.ATTEMPT))
    writer = threading.Thread(target=log.drain)
    writer.start()
    assert disk.asked.wait(10)
    second = log.put(of("karma_stop"))
    log.drain()  # the other thread is at it, and this one goes on
    assert not first.done() and not second.done()
    disk.goes_on.set()
    writer.join(10)
    assert first.result(0) and second.result(0)
    assert [entry["command"] for entry in lines(file)] == ["atk_rickroll", "karma_stop"]


def test_a_record_that_comes_just_as_the_writer_is_done_is_written_too(file):
    """Whoever put it found the file taken, and has gone on."""
    log = AuditLog(file, LOG)

    class Taken:
        """A lock at whose release somebody else has just tried for it."""

        held = late = False

        def acquire(self, blocking: bool) -> bool:
            free, self.held = not self.held, True
            return free

        def release(self) -> None:
            if not self.late:
                self.late = True
                log.put(of("karma_stop"))
                log.drain()
            self.held = False

    log._writing = Taken()
    assert log.write(of("atk_rickroll"))
    assert [entry["command"] for entry in lines(file)] == ["atk_rickroll", "karma_stop"]


def test_nothing_is_left_behind_when_many_threads_write(file):
    log = AuditLog(file, LOG)

    def writes(name: str) -> None:
        for number in range(200):
            log.put(of("portal_list", device=f"{name}-{number}"))
            log.drain()

    threads = [threading.Thread(target=writes, args=(name,)) for name in "abcd"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    written = [entry["device"] for entry in lines(file)]
    assert len(written) == 800
    for name in "abcd":
        assert [d for d in written if d[0] == name] == [f"{name}-{n}" for n in range(200)]


def test_what_waits_has_a_limit(file, monkeypatch, caplog):
    monkeypatch.setattr(audit, "_MOST_WAITING", 2)
    log = AuditLog(file, LOG)
    taken = [log.put(of("atk_rickroll", device=str(number))) for number in range(3)]
    assert [written.done() for written in taken] == [False, False, True]
    assert taken[2].result(0) is False
    failure, line = caplog.records
    assert failure.levelname == "ERROR" and '"device": "2"' in line.getMessage()
    log.drain()
    assert [entry["device"] for entry in lines(file)] == ["0", "1"]


# -- the same scan, over and over ----------------------------------------------


def of_scan(log: AuditLog, came_to: str = audit.SENT, detail: str = "", **about) -> str:
    """An active scan, from its attempt on. Returns its id."""
    attempt = of("wardrive", audit.ATTEMPT, **about)
    assert log.write(attempt)
    assert log.write(audit.outcome(attempt, came_to, detail))
    return attempt["id"]


def test_an_active_scan_that_is_repeated_is_counted_and_written_once_an_hour(file):
    clock = Clock()
    log = AuditLog(file, LOG, clock=clock)
    for _ in range(130):  # every minute
        of_scan(log)
        clock.now += 60
    assert [(entry["event"], entry.get("repeats")) for entry in lines(file)] == [
        ("attempt", None),
        ("sent", None),
        ("attempt", 59),
        ("sent", None),
        ("attempt", 59),
        ("sent", None),
    ]


def test_one_that_ends_otherwise_is_written_with_its_attempt(file):
    log = AuditLog(file, LOG)
    ends = [("sent", ""), ("sent", ""), ("failed", "link_lost"), ("failed", "link_lost")]
    ends += [("failed", "internal_error"), ("sent", ""), ("sent", "")]
    ids = [of_scan(log, *end) for end in ends]
    assert [(r["id"], r["event"], r["detail"], r.get("repeats")) for r in lines(file)] == [
        (ids[0], "attempt", "", None),
        (ids[0], "sent", "", None),
        (ids[2], "attempt", "", 1),
        (ids[2], "failed", "link_lost", None),
        (ids[4], "attempt", "", 1),
        (ids[4], "failed", "internal_error", None),
        (ids[5], "attempt", "", None),
        (ids[5], "sent", "", None),
    ]


@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from([("sent", ""), ("failed", "link_lost"), ("failed", "cancelled")]),
            st.integers(0, 2500),  # until it is sent
            st.integers(0, 2500),  # until the next
            st.booleans(),  # whether the next starts before this one is over
        ),
        max_size=30,
    )
)
def test_an_attempt_and_its_outcome_are_both_there_or_neither(scans):
    """Or it would look as if the app had ended in between."""
    clock, put, waits = Clock(), [], None
    with tempfile.TemporaryDirectory() as folder:
        log = AuditLog(Path(folder) / "audit.log", LOG, clock=clock)
        for (event, detail), first, second, overlaps in scans:
            attempt = of("wardrive", audit.ATTEMPT)
            log.write(attempt)
            clock.now += first
            if waits is not None:
                log.write(waits)
            waits = audit.outcome(attempt, event, detail)
            if not overlaps:
                log.write(waits)
                waits = None
            clock.now += second
            put.append(attempt["id"])
        if waits is not None:
            log.write(waits)
        file = Path(folder) / "audit.log"
        written = lines(file) if file.exists() else []
    events = {}
    for entry in written:
        events.setdefault(entry["id"], []).append(entry["event"])
    assert all(e[0] == "attempt" and len(e) == 2 for e in events.values()), events
    # And every scan is there or counted, the last ones not in the file yet.
    counted = sum(entry.get("repeats", 0) for entry in written)
    counted += sum(run.repeats for run in log._runs.values())
    assert len(events) + counted == len(put)


@pytest.mark.parametrize(
    "other",
    [
        of("wardriveall"),
        of("wardrive", caller=Caller(audit.INTERFACE, "f" * 32)),
        of("wardrive", caller=Caller(audit.ACTION, USER)),
        of("wardrive", device="another"),
    ],
    ids=["another scan", "somebody else", "another way in", "another Biscuit"],
)
def test_what_differs_is_not_a_repeat(file, other):
    log = AuditLog(file, LOG)
    for entry in (of("wardrive"), other, of("wardrive"), other):
        assert log.write(entry)
    assert [entry["id"] for entry in lines(file)][1:] == [other["id"]]


def test_a_refusal_over_and_over_is_counted_too(file):
    log = AuditLog(file, LOG)
    for detail in ("not_accepted_over_mqtt",) * 3 + ("not_connected",):
        assert log.write(of("wardrive", audit.REFUSED, detail=detail))
    assert [(r["detail"], r.get("repeats")) for r in lines(file)] == [
        ("not_accepted_over_mqtt", None),
        ("not_connected", 2),
    ]


@pytest.mark.parametrize("key", ["atk_rickroll", "portal_list", "sniff_pmkid"])
def test_everything_else_is_written_each_time(file, key):
    log = AuditLog(file, LOG)
    for _ in range(3):
        assert log.write(of(key))
    assert len(lines(file)) == 3


def test_a_scan_that_could_not_be_written_is_not_taken_for_one_that_was(file):
    log = AuditLog(file, LOG)
    file.mkdir(parents=True)
    assert not log.write(of("wardrive"))
    file.rmdir()
    assert log.write(of("wardrive"))
    assert len(lines(file)) == 1


def test_what_is_remembered_has_a_limit(file):
    log = AuditLog(file, LOG)
    for number in range(300):
        of_scan(log, device=str(number))
        log.write(of("wardrive", audit.ATTEMPT, device=str(number)))  # held back
        log.write(of("wardrive", audit.ATTEMPT, device=f"{number} without an outcome"))
    assert [len(kept) for kept in (log._runs, log._open, log._held)] == [256] * 3


def test_terms_accepted_on_the_command_line_are_named_in_the_log(file, monkeypatch, capsys):
    cfg = BridgeConfig()
    cfg.attacks.audit_log = str(file)
    cfg.legal.acceptance_log = str(file.with_name("ledger"))
    monkeypatch.setattr(accept_terms, "load_config", lambda _path: cfg)
    monkeypatch.setattr("builtins.input", lambda _prompt: "ACCEPT")
    assert accept_terms.main(["--accept", "--by", "A Person"]) == 0
    [accepted] = lines(file.with_name("ledger"))
    [named] = lines(file)
    assert (named["event"], named["source"], named["node"]) == (
        "terms_accepted",
        "bridge_cli",
        "node-01",
    )
    assert (named["ts"], named["record_hash"]) == (accepted["accepted_at"], accepted["record_hash"])
    assert accepted["record_hash"] in capsys.readouterr().out


# -- the bridge ------------------------------------------------------------------


class Publisher:
    is_connected, profile, tier, shared_account, findings = False, "tls", "", False, ()

    def __init__(self) -> None:
        self.results: list[dict] = []

    def publish_command_result(self, result: dict) -> None:
        self.results.append(result)

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


class Link:
    is_connected = True

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fault: BaseException | None = None

    async def send(self, frame: str) -> None:
        if self.fault is not None:
            raise self.fault
        self.sent.append(frame)


@pytest.fixture
def bridge(file) -> Runner:
    """A bridge with every interlock open and a Biscuit connected."""
    cfg = BridgeConfig()
    cfg.attacks.enabled = True
    cfg.attacks.audit_log = str(file)
    cfg.legal.require_acceptance = False
    runner = Runner(cfg, Publisher())  # type: ignore[arg-type]
    runner._ble = Link()  # type: ignore[assignment]
    runner.connected = "02:00:00:00:00:01"
    return runner


def run(bridge: Runner, key: str, args: str = "", caller: Caller = SOMEBODY) -> str:
    """The error code, "" for none."""
    payload = {"command": "run", "key": key, "args": args, "confirm": key}
    return asyncio.run(bridge._attempt(payload, bridge._execute, payload, caller))


def test_a_record_says_who_asked_for_what_on_which_biscuit(bridge, file, monkeypatch):
    times = [f"2026-12-26T10:00:0{second}.000+00:00" for second in range(3)]
    monkeypatch.setattr(audit, "_now", iter(times).__next__)
    assert run(bridge, "atk_rickroll") == ""
    assert run(bridge, "atk_rickroll", caller=OVER_MQTT) == "attack_not_accepted_over_mqtt"
    attempt, sent, refused = lines(file)
    about = {
        "v": 2,
        "node": "node-01",
        "device": "02:00:00:00:00:01",
        "command": "atk_rickroll",
        "class": "attack",
    }
    assert attempt == {
        **about,
        "id": sent["id"],
        "ts": times[0],
        "event": "attempt",
        "source": "interface",
        "user": USER,
        "frame": bridge._ble.sent[0],
        "detail": "",
    }
    assert sent == {**attempt, "event": "sent", "ts": times[1]}
    assert (refused["source"], refused["user"], refused["frame"]) == ("mqtt", None, "")
    assert refused["id"] != sent["id"]


@pytest.mark.parametrize(
    ("fault", "code"),
    [
        (BluetoothError("bluetooth_failed", "about 02:00:00:00:00:01"), "bluetooth_failed"),
        (OSError("something with 02:00:00:00:00:01"), "internal_error"),
        (asyncio.CancelledError(), "internal_error"),
    ],
)
@pytest.mark.parametrize("key", ["atk_rickroll", "wardrive", "bond_clearall"])
def test_what_fails_on_the_way_is_not_on_record_as_sent(bridge, file, key, fault, code):
    bridge._ble.fault = fault
    assert run(bridge, key) == code
    attempt, failed = lines(file)
    assert (attempt["event"], failed["event"], failed["detail"]) == ("attempt", "failed", code)
    assert attempt["id"] == failed["id"]


def test_an_attack_that_cannot_be_put_on_record_is_not_sent(bridge, file):
    file.mkdir(parents=True)
    attacks = [key for key, spec in INDEX.items() if spec.attack and not spec.requires_args]
    assert attacks
    for key in attacks:
        if INDEX[key].one_of:
            continue
        assert run(bridge, key) == audit.AUDIT_UNAVAILABLE, key
    assert bridge._ble.sent == []
    assert bridge.pub.results[-1]["error"] == bridge.last_error == audit.AUDIT_UNAVAILABLE
    # Nothing else waits for the disk, a stop least of all.
    others = ["scan_all", "wardrive", "sniff_pmkid", "portal_list", "karma_stop", "stopscan"]
    for key in others:
        assert run(bridge, key) == "", key
    assert len(bridge._ble.sent) == len(others) and bridge.last_error == ""


def test_an_attack_waits_for_the_disk_and_nothing_else_does(bridge, file, disk, monkeypatch):
    sent = bridge._ble.sent

    async def scenario() -> None:
        def start(key: str) -> asyncio.Task[str]:
            payload = {"command": "run", "key": key, "confirm": key}
            return asyncio.ensure_future(
                bridge._attempt(payload, bridge._execute, payload, SOMEBODY)
            )

        attack = start("atk_rickroll")
        assert await asyncio.to_thread(disk.asked.wait, 10)
        # These can come from another door meanwhile. The disk still hangs.
        for key in ("karma_stop", "wardrive", "portal_list"):
            assert await start(key) == ""
        assert not attack.done() and len(sent) == 3
        disk.goes_on.set()
        assert await attack == ""
        assert len(sent) == 4
        # And not for ever.
        monkeypatch.setattr(audit, "WAIT_SECONDS", 0.01)
        disk.goes_on.clear()
        assert await start("atk_rickroll") == audit.AUDIT_UNAVAILABLE
        assert len(sent) == 4
        disk.goes_on.set()

    asyncio.run(scenario())
    *_, attempt, failed = lines(file)
    assert (attempt["event"], failed["event"]) == ("attempt", "failed")
    assert (attempt["id"], failed["detail"]) == (failed["id"], audit.AUDIT_UNAVAILABLE)


def test_an_attack_that_waited_does_not_go_to_another_biscuit(bridge, file, disk):
    first, second = bridge._ble, Link()

    async def scenario() -> None:
        payload = {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}
        attack = asyncio.ensure_future(bridge._execute(payload, SOMEBODY))
        assert await asyncio.to_thread(disk.asked.wait, 10)
        bridge._ble, bridge.connected = second, "02:00:00:00:00:02"
        first.fault = BluetoothError("bluetooth_failed", "it is gone")
        disk.goes_on.set()
        with pytest.raises(BluetoothError):
            await attack

    asyncio.run(scenario())
    assert second.sent == []
    assert [(r["event"], r["device"]) for r in lines(file)] == [
        ("attempt", "02:00:00:00:00:01"),
        ("failed", "02:00:00:00:00:01"),
    ]


def test_a_flood_of_refused_attacks_does_not_touch_the_disk_or_hold_up_a_stop(bridge, disk):
    async def scenario() -> None:
        for _ in range(500):
            await bridge.submit_command({"command": "run", "key": "atk_rickroll"}, OVER_MQTT)
        await bridge.submit_command({"command": "stop_scan"}, OVER_MQTT)
        loop = asyncio.create_task(bridge._command_loop())
        async with asyncio.timeout(10):
            while not bridge._ble.sent:
                await asyncio.sleep(0.01)
        loop.cancel()

    asyncio.run(scenario())
    assert bridge._ble.sent == ["CMD:stopscan:"] and disk.forced == 0


def test_who_asked_is_known_however_a_command_is_handed_over(bridge, file):
    scan = {"command": "run", "key": "wardriveall"}

    async def scenario() -> None:
        loop = asyncio.create_task(bridge._command_loop())
        await bridge.submit_command({"command": "run", "key": "wardrive"}, SOMEBODY)
        assert await bridge.carry_out(scan, SOMEBODY) == ""
        # One for a Biscuit behind Home Assistant is not about the one here.
        bridge.note_from_interface(
            audit.FAILED, "wardrive", SOMEBODY, "unreachable", node="", device="another"
        )
        loop.cancel()

    asyncio.run(scenario())
    assert {(r["source"], r["user"]) for r in lines(file)} == {("interface", USER)}
    assert [(r["event"], r["node"], r["device"]) for r in lines(file)] == [
        ("attempt", "node-01", "02:00:00:00:00:01"),
        ("sent", "node-01", "02:00:00:00:00:01"),
    ] * 2 + [("failed", "", "another")]


def test_a_scan_that_was_taken_back_or_no_longer_fits_is_on_record(bridge, file):
    """``LocalLine``: the app's own scans, on a Biscuit that does not answer in time."""

    async def scenario() -> None:
        scan = {"command": "run", "key": "wardrive"}
        waits = asyncio.ensure_future(bridge.carry_out(scan, SOMEBODY))
        await asyncio.sleep(0)
        waits.cancel()
        loop = asyncio.create_task(bridge._command_loop())
        answer = await bridge.carry_out(scan, SOMEBODY, objection=lambda: "taken_over")
        assert answer == "taken_over"
        bridge.connected = ""
        with pytest.raises(ScanError):
            await LocalLine(bridge, SOMEBODY).send(Scan("wardrive", ""))
        loop.cancel()

    asyncio.run(scenario())
    assert bridge._ble.sent == []
    assert [(r["event"], r["detail"], r["user"]) for r in lines(file)] == [
        ("refused", detail, USER) for detail in ("withdrawn", "taken_over", "not_connected")
    ]


@pytest.mark.parametrize(
    ("key", "args"),
    [
        ("atk_bt_airtag", "target=²"),
        ("atk_bt_airtag", "target=٣"),
        ("atk_bt_airtag", "target=256"),
        ("portal_start", "ssid=\ud800"),
        ("portal_remote", "ssid=Example,password=eight or more \udfff"),
    ],
)
def test_what_is_no_number_or_no_text_is_a_refusal_on_record(bridge, file, key, args):
    """And not a fault in the bridge, which would leave none."""
    assert run(bridge, key, args) == "bad_value"
    assert [(r["event"], r["detail"]) for r in lines(file)] == [("refused", "bad_value")]


PASSWORD = "a-made-up-passphrase"


@pytest.mark.parametrize("fault", [None, OSError("no link")], ids=["sent", "failed"])
@pytest.mark.parametrize(
    ("key", "more"), [("portal_remote", ""), ("portal_download", ",file=page.html")]
)
def test_a_password_reaches_the_biscuit_and_nothing_else(bridge, file, caplog, key, more, fault):
    bridge._ble.fault = fault
    with caplog.at_level(logging.DEBUG):
        run(bridge, key, f"ssid=Example,password={PASSWORD}{more}")
        run(bridge, key, f"ssid=Example,password={PASSWORD}{more}", OVER_MQTT)
        run(bridge, key, f"ssid=Example,password={PASSWORD}{more},wrong=1", FROM_INTERFACE)
    if fault is None:
        [frame] = bridge._ble.sent
        assert PASSWORD in frame
        assert bridge.pub.results[0]["sent"] == lines(file)[0]["frame"]
    assert "password=(hidden)" in lines(file)[0]["frame"]
    said = [file.read_text(encoding="utf-8"), caplog.text, json.dumps(bridge.pub.results)]
    said.append(json.dumps(bridge.state_snapshot(), default=str))
    assert [PASSWORD in text for text in said] == [False] * 4


def test_nothing_that_only_listens_is_on_record(bridge, file):
    assert run(bridge, "scan_all") == run(bridge, "stopscan") == ""
    with pytest.raises(CommandError, match="unknown_key"):
        asyncio.run(bridge._execute({"command": "run", "key": "nonsense"}))
    assert not file.exists()


def test_the_bluetooth_library_never_writes_a_command_to_the_log(tmp_path, monkeypatch):
    """At DEBUG it writes each one in full, with the password that is in it."""
    monkeypatch.setattr(logging, "basicConfig", lambda level, **_: logging.root.setLevel(level))
    before = logging.root.level, logging.getLogger("bleak").level
    try:
        for level, of_library in (("DEBUG", logging.INFO), ("ERROR", logging.ERROR)):
            main(["--config", str(tmp_path / "none.toml"), "--log-level", level])
            assert logging.root.level == getattr(logging, level)
            assert logging.getLogger("bleak.backends").getEffectiveLevel() == of_library
    finally:
        logging.root.setLevel(before[0])
        logging.getLogger("bleak").setLevel(before[1])
