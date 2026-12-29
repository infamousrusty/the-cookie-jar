"""The admin UI's wardrive data views: the path from a browser to the receiver's index.

Same arrangement as ``test_receiver_admin.py``: the real UI application, in
front of a stand-in for the receiver on a real Unix socket. These tests pin
what crosses that boundary in each direction: which browser input is refused
before it reaches the socket, what is rebuilt and sent on, what of the
receiver's answers reaches a browser, who is allowed to ask, and how an
original upload is streamed.

That the stand-in matches the real receiver is tested in
``receiver/tests/test_admin_ui_contract.py``.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import access, receiver_admin, receiver_data  # noqa: E402
from biscuit_bridge.access import (  # noqa: E402
    REMOTE_USER_GROUPS_HEADER,
    REMOTE_USER_ID_HEADER,
    WRITE_HEADER,
    admin_refusal,
)
from biscuit_bridge.receiver_admin import ReceiverAdmin  # noqa: E402
from biscuit_bridge.receiver_errors import ReceiverError, ReceiverUnavailable  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402
from biscuit_bridge.webui_app import build_shell_app  # noqa: E402

WRITE = {WRITE_HEADER: "1"}
UPLOAD = "0123456789abcdef0123456789abcdef"
# Which observation a page means when it writes on one.
PLACE = {"upload_id": UPLOAD, "source_row": 3}
ACTOR = "a" * 32
SHA = "ab" * 32
PAYLOAD = b"MAC,SSID\nAA:BB:CC:DD:EE:FF,net\n"
SEARCH = "c" * 32
LOOKUP = "d" * 32
FINDING = "e" * 32
EXPORT_BODY = b"id,mac\r\n7,REDACTED\r\n"


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def _page(items: list[dict]) -> dict:
    return {"items": items, "page": 1, "page_size": 50, "total": len(items), "pages": 1}


class FakeData:
    """The receiver's data routes, in memory, answering with extra fields to drop."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, object, dict]] = []
        self.override: Callable[[web.Request], web.StreamResponse] | None = None
        self.original_headers = {
            "X-Upload-Sha256": SHA,
            "X-Upload-Format": "csv",
            "Content-Type": "application/octet-stream",
        }
        self.original_body = PAYLOAD
        self.rebuild: dict = {"state": "running", "uploads": 9, "done": 2, "path": "/data"}
        # When set, the original is sent in these chunks with no declared length.
        self.stream_chunks: list[bytes] | None = None
        self.search = {
            "id": SEARCH,
            "name": "Wi-Fi",
            "filters": {"radio_type": "WIFI", "has_gps": "1"},
            "updated_at": "2026-12-16T05:00:00+00:00",
            "owner": "not on the allow-list",
        }
        self.export_headers = {
            "X-Export-Sha256": SHA,
            "X-Export-Format": "csv",
            "X-Export-Profile": "share_safe",
            "X-Export-Rows": "1",
            "X-Export-Matched": "3",
            "Content-Type": "application/octet-stream",
        }
        self.export_body = EXPORT_BODY
        self.lookup = {
            "id": LOOKUP,
            "name": "Rules",
            "kind": "classification_rules",
            "origin": "remote",
            "enabled": True,
            "url": "https://raw.githubusercontent.com/a/b/main/r.json",
            "expected_sha256": SHA,
            "pinned": True,
            "sha256": SHA,
            "refreshed_at": "2026-12-16T05:00:00+00:00",
            "entry_count": 1,
            "status": "ready",
            "entries": [{"id": "not passed on"}],
        }
        self.signatures = {
            "lookup_sha256": SHA,
            "entries": {"oui": 3, "company_ids": 2, "service_uuids": 1, "rules": 2, "x": 9},
            "rules": [
                {
                    "id": "wifi-ap",
                    "technology": "WIFI",
                    "category": "WIFI_ACCESS_POINT",
                    "confidence": 0.7,
                    "match": [
                        {"field": "SSID", "operator": "present", "extra": 1},
                        {"field": "Type", "operator": "contains", "value": "v" * 300},
                    ],
                    "origin": "built_in",
                    "path": "/data",
                }
            ],
            "rules_total": 2,
            "lookup_sets": [
                {
                    "id": 1,
                    "sha256": SHA,
                    "first_used_at": "t",
                    "entries": {"oui": 3, "company_ids": 2, "service_uuids": 1, "rules": 2},
                    "current": True,
                    "summary_json": "{}",
                }
            ],
        }

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        return app

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        body = json.loads(raw) if raw else None
        self.calls.append(
            (request.method, request.path, dict(request.rel_url.query), body, dict(request.headers))
        )
        if self.override is not None:
            return self.override(request)
        method, path = request.method, request.path
        observation = {
            "id": 7,
            "upload_id": UPLOAD,
            "timestamp": "2026-10-12T00:01:00",
            "radio_type": "WIFI",
            "detection_category": "UNCLASSIFIED",
            "mac": "AA:BB:CC:DD:EE:FF",
            "ssid": "net",
            "rssi": -58.0,
            "latitude": 54.5,
            "longitude": float("inf"),  # not finite: must not reach JSON as Infinity
            "advertising_data": "f" * 9000,
            "review_status": "new",
            "map_excluded": 0,
            "lookup_set_id": 3,  # not on the allow-list
            "archive_relative_path": "incoming/x",
            "raw": {"MAC": "AA:BB:CC:DD:EE:FF", "nested": {"a": 1}, "": "empty key", "k" * 200: 1},
        }
        if (method, path) == ("GET", "/v1/data/stats"):
            return web.json_response(
                {
                    "uploads": 1,
                    "observations": 2,
                    "mapped_observations": 1,
                    "archive_bytes": 100,
                    "index_bytes": 200,
                    "max_archive_bytes": 1000,
                    "integrity_warnings": 0,
                    "retention_days": 14,
                    "remember_devices_days": 0,
                    "devices": 2,
                    "groups": {"networks": 1, "personal": 1},
                    "latest_upload": {
                        "upload_id": UPLOAD,
                        "received_at": "t",
                        "record_count": 2,
                        "format": "csv",
                        "archive_relative_path": "incoming/x",
                    },
                    "radio_types": {"WIFI": 1, "BLE": 1, "BAD": "x"},
                    "detection_categories": {"UNCLASSIFIED": 2},
                    "data_dir": "/data/receiver",
                }
            )
        if (method, path) == ("GET", "/v1/data/health"):
            return web.json_response(
                {
                    "integrity": {
                        "ok": True,
                        "check": "quick_check",
                        "results": ["ok"],
                        "foreign_key_violations": 0,
                        "schema_version": 10,
                        "path": "/data",
                    },
                }
            )
        if (method, path) == ("POST", "/v1/data/reindex"):
            return web.json_response(
                {"indexed": 1, "missing": 0, "quarantined": 0, "deferred": 0, "paths": ["/x"]}
            )
        if (method, path) == ("POST", "/v1/data/rebuild"):
            return web.json_response(self.rebuild, status=202)
        if (method, path) == ("GET", "/v1/data/rebuild"):
            return web.json_response(self.rebuild)
        if (method, path) == ("GET", "/v1/data/uploads"):
            return web.json_response(
                _page(
                    [
                        {
                            "upload_id": UPLOAD,
                            "format": "csv",
                            "sha256": SHA,
                            "archive_relative_path": "incoming/2026/x",
                        }
                    ]
                )
            )
        if (method, path) == ("GET", f"/v1/data/uploads/{UPLOAD}"):
            return web.json_response(
                {
                    "upload_id": UPLOAD,
                    "archive_relative_path": "incoming/x",
                    "source_metadata": {"device": "Biscuit", "list": [1, 2]},
                }
            )
        if (method, path) == ("DELETE", f"/v1/data/uploads/{UPLOAD}"):
            return web.json_response({"upload_id": UPLOAD, "deleted": True})
        if (method, path) == ("POST", f"/v1/data/uploads/{UPLOAD}/original"):
            if self.stream_chunks is None:
                return web.Response(body=self.original_body, headers=self.original_headers)
            response = web.StreamResponse(headers=self.original_headers)
            response.enable_chunked_encoding()
            await response.prepare(request)
            for chunk in self.stream_chunks:
                await response.write(chunk)
            await response.write_eof()
            return response
        if (method, path) == ("GET", "/v1/data/observations"):
            return web.json_response(_page([observation]))
        if (method, path) == ("GET", "/v1/data/observations/7"):
            return web.json_response(observation)
        if (method, path) == ("PATCH", "/v1/data/observations/7"):
            return web.json_response({"id": 7, "updated": True})
        if (method, path) == ("GET", "/v1/data/devices"):
            return web.json_response(
                _page([{"technology": "WIFI", "mac": "AA", "observations": 1, "secret": "x"}])
            )
        if (method, path) == ("GET", "/v1/data/devices/profile"):
            return web.json_response(
                {
                    "summary": {
                        "technology": "WIFI",
                        "mac": "AA",
                        "observations": 1,
                        "raw_json": "{}",
                    },
                    "sources": [{"name": "Van", "observations": 1, "upload_id": UPLOAD}],
                    "history": [{"id": 7, "rssi": -50.0, "note": "private"}],
                }
            )
        finding = {
            **dict.fromkeys(receiver_data.FINDING_FIELDS, "x"),
            "key": FINDING,
            "confidence": 0.6,
            "subject": "private",
        }
        if (method, path) == ("GET", "/v1/data/findings"):
            counts = {
                "statuses": {"new": 1},
                "severities": {"high": 1},
                "modules": {"wifi": 1},
                "waiting": 0,
                "sql": "SELECT",
            }
            return web.json_response({**_page([finding]), "counts": counts})
        if (method, path) == ("GET", f"/v1/data/findings/{FINDING}"):
            said = {
                **dict.fromkeys(receiver_data.FINDING_SAID_FIELDS, "x"),
                "reasons": [{"text": "It is stronger", "effect": 0.1, "secret": 1}],
                "facts": {"protected": ["one", "two"], "count": 2, "deep": {"a": 1}},
                "observations": [7, True, "8"],
                "finding_id": "private",
            }
            return web.json_response(
                {
                    **finding,
                    "could_be": ["A guest network", 3],
                    "missing": [],
                    "said_by": [said],
                    "notes": [{"at": "x", "actor": ACTOR, "text": "Go.", "path": "/data"}],
                    "uploads_held": 1,
                }
            )
        if (method, path) == ("PATCH", f"/v1/data/findings/{FINDING}"):
            return web.json_response({"key": FINDING, "updated": True})
        if (method, path) == ("GET", "/v1/data/detection"):
            module = {
                **dict.fromkeys(receiver_data.MODULE_FIELDS, "x"),
                "rules": [{**dict.fromkeys(receiver_data.RULE_FIELDS, "x"), "sql": "SELECT"}],
                "path": "/data",
            }
            about = {"modules": [module], "last_run": "now", "waiting": 2}
            return web.json_response({**about, "decisions_readable": True, "dir": "/data"})
        if (method, path) == ("GET", "/v1/data/sessions"):
            return web.json_response(
                {"items": [{"upload_id": UPLOAD, "mapped_observations": 1, "x": 1}], "total": 1}
            )
        if (method, path) == ("GET", "/v1/data/audit"):
            return web.json_response(
                _page(
                    [
                        {
                            "id": 1,
                            "created_at": "t",
                            "action": "delete_upload",
                            "target_type": "upload",
                            "target_id": UPLOAD,
                            "details": {"actor": ACTOR, "nested": {"x": 1}},
                            "details_json": "{}",
                        }
                    ]
                )
            )
        if (method, path) == ("GET", "/v1/data/map/summary"):
            box = {"south": 54.0, "west": -1.5, "north": 55.0, "east": -1.0, "note": "private"}
            return web.json_response({"total": 9, "bounds": box, "sql": "SELECT"})
        if (method, path) == ("GET", "/v1/data/map/tracks"):
            drive = {
                "upload_id": UPLOAD,
                "received_at": "2026-12-14T00:00:00+00:00",
                "distance_m": 1200,
                "segments": [[[54.0, -1.5], [54.01, -1.5]]],
                "source_name": "private",
            }
            return web.json_response({"items": [drive], "more": False, "sql": "SELECT"})
        if (method, path) == ("GET", "/v1/data/map/view") and request.query["zoom"] == "5":
            cell = {"latitude": 54.0, "longitude": -1.5, "count": 7, "radio_types": {"WIFI": 7}}
            return web.json_response(
                {
                    "cells": [
                        {**cell, "ssid": "private"},
                        {**cell, "latitude": None},
                        {**cell, "longitude": 181},
                        "nonsense",
                    ],
                    "in_view": 7,
                    "sql": "SELECT",
                }
            )
        if (method, path) == ("GET", "/v1/data/map/view"):
            point = {key: observation[key] for key in receiver_data.MAP_FIELDS if key != "id"}
            return web.json_response(
                {
                    "items": [
                        {**point, "id": 1, "longitude": -1.5, "note": "private"},
                        # No real position: never drawn.
                        {**point, "id": 2, "latitude": 91.0, "longitude": 0.0},
                        {**point, "id": 3, "latitude": "54", "longitude": 1.0},
                        {**point, "id": 4, "latitude": True, "longitude": 1.0},
                        {**point, "id": 5, "latitude": None, "longitude": None},
                    ],
                    "in_view": 9,
                    "truncated": True,
                    "sql": "SELECT",
                }
            )
        if (method, path) == ("GET", "/v1/data/searches"):
            return web.json_response({"items": [self.search], "limit": 50, "path": "/data"})
        if (method, path) == ("POST", "/v1/data/searches"):
            return web.json_response({**self.search, **body}, status=201)
        if (method, path) == ("PUT", f"/v1/data/searches/{SEARCH}"):
            return web.json_response({**self.search, **body})
        if (method, path) == ("DELETE", f"/v1/data/searches/{SEARCH}"):
            return web.json_response({"id": SEARCH, "deleted": True})
        if (method, path) == ("POST", "/v1/data/export"):
            return web.Response(body=self.export_body, headers=self.export_headers)
        if (method, path) == ("GET", "/v1/data/lookups"):
            built_in = {
                "id": "built-in-ieee-oui",
                "name": "Built-in IEEE OUI assignments",
                "kind": "ieee_oui",
                "origin": "built_in",
                "enabled": True,
                "status": "offline",
            }
            return web.json_response({"items": [built_in, self.lookup], "dir": "/data"})
        if (method, path) == ("POST", "/v1/data/lookups"):
            return web.json_response(self.lookup, status=201)
        if (method, path) == ("PUT", f"/v1/data/lookups/{LOOKUP}"):
            return web.json_response(self.lookup)
        if (method, path) == ("DELETE", f"/v1/data/lookups/{LOOKUP}"):
            return web.json_response({"id": LOOKUP, "deleted": True})
        if (method, path) == ("GET", "/v1/data/signatures"):
            return web.json_response(self.signatures)
        return web.json_response({"error": "not_in_fake"}, status=404)  # pragma: no cover


def _serve(body, *, enabled: bool = True, running: bool = True):
    async def main():
        root = Path(tempfile.mkdtemp(prefix="cj-"))
        socket_path = str(root / "admin.sock")
        fake = FakeData()
        backend = web.AppRunner(fake.app())
        await backend.setup()
        if running:
            await web.UnixSite(backend, socket_path).start()
        admin = ReceiverAdmin(socket_path) if enabled else None
        client = TestClient(TestServer(build_app(StubRunner(), (), admin)))
        await client.start_server()
        try:
            return await body(client, fake)
        finally:
            await client.close()
            await backend.cleanup()
            shutil.rmtree(root, ignore_errors=True)

    return asyncio.run(main())


async def _json(response) -> tuple[int, dict]:
    return response.status, await response.json()


# -- who may ask -----------------------------------------------------------------

DATA_ROUTES = [
    ("GET", "/app/api/data/stats"),
    ("GET", "/app/api/data/live"),
    ("GET", "/app/api/data/health"),
    ("POST", "/app/api/data/reindex"),
    ("GET", "/app/api/data/rebuild"),
    ("POST", "/app/api/data/rebuild"),
    ("GET", "/app/api/data/uploads"),
    ("POST", "/app/api/data/uploads"),
    ("GET", f"/app/api/data/uploads/{UPLOAD}"),
    ("POST", f"/app/api/data/uploads/{UPLOAD}/original"),
    ("DELETE", f"/app/api/data/uploads/{UPLOAD}"),
    ("GET", "/app/api/data/observations"),
    ("GET", "/app/api/data/observations/7"),
    ("PATCH", "/app/api/data/observations/7"),
    ("GET", "/app/api/data/devices"),
    ("GET", "/app/api/data/devices/profile"),
    ("GET", "/app/api/data/findings"),
    ("GET", f"/app/api/data/findings/{FINDING}"),
    ("PATCH", f"/app/api/data/findings/{FINDING}"),
    ("GET", "/app/api/data/detection"),
    ("GET", "/app/api/data/sessions"),
    ("GET", "/app/api/data/audit"),
    ("GET", "/app/api/data/map/summary"),
    ("GET", "/app/api/data/map/view"),
    ("GET", "/app/api/data/map/tracks"),
    ("GET", "/app/api/data/searches"),
    ("POST", "/app/api/data/searches"),
    ("PUT", f"/app/api/data/searches/{SEARCH}"),
    ("DELETE", f"/app/api/data/searches/{SEARCH}"),
    ("POST", "/app/api/data/export"),
    ("GET", "/app/api/data/lookups"),
    ("POST", "/app/api/data/lookups"),
    ("PUT", f"/app/api/data/lookups/{LOOKUP}"),
    ("DELETE", f"/app/api/data/lookups/{LOOKUP}"),
    ("GET", "/app/api/data/signatures"),
]
# Answered by the bridge alone: the map's tile settings.
BRIDGE_DATA_ROUTES = [("GET", "/app/api/data/map/config")]
RECEIVER_ROUTES = [
    ("POST", "/app/api/receiver/switch"),
    ("GET", "/app/api/receiver"),
    ("POST", "/app/api/receiver/nodes"),
    ("POST", "/app/api/receiver/nodes/0123456789abcdef/rotate"),
    ("PATCH", "/app/api/receiver/nodes/0123456789abcdef"),
    ("DELETE", "/app/api/receiver/nodes/0123456789abcdef"),
    ("POST", "/app/api/receiver/diagnostics"),
    ("GET", "/app/api/receiver/own"),
    ("POST", "/app/api/receiver/own"),
]


@pytest.mark.parametrize(("ingress", "code"), [(False, "admin_required"), (True, "role_unknown")])
def test_every_data_and_node_route_is_for_administrators_only(monkeypatch, ingress, code):
    if ingress:  # from its address, and nobody who vouches for the role
        monkeypatch.setattr(access, "_GATEWAY", access.parse_peers(["127.0.0.1"]))

    async def body(client, fake):
        answers = []
        for method, path in DATA_ROUTES + BRIDGE_DATA_ROUTES + RECEIVER_ROUTES:
            async with client.request(
                method,
                path,
                json={},
                headers={**WRITE, REMOTE_USER_GROUPS_HEADER: "system-users"},
            ) as resp:
                answers.append((path, *await _json(resp)))
        return answers, fake.calls

    answers, calls = _serve(body)
    assert all(status == 403 and data == {"error": code} for _p, status, data in answers)
    assert calls == []


def test_every_data_route_is_on_the_admin_check_list():
    # A new route under api/data or api/receiver must be added to the lists
    # above, so that the administrators-only test covers it.
    app = build_shell_app(StubRunner(), ReceiverAdmin("/nonexistent"))
    listed = {
        (
            method,
            path.removeprefix("/app")
            .replace(UPLOAD, "{upload_id}")
            .replace("/observations/7", "/observations/{observation_id}")
            .replace(FINDING, "{key}")
            .replace(SEARCH, "{search_id}")
            .replace(LOOKUP, "{list_id}")
            .replace("0123456789abcdef", "{source_id}"),
        )
        for method, path in DATA_ROUTES + BRIDGE_DATA_ROUTES + RECEIVER_ROUTES
    }
    found = {
        (route.method, route.resource.canonical)
        for route in app.router.routes()
        if route.method != "HEAD"
        and route.resource is not None
        and route.resource.canonical.startswith(("/api/data", "/api/receiver"))
    }
    assert found == listed


def test_an_administrator_and_a_header_free_deployment_are_both_let_through():
    assert admin_refusal(None, ingress=False) is None
    assert admin_refusal(None, ingress=True) == "role_unknown"
    for ingress in (False, True):
        assert admin_refusal("system-users, system-admin", ingress=ingress) is None
        assert admin_refusal("system-users", ingress=ingress) == "admin_required"
        assert admin_refusal("", ingress=ingress) == "admin_required"

    async def body(client, fake):
        async with client.get(
            "/app/api/data/stats", headers={REMOTE_USER_GROUPS_HEADER: "system-admin"}
        ) as resp:
            first = resp.status
        async with client.get("/app/api/data/stats") as resp:
            return first, resp.status

    assert _serve(body) == (200, 200)


def test_without_a_receiver_every_data_route_says_so():
    async def body(client, fake):
        answers = []
        for method, path in DATA_ROUTES:
            async with client.request(method, path, json={}, headers=WRITE) as resp:
                answers.append(await _json(resp))
        return answers

    assert _serve(body, enabled=False) == [(404, {"error": "receiver_not_enabled"})] * len(
        DATA_ROUTES
    )


def test_a_receiver_that_is_down_is_reported():
    async def body(client, fake):
        async with client.get("/app/api/data/stats") as resp:
            stats = await _json(resp)
        async with client.post(f"/app/api/data/uploads/{UPLOAD}/original", headers=WRITE) as resp:
            return stats, await _json(resp)

    assert _serve(body, running=False) == (
        (503, {"error": "receiver_unavailable"}),
        (503, {"error": "receiver_unavailable"}),
    )


def test_writes_need_the_same_origin_header():
    async def body(client, fake):
        statuses = []
        for method, path in DATA_ROUTES:
            if method == "GET":
                continue
            async with client.request(method, path, json={}) as resp:
                statuses.append(resp.status)
        return statuses, fake.calls

    statuses, calls = _serve(body)
    assert statuses and set(statuses) == {403}
    assert calls == []


# -- what reaches a browser ---------------------------------------------------------


def test_answers_are_allow_listed_projections():
    async def body(client, fake):
        out = {}
        for name, path in (
            ("stats", "/app/api/data/stats"),
            ("health", "/app/api/data/health"),
            ("uploads", "/app/api/data/uploads"),
            ("upload", f"/app/api/data/uploads/{UPLOAD}"),
            ("observations", "/app/api/data/observations"),
            ("observation", "/app/api/data/observations/7"),
            ("devices", "/app/api/data/devices"),
            ("device", "/app/api/data/devices/profile?technology=WIFI&address=AA"),
            ("findings", "/app/api/data/findings"),
            ("finding", f"/app/api/data/findings/{FINDING}"),
            ("detection", "/app/api/data/detection"),
            ("sessions", "/app/api/data/sessions"),
            ("audit", "/app/api/data/audit"),
        ):
            async with client.get(path) as resp:
                assert resp.status == 200, (name, await resp.text())
                assert resp.headers["Cache-Control"] == "no-store"
                out[name] = await resp.json()
        return out

    out = _serve(body)
    text = json.dumps(out)
    for leaked in (
        "archive_relative_path",
        "incoming/",
        "/data",
        "lookup_set_id",
        "secret",
        "raw_json",
        "details_json",
        "cursor",
        "paths",
        "private",
        "SELECT",
    ):
        assert leaked not in text, leaked
    assert set(out["findings"]["items"][0]) == set(receiver_data.FINDING_FIELDS)
    (said,) = out["finding"]["said_by"]
    assert said["reasons"] == [{"text": "It is stronger", "effect": 0.1}]
    assert said["facts"] == {"protected": "one, two", "count": 2, "deep": '{"a": 1}'}
    assert said["observations"] == [7] and out["finding"]["could_be"] == ["A guest network", ""]
    assert out["finding"]["notes"] == [{"at": "x", "actor": ACTOR, "text": "Go."}]
    assert set(out["detection"]["modules"][0]) == {*receiver_data.MODULE_FIELDS, "rules"}
    assert out["stats"]["radio_types"] == {"WIFI": 1, "BLE": 1}
    assert out["stats"]["groups"] == {"networks": 1, "personal": 1}
    assert set(out["stats"]["latest_upload"]) == {
        "upload_id",
        "received_at",
        "record_count",
        "format",
    }
    observation = out["observation"]
    assert observation["longitude"] is None
    assert len(observation["advertising_data"]) == 4096
    # A list or an object that a file had is passed on as text, and stays one line.
    assert observation["raw"] == {"MAC": "AA:BB:CC:DD:EE:FF", "nested": '{"a": 1}'}
    assert set(out["observations"]["items"][0]) == set(receiver_data.OBSERVATION_FIELDS)
    assert out["upload"]["source_metadata"] == {"device": "Biscuit", "list": "[1, 2]"}
    assert out["device"]["history"] == [
        {key: ({"id": 7, "rssi": -50.0}).get(key) for key in receiver_data.DEVICE_HISTORY_FIELDS}
    ]
    assert out["audit"]["items"][0]["details"] == {"actor": ACTOR, "nested": '{"x": 1}'}
    assert out["health"] == {
        "integrity": {
            "ok": True,
            "check": "quick_check",
            "results": ["ok"],
            "foreign_key_violations": 0,
            "schema_version": 10,
        }
    }


def test_a_malformed_answer_is_not_passed_on():
    async def body(client, fake):
        answers = []
        for payload in (
            {"items": "no"},
            {"items": [], "page": -1},
            [1, 2],
            {"items": [], "page": True},
        ):
            fake.override = lambda _request, payload=payload: web.json_response(payload)
            async with client.get("/app/api/data/uploads") as resp:
                answers.append(await _json(resp))
        fake.override = lambda _request: web.json_response({"integrity": "x"})
        async with client.get("/app/api/data/health") as resp:
            answers.append(await _json(resp))
        fake.override = lambda _request: web.json_response({"summary": {}, "history": "x"})
        async with client.get("/app/api/data/devices/profile?technology=WIFI&address=A") as resp:
            answers.append(await _json(resp))
        fake.override = lambda _request: web.json_response({"items": "x"})
        async with client.get("/app/api/data/sessions") as resp:
            answers.append(await _json(resp))
        fake.override = lambda _request: web.json_response({"summary": "x", "history": []})
        async with client.get("/app/api/data/devices/profile?technology=WIFI&address=A") as resp:
            answers.append(await _json(resp))
        return answers

    assert _serve(body) == [(503, {"error": "receiver_bad_response"})] * 8


def test_receiver_errors_are_compared_never_echoed():
    async def body(client, fake):
        answers = []
        for status, code in (
            (404, "upload_not_found"),
            (410, "archive_missing"),
            (400, "<script>alert(1)</script>"),
            (500, "index_error"),
            (418, "teapot"),
        ):
            fake.override = lambda _request, s=status, c=code: web.json_response(
                {"error": c}, status=s
            )
            async with client.get(f"/app/api/data/uploads/{UPLOAD}") as resp:
                answers.append(await _json(resp))
        return answers

    assert _serve(body) == [
        (404, {"error": "upload_not_found"}),
        (410, {"error": "archive_missing"}),
        (400, {"error": "request_refused"}),
        (502, {"error": "index_error"}),
        (400, {"error": "request_refused"}),
    ]


# -- what crosses the socket ----------------------------------------------------------


def test_filters_are_checked_and_rebuilt_before_they_cross():
    async def body(client, fake):
        refused = []
        for query in (
            "colour=red",
            "page=1&page=2",
            "page=0",
            "page_size=101",
            "min_rssi=loud",
            "min_rssi=-500",
            "min_rssi=-10&max_rssi=-90",
            "since=2026-13-40",
            "until=soon",
            "radio_type=wifi;drop",
            "upload_id=../../x",
            "review_status=gone",
            "has_gps=maybe",
            "query=" + "a" * 101,
            "query=a%00b",
        ):
            async with client.get("/app/api/data/observations?" + query) as resp:
                refused.append(resp.status)
        before = len(fake.calls)
        async with client.get(
            "/app/api/data/observations?query=%20net%20&radio_type=all&has_gps=true"
            "&review_status=all&min_rssi=-90&since=2026-10-12&until=2026-10-12T23:59:59"
        ) as resp:
            assert resp.status == 200
        sent = fake.calls[before][2]
        async with client.get("/app/api/data/devices?maker=Example%20Ltd&order=maker") as resp:
            assert resp.status == 200
        chosen = fake.calls[-1][2]
        assert (chosen["maker"], chosen["order"]) == ("Example Ltd", "maker")
        for path in (
            "/app/api/data/devices?technology=bad%20label",
            "/app/api/data/devices?order=address%20desc",
            "/app/api/data/devices?maker=" + "m" * 201,
            "/app/api/data/devices/profile?address=A",
            "/app/api/data/devices/profile?technology=WIFI&address=" + "x" * 65,
            "/app/api/data/sessions?limit=501",
            "/app/api/data/audit?page_size=500",
            "/app/api/data/uploads?query=" + "q" * 101,
        ):
            async with client.get(path) as resp:
                refused.append(resp.status)
        return refused, before, sent

    refused, before, sent = _serve(body)
    assert set(refused) == {400}
    # Nothing refused ever reached the receiver.
    assert before == 0
    assert sent == {
        "query": "net",
        "has_gps": "1",
        "min_rssi": "-90",
        "since": "2026-10-12",
        "until": "2026-10-12T23:59:59",
    }


def test_ids_in_paths_must_match_before_they_cross():
    async def body(client, fake):
        statuses = []
        for method, path in (
            ("GET", "/app/api/data/uploads/..%2f..%2fv1%2fsources"),
            ("GET", "/app/api/data/uploads/ABCDEF"),
            ("POST", "/app/api/data/uploads/xyz/original"),
            ("DELETE", "/app/api/data/uploads/xyz"),
            ("GET", "/app/api/data/observations/0"),
            ("GET", "/app/api/data/observations/-1"),
            ("PATCH", f"/app/api/data/observations/{2**63}"),
        ):
            payload = (
                {"confirm": "xyz"}
                if method == "DELETE"
                else {"note": "", "review_status": "new", "map_excluded": False, **PLACE}
            )
            async with client.request(method, path, json=payload, headers=WRITE) as resp:
                statuses.append(resp.status)
        return statuses, fake.calls

    statuses, calls = _serve(body)
    assert statuses == [404] * 7
    assert calls == []


def test_a_decision_on_a_finding_is_checked_and_carries_the_actor():
    good = {"status": "trusted", "note": "Mine.\nSince May."}
    path = f"/app/api/data/findings/{FINDING}"

    async def body(client, fake):
        refused = []
        for bad in (
            {},
            {"status": "guilty"},
            {"status": ["new"]},
            {"note": "\x00"},
            {"note": "n" * 2001},
            {"note": None},
            {**good, "confidence": 1},
        ):
            async with client.patch(path, json=bad, headers=WRITE) as resp:
                refused.append(resp.status)
        for query in ("status=guilty", "module=x", "severity=9", "page_size=101", "order=1"):
            async with client.get(f"/app/api/data/findings?{query}") as resp:
                refused.append(resp.status)
        async with client.get("/app/api/data/findings/..%2Faudit") as resp:
            refused.append(resp.status)
        assert fake.calls == []
        headers = {**WRITE, REMOTE_USER_ID_HEADER: ACTOR}
        async with client.patch(path, json=good, headers=headers) as resp:
            return refused, await _json(resp), fake.calls

    refused, answer, ((_method, asked, _query, sent, headers),) = _serve(body)
    assert set(refused) == {400}
    assert answer == (200, {"key": FINDING, "updated": True})
    assert (asked, sent) == (f"/v1/data/findings/{FINDING}", good)
    assert headers[receiver_admin.ACTOR_HEADER] == ACTOR


def test_annotation_is_checked_rebuilt_and_carries_the_actor():
    good = {"note": "a\nb", "review_status": "reviewed", "map_excluded": True, **PLACE}

    async def body(client, fake):
        refused = []
        for bad in (
            {"note": "x"},
            {**good, "review_status": "gone"},
            {**good, "map_excluded": 1},
            {**good, "note": "\x00"},
            {**good, "note": "n" * 2001},
            {**good, "note": None},
            {**good, "upload_id": "../x"},
            {**good, "upload_id": 1},
            {**good, "source_row": 0},
            {**good, "source_row": True},
            {**good, "source_row": 2**63},
            {name: value for name, value in good.items() if name not in PLACE},
        ):
            async with client.patch(
                "/app/api/data/observations/7", json=bad, headers=WRITE
            ) as resp:
                refused.append(resp.status)
        async with client.patch(
            "/app/api/data/observations/7", json={**good, "extra": 1}, headers=WRITE
        ) as resp:
            refused.append(resp.status)
        assert fake.calls == []
        async with client.patch(
            "/app/api/data/observations/7",
            json=good,
            headers={**WRITE, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            answer = await _json(resp)
        async with client.patch(
            "/app/api/data/observations/7",
            json=good,
            headers={**WRITE, REMOTE_USER_ID_HEADER: "not-an-id"},
        ) as resp:
            assert resp.status == 200
        return refused, answer, fake.calls

    refused, answer, calls = _serve(body)
    assert set(refused) == {400}
    assert answer == (200, {"id": 7, "updated": True})
    (_m, path, _q, sent, headers), (_m2, _p2, _q2, _s2, headers2) = calls
    assert path == "/v1/data/observations/7" and sent == good
    assert headers[receiver_admin.ACTOR_HEADER] == ACTOR
    assert receiver_admin.ACTOR_HEADER not in headers2


def test_delete_needs_the_id_as_confirmation():
    async def body(client, fake):
        path = f"/app/api/data/uploads/{UPLOAD}"
        async with client.delete(path, json={}, headers=WRITE) as resp:
            missing = await _json(resp)
        async with client.delete(path, json={"confirm": "f" * 32}, headers=WRITE) as resp:
            wrong = await _json(resp)
        calls_before = list(fake.calls)
        async with client.delete(
            path, json={"confirm": UPLOAD}, headers={**WRITE, REMOTE_USER_ID_HEADER: ACTOR}
        ) as resp:
            done = await _json(resp)
        return missing, wrong, calls_before, done, fake.calls

    missing, wrong, before, done, calls = _serve(body)
    assert missing == wrong == (400, {"error": "confirmation_required"})
    assert before == []
    assert done == (200, {"upload_id": UPLOAD, "deleted": True})
    (method, path, _q, sent, headers) = calls[0]
    assert (method, path, sent) == ("DELETE", f"/v1/data/uploads/{UPLOAD}", {"confirm": UPLOAD})
    assert headers[receiver_admin.ACTOR_HEADER] == ACTOR


def test_reindex_carries_the_actor_and_projects_its_summary():
    async def body(client, fake):
        async with client.post(
            "/app/api/data/reindex", headers={**WRITE, REMOTE_USER_ID_HEADER: ACTOR}
        ) as resp:
            return await _json(resp), fake.calls

    answer, calls = _serve(body)
    assert answer == (200, {"indexed": 1, "missing": 0, "quarantined": 0, "deferred": 0})
    assert calls[0][4][receiver_admin.ACTOR_HEADER] == ACTOR


def test_an_index_is_made_anew_for_somebody_who_confirms_it():
    async def body(client, fake):
        url, headers = "/app/api/data/rebuild", {**WRITE, REMOTE_USER_ID_HEADER: ACTOR}
        answers = []
        for sent in ({}, {"confirm": True}, {"confirm": "yes"}):
            async with client.post(url, json=sent, headers=headers) as resp:
                answers.append(await _json(resp))
        assert fake.calls == []
        async with client.post(url, json={"confirm": "rebuild"}, headers=headers) as resp:
            began = await _json(resp)
        return answers, began, fake.calls

    refused, began, calls = _serve(body)
    assert refused == [(400, {"error": "confirmation_required"})] * 3
    assert began == (202, {"state": "running", "uploads": 9, "done": 2})
    ((method, path, _query, sent, headers),) = calls
    assert (method, path, sent) == ("POST", "/v1/data/rebuild", {"confirm": "rebuild"})
    assert headers[receiver_admin.ACTOR_HEADER] == ACTOR


def test_what_came_of_an_index_made_anew_is_told_in_counts_and_known_words():
    counts = {
        "uploads": 9,
        "failed": 1,
        "unreadable": 4,
        "annotations": 3,
        "audit_rows": 40,
        "not_taken_over": 2,
        "observations_unread": 5,
        "parts_unread": 1,
        "uploads_lost": 0,
    }
    finished = {"finished_at": "2026-12-27T01:00:00+00:00"}
    space = {"needed_bytes": 5, "free_bytes": 7}
    cases = [
        ({"state": "none", "uploads": 1, **finished}, (200, {"state": "none"})),
        ({"state": "none", **space, "path": "/data"}, (200, {"state": "none", **space})),
        (
            {"state": "done", **finished, **counts, **space, "actor": "x"},
            (200, {"state": "done", **finished, **counts, **space}),
        ),
        # There was no old index to take anything from.
        (
            {"state": "done", **finished, "uploads": 9, "failed": 0},
            (200, {"state": "done", **finished, **dict.fromkeys(counts, 0), "uploads": 9}),
        ),
        *(
            (
                {"state": "failed", **finished, "error": told},
                (200, {"state": "failed", **finished, "error": shown}),
            )
            for told, shown in (
                ("rebuild_failed", "rebuild_failed"),
                ("not_enough_disk_space", "not_enough_disk_space"),
                ("<script>", "rebuild_failed"),
            )
        ),
        ({"state": "lost"}, (503, {"error": "receiver_bad_response"})),
        ({"state": ["done"]}, (503, {"error": "receiver_bad_response"})),
        ({"state": "running", "done": -1}, (503, {"error": "receiver_bad_response"})),
        ({"state": "none", "free_bytes": "7"}, (503, {"error": "receiver_bad_response"})),
    ]

    async def body(client, fake):
        answers = []
        for fake.rebuild, _expected in cases:
            async with client.get("/app/api/data/rebuild") as resp:
                answers.append(await _json(resp))
        return answers

    assert _serve(body) == [expected for _answer, expected in cases]


# -- the original file ------------------------------------------------------------------


def test_original_is_streamed_as_an_attachment_that_cannot_render():
    async def body(client, fake):
        async with client.post(
            f"/app/api/data/uploads/{UPLOAD}/original",
            headers={**WRITE, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            return resp.status, await resp.read(), dict(resp.headers), fake.calls

    status, data, headers, calls = _serve(body)
    assert status == 200 and data == PAYLOAD
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Disposition"] == f'attachment; filename="wardrive-upload-{UPLOAD}.csv"'
    assert headers["Content-Security-Policy"].startswith("sandbox")
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Upload-Sha256"] == SHA
    assert calls[0][4][receiver_admin.ACTOR_HEADER] == ACTOR


def test_original_with_bad_headers_or_errors_is_refused():
    async def body(client, fake):
        answers = []
        path = f"/app/api/data/uploads/{UPLOAD}/original"
        for change in ({"X-Upload-Sha256": "nope"}, {"X-Upload-Format": "exe"}):
            fake.original_headers = {**fake.original_headers, **change}
            async with client.post(path, headers=WRITE) as resp:
                answers.append(await _json(resp))
            fake.original_headers = {
                "X-Upload-Sha256": SHA,
                "X-Upload-Format": "csv",
                "Content-Type": "application/octet-stream",
            }
        for status, payload in (
            (410, {"error": "archive_missing"}),
            (500, {"error": "audit_not_written"}),
            (302, {}),
        ):
            fake.override = lambda _r, s=status, p=payload: web.json_response(p, status=s)
            async with client.post(path, headers=WRITE) as resp:
                answers.append(await _json(resp))
        fake.override = lambda _r: web.Response(status=404, body=b"<html>")
        async with client.post(path, headers=WRITE) as resp:
            answers.append(await _json(resp))
        return answers

    assert _serve(body) == [
        (503, {"error": "receiver_bad_response"}),
        (503, {"error": "receiver_bad_response"}),
        (410, {"error": "archive_missing"}),
        (502, {"error": "audit_not_written"}),
        (503, {"error": "receiver_bad_response"}),
        (404, {"error": "request_refused"}),
    ]


def test_original_declared_larger_than_the_ceiling_is_refused(monkeypatch):
    monkeypatch.setattr(receiver_admin, "MAX_ORIGINAL_BYTES", 10)

    async def body(client, fake):
        async with client.post(f"/app/api/data/uploads/{UPLOAD}/original", headers=WRITE) as resp:
            return await _json(resp)

    # The receiver declared its length; nothing is sent once that is too much.
    assert _serve(body) == (503, {"error": "receiver_bad_response"})


def test_original_streamed_past_the_ceiling_is_cut_off(monkeypatch):
    monkeypatch.setattr("biscuit_bridge.webui_app.server.MAX_ORIGINAL_BYTES", 10)

    async def body(client, fake):
        fake.stream_chunks = [b"x" * 8] * 4
        with pytest.raises(aiohttp.ClientPayloadError):
            async with client.post(
                f"/app/api/data/uploads/{UPLOAD}/original", headers=WRITE
            ) as resp:
                await resp.read()

    _serve(body)


# -- the pure parts -----------------------------------------------------------------------


def test_pure_checks():
    assert receiver_data.actor_from(None) is None
    assert receiver_data.actor_from("A" * 32) is None
    assert receiver_data.actor_from(ACTOR) == ACTOR
    assert receiver_data.scalar(float("nan")) is None
    assert receiver_data.scalar([1]) is None
    assert receiver_data.scalar(True) is True
    assert receiver_data.scalar("x" * 5000) == "x" * 4096
    assert receiver_data.project_mapping("no") == {}
    assert len(receiver_data.project_mapping({f"k{i}": i for i in range(500)})) == 200
    assert receiver_data.project_mapping({"a\x00": 1, 5: 2, "ok": 3}) == {"ok": 3}
    assert receiver_data.download_name(UPLOAD, "biscuit_stream").endswith(".txt")
    with pytest.raises(ReceiverUnavailable):
        receiver_data.download_name(UPLOAD, "exe")
    with pytest.raises(ReceiverError):
        receiver_data.valid_upload_id(None)
    with pytest.raises(ReceiverError):
        receiver_data.valid_observation_id(7)
    with pytest.raises(ReceiverUnavailable):
        receiver_data.project_row("x", ("a",))
    assert receiver_data.page_filters({"page": "2"}, "audit") == {"page": "2"}
    assert receiver_data.session_filters({}) == {}
    assert receiver_data.device_filters({"detection_category": "FLOCK_FAMILY"}) == {
        "detection_category": "FLOCK_FAMILY"
    }
    assert receiver_data.upload_filters({"query": "  "}) == {}
    assert (
        receiver_data.project_stats(
            {
                **dict.fromkeys(
                    (
                        "uploads",
                        "observations",
                        "mapped_observations",
                        "archive_bytes",
                        "index_bytes",
                        "max_archive_bytes",
                        "integrity_warnings",
                        "retention_days",
                        "remember_devices_days",
                        "devices",
                    ),
                    0,
                ),
                "latest_upload": None,
                "radio_types": "x",
            }
        )["radio_types"]
        == {}
    )
    with pytest.raises(ReceiverUnavailable):
        receiver_data.project_reindex({"indexed": -1})


# -- the map and saved searches ------------------------------------------------------


AREA = "south=53&west=-2&north=55&east=-1"
SENT_AREA = {"south": "53", "west": "-2", "north": "55", "east": "-1"}


def test_a_map_view_carries_drawn_fields_and_real_positions_only():
    async def body(client, fake):
        async with client.get(
            f"/app/api/data/map/view?{AREA}&zoom=15&radio_type=WIFI&limit=10"
        ) as resp:
            status, data = await _json(resp)
            cache = resp.headers.get("Cache-Control")
        return status, data, cache, fake.calls[-1][2]

    status, data, cache, sent = _serve(body)
    assert (status, cache) == (200, "no-store")
    assert set(data) == {"items", "in_view", "truncated"}
    assert [point["id"] for point in data["items"]] == [1]
    assert set(data["items"][0]) == set(receiver_data.MAP_FIELDS)
    assert (data["in_view"], data["truncated"]) == (9, True)
    assert sent == {**SENT_AREA, "zoom": "15", "radio_type": "WIFI", "limit": "10"}


def test_counts_a_summary_and_drives_carry_what_is_drawn_and_nothing_else():
    async def body(client, fake):
        answers = []
        for path in (
            f"view?{AREA}&zoom=5",
            "summary?radio_type=BLE",
            f"tracks?{AREA}&limit=20",
        ):
            async with client.get("/app/api/data/map/" + path) as resp:
                assert resp.headers.get("Cache-Control") == "no-store"
                answers.append((await _json(resp), fake.calls[-1][2]))
        return answers

    (view, _), (summary, summary_sent), (tracks, tracks_sent) = _serve(body)
    assert view == (
        200,
        {
            "cells": [
                {"latitude": 54.0, "longitude": -1.5, "count": 7, "radio_types": {"WIFI": 7}}
            ],
            "in_view": 7,
        },
    )
    assert summary == (
        200,
        {"total": 9, "bounds": {"south": 54.0, "west": -1.5, "north": 55.0, "east": -1.0}},
    )
    assert summary_sent == {"radio_type": "BLE"}
    assert tracks == (
        200,
        {
            "items": [
                {
                    "upload_id": UPLOAD,
                    "received_at": "2026-12-14T00:00:00+00:00",
                    "distance_m": 1200,
                    "segments": [[[54.0, -1.5], [54.01, -1.5]]],
                }
            ],
            "more": False,
        },
    )
    assert tracks_sent == {**SENT_AREA, "limit": "20"}


@pytest.mark.parametrize(
    ("path", "code"),
    [
        (f"view?{AREA}&zoom=9&has_gps=1", "unknown_filter"),
        (f"view?{AREA}&zoom=9&page=2", "unknown_filter"),
        (f"view?{AREA}&zoom=9&limit=0", "invalid_limit"),
        (f"view?{AREA}&zoom=9&limit=2001", "invalid_limit"),
        (f"view?{AREA}&zoom=9&radio_type=x y", "invalid_radio_type"),
        (f"view?{AREA}", "invalid_zoom"),
        (f"view?{AREA}&zoom=0", "invalid_zoom"),
        (f"view?{AREA}&zoom=20", "invalid_zoom"),
        (f"view?{AREA}&zoom=9&zoom=9", "invalid_filter"),
        ("view?zoom=9", "invalid_area"),
        ("view?south=55&west=-2&north=53&east=-1&zoom=9", "invalid_area"),
        ("view?south=53&west=-2&north=55&east=-2&zoom=9", "invalid_area"),
        ("view?south=53&west=-200&north=55&east=-1&zoom=9", "invalid_area"),
        ("view?south=53&west=-2&north=91&east=-1&zoom=9", "invalid_area"),
        ("view?south=5e1&west=-2&north=55&east=-1&zoom=9", "invalid_area"),
        ("view?south=nan&west=-2&north=55&east=-1&zoom=9", "invalid_area"),
        (f"summary?{AREA}", "unknown_filter"),
        ("summary?limit=5", "unknown_filter"),
        (f"tracks?{AREA}&zoom=9", "unknown_filter"),
        (f"tracks?{AREA}&limit=21", "invalid_limit"),
        ("tracks?", "invalid_area"),
    ],
)
def test_map_questions_are_checked_before_they_cross(path, code):
    async def body(client, fake):
        async with client.get("/app/api/data/map/" + path) as resp:
            return await _json(resp), fake.calls

    assert _serve(body) == ((400, {"error": code}), [])


_DRIVE = {"upload_id": UPLOAD, "received_at": None, "distance_m": 1, "segments": []}
_CELL = {"latitude": 54.0, "longitude": -1.5, "count": 1, "radio_types": {}}
_POINT = {"id": 1, "latitude": 54.0, "longitude": -1.5}


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        (f"view?{AREA}&zoom=9", {"items": [], "in_view": 0}),
        (f"view?{AREA}&zoom=9", {"in_view": 0}),
        (f"view?{AREA}&zoom=9", {"items": [], "cells": [], "in_view": 0, "truncated": False}),
        # More than one view can hold is not cut short without a word.
        (f"view?{AREA}&zoom=9", {"cells": [_CELL] * 4001, "in_view": 4001}),
        (f"view?{AREA}&zoom=9", {"items": [_POINT] * 2001, "in_view": 2001, "truncated": False}),
        (f"tracks?{AREA}", {"items": [_DRIVE] * 21, "more": False}),
        ("summary", {"total": 1, "bounds": []}),
        ("summary", {"total": 1, "bounds": {"south": 1, "west": 1, "north": 1}}),
        ("summary", {"total": 1, "bounds": {"south": 1, "west": 1, "north": 1, "east": 999}}),
        (f"tracks?{AREA}", {"items": []}),
        (f"tracks?{AREA}", {"items": ["x"], "more": False}),
        (f"tracks?{AREA}", {"items": [{**_DRIVE, "upload_id": "../x"}], "more": False}),
        (f"tracks?{AREA}", {"items": [{**_DRIVE, "segments": ["x"]}], "more": False}),
        (f"tracks?{AREA}", {"items": [{**_DRIVE, "segments": [[[1, 2, 3]]]}], "more": False}),
        (f"tracks?{AREA}", {"items": [{**_DRIVE, "segments": [[[1, "2"]]]}], "more": False}),
        (
            f"tracks?{AREA}",
            {"items": [{**_DRIVE, "segments": [[[1, 2]] * 2001]}], "more": False},
        ),
    ],
)
def test_a_map_answer_that_is_not_a_map_is_not_passed_on(path, answer):
    async def body(client, fake):
        fake.override = lambda _r: web.json_response(answer)
        async with client.get("/app/api/data/map/" + path) as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


def test_saved_searches_are_rebuilt_on_the_way_in_and_projected_on_the_way_out():
    async def body(client, fake):
        async with client.get("/app/api/data/searches") as resp:
            listed = await _json(resp)
        async with client.post(
            "/app/api/data/searches",
            json={"name": "  Strong  ", "filters": {"min_rssi": "-60", "review_status": "all"}},
            headers=WRITE,
        ) as resp:
            created = await _json(resp)
        created_sent = fake.calls[-1][3]
        async with client.put(
            f"/app/api/data/searches/{SEARCH}",
            json={"name": "Renamed", "filters": {}},
            headers=WRITE,
        ) as resp:
            replaced = await _json(resp)
        async with client.delete(f"/app/api/data/searches/{SEARCH}", headers=WRITE) as resp:
            deleted = await _json(resp)
        return listed, created, created_sent, replaced, deleted

    listed, created, created_sent, replaced, deleted = _serve(body)
    assert listed == (
        200,
        {
            "items": [
                {
                    "id": SEARCH,
                    "name": "Wi-Fi",
                    "filters": {"radio_type": "WIFI", "has_gps": "1"},
                    "updated_at": "2026-12-16T05:00:00+00:00",
                }
            ],
            "limit": 50,
        },
    )
    assert created_sent == {"name": "Strong", "filters": {"min_rssi": "-60"}}
    assert created[0] == 201 and created[1]["name"] == "Strong" and "owner" not in created[1]
    assert replaced == (
        200,
        {"id": SEARCH, "name": "Renamed", "filters": {}, "updated_at": "2026-12-16T05:00:00+00:00"},
    )
    assert deleted == (200, {"id": SEARCH, "deleted": True})


def test_a_saved_search_is_refused_before_it_crosses():
    async def body(client, fake):
        answers = []
        for method, path, payload in (
            ("POST", "/app/api/data/searches", {"name": "x"}),
            ("POST", "/app/api/data/searches", {"name": "x", "filters": {}, "more": 1}),
            ("POST", "/app/api/data/searches", {"name": " ", "filters": {}}),
            ("POST", "/app/api/data/searches", {"name": "n" * 65, "filters": {}}),
            ("POST", "/app/api/data/searches", {"name": 1, "filters": {}}),
            ("POST", "/app/api/data/searches", {"name": "x", "filters": {"page": "1"}}),
            ("POST", "/app/api/data/searches", {"name": "x", "filters": {"min_rssi": -5}}),
            ("POST", "/app/api/data/searches", {"name": "x", "filters": ["WIFI"]}),
            ("POST", "/app/api/data/searches", {"name": "x", "filters": {"since": "later"}}),
            ("PUT", "/app/api/data/searches/" + "C" * 32, {"name": "x", "filters": {}}),
            ("PUT", "/app/api/data/searches/..%2f..%2fv1%2fsources", {"name": "x", "filters": {}}),
            ("DELETE", "/app/api/data/searches/short", None),
        ):
            async with client.request(method, path, json=payload, headers=WRITE) as resp:
                answers.append(await _json(resp))
        return answers, fake.calls

    answers, calls = _serve(body)
    assert [answer[1]["error"] for answer in answers] == [
        "missing_field",
        "unknown_field",
        "invalid_name",
        "invalid_name",
        "invalid_name",
        "invalid_filters",
        "invalid_filters",
        "invalid_filters",
        "invalid_since",
        "search_not_found",
        "search_not_found",
        "search_not_found",
    ]
    assert calls == []


def test_a_malformed_saved_search_from_the_receiver_is_not_passed_on():
    async def body(client, fake):
        answers = []
        for broken in (
            {"id": "x", "name": "n", "filters": {}},
            {"id": SEARCH, "name": "", "filters": {}},
            {"id": SEARCH, "name": "n", "filters": {"radio_type": "wifi"}},
            {"id": SEARCH, "name": "n", "filters": {"secret": "1"}},
            "not an object",
        ):
            fake.search = broken
            async with client.get("/app/api/data/searches") as resp:
                answers.append(await _json(resp))
        fake.override = lambda _r: web.json_response({"items": "nope"})
        async with client.get("/app/api/data/searches") as resp:
            answers.append(await _json(resp))
        return answers

    assert _serve(body) == [(503, {"error": "receiver_bad_response"})] * 6


def test_receiver_refusals_of_a_search_arrive_as_their_codes():
    async def body(client, fake):
        answers = []
        for status, code in (
            (409, "search_name_taken"),
            (409, "search_limit"),
            (500, "searches_unreadable"),
        ):
            fake.override = lambda _r, s=status, c=code: web.json_response({"error": c}, status=s)
            async with client.post(
                "/app/api/data/searches", json={"name": "x", "filters": {}}, headers=WRITE
            ) as resp:
                answers.append(await _json(resp))
        return answers

    assert _serve(body) == [
        (409, {"error": "search_name_taken"}),
        (409, {"error": "search_limit"}),
        (502, {"error": "searches_unreadable"}),
    ]


def test_every_code_the_bridge_passes_on_has_a_message_in_the_page():
    import re

    import biscuit_bridge.webui_app as webui_app

    source = (Path(webui_app.__file__).parent / "static" / "ui.js").read_text(encoding="utf-8")
    table = source.split("export const ERRORS = {", 1)[1].split("\n};", 1)[0]
    messages = set(re.findall(r"^\s+([a-z0-9_]+):", table, re.MULTILINE))
    own = {"receiver_not_enabled", "receiver_unavailable", "receiver_bad_response"}
    missing = (receiver_admin._KNOWN_ERRORS | own) - messages
    assert not missing, sorted(missing)


# -- export ------------------------------------------------------------------------------

SHARE_SAFE = {"format": "csv", "profile": "share_safe", "filters": {"radio_type": "WIFI"}}
EVIDENCE = {"format": "csv", "profile": "evidence", "confirm": "evidence"}


def test_an_export_is_rebuilt_streamed_and_offered_as_a_file_that_cannot_render():
    async def body(client, fake):
        async with client.post(
            "/app/api/data/export",
            json=SHARE_SAFE,
            headers={**WRITE, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            return resp.status, await resp.read(), dict(resp.headers), fake.calls

    status, data, headers, calls = _serve(body)
    assert status == 200 and data == EXPORT_BODY
    assert headers["Content-Type"] == "text/csv; charset=utf-8"
    assert re.fullmatch(
        r'attachment; filename="cookie-jar-share-safe-\d{8}T\d{6}Z\.csv"',
        headers["Content-Disposition"],
    )
    assert headers["Content-Security-Policy"].startswith("sandbox")
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert (headers["X-Export-Sha256"], headers["X-Export-Rows"]) == (SHA, "1")
    assert headers["X-Export-Matched"] == "3"
    (method, path, _query, sent, sent_headers) = calls[0]
    assert (method, path) == ("POST", "/v1/data/export")
    # Rebuilt: the default precision made explicit, the filters checked.
    assert sent == {**SHARE_SAFE, "coordinate_decimals": 2}
    assert sent_headers[receiver_admin.ACTOR_HEADER] == ACTOR


@pytest.mark.parametrize(
    ("fmt", "content_type", "name"),
    [
        ("json", "application/json", r"cookie-jar-evidence-\d{8}T\d{6}Z\.json"),
        ("geojson", "application/geo+json", r"cookie-jar-evidence-\d{8}T\d{6}Z\.geojson"),
        # Two of them are tables, so the name says which.
        ("wigle", "text/csv; charset=utf-8", r"cookie-jar-evidence-wigle-\d{8}T\d{6}Z\.csv"),
    ],
)
def test_an_evidence_export_needs_its_confirmation_and_is_named_so(fmt, content_type, name):
    request = {"format": fmt, "profile": "evidence", "confirm": "evidence"}

    async def body(client, fake):
        said = {"X-Export-Profile": "evidence", "X-Export-Format": fmt}
        fake.export_headers = {**fake.export_headers, **said}
        async with client.post("/app/api/data/export", json=request, headers=WRITE) as resp:
            return resp.status, dict(resp.headers), fake.calls[0][3]

    status, headers, sent = _serve(body)
    assert status == 200
    assert re.fullmatch(f'attachment; filename="{name}"', headers["Content-Disposition"])
    assert headers["Content-Type"] == content_type
    assert sent == {**request, "filters": {}}


@pytest.mark.parametrize(
    ("request_body", "code"),
    [
        ({"format": "pdf", "profile": "share_safe"}, "invalid_format"),
        ({"format": "csv", "profile": "everything"}, "invalid_profile"),
        ({"format": "csv", "profile": "evidence"}, "confirmation_required"),
        ({"format": "csv", "profile": "evidence", "confirm": True}, "confirmation_required"),
        ({**EVIDENCE, "coordinate_decimals": 2}, "invalid_coordinate_decimals"),
        ({**SHARE_SAFE, "confirm": "evidence"}, "unknown_field"),
        ({**SHARE_SAFE, "format": "wigle"}, "evidence_only"),
        ({**EVIDENCE, "format": "wigle", "confirm": ""}, "confirmation_required"),
        ({**SHARE_SAFE, "coordinate_decimals": 5}, "invalid_coordinate_decimals"),
        ({**SHARE_SAFE, "coordinate_decimals": False}, "invalid_coordinate_decimals"),
        ({"format": "csv", "profile": "share_safe", "filters": {"page": "1"}}, "invalid_filters"),
        ({"format": "csv", "profile": "share_safe", "filters": {"since": "x"}}, "invalid_since"),
        ({"format": "csv", "profile": "share_safe", "filters": []}, "invalid_filters"),
        ({"format": "csv", "profile": "share_safe", "rows": 1}, "unknown_field"),
    ],
)
def test_an_export_is_checked_before_it_crosses(request_body, code):
    async def body(client, fake):
        async with client.post("/app/api/data/export", json=request_body, headers=WRITE) as resp:
            return await _json(resp), fake.calls

    answer, calls = _serve(body)
    assert answer == (400, {"error": code}) and calls == []


@pytest.mark.parametrize(
    "change",
    [
        {"X-Export-Sha256": "nope"},
        {"X-Export-Format": "kml"},
        {"X-Export-Profile": "evidence"},
        {"X-Export-Rows": "10001"},
        {"X-Export-Rows": "-1"},
        {"X-Export-Matched": "many"},
    ],
)
def test_an_export_with_headers_that_do_not_fit_the_request_is_refused(change):
    async def body(client, fake):
        fake.export_headers = {**fake.export_headers, **change}
        async with client.post("/app/api/data/export", json=SHARE_SAFE, headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


def test_export_refusals_from_the_receiver_arrive_as_their_codes():
    async def body(client, fake):
        fake.override = lambda _r: web.json_response({"error": "audit_not_written"}, status=500)
        async with client.post("/app/api/data/export", json=SHARE_SAFE, headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(body) == (502, {"error": "audit_not_written"})


def test_an_export_declared_or_streamed_past_the_ceiling_is_stopped(monkeypatch):
    monkeypatch.setattr(receiver_admin, "MAX_EXPORT_BYTES", 10)

    async def declared(client, _fake):
        async with client.post("/app/api/data/export", json=SHARE_SAFE, headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(declared) == (503, {"error": "receiver_bad_response"})

    monkeypatch.setattr(receiver_admin, "MAX_EXPORT_BYTES", 64 * 1024 * 1024)
    monkeypatch.setattr("biscuit_bridge.webui_app.server.MAX_EXPORT_BYTES", 10)

    async def streamed(client, fake):
        async def chunked(request):
            response = web.StreamResponse(headers=fake.export_headers)
            response.enable_chunked_encoding()
            await response.prepare(request)
            for _ in range(4):
                await response.write(b"y" * 8)
            await response.write_eof()
            return response

        fake.override = None
        original = fake._handle

        async def handle(request):
            if request.path == "/v1/data/export":
                await request.read()
                return await chunked(request)
            return await original(request)  # pragma: no cover

        fake._handle = handle
        with pytest.raises(aiohttp.ClientPayloadError):
            async with client.post("/app/api/data/export", json=SHARE_SAFE, headers=WRITE) as resp:
                await resp.read()

    _serve_with_handler_swap(streamed)


def _serve_with_handler_swap(body):
    """``_serve``, but the fake's handler is looked up per request (it is swapped)."""

    async def main():
        root = Path(tempfile.mkdtemp(prefix="cj-"))
        socket_path = str(root / "admin.sock")
        fake = FakeData()
        app = web.Application()

        async def dispatch(request):
            return await fake._handle(request)

        app.router.add_route("*", "/{tail:.*}", dispatch)
        backend = web.AppRunner(app)
        await backend.setup()
        await web.UnixSite(backend, socket_path).start()
        client = TestClient(TestServer(build_app(StubRunner(), (), ReceiverAdmin(socket_path))))
        await client.start_server()
        try:
            return await body(client, fake)
        finally:
            await client.close()
            await backend.cleanup()
            shutil.rmtree(root, ignore_errors=True)

    return asyncio.run(main())


# -- lookup lists and signatures ---------------------------------------------------------

NEW_LIST = {
    "name": "  Rules  ",
    "kind": "classification_rules",
    "url": "https://raw.githubusercontent.com/a/b/main/r.json",
    "expected_sha256": SHA.upper(),
}


def test_lookup_lists_are_projected_without_their_entries():
    async def body(client, _fake):
        async with client.get("/app/api/data/lookups") as resp:
            return await _json(resp)

    status, answer = _serve(body)
    assert status == 200 and answer["limit"] == 16
    built_in, remote = answer["items"]
    assert built_in["origin"] == "built_in" and built_in["sha256"] == ""
    assert set(remote) == set(receiver_data.LOOKUP_FIELDS)
    assert remote["id"] == LOOKUP and "entries" not in remote


def test_a_new_list_is_rebuilt_and_carries_the_actor():
    async def body(client, fake):
        async with client.post(
            "/app/api/data/lookups",
            json=NEW_LIST,
            headers={**WRITE, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            return await _json(resp), fake.calls[0]

    (status, answer), (_m, path, _q, sent, headers) = _serve(body)
    assert status == 201 and "entries" not in answer
    assert path == "/v1/data/lookups"
    assert sent == {**NEW_LIST, "name": "Rules", "expected_sha256": SHA}
    assert headers[receiver_admin.ACTOR_HEADER] == ACTOR


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"name": ""}, "invalid_name"),
        ({"name": "x" * 65}, "invalid_name"),
        ({"name": 3}, "invalid_name"),
        ({"kind": "everything"}, "invalid_lookup_kind"),
        ({"url": "http://raw.githubusercontent.com/a/b/r.json"}, "invalid_lookup_url"),
        ({"url": "https://raw.githubusercontent.com/a b/r.json"}, "invalid_lookup_url"),
        ({"url": "https://x/" + "a" * 2048}, "invalid_lookup_url"),
        ({"url": None}, "invalid_lookup_url"),
        ({"expected_sha256": ""}, "lookup_pin_required"),
        ({"expected_sha256": "ab" * 31}, "invalid_lookup_sha256"),
        ({"expected_sha256": 5}, "invalid_lookup_sha256"),
    ],
)
def test_a_new_list_is_refused_before_it_crosses(change, code):
    async def body(client, fake):
        async with client.post(
            "/app/api/data/lookups", json={**NEW_LIST, **change}, headers=WRITE
        ) as resp:
            return await _json(resp), fake.calls

    assert _serve(body) == ((400, {"error": code}), [])


def test_updating_and_removing_a_list_check_the_id_pin_and_confirmation():
    async def body(client, fake):
        answers = []
        for method, path, payload in (
            ("PUT", f"/app/api/data/lookups/{LOOKUP}", {"expected_sha256": SHA}),
            ("PUT", f"/app/api/data/lookups/{LOOKUP}", {"expected_sha256": "nope"}),
            ("PUT", f"/app/api/data/lookups/{LOOKUP}", {}),
            ("PUT", "/app/api/data/lookups/built-in-ieee-oui", {"expected_sha256": SHA}),
            ("DELETE", f"/app/api/data/lookups/{LOOKUP}", {"confirm": "yes"}),
            ("DELETE", f"/app/api/data/lookups/{LOOKUP}", {"confirm": LOOKUP}),
        ):
            async with client.request(method, path, json=payload, headers=WRITE) as resp:
                answers.append(await _json(resp))
        return answers, [(m, p, b) for m, p, _q, b, _h in fake.calls]

    answers, calls = _serve(body)
    assert answers[0][0] == 200 and "entries" not in answers[0][1]
    assert answers[1:5] == [
        (400, {"error": "invalid_lookup_sha256"}),
        (400, {"error": "invalid_lookup_sha256"}),
        (404, {"error": "lookup_not_found"}),
        (400, {"error": "confirmation_required"}),
    ]
    assert answers[5] == (200, {"id": LOOKUP, "deleted": True})
    assert calls == [
        ("PUT", f"/v1/data/lookups/{LOOKUP}", {"expected_sha256": SHA}),
        ("DELETE", f"/v1/data/lookups/{LOOKUP}", {"confirm": LOOKUP}),
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "anything"},
        {"origin": "elsewhere"},
        {"id": "../../v1/sources"},
        {"name": None},
    ],
)
def test_a_malformed_list_from_the_receiver_is_not_passed_on(change):
    async def body(client, fake):
        fake.lookup = {**fake.lookup, **change}
        async with client.get("/app/api/data/lookups") as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


def test_lookup_refusals_from_the_receiver_arrive_as_their_codes():
    async def body(client, fake):
        answers = []
        for status, code in (
            (409, "lookup_pin_mismatch"),
            (422, "invalid_lookup_payload"),
            (502, "lookup_fetch_failed"),
            (500, "lookups_unreadable"),
        ):
            fake.override = lambda _r, s=status, c=code: web.json_response({"error": c}, status=s)
            async with client.post("/app/api/data/lookups", json=NEW_LIST, headers=WRITE) as resp:
                answers.append(await _json(resp))
        return answers

    assert _serve(body) == [
        (409, {"error": "lookup_pin_mismatch"}),
        (400, {"error": "invalid_lookup_payload"}),
        (502, {"error": "lookup_fetch_failed"}),
        (502, {"error": "lookups_unreadable"}),
    ]


def test_signatures_are_projected():
    async def body(client, _fake):
        async with client.get("/app/api/data/signatures") as resp:
            return await _json(resp)

    status, answer = _serve(body)
    assert status == 200
    assert answer["entries"] == {"oui": 3, "company_ids": 2, "service_uuids": 1, "rules": 2}
    (rule,) = answer["rules"]
    assert set(rule) == {"id", "technology", "category", "confidence", "match", "origin"}
    assert rule["match"][0] == {"field": "SSID", "operator": "present"}
    assert rule["match"][1]["value"] == "v" * 256
    (entry,) = answer["lookup_sets"]
    assert "summary_json" not in entry and entry["current"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"lookup_sha256": "nope"},
        {"rules": "all"},
        {"rules": [{"id": "x", "match": [{"field": "f", "operator": "regex"}]}]},
        {"rules": [{"id": "x", "match": "f"}]},
        {"lookup_sets": [{"id": 1, "sha256": "x", "entries": {}}]},
        {"lookup_sets": [{"id": -1, "sha256": SHA, "entries": {}}]},
        {"entries": None},
        {"rules_total": "2"},
    ],
)
def test_malformed_signatures_are_not_passed_on(change):
    async def body(client, fake):
        fake.signatures = {**fake.signatures, **change}
        async with client.get("/app/api/data/signatures") as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


def test_export_names_are_built_from_checked_values_only():
    from datetime import UTC, datetime

    when = datetime(2026, 12, 16, 5, 30, 1, tzinfo=UTC)
    assert receiver_data.export_name("kml", "share_safe", when) == (
        "cookie-jar-share-safe-20261216T053001Z.kml"
    )
    with pytest.raises(ReceiverUnavailable):
        receiver_data.export_name("exe", "share_safe", when)
