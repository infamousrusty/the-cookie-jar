"""The receiver's support diagnostics on their way to a browser.

The receiver builds the document from its own allow-list. What is tested here
is the second one, in the admin UI: whatever the receiver answers, only named
values of the expected kind reach the download, and no value is free text.
The stand-in receiver here is hostile on purpose. That the real receiver's
document passes through whole is tested against the real service in
``receiver/tests/test_service_diagnostics.py``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import shutil
import tempfile
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import biscuit_bridge  # noqa: E402
from biscuit_bridge import receiver_diagnostics  # noqa: E402
from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.receiver_admin import ReceiverAdmin  # noqa: E402
from biscuit_bridge.receiver_diagnostics import project  # noqa: E402
from biscuit_bridge.supervisor import Access, Way  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402
from biscuit_bridge.webui_app import server as ui_server  # noqa: E402

WRITE = {WRITE_HEADER: "1"}
STATIC = Path(ui_server.__file__).parent / "static"

DOCUMENT = {
    "schema": 1,
    "generated_at": "2026-12-15T16:20:00+00:00",
    "versions": {
        "python": "3.13.1",
        "implementation": "CPython",
        "aiohttp": "3.14.4",
        "sqlite": "3.46.1",
        "index_schema": "8",
        "machine": "aarch64",
    },
    "listener": {
        "bind": "all_interfaces",
        "port": 8443,
        "tls": True,
        "require_https": True,
        "trusted_proxies": 1,
        "max_payload_bytes": 10485760,
        "max_concurrent": 2,
        "aggregate_per_minute": 120,
        "body_timeout_seconds": 120.0,
    },
    "storage": {
        "max_archive_bytes": 8589934592,
        "min_free_bytes": 2147483648,
        "retention_days": 14,
        "remember_devices_days": 90,
        "quarantine_days": 14,
    },
    "events": {"first_seen": False, "max_per_upload": 20, "home_assistant_details": False},
    "process": {
        "uptime_seconds": 3600,
        "accepted_since_start": 7,
        "replayed_since_start": 1,
        "archive_bytes": 524288000,
        "free_bytes": 17179869184,
        "refusing_uploads": "no",
    },
    "nodes": {"registered": 2, "enabled": 1},
    "newer_data": {"index": 0, "nodes": 0, "searches": 2, "lookups": 0},
    "retention": {
        "ran_at": "2026-12-15T16:00:00+00:00",
        "cutoff": "2026-12-01T16:00:00+00:00",
        "complete": True,
        "uploads_purged": 3,
        "bytes_freed": 4096,
        "quarantine_expired": 0,
    },
    "index": {"uploads": 41, "observations": 123456, "integrity_warnings": 0},
    "quarantine": {"entries": 3, "bytes": 9000},
    "files": {"index_bytes": 1048576, "index_wal_bytes": 4096},
    "unavailable": [],
    "audited": True,
}

# Things that must never reach a downloaded document, whatever sends them.
SECRETS = (
    "AA:BB:CC:DD:EE:FF",
    "home-network",
    "54.9876",
    "/data/receiver",
    "North gate",
    "tok_",
    "192.0.2.7",
    "<script>",
)


class StubRunner:
    def state_snapshot(self) -> dict:
        return {
            "name": "Node",
            "transport": "ble",
            "counts": {},
            # More than the document may carry: only the three named fields go.
            "connection": {
                "profile": "plain",
                "tier": "plain",
                "shared_account": False,
                "host": "broker.lan",
                "password": "hunter2",
            },
        }


class Receiver:
    """A stand-in admin socket that answers every request with ``answer``."""

    def __init__(self, answer: object = None, status: int = 200) -> None:
        self.answer = DOCUMENT if answer is None else answer
        self.status = status
        self.calls: list[tuple[str, str]] = []

    async def handle(self, request: web.Request) -> web.Response:
        self.calls.append((request.method, request.path))
        return web.json_response(self.answer, status=self.status)


def _serve(body, receiver: Receiver | None = None, *, enabled: bool = True, running: bool = True):
    """Run ``body(ui, admin, receiver)`` with the UI in front of the stand-in."""
    receiver = receiver or Receiver()

    async def main():
        root = Path(tempfile.mkdtemp(prefix="cj-"))
        socket_path = str(root / "admin.sock")
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", receiver.handle)
        backend = web.AppRunner(app)
        await backend.setup()
        if running:
            await web.UnixSite(backend, socket_path).start()
        admin = ReceiverAdmin(socket_path) if enabled else None
        access = Access(Way(socket="/run/made-up.sock"), Way(token="made-up"))
        access.took(access.ways[1])
        ui = TestClient(TestServer(build_app(StubRunner(), (), admin, access=access)))
        await ui.start_server()
        try:
            return await body(ui, admin, receiver)
        finally:
            await ui.close()
            await backend.cleanup()
            shutil.rmtree(root, ignore_errors=True)

    return asyncio.run(main())


# -- the projection -------------------------------------------------------------


def test_a_well_formed_document_passes_through_whole():
    assert project(copy.deepcopy(DOCUMENT)) == DOCUMENT


def test_the_projection_names_every_section_it_passes():
    assert set(receiver_diagnostics.SECTIONS) | {
        "schema",
        "generated_at",
        "unavailable",
        "audited",
    } == set(DOCUMENT)
    for name, fields in receiver_diagnostics._SECTIONS.items():
        assert set(fields) == set(DOCUMENT[name]), name


def test_anything_the_receiver_adds_is_dropped():
    answer = copy.deepcopy(DOCUMENT)
    answer["sources"] = [{"name": "North gate", "source_id": "0123456789abcdef"}]
    answer["data_dir"] = "/data/receiver"
    answer["latest_upload"] = {"mac": "AA:BB:CC:DD:EE:FF", "ssid": "home-network"}
    answer["index"]["radio_types"] = {"home-network": 3}
    answer["listener"]["host"] = "192.0.2.7"
    answer["nodes"]["names"] = ["North gate"]
    answer["versions"]["hostname"] = "attic-pi"
    assert project(answer) == DOCUMENT


@pytest.mark.parametrize(
    ("section", "field", "hostile"),
    [
        # Text where a version belongs: free text, a path, markup, too long.
        ("versions", "python", "3.13.1 on /data/receiver"),
        ("versions", "aiohttp", "<script>alert(1)</script>"),
        ("versions", "sqlite", "AA:BB:CC:DD:EE:FF"),
        ("versions", "machine", "x" * 41),
        ("versions", "implementation", ""),
        ("versions", "index_schema", 8),
        # A timestamp that is not exactly one, or has something after it.
        ("retention", "ran_at", "2026-12-15T16:00:00+00:00 home-network"),
        ("retention", "cutoff", "yesterday"),
        ("retention", "ran_at", "2026-12-15T16:00:00+01:00"),
        # The bind is a kind, never an address.
        ("listener", "bind", "192.0.2.7"),
        ("listener", "bind", "LOOPBACK"),
        # Numbers that are not counts.
        ("listener", "port", "8443"),
        ("listener", "port", True),
        ("listener", "trusted_proxies", ["192.0.2.7"]),
        ("nodes", "registered", -1),
        ("nodes", "enabled", 1.5),
        ("newer_data", "index", "99 in /data/receiver"),
        ("index", "uploads", {"North gate": 1}),
        ("process", "archive_bytes", None),
        ("listener", "body_timeout_seconds", float("inf")),
        ("listener", "body_timeout_seconds", float("nan")),
        ("listener", "body_timeout_seconds", -1),
        ("listener", "body_timeout_seconds", "120"),
        ("listener", "body_timeout_seconds", True),
        # Flags that are not flags.
        ("listener", "tls", "yes"),
        ("listener", "require_https", 1),
        ("retention", "complete", "true"),
    ],
)
def test_a_value_of_the_wrong_kind_becomes_null_and_nothing_else_changes(section, field, hostile):
    answer = copy.deepcopy(DOCUMENT)
    answer[section][field] = hostile
    expected = copy.deepcopy(DOCUMENT)
    expected[section][field] = None
    projected = project(answer)
    assert projected == expected
    assert json.dumps(projected)  # still a document that can be written out


def test_a_section_that_is_missing_or_not_a_mapping_is_null():
    for broken in (None, "index", ["uploads", 41], 41, True):
        answer = copy.deepcopy(DOCUMENT)
        answer["index"] = broken
        assert project(answer)["index"] is None
    answer = copy.deepcopy(DOCUMENT)
    del answer["retention"]
    assert project(answer)["retention"] is None


def test_only_known_part_names_are_listed_as_unavailable():
    answer = copy.deepcopy(DOCUMENT)
    answer["unavailable"] = ["files", "/data/receiver", "index", 5, None, "North gate", "index"]
    # Known names only, each once, in a fixed order.
    assert project(answer)["unavailable"] == ["index", "files"]
    for broken in ("index", {"index": True}, None, 3):
        answer["unavailable"] = broken
        assert project(answer)["unavailable"] == []


def test_audited_is_true_only_when_the_receiver_said_exactly_that():
    for said, shown in ((True, True), (False, False), ("true", False), (1, False), (None, False)):
        answer = copy.deepcopy(DOCUMENT)
        answer["audited"] = said
        assert project(answer)["audited"] is shown
    answer = copy.deepcopy(DOCUMENT)
    del answer["audited"]
    assert project(answer)["audited"] is False


def test_a_bad_schema_or_time_is_null():
    for field, bad in (("schema", "1"), ("schema", -1), ("schema", True), ("generated_at", "now")):
        answer = copy.deepcopy(DOCUMENT)
        answer[field] = bad
        assert project(answer)[field] is None


def test_an_answer_made_only_of_secrets_yields_a_document_with_none_of_them():
    hostile = {
        name: dict.fromkeys(fields, secret)
        for (name, fields), secret in zip(
            receiver_diagnostics._SECTIONS.items(), SECRETS * 2, strict=False
        )
    }
    hostile.update(schema="/data/receiver", generated_at="North gate", unavailable=list(SECRETS))
    hostile["audited"] = "tok_abc"
    text = json.dumps(project(hostile))
    for secret in SECRETS:
        assert secret not in text
    # The shape is intact: every section is there, every value is null.
    projected = project(hostile)
    assert all(
        value is None
        for name in receiver_diagnostics.SECTIONS
        for value in projected[name].values()
    )


# -- the route --------------------------------------------------------------------


def test_the_download_is_a_file_holding_the_projected_document(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_admin")
    hostile = copy.deepcopy(DOCUMENT)
    hostile["sources"] = [{"name": "North gate"}]
    hostile["versions"]["python"] = "/data/receiver"
    receiver = Receiver(hostile)

    async def body(ui, _admin, _receiver):
        async with ui.post("/app/api/receiver/diagnostics", headers=WRITE) as resp:
            return resp.status, dict(resp.headers), await resp.json(), await resp.text()

    status, headers, document, text = _serve(body, receiver)
    assert status == 200
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Disposition"] == (
        'attachment; filename="cookie-jar-receiver-diagnostics.json"'
    )
    assert headers["Content-Type"].startswith("application/json")
    assert headers["X-Content-Type-Options"] == "nosniff"
    expected = copy.deepcopy(DOCUMENT)
    expected["versions"]["python"] = None
    assert document == {
        "kind": "cookie-jar-receiver-support-diagnostics",
        "app_version": biscuit_bridge.__version__,
        "connection": {"profile": "plain", "tier": "plain", "shared_account": False},
        "supervisor": "tcp",
        "receiver": expected,
    }
    assert "North gate" not in text and "/data/receiver" not in text
    assert "broker.lan" not in text and "hunter2" not in text and "made-up" not in text
    # One request to the receiver, and the one that is meant.
    assert receiver.calls == [("GET", "/v1/diagnostics")]
    assert "receiver support diagnostics made for the admin UI" in caplog.text


@pytest.mark.parametrize(
    "headers",
    [{}, {WRITE_HEADER: "0"}, {**WRITE, "Sec-Fetch-Site": "cross-site"}],
)
def test_a_page_on_another_site_cannot_cause_a_document_to_be_made(headers):
    """Each one made is written to the receiver's audit trail: that is a write."""

    async def body(ui, _admin, receiver):
        async with ui.post("/app/api/receiver/diagnostics", headers=headers) as resp:
            return resp.status, receiver.calls

    status, calls = _serve(body)
    assert status == 403
    assert calls == []


def test_the_document_cannot_be_fetched_with_a_plain_link():
    async def body(ui, _admin, receiver):
        async with ui.get("/app/api/receiver/diagnostics") as resp:
            return resp.status, receiver.calls

    status, calls = _serve(body)
    assert status == 405
    assert calls == []


def test_without_a_receiver_there_are_no_diagnostics_to_download():
    async def body(ui, _admin, _receiver):
        async with ui.post("/app/api/receiver/diagnostics", headers=WRITE) as resp:
            return resp.status, await resp.json(), resp.headers.get("Content-Disposition")

    assert _serve(body, enabled=False) == (404, {"error": "receiver_not_enabled"}, None)


def test_a_receiver_that_is_down_is_an_error_not_an_empty_file():
    async def body(ui, _admin, _receiver):
        async with ui.post("/app/api/receiver/diagnostics", headers=WRITE) as resp:
            return resp.status, await resp.json(), resp.headers.get("Content-Disposition")

    assert _serve(body, running=False) == (503, {"error": "receiver_unavailable"}, None)


@pytest.mark.parametrize(
    ("status", "answer", "expected"),
    [
        (500, {"error": "/data/receiver is broken"}, (502, {"error": "receiver_error"})),
        (200, ["not", "an", "object"], (503, {"error": "receiver_bad_response"})),
    ],
)
def test_a_refusal_or_a_malformed_answer_is_a_known_code(status, answer, expected):
    async def body(ui, _admin, _receiver):
        async with ui.post("/app/api/receiver/diagnostics", headers=WRITE) as resp:
            return resp.status, await resp.json()

    assert _serve(body, Receiver(answer, status)) == expected


# -- the front end ------------------------------------------------------------------


def test_the_page_asks_for_the_document_as_a_guarded_write_and_saves_it_as_a_file():
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'api("POST", "api/receiver/diagnostics")' in script
    assert '"GET", "api/receiver/diagnostics"' not in script
    # The name the page saves under is the name the server gives.
    assert f'saveAsFile("{ui_server.DIAGNOSTICS_FILENAME}"' in script
    # Saved through a link the shared helpers build, never written into the page.
    helpers = (STATIC / "ui.js").read_text(encoding="utf-8")
    assert 'link.setAttribute("download", filename)' in helpers
    assert "URL.revokeObjectURL(url)" in helpers
