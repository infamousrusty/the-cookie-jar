"""Switching the upload receiver on from the interface, and why there is none.

The Supervisor is a stand-in that keeps an app's options and ports as the real one does: it
takes each as a whole.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer

from biscuit_bridge import receiver_switch
from biscuit_bridge.access import WRITE_HEADER
from biscuit_bridge.receiver_admin import ReceiverAdmin
from biscuit_bridge.receiver_switch import (
    PORT,
    PortTaken,
    ReceiverSwitch,
    why_stopped,
)
from biscuit_bridge.supervisor import Access, ServiceUnavailable, Way
from biscuit_bridge.webui import build_app

WRITE = {WRITE_HEADER: "1"}


class Supervisor:
    def __init__(self, port: int | None = None) -> None:
        self.options: dict[str, Any] = {"receiver_enabled": False, "node_id": "kitchen"}
        self.network: dict[str, Any] | None = {PORT: port, "8444/tcp": 18444}
        self.asked: list[tuple[str, str]] = []
        self.status = 200

    def __call__(self, _access, method, path, _timeout, body=None, *, limit=0):
        self.asked.append((method, path))
        if path.endswith("/info"):
            about = {"options": self.options, "network": self.network, "slug": "x"}
            return self.status, json.dumps({"data": about}).encode()
        if path.endswith("/options") and self.status == 200:
            self.options, self.network = body["options"], body["network"]
        return self.status, b"{}"


ACCESS = Access(Way(token="t"))


def _switch(supervisor: Supervisor, taken: tuple[int, ...] = ()) -> ReceiverSwitch:
    return ReceiverSwitch(ACCESS, exchange=supervisor, answers=lambda port: port in taken)


def test_switching_it_on_gives_it_a_port_and_leaves_everything_else():
    supervisor = Supervisor()
    switch = _switch(supervisor)
    switch.turn_on()
    assert supervisor.options == {"receiver_enabled": True, "node_id": "kitchen"}
    assert supervisor.network == {PORT: 8443, "8444/tcp": 18444}
    assert switch.port() == 8443
    switch.turn_off()
    assert supervisor.options["receiver_enabled"] is False
    assert supervisor.network == {PORT: None, "8444/tcp": 18444}


def test_a_port_that_somebody_chose_stays_and_is_not_tried():
    supervisor = Supervisor(port=9443)
    # It answers, because it is the receiver itself.
    _switch(supervisor, taken=(9443, 8443)).turn_on()
    assert supervisor.network is not None and supervisor.network[PORT] == 9443


def test_a_port_that_is_taken_changes_nothing():
    supervisor = Supervisor()
    with pytest.raises(PortTaken):
        _switch(supervisor, taken=(8443,)).turn_on()
    assert supervisor.options["receiver_enabled"] is False
    assert ("POST", "/addons/self/options") not in supervisor.asked


@pytest.mark.parametrize("answer", [(500, b""), (200, b"[]"), (200, b'{"data": {"options": 1}}')])
def test_settings_that_cannot_be_read_are_not_written(answer):
    asked = []

    def exchange(_access, method, path, *_a, **_k):
        asked.append(method)
        return answer

    with pytest.raises(ServiceUnavailable):
        ReceiverSwitch(ACCESS, exchange=exchange, answers=lambda _p: False).turn_on()
    assert asked == ["GET"]


def test_the_reason_why_there_is_no_receiver(tmp_path):
    socket = tmp_path / "admin.sock"
    assert why_stopped(socket) == {}
    reason = tmp_path / "stopped"
    reason.write_text("certificate_missing\nno \x1b[31mfile\n", encoding="utf-8")
    assert why_stopped(socket) == {"code": "certificate_missing", "text": "no [31mfile"}
    reason.write_text("crashed\n", encoding="utf-8")
    assert why_stopped(socket) == {"code": "crashed", "text": ""}
    for odd in ("", "Not A Code\nx", "x" * 5000):
        reason.write_text(odd, encoding="utf-8")
        assert why_stopped(socket) == {}
    reason.write_bytes(b"\xff\xfe\n")
    assert why_stopped(socket) == {}


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def _page(monkeypatch, supervisor, body, *, admin=None, access=ACCESS, taken=()):
    restarted = []

    class Switch(ReceiverSwitch):
        def __init__(self, given):
            super().__init__(given, exchange=supervisor, answers=lambda port: port in taken)

        def restart(self):
            restarted.append(True)

    monkeypatch.setattr("biscuit_bridge.webui_app.server.ReceiverSwitch", Switch)

    async def scenario():
        client = TestClient(TestServer(build_app(StubRunner(), (), admin, access=access)))
        await client.start_server()
        try:
            return await body(client), restarted
        finally:
            await client.close()

    return asyncio.run(scenario())


def test_the_page_switches_it_on_and_then_the_app_starts_again(monkeypatch):
    supervisor = Supervisor()

    async def body(client):
        async with client.get("/app/api/receiver") as resp:
            assert await resp.json() == {"enabled": False, "port": None, "can_switch": True}
        async with client.post(
            "/app/api/receiver/switch", json={"on": True, "port": 9443}, headers=WRITE
        ) as resp:
            assert (resp.status, await resp.json()) == (202, {"restarting": True})
        await asyncio.sleep(1.3)

    _, restarted = _page(monkeypatch, supervisor, body)
    assert restarted == [True]
    assert supervisor.options["receiver_enabled"] is True
    assert supervisor.network is not None and supervisor.network[PORT] == 9443


@pytest.mark.parametrize(
    ("sent", "headers", "status", "code"),
    [
        ({"on": True}, {}, 403, "missing_request_header"),
        ({"on": "yes"}, WRITE, 400, "invalid_enabled"),
        ({"on": True, "port": 80}, WRITE, 400, "invalid_port"),
        ({"on": True, "port": True}, WRITE, 400, "invalid_port"),
        ({"on": True, "node_id": "x"}, WRITE, 400, "unknown_field"),
        ({"on": True}, WRITE, 409, "port_taken"),
    ],
)
def test_what_is_wrong_with_a_switch_changes_nothing(monkeypatch, sent, headers, status, code):
    supervisor = Supervisor()

    async def body(client):
        async with client.post("/app/api/receiver/switch", json=sent, headers=headers) as resp:
            assert (resp.status, (await resp.json())["error"]) == (status, code)

    _, restarted = _page(monkeypatch, supervisor, body, taken=(8443,))
    assert restarted == []
    assert supervisor.options["receiver_enabled"] is False


def test_without_a_supervisor_there_is_nothing_to_switch(monkeypatch):
    async def body(client):
        async with client.post(
            "/app/api/receiver/switch", json={"on": True}, headers=WRITE
        ) as resp:
            assert (resp.status, await resp.json()) == (409, {"error": "no_supervisor"})

    _page(monkeypatch, Supervisor(), body, access=Access())


def test_the_page_says_why_there_is_no_receiver(monkeypatch, tmp_path):
    (tmp_path / "stopped").write_text("certificate_unusable\nno such key\n", encoding="utf-8")

    async def body(client):
        async with client.get("/app/api/receiver") as resp:
            assert await resp.json() == {
                "enabled": True,
                "reachable": False,
                "stopped": {"code": "certificate_unusable", "text": "no such key"},
                "port": 8443,
                "can_switch": True,
            }

    admin = ReceiverAdmin(str(tmp_path / "admin.sock"))
    _page(monkeypatch, Supervisor(port=8443), body, admin=admin)


def test_the_port_is_the_manifests_and_every_reason_has_words():
    yaml = pytest.importorskip("yaml")
    repo = Path(__file__).resolve().parents[2]
    manifest = yaml.safe_load((repo / "addon" / "config.yaml").read_text(encoding="utf-8"))
    assert receiver_switch.PORT in manifest["ports"]
    script = (repo / "addon" / "receiver.sh").read_text(encoding="utf-8")
    codes = set(re.findall(r"\brefuse ([a-z_]+) ", script))
    assert codes == {"options_unusable", "certificate_not_made", "certificate_missing"}
    # What the receiver itself and s6's finish script leave.
    codes |= {"configuration_refused", "certificate_unusable", "state_unusable", "cannot_start"}
    codes |= {"crashed"}
    page = (repo / "bridge/biscuit_bridge/webui_app/static/app.js").read_text(encoding="utf-8")
    assert [code for code in sorted(codes) if f"  {code}: " not in page] == []
