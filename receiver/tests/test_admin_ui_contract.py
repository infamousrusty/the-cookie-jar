"""The admin UI's node management, against the real receiver.

The bridge's own tests (``bridge/tests/test_receiver_admin.py``) drive the UI in
front of a stand-in for the receiver. This file removes the stand-in: the real
service on a real Unix socket, the real UI application in front of it, and a
real upload with the credential the UI handed out. It also pins the values the
two packages must agree on, which neither can import from the other at run
time (they ship as separate programs).
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from service_helpers import (
    CSV_UPLOAD,
    INGEST_PATH,
    bearer,
    cleanup,
    make_config,
    run,
    short_directory,
)

from biscuit_bridge import receiver_admin
from biscuit_bridge.access import WRITE_HEADER
from biscuit_bridge.receiver_admin import ReceiverAdmin
from biscuit_bridge.webui import build_app
from wardrive_receiver import security
from wardrive_receiver.service import admin as receiver_api
from wardrive_receiver.service.server import Service
from wardrive_receiver.service.settings import AdminConfig

WRITE = {WRITE_HEADER: "1"}
SERVICE_SOURCES = Path(receiver_api.__file__).resolve().parent


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def _with_ui(tmp_path, body, **ingest):
    """Run ``body(ui, upload)`` with the UI in front of a running receiver.

    ``upload(token)`` sends one capture to the real upload endpoint and returns
    the HTTP status.
    """
    root = short_directory()
    config = replace(
        make_config(tmp_path, **ingest), admin=AdminConfig(socket=root / "run" / "admin.sock")
    )

    async def scenario():
        service = Service(config)
        await service.start()
        ui = TestClient(
            TestServer(build_app(StubRunner(), (), ReceiverAdmin(str(config.admin.socket))))
        )
        await ui.start_server()

        async def upload(token: str) -> int:
            url = f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
            headers = {**bearer(token), "Content-Type": "text/csv"}
            async with ui.session.post(url, data=CSV_UPLOAD, headers=headers) as response:
                return response.status

        try:
            return await body(ui, upload)
        finally:
            await ui.close()
            await service.stop()

    try:
        return run(scenario())
    finally:
        cleanup(root)


async def _json(response) -> tuple[int, dict]:
    return response.status, await response.json()


def test_a_node_registered_in_the_ui_can_upload_until_it_is_revoked(tmp_path):
    async def body(ui, upload):
        async with ui.get("/app/api/receiver") as resp:
            status, empty = await _json(resp)
        assert status == 200 and empty["reachable"] is True and empty["sources"] == []

        async with ui.post(
            "/app/api/receiver/nodes",
            json={"name": "  North   gate ", "quota_per_hour": 5},
            headers=WRITE,
        ) as resp:
            status, issued = await _json(resp)
            assert resp.headers["Cache-Control"] == "no-store"
        assert status == 201
        node, token = issued["source_id"], issued["token"]
        assert security.token_is_strong(token)
        assert await upload(token) == 200
        assert await upload("x" * len(token)) == 401

        async with ui.get("/app/api/receiver") as resp:
            _, listed = await _json(resp)
        assert listed["sources"] == [
            {"source_id": node, "name": "North gate", "enabled": True, "quota_per_hour": 5}
        ]
        assert listed["status"]["sources"] == 1 and listed["status"]["uploads"] == 1
        assert listed["status"]["observations"] == 2
        # The credential is in the one answer that issued it and nowhere else.
        assert token not in str(listed)

        async with ui.post(f"/app/api/receiver/nodes/{node}/rotate", headers=WRITE) as resp:
            status, rotated = await _json(resp)
        assert status == 200 and rotated["source_id"] == node and rotated["token"] != token
        assert await upload(token) == 401
        assert await upload(rotated["token"]) == 200

        async with ui.patch(
            f"/app/api/receiver/nodes/{node}", json={"enabled": False}, headers=WRITE
        ) as resp:
            assert await _json(resp) == (200, {"source_id": node})
        # A disabled node is answered like an unknown one: 401, no detail.
        assert await upload(rotated["token"]) == 401
        async with ui.get("/app/api/receiver") as resp:
            assert (await resp.json())["sources"][0]["enabled"] is False

        async with ui.patch(
            f"/app/api/receiver/nodes/{node}",
            json={"enabled": True, "quota_per_hour": security.MAX_SOURCE_QUOTA_PER_HOUR},
            headers=WRITE,
        ) as resp:
            assert resp.status == 200
        assert await upload(rotated["token"]) == 200

        async with ui.delete(f"/app/api/receiver/nodes/{node}", headers=WRITE) as resp:
            assert await _json(resp) == (200, {"source_id": node})
        assert await upload(rotated["token"]) == 401
        async with ui.delete(f"/app/api/receiver/nodes/{node}", headers=WRITE) as resp:
            assert await _json(resp) == (404, {"error": "source_not_found"})

    _with_ui(tmp_path, body)


def test_the_receivers_refusals_reach_the_ui_as_codes_it_knows(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "MAX_SOURCE_COUNT", 1)

    async def body(ui, upload):
        async with ui.post("/app/api/receiver/nodes", json={"name": "one"}, headers=WRITE) as resp:
            status, first = await _json(resp)
        assert status == 201
        async with ui.post("/app/api/receiver/nodes", json={"name": "two"}, headers=WRITE) as resp:
            assert await _json(resp) == (409, {"error": "maximum_sources"})
        absent = "0" * 16
        assert absent != first["source_id"]
        async with ui.post(f"/app/api/receiver/nodes/{absent}/rotate", headers=WRITE) as resp:
            assert await _json(resp) == (404, {"error": "source_not_found"})
        async with ui.patch(
            f"/app/api/receiver/nodes/{absent}", json={"enabled": False}, headers=WRITE
        ) as resp:
            assert await _json(resp) == (404, {"error": "source_not_found"})

    _with_ui(tmp_path, body)


def test_the_ui_and_the_receiver_agree_on_limits_and_formats():
    assert receiver_admin.MAX_NAME_LENGTH == security.MAX_SOURCE_NAME_LENGTH
    assert receiver_admin.MAX_QUOTA_PER_HOUR == security.MAX_SOURCE_QUOTA_PER_HOUR
    assert receiver_admin._SOURCE_ID.pattern == receiver_api._SOURCE_ID.pattern
    # The UI refuses a create or rotate answer whose token does not look like
    # one: every token the receiver can issue must look like one.
    for _ in range(200):
        assert receiver_admin._TOKEN.fullmatch(security.generate_token())
    # A request the UI lets through fits the receiver's own body limit.
    assert receiver_admin.MAX_NAME_LENGTH * 4 + 256 < receiver_api._MAX_BODY_BYTES


def test_the_ui_knows_every_refusal_the_receiver_can_send_it():
    """A new error code in the receiver must be added to the UI's list.

    An unknown code is shown as a generic refusal, so nothing breaks; this is
    what stops the list going stale without anyone deciding that.
    """
    source = "".join(
        (SERVICE_SOURCES / name).read_text(encoding="utf-8") for name in ("admin.py", "receiver.py")
    )
    sent = set(re.findall(r'(?:AdminError|_fail)\(\s*\d+,\s*"([a-z_]+)"', source))
    assert {"invalid_name", "source_not_found", "state_not_written"} <= sent
    # Refusals the UI's own checks make unreachable: it sends well-formed JSON
    # with known fields only.
    unreachable = {"invalid_json", "unknown_field"}
    assert sent - unreachable <= receiver_admin._KNOWN_ERRORS
    # Refusals raised by the credential registry rather than the API layer.
    assert {"maximum_sources"} <= receiver_admin._KNOWN_ERRORS
