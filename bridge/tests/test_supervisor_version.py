"""Whether the Supervisor names a user's groups (``supervisor.GroupsFromSupervisor``).

It does from a version on, so the app asks for the version. The Supervisor is a
real HTTP server on loopback, so what is under test includes what it is sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from biscuit_bridge import __main__ as entry_point
from biscuit_bridge import supervisor
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.supervisor import (
    Access,
    GroupsFromSupervisor,
    ServiceUnavailable,
    Way,
    installed_version,
)

TOKEN = "supervisor-token-0123456789abcdef"


@pytest.fixture
def hassio():
    """``answer`` is the status and the body; ``asked`` what it was asked."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            server.asked.append((self.path, self.headers.get("Authorization")))
            status, body = server.answer
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def ask(hassio, token: str = TOKEN) -> tuple[int, ...]:
    way = Way(token=token, host="127.0.0.1", port=hassio.server_address[1])
    return installed_version(Access(*[way] if token else []), timeout=5)


@pytest.mark.parametrize(
    ("said", "version"),
    [
        ("2026.10.4", (2026, 10, 4)),
        ("2026.12.0", (2026, 12, 0)),
        ("2027.01.1.dev0301", (2027, 1, 1)),
    ],
)
def test_the_version_is_asked_for_with_the_apps_token(hassio, said, version):
    hassio.answer = 200, {"result": "ok", "data": {"supervisor": said, "arch": "amd64"}}
    assert ask(hassio) == version
    assert hassio.asked == [("/info", f"Bearer {TOKEN}")]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ((403, {"result": "error"}), supervisor.UNREACHABLE),
        ((200, b"<html>"), supervisor.MALFORMED),
        ((200, {"result": "ok", "data": {}}), supervisor.MALFORMED),
        ((200, {"result": "ok", "data": {"supervisor": None}}), supervisor.MALFORMED),
        ((200, {"result": "ok", "data": {"supervisor": "latest"}}), supervisor.MALFORMED),
        ((200, {"result": "ok", "data": {"supervisor": " 2026.10.4"}}), supervisor.MALFORMED),
    ],
)
def test_an_answer_without_a_version_is_none(hassio, answer, reason):
    hassio.answer = answer
    with pytest.raises(ServiceUnavailable) as refusal:
        ask(hassio)
    assert refusal.value.reason == reason


def test_without_a_token_nobody_is_asked(hassio):
    with pytest.raises(ServiceUnavailable) as refusal:
        ask(hassio, "")
    assert refusal.value.reason == supervisor.NO_SUPERVISOR
    assert hassio.asked == []


@pytest.mark.parametrize(
    ("version", "names"),
    [
        ((2026, 3, 0), False),
        ((2026, 10, 3), False),
        ((2026, 9, 12), False),
        ((2026, 10, 4), True),
        ((2026, 11, 0), True),
        ((2027, 1, 0), True),
    ],
)
def test_the_groups_are_the_supervisors_from_one_version_on(version, names):
    assert asyncio.run(GroupsFromSupervisor(lambda: version)()) is names


def test_it_is_asked_again_until_it_is_new_enough_and_then_never(caplog):
    """The Supervisor updates itself, and the app is not restarted for that."""
    now = [100.0]
    answers = [
        ServiceUnavailable(supervisor.UNREACHABLE),
        (2026, 10, 3),
        (2026, 10, 3),
        (2026, 12, 0),
    ]
    asked = []

    def version():
        answer = answers[len(asked)]
        asked.append(now[0])
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def go():
        names_groups = GroupsFromSupervisor(version, clock=lambda: now[0])
        found = []
        for _ in range(12):
            # Several requests at once, as a page makes them, ask once.
            found.append(set(await asyncio.gather(*(names_groups() for _ in range(3)))))
            now[0] += GroupsFromSupervisor.AGAIN / 2
        return found

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(go()) == [{False}] * 6 + [{True}] * 6
    assert asked == [100.0, 115.0, 130.0, 145.0]
    # Said once for each reason, with the version it takes.
    assert [("2026.10.4 or later" in line, "2026.10.3" in line) for line in caplog.messages] == [
        (True, False),
        (True, True),
    ]
    assert TOKEN not in caplog.text


def test_the_bridge_gives_the_interface_the_supervisors_word(monkeypatch):
    from biscuit_bridge import webui

    given = {}

    async def start(*_args, names_groups, **_more):
        given["names"] = await names_groups()
        return None

    class FakeRunner:
        def __init__(self, *_a, **_k) -> None:
            pass

        async def run(self) -> int:
            return 0

    def version(access):
        given["ways"] = access.ways
        return (2026, 10, 4)

    monkeypatch.setattr(webui, "start", start)
    monkeypatch.setattr(entry_point, "Runner", FakeRunner)
    monkeypatch.setattr(supervisor, "installed_version", version)
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    cfg = BridgeConfig()
    cfg.webui.enabled = True
    assert asyncio.run(entry_point._amain(cfg)) == 0
    assert given == {"names": True, "ways": (Way(token=TOKEN),)}
