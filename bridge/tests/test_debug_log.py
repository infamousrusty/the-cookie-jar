"""The debug log (``debug_log.py``, ADR-0084): what gets into it, and who may have it."""

from __future__ import annotations

import ast
import asyncio
import json
import logging
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hypothesis import given
from hypothesis import strategies as st

from biscuit_bridge import audit, debug_log
from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER, REMOTE_USER_ID_HEADER
from biscuit_bridge.debug_log import DebugLog, Said, shape
from biscuit_bridge.transports.link import LinkLost
from biscuit_bridge.webui import build_app
from biscuit_bridge.webui_app.server import WRITE_HEADER

PACKAGE = Path(debug_log.__file__).parent
log = logging.getLogger("biscuit_bridge.somewhere")
HOME = "Smith home"
USER = "0123456789abcdef0123456789abcdef"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def gathered(write, **options) -> str:
    async def main() -> str:
        debug = DebugLog(**options)
        debug.switch_on(60)
        try:
            write()
            return debug.file().decode()
        finally:
            debug.switch_off()

    return asyncio.run(main())


def test_only_what_is_known_to_be_harmless_is_shown():
    device = "d_01HZXW7Q2N4T6V8Y0A1B2C3D4E"

    def write() -> None:
        log.debug("%s heard %s, %d dBm, %s", device, HOME, -50, Said("in_use"))
        log.info("error %s and %s", LinkLost(HOME), "TimeoutError")
        log.warning("a list %s, %r, %s", [HOME], HOME, None)
        try:
            raise ValueError(HOME)
        except ValueError:
            log.exception("it failed for %s", HOME)

    text = gathered(write)
    assert "Smith" not in text and "home" not in text
    assert f"somewhere: {device} heard <10 characters>, -50 dBm, in_use\n" in text
    assert "error LinkLost and TimeoutError\n" in text
    assert "a list <list>, '<10 characters>', None\n" in text
    assert "it failed for <10 characters> [ValueError at test_debug_log.py:" in text


@pytest.mark.parametrize(
    ("message", "args", "shown"),
    [
        ("%d of a text", (HOME,), "a message that could not be shown"),
        ("%s and %s", (HOME,), "a message that could not be shown"),
        ("named %(who)s", ({"who": HOME},), "<a message with named parts>"),
        (LinkLost(HOME), (), "<not a text>"),
    ],
)
def test_a_message_that_does_not_fit_gives_nothing_away(message, args, shown):
    async def main() -> str:
        # Never switched on, so with the machine's own clock its lines would be too old
        # to keep on one that has been up for hours.
        debug = DebugLog(clock=Clock())
        debug.emit(logging.LogRecord(log.name, logging.INFO, "", 0, message, args, None))
        return debug.file().decode()

    text = asyncio.run(main())
    assert text.endswith(f"INFO    somewhere: {shown}\n") and "Smith" not in text


def test_a_line_of_a_device_is_shown_by_its_shape():
    said = "WD:AP ts=12345 bssid=02:AA:00:00:00:01 ssid_hex=536d697468 rssi=-40 ch=11 auth=WPA2"
    assert shape(said) == (
        "WD:AP ts=00000 bssid=00:XX:00:00:00:00 ssid_hex=000x000000 rssi=-00 ch=00 auth=WPA2"
    )
    assert shape("New Station:\x1b[0m Größe") == "Xxx Station:?[0x Xx??x"
    assert shape("x" * 1000).endswith("… (1000 characters)")


def test_the_version_of_a_firmware_is_shown_and_an_address_is_not():
    assert [debug_log.version(one) for one in ("v2.2.2", "1.17", "192.0.2.1", "Smith", None)] == [
        "v2.2.2", "1.17", "000.0.0.0", "Xxxxx", "-",
    ]  # fmt: skip


@given(st.text(max_size=60))
def test_no_other_word_of_a_line_gets_through(text):
    shown = shape(text)
    assert len(shown) == len(text) and shown.isascii() and shown.isprintable()
    at = 0
    for word in debug_log._PIECE.findall(text):
        here, at = shown[at : at + len(word)], at + len(word)
        assert word in debug_log._WORDS or not any(ch.isalnum() and ch not in "xX0" for ch in here)
    assert at == len(text)


def test_every_message_has_its_words_from_the_source():
    """The log shows them as they are, so none may be put together out of anything else."""
    calls = 0
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
            levels = ("debug", "info", "warning", "error", "critical", "exception", "log")
            if name not in ("log", "_log", "logger") or node.func.attr not in levels:
                continue
            calls += 1
            words = node.args[1 if node.func.attr == "log" else 0]
            assert isinstance(words, ast.Constant) and isinstance(words.value, str), (
                f"{path.name}:{node.lineno}"
            )
    assert calls > 100


def test_it_leaves_the_ordinary_log_as_it_was(caplog):
    logger = logging.getLogger(debug_log.ROOT)
    before = logger.level, list(logger.handlers)

    async def main() -> None:
        debug = DebugLog()
        debug.switch_on(60)
        assert log.isEnabledFor(logging.DEBUG)
        debug.switch_on(30)  # once more, from the beginning
        assert logger.handlers.count(debug) == 1
        debug.switch_off()
        debug.switch_off()

    asyncio.run(main())
    assert (logger.level, logger.handlers) == before


def test_what_it_gathers_does_not_come_out_with_the_ordinary_log():
    """The outputs have a level of their own, because that of the loggers changes."""
    source = (PACKAGE / "__main__.py").read_text(encoding="utf-8")
    assert "output.setLevel(level)" in source and "handlers=[output]" in source


def test_it_ends_by_itself_and_forgets():
    async def main() -> None:
        clock = Clock()
        debug = DebugLog(clock=clock)
        for wrong in (0, -1, debug_log.LONGEST_S + 1):
            with pytest.raises(ValueError):
                debug.switch_on(wrong)
        assert debug.status()["on"] is False and debug.file() == b""
        debug.switch_on(1)
        log.debug("something")
        assert debug.status()["seconds_left"] == 1
        await asyncio.sleep(1.1)
        assert debug.status() | {"bytes": 0} == {
            "on": False, "seconds_left": None, "lines": 1, "bytes": 0, "left_out": 0,
            "longest": 3600,
        }  # fmt: skip
        log.debug("nobody hears this")
        assert b"something" in debug.file() and b"nobody" not in debug.file()
        clock.now += debug_log.KEPT_S + 1
        assert debug.file() == b"" and debug.status()["lines"] == 0

    asyncio.run(main())


def test_the_oldest_lines_make_room():
    def write() -> None:
        for number in range(100):
            log.debug("line %d", number)

    text = gathered(write, max_bytes=1000)
    assert len(text) < 1300
    assert "line 99\n" in text and "line 10\n" not in text
    assert "0 older lines" not in text and " older lines were left out" in text


def test_it_says_how_things_stand_and_not_why_it_could_not():
    assert "FACT    now: board d_1: ready\n" in gathered(
        lambda: None, facts=lambda: ["board d_1: ready"]
    )

    def broken():
        raise RuntimeError(HOME)

    text = gathered(lambda: None, facts=broken)
    assert "they could not be gathered (RuntimeError)" in text and "Smith" not in text


# -- the routes ----------------------------------------------------------------------

ROUTES = [
    ("GET", "", None),
    ("POST", "/on", {"minutes": 5}),
    ("POST", "/off", {}),
    ("POST", "/download", {}),
]


class StubRunner:
    devices = ()

    def __init__(self) -> None:
        self.noted: list[tuple[str, str, str | None, str]] = []

    def state_snapshot(self):
        return {"transport": "ble", "counts": {}}

    def note(self, key, kind, caller, detail=""):
        self.noted.append((key, kind, caller.user, detail))


def serve(scenario):
    async def main():
        runner, debug = StubRunner(), DebugLog()
        headers = {WRITE_HEADER: "1", REMOTE_USER_ID_HEADER: USER}
        async with TestClient(TestServer(build_app(runner, (), debug=debug))) as client:

            async def call(method, path, body=None, **more):
                address = "/app/api/debug-log" + path
                async with client.request(
                    method, address, json=body, headers={**headers, **more}
                ) as resp:
                    raw = await resp.read()
                    is_json = resp.content_type == "application/json"
                    return resp, json.loads(raw) if is_json else raw.decode()

            try:
                await scenario(call, runner, debug)
            finally:
                debug.switch_off()

    asyncio.run(main())


def test_an_administrator_switches_it_on_saves_it_and_is_on_record():
    async def scenario(call, runner, debug):
        resp, state = await call("GET", "")
        assert (resp.status, state["on"], state["lines"]) == (200, False, 0)
        resp, answer = await call("POST", "/download", {})
        assert (resp.status, answer) == (409, {"error": "debug_log_empty"})
        resp, state = await call("POST", "/on", {"minutes": 5})
        assert (resp.status, state["on"]) == (200, True) and 295 <= state["seconds_left"] <= 300
        log.debug("something")
        resp, text = await call("POST", "/download", {})
        assert "something" in text
        assert resp.headers["Content-Disposition"] == 'attachment; filename="cookie-jar-debug.txt"'
        assert "sandbox" in resp.headers["Content-Security-Policy"]
        assert resp.headers["Cache-Control"] == "no-store"
        _, state = await call("POST", "/off", {})
        assert state["on"] is False and state["lines"]
        assert [(key, kind, who) for key, kind, who, _ in runner.noted] == [
            ("debug_log.on", "debug", USER),
            ("debug_log.download", "debug", USER),
            ("debug_log.off", "debug", USER),
        ]
        assert runner.noted[0][3] == "5 min"

    serve(scenario)


def test_nobody_else_can_and_nothing_else_is_taken():
    async def scenario(call, runner, debug):
        for method, path, body in ROUTES:
            resp, answer = await call(method, path, body, **{REMOTE_USER_GROUPS_HEADER: "users"})
            assert (resp.status, answer) == (403, {"error": "admin_required"})
        for method, path, body in ROUTES[1:]:
            resp, _ = await call(method, path, body, **{WRITE_HEADER: ""})
            assert resp.status == 403
        for body in ({}, {"minutes": 0}, {"minutes": 61}, {"minutes": True}, {"minutes": "5"},
                     {"minutes": 5, "path": "/data"}):  # fmt: skip
            resp, _ = await call("POST", "/on", body)
            assert resp.status == 400
        assert debug.status()["on"] is False and runner.noted == []

    serve(scenario)


def test_the_record_is_one_of_the_audit_log(tmp_path):
    entry = audit.record(audit.DONE, "debug_log.on", "debug", audit.Caller("interface", USER))
    path = tmp_path / "audit.log"
    assert audit.AuditLog(path, logging.getLogger("test")).write(entry)
    assert json.loads(path.read_text())["command"] == "debug_log.on"
