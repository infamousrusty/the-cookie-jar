"""The app's own entry in Home Assistant's sidebar (``supervisor.offer_sidebar_entry``).

Switched on once for an installation and never again, so that an operator who
switches it off has the last word. The Supervisor is a real HTTP server on
loopback, so what is under test includes what the app sends it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from biscuit_bridge import __main__ as entry_point
from biscuit_bridge import supervisor
from biscuit_bridge.config import BridgeConfig, load

TOKEN = "supervisor-token-0123456789abcdef"


class _Supervisor:
    def __init__(self) -> None:
        self.status = 200
        self.requests: list[tuple[str, str, str | None, object]] = []
        self.answered = threading.Event()
        self.go_on = threading.Event()  # cleared: applied, but the answer waits
        self.go_on.set()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                assert self.headers["Content-Type"] == "application/json"
                outer.requests.append(
                    (self.command, self.path, self.headers.get("Authorization"), json.loads(body))
                )
                outer.go_on.wait(10)
                answer = b'{"result": "ok", "data": {}}'
                self.send_response(outer.status)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)
                outer.answered.set()

            def log_message(self, *_args) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def hassio():
    instance = _Supervisor()
    yield instance
    instance.close()


@pytest.fixture
def done(tmp_path):
    return tmp_path / "sidebar-entry-added"


def offer(hassio, done, token: str | None = TOKEN) -> bool:
    return supervisor.offer_sidebar_entry(
        token, done, host="127.0.0.1", port=hassio.port, timeout=5
    )


def test_the_entry_is_switched_on_once(hassio, done, caplog):
    with caplog.at_level(logging.INFO, logger="biscuit_bridge.supervisor"):
        assert offer(hassio, done) is True
        assert offer(hassio, done) is False
        assert offer(hassio, done) is False
    # Its own options, and nothing in them but the one setting.
    assert hassio.requests == [
        ("POST", "/addons/self/options", f"Bearer {TOKEN}", {"ingress_panel": True})
    ]
    assert stat.S_IMODE(done.stat().st_mode) == 0o600
    # The operator is told once, and how to undo it. The token is not logged.
    [record] = caplog.records
    assert "Show in sidebar" in record.getMessage()
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500])
def test_a_refusal_is_tried_again_at_the_next_start(hassio, done, status, caplog):
    hassio.status = status
    with caplog.at_level(logging.INFO, logger="biscuit_bridge.supervisor"):
        assert offer(hassio, done) is False
    assert not done.exists()
    assert f"HTTP {status}" in caplog.text
    hassio.status = 200
    assert offer(hassio, done) is True


def test_no_answer_is_not_asked_again(hassio, done, caplog):
    """The Supervisor may have done it all the same, and been overruled by the operator since."""
    hassio.go_on.clear()
    with caplog.at_level(logging.INFO, logger="biscuit_bridge.supervisor"):
        assert (
            supervisor.offer_sidebar_entry(
                TOKEN, done, host="127.0.0.1", port=hassio.port, timeout=0.2
            )
            is False
        )
    hassio.go_on.set()
    assert done.exists()
    assert "Show in sidebar" in caplog.text
    assert offer(hassio, done) is False
    assert len(hassio.requests) == 1


def test_a_supervisor_that_is_not_there_is_asked_at_the_next_start(hassio, done):
    hassio.close()
    assert offer(hassio, done) is False
    assert not done.exists()


def test_without_a_supervisor_nothing_happens(hassio, done):
    assert offer(hassio, done, token=None) is False
    assert offer(hassio, done, token="") is False
    assert hassio.requests == []
    assert not done.exists()


def test_nothing_is_asked_when_it_could_not_be_remembered(hassio, tmp_path):
    """Otherwise the entry would come back at every start, whatever the operator chose."""
    assert offer(hassio, tmp_path / "missing" / "marker") is False
    assert hassio.requests == []


def test_the_marker_is_a_path_and_absent_by_default(tmp_path):
    path = tmp_path / "bridge.toml"
    path.write_text("[privacy]\nmac_mode = 'truncated'\n", encoding="utf-8")
    assert load(str(path)).homeassistant.sidebar_marker == ""
    path.write_text(
        "[privacy]\nmac_mode = 'truncated'\n[homeassistant]\nsidebar_marker = true\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="sidebar_marker"):
        load(str(path))


@pytest.mark.parametrize("configured", [True, False])
def test_the_bridge_offers_it_at_start_only_when_configured(monkeypatch, done, configured):
    calls: list[tuple] = []
    offered = threading.Event()

    def record(token, marker):
        calls.append((token, marker))
        offered.set()

    class FakeRunner:
        def __init__(self, *_a, **_k) -> None:
            pass

        async def run(self) -> int:
            if configured:
                await asyncio.to_thread(offered.wait, 5)
            return 0

    monkeypatch.setattr(entry_point, "offer_sidebar_entry", record)
    monkeypatch.setattr(entry_point, "Runner", FakeRunner)
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    cfg = BridgeConfig()
    cfg.webui.enabled = False
    cfg.homeassistant.sidebar_marker = str(done) if configured else ""
    assert asyncio.run(entry_point._amain(cfg)) == 0
    assert calls == ([(TOKEN, done)] if configured else [])
