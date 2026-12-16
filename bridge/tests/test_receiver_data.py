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
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import receiver_admin, receiver_data  # noqa: E402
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
ACTOR = "a" * 32
SHA = "ab" * 32
PAYLOAD = b"MAC,SSID\nAA:BB:CC:DD:EE:FF,net\n"
SEARCH = "c" * 32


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
        # When set, the original is sent in these chunks with no declared length.
        self.stream_chunks: list[bytes] | None = None
        self.search = {
            "id": SEARCH,
            "name": "Wi-Fi",
            "filters": {"radio_type": "WIFI", "has_gps": "1"},
            "updated_at": "2026-12-16T05:00:00+00:00",
            "owner": "not on the allow-list",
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
                    "max_archive_bytes": 1000,
                    "integrity_warnings": 0,
                    "retention_days": 14,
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
                        "schema_version": 9,
                        "path": "/data",
                    },
                    "migrations": [{"migration_key": "m", "state": "completed", "cursor": 5}],
                }
            )
        if (method, path) == ("POST", "/v1/data/reindex"):
            return web.json_response(
                {"indexed": 1, "missing": 0, "quarantined": 0, "deferred": 0, "paths": ["/x"]}
            )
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
                    "history": [{"id": 7, "rssi": -50.0, "note": "private"}],
                }
            )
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
        if (method, path) == ("GET", "/v1/data/map/points"):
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
                    "total": 9,
                    "limit": 5000,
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
    ("GET", "/app/api/data/health"),
    ("POST", "/app/api/data/reindex"),
    ("GET", "/app/api/data/uploads"),
    ("GET", f"/app/api/data/uploads/{UPLOAD}"),
    ("POST", f"/app/api/data/uploads/{UPLOAD}/original"),
    ("DELETE", f"/app/api/data/uploads/{UPLOAD}"),
    ("GET", "/app/api/data/observations"),
    ("GET", "/app/api/data/observations/7"),
    ("PATCH", "/app/api/data/observations/7"),
    ("GET", "/app/api/data/devices"),
    ("GET", "/app/api/data/devices/profile"),
    ("GET", "/app/api/data/sessions"),
    ("GET", "/app/api/data/audit"),
    ("GET", "/app/api/data/map/points"),
    ("GET", "/app/api/data/searches"),
    ("POST", "/app/api/data/searches"),
    ("PUT", f"/app/api/data/searches/{SEARCH}"),
    ("DELETE", f"/app/api/data/searches/{SEARCH}"),
]
# Answered by the bridge alone: the map's tile settings.
BRIDGE_DATA_ROUTES = [("GET", "/app/api/data/map/config")]
RECEIVER_ROUTES = [
    ("GET", "/app/api/receiver"),
    ("POST", "/app/api/receiver/nodes"),
    ("POST", "/app/api/receiver/nodes/0123456789abcdef/rotate"),
    ("PATCH", "/app/api/receiver/nodes/0123456789abcdef"),
    ("DELETE", "/app/api/receiver/nodes/0123456789abcdef"),
    ("POST", "/app/api/receiver/diagnostics"),
]


def test_every_data_and_node_route_is_for_administrators_only():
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
    assert all(
        status == 403 and data == {"error": "admin_required"} for _p, status, data in answers
    )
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
            .replace(SEARCH, "{search_id}")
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
    assert admin_refusal(None) is None
    assert admin_refusal("system-users, system-admin") is None
    assert admin_refusal("system-users") == "admin_required"
    assert admin_refusal("") == "admin_required"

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
    ):
        assert leaked not in text, leaked
    assert out["stats"]["radio_types"] == {"WIFI": 1, "BLE": 1}
    assert set(out["stats"]["latest_upload"]) == {
        "upload_id",
        "received_at",
        "record_count",
        "format",
    }
    observation = out["observation"]
    assert observation["longitude"] is None
    assert len(observation["advertising_data"]) == 4096
    assert observation["raw"] == {"MAC": "AA:BB:CC:DD:EE:FF", "nested": None}
    assert set(out["observations"]["items"][0]) == set(receiver_data.OBSERVATION_FIELDS)
    assert out["upload"]["source_metadata"] == {"device": "Biscuit", "list": None}
    assert out["device"]["history"] == [
        {key: ({"id": 7, "rssi": -50.0}).get(key) for key in receiver_data.DEVICE_HISTORY_FIELDS}
    ]
    assert out["audit"]["items"][0]["details"] == {"actor": ACTOR, "nested": None}
    assert out["health"]["migrations"][0]["state"] == "completed"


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
        fake.override = lambda _request: web.json_response({"integrity": "x", "migrations": []})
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
        for path in (
            "/app/api/data/devices?technology=bad%20label",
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
                else {"note": "", "review_status": "new", "map_excluded": False}
            )
            async with client.request(method, path, json=payload, headers=WRITE) as resp:
                statuses.append(resp.status)
        return statuses, fake.calls

    statuses, calls = _serve(body)
    assert statuses == [404] * 7
    assert calls == []


def test_annotation_is_checked_rebuilt_and_carries_the_actor():
    good = {"note": "a\nb", "review_status": "reviewed", "map_excluded": True}

    async def body(client, fake):
        refused = []
        for bad in (
            {"note": "x"},
            {**good, "review_status": "gone"},
            {**good, "map_excluded": 1},
            {**good, "note": "\x00"},
            {**good, "note": "n" * 2001},
            {**good, "note": None},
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
                        "max_archive_bytes",
                        "integrity_warnings",
                        "retention_days",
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


def test_map_points_carry_drawn_fields_and_real_positions_only():
    async def body(client, fake):
        async with client.get("/app/api/data/map/points?radio_type=WIFI&limit=10") as resp:
            status, data = await _json(resp)
            cache = resp.headers.get("Cache-Control")
        return status, data, cache, fake.calls[-1][2]

    status, data, cache, sent = _serve(body)
    assert (status, cache) == (200, "no-store")
    assert [point["id"] for point in data["items"]] == [1]
    assert set(data["items"][0]) == set(receiver_data.MAP_FIELDS)
    assert (data["total"], data["limit"], data["truncated"]) == (9, 5000, True)
    assert "sql" not in data
    assert sent == {"radio_type": "WIFI", "limit": "10"}


def test_map_filters_are_checked_before_they_cross():
    async def body(client, fake):
        refused = []
        for query in ("has_gps=1", "page=2", "limit=0", "limit=5001", "radio_type=x y"):
            async with client.get("/app/api/data/map/points?" + query) as resp:
                refused.append(await _json(resp))
        return refused, fake.calls

    refused, calls = _serve(body)
    assert [code for _status, code in refused] == [
        {"error": "unknown_filter"},
        {"error": "unknown_filter"},
        {"error": "invalid_limit"},
        {"error": "invalid_limit"},
        {"error": "invalid_radio_type"},
    ]
    assert calls == []


def test_a_map_answer_that_is_not_a_map_is_not_passed_on():
    async def body(client, fake):
        fake.override = lambda _r: web.json_response({"items": [], "total": 0, "limit": 1})
        async with client.get("/app/api/data/map/points") as resp:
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
    messages = set(re.findall(r"^\s+([a-z_]+):", table, re.MULTILINE))
    own = {"receiver_not_enabled", "receiver_unavailable", "receiver_bad_response"}
    missing = (receiver_admin._KNOWN_ERRORS | own) - messages
    assert not missing, sorted(missing)
