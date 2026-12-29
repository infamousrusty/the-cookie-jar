"""Upload-node management in the admin UI: the path from a browser to the receiver.

The receiver's administration API is unauthenticated on a Unix socket, and the
admin UI is the only network path to it. These tests drive the real UI
application on a real socket, in front of a stand-in for the receiver on a real
Unix socket, and pin what that path must and must not do: which requests can be
made at all, what a cross-site page can do (nothing), what reaches a browser
from the receiver's answers, and that a token is never logged.

The stand-in speaks the receiver's API. That it matches the real one is tested
in ``receiver/tests/test_admin_ui_contract.py``, against the real service.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import biscuit_bridge.webui_app as webui_app  # noqa: E402
from biscuit_bridge import receiver_admin  # noqa: E402
from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.config import load  # noqa: E402
from biscuit_bridge.receiver_admin import (  # noqa: E402
    ReceiverAdmin,
    ReceiverError,
    ReceiverUnavailable,
    clean_name,
    clean_quota,
    project_sources,
    project_status,
    read_limited,
    valid_source_id,
)
from biscuit_bridge.webui import build_app  # noqa: E402

WRITE = {WRITE_HEADER: "1"}
NODE = "0123456789abcdef"
OTHER = "fedcba9876543210"
# Beside a bridge that has no Supervisor.
NO_SWITCH = {"port": None, "can_switch": False}
TOKEN = "tok_" + "Aa0-_" * 8  # 44 characters from the token alphabet


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}

    async def submit_command(self, payload: dict) -> None:  # pragma: no cover - unused
        raise AssertionError("no command is expected here")


class FakeReceiver:
    """The receiver's admin API, in memory, with switches for misbehaviour."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object]] = []
        self.sources: dict[str, dict] = {
            NODE: {"name": "North gate", "enabled": True, "quota_per_hour": 60}
        }
        # When set, every request is answered with this instead.
        self.override: Callable[[], web.Response] | None = None
        self.delay = 0.0
        self.issue_token = TOKEN
        self.issue_id: str | None = None
        # Sent with every create and rotate answer; the UI must not pass it on.
        self.issue_extra = {"token_sha256": "ab" * 32, "state_file": "/data/receiver/sources.json"}

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        return app

    async def _handle(self, request: web.Request) -> web.Response:
        raw = await request.read()
        body = json.loads(raw) if raw else None
        self.calls.append((request.method, request.path, body))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.override is not None:
            # A response object serves one request: build one per call.
            return self.override()
        method, path = request.method, request.path
        if (method, path) == ("GET", "/v1/status"):
            return web.json_response(
                {
                    "uptime_seconds": 12,
                    "sources": len(self.sources),
                    "uploads": 3,
                    "observations": 40,
                    "archive_bytes": 2048,
                    "max_archive_bytes": 4096,
                    "retention_days": 14,
                    "quarantined": 0,
                    # Fields the UI must not pass on:
                    "last_retention_run": {"deleted": 1, "path": "/data/receiver"},
                    "internal_path": "/data/receiver/index.sqlite",
                    "retention_days_text": "14",
                }
            )
        if (method, path) == ("GET", "/v1/sources"):
            listed = [{"source_id": sid, **entry} for sid, entry in self.sources.items()]
            return web.json_response({"sources": listed})
        if (method, path) == ("POST", "/v1/sources"):
            new_id = self.issue_id or OTHER
            self.sources[new_id] = {
                "name": body["name"],
                "enabled": True,
                "quota_per_hour": body.get("quota_per_hour", 60),
            }
            return web.json_response(
                {"source_id": new_id, "token": self.issue_token, **self.issue_extra}, status=201
            )
        source_id = path.split("/")[3] if path.startswith("/v1/sources/") else ""
        if source_id not in self.sources:
            return web.json_response({"error": "source_not_found"}, status=404)
        if method == "POST" and path.endswith("/rotate"):
            return web.json_response(
                {
                    "source_id": self.issue_id or source_id,
                    "token": self.issue_token,
                    **self.issue_extra,
                }
            )
        if method == "PATCH":
            self.sources[source_id].update(body)
            return web.json_response({"source_id": source_id})
        if method == "DELETE":
            del self.sources[source_id]
            return web.json_response({"source_id": source_id})
        return web.json_response({"error": "unknown"}, status=400)  # pragma: no cover


def _serve(body, *, enabled: bool = True, running: bool = True):
    """Run ``body(client, fake)`` with the UI in front of a fake receiver."""

    async def main():
        # A short path: a Unix socket address is limited to about 108 bytes.
        root = Path(tempfile.mkdtemp(prefix="cj-"))
        socket_path = str(root / "admin.sock")
        fake = FakeReceiver()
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


# -- what the UI shows --------------------------------------------------------


def test_without_a_receiver_the_view_says_so_and_offers_nothing():
    async def body(client, fake):
        async with client.get("/app/api/receiver") as resp:
            overview = await _json(resp)
        writes = []
        for method, path in (
            ("POST", "/app/api/receiver/nodes"),
            ("POST", f"/app/api/receiver/nodes/{NODE}/rotate"),
            ("PATCH", f"/app/api/receiver/nodes/{NODE}"),
            ("DELETE", f"/app/api/receiver/nodes/{NODE}"),
        ):
            async with client.request(method, path, json={"name": "x"}, headers=WRITE) as resp:
                writes.append(await _json(resp))
        return overview, writes, fake.calls

    overview, writes, calls = _serve(body, enabled=False)
    assert overview == (200, {"enabled": False, **NO_SWITCH})
    assert writes == [(404, {"error": "receiver_not_enabled"})] * 4
    assert calls == []


def test_a_receiver_that_is_not_answering_is_reported_not_hidden(caplog):
    async def body(client, fake):
        async with client.get("/app/api/receiver") as resp:
            overview = await _json(resp)
        async with client.post(
            "/app/api/receiver/nodes", json={"name": "x"}, headers=WRITE
        ) as resp:
            return overview, await _json(resp)

    with caplog.at_level(logging.WARNING, logger="biscuit_bridge.receiver_admin"):
        overview, add = _serve(body, running=False)
    assert overview == (200, {"enabled": True, "reachable": False, "stopped": {}, **NO_SWITCH})
    assert add == (503, {"error": "receiver_unavailable"})
    # Why it failed is for the log, not the browser.
    assert "receiver admin socket" in caplog.text


def test_the_overview_is_an_allow_listed_projection():
    async def body(client, fake):
        fake.sources["not-an-id"] = {"name": "x", "enabled": True, "quota_per_hour": 1}
        fake.sources[OTHER] = {
            "name": "South " + "x" * 200,
            "enabled": False,
            "quota_per_hour": 5,
            "token_sha256": "ab" * 32,
        }
        async with client.get("/app/api/receiver") as resp:
            return resp.status, await resp.json(), resp.headers

    status, data, headers = _serve(body)
    assert status == 200
    assert data["enabled"] is True and data["reachable"] is True
    assert data["status"] == {
        "uptime_seconds": 12,
        "sources": 3,
        "uploads": 3,
        "observations": 40,
        "archive_bytes": 2048,
        "max_archive_bytes": 4096,
        "retention_days": 14,
        "quarantined": 0,
    }
    assert data["sources"] == [
        {"source_id": NODE, "name": "North gate", "enabled": True, "quota_per_hour": 60},
        {
            "source_id": OTHER,
            "name": ("South " + "x" * 200)[:64],
            "enabled": False,
            "quota_per_hour": 5,
        },
    ]
    assert "token_sha256" not in json.dumps(data) and "/data/receiver" not in json.dumps(data)
    assert headers["Cache-Control"] == "no-store"
    assert "default-src 'self'" in headers["Content-Security-Policy"]


# -- issuing and changing credentials -----------------------------------------


def test_registering_a_node_returns_its_token_once_and_never_logs_it(caplog):
    async def body(client, fake):
        async with client.post(
            "/app/api/receiver/nodes",
            json={"name": "  South   gate ", "quota_per_hour": 12},
            headers=WRITE,
        ) as resp:
            return resp.status, await resp.json(), resp.headers, fake.calls

    with caplog.at_level(logging.DEBUG):
        status, data, headers, calls = _serve(body)
    assert (status, data) == (201, {"source_id": OTHER, "token": TOKEN})
    assert headers["Cache-Control"] == "no-store"
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    # The body sent on is rebuilt from validated fields.
    assert calls == [("POST", "/v1/sources", {"name": "South gate", "quota_per_hour": 12})]
    assert TOKEN not in caplog.text
    assert f"node {OTHER} registered from the admin UI" in caplog.text


def test_rotate_disable_requota_and_revoke(caplog):
    async def body(client, fake):
        results = {}
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            results["rotate"] = await _json(resp)
        async with client.patch(
            f"/app/api/receiver/nodes/{NODE}", json={"enabled": False}, headers=WRITE
        ) as resp:
            results["disable"] = await _json(resp)
        async with client.patch(
            f"/app/api/receiver/nodes/{NODE}", json={"quota_per_hour": 7}, headers=WRITE
        ) as resp:
            results["quota"] = await _json(resp)
        state = dict(fake.sources[NODE])
        async with client.delete(f"/app/api/receiver/nodes/{NODE}", headers=WRITE) as resp:
            results["revoke"] = await _json(resp)
        return results, state, fake.sources, fake.calls

    with caplog.at_level(logging.DEBUG):
        results, state, sources, calls = _serve(body)
    assert TOKEN not in caplog.text and "token_sha256" not in caplog.text
    assert f"node {NODE} token rotated from the admin UI" in caplog.text
    assert results["rotate"] == (200, {"source_id": NODE, "token": TOKEN})
    assert results["disable"] == (200, {"source_id": NODE})
    assert results["quota"] == (200, {"source_id": NODE})
    assert results["revoke"] == (200, {"source_id": NODE})
    assert state == {"name": "North gate", "enabled": False, "quota_per_hour": 7}
    assert sources == {}
    assert [(method, path) for method, path, _ in calls] == [
        ("POST", f"/v1/sources/{NODE}/rotate"),
        ("PATCH", f"/v1/sources/{NODE}"),
        ("PATCH", f"/v1/sources/{NODE}"),
        ("DELETE", f"/v1/sources/{NODE}"),
    ]


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "invalid_name"),
        ({"name": ""}, "invalid_name"),
        ({"name": "   "}, "invalid_name"),
        ({"name": "x" * 65}, "invalid_name"),
        ({"name": 7}, "invalid_name"),
        ({"name": ["a"]}, "invalid_name"),
        ({"name": "bell\x07"}, "invalid_name"),
        ({"name": "ok", "quota_per_hour": 0}, "invalid_quota"),
        ({"name": "ok", "quota_per_hour": 10001}, "invalid_quota"),
        ({"name": "ok", "quota_per_hour": True}, "invalid_quota"),
        ({"name": "ok", "quota_per_hour": "60"}, "invalid_quota"),
        ({"name": "ok", "quota_per_hour": 1.5}, "invalid_quota"),
        ({"name": "ok", "token": "chosen-by-the-operator"}, "unknown_field"),
        ({"name": "ok", "enabled": False}, "unknown_field"),
    ],
)
def test_a_bad_registration_is_refused_before_it_reaches_the_receiver(payload, code):
    async def body(client, fake):
        async with client.post("/app/api/receiver/nodes", json=payload, headers=WRITE) as resp:
            return await _json(resp), fake.calls

    assert _serve(body) == ((400, {"error": code}), [])


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "no_changes"),
        ({"enabled": "false"}, "invalid_enabled"),
        ({"enabled": 0}, "invalid_enabled"),
        ({"quota_per_hour": -1}, "invalid_quota"),
        ({"name": "renamed"}, "unknown_field"),
    ],
)
def test_a_bad_update_is_refused_before_it_reaches_the_receiver(payload, code):
    async def body(client, fake):
        async with client.patch(
            f"/app/api/receiver/nodes/{NODE}", json=payload, headers=WRITE
        ) as resp:
            return await _json(resp), fake.calls

    assert _serve(body) == ((400, {"error": code}), [])


@pytest.mark.parametrize(
    "body_kwargs",
    [
        {"data": b"name=x", "headers": {"Content-Type": "application/x-www-form-urlencoded"}},
        {"data": b'{"name": "x"}', "headers": {"Content-Type": "text/plain"}},
        {"data": b'{"name": "x"}'},
    ],
)
def test_only_json_bodies_are_accepted(body_kwargs):
    async def body(client, fake):
        headers = {**WRITE, **body_kwargs.get("headers", {})}
        async with client.post(
            "/app/api/receiver/nodes", data=body_kwargs["data"], headers=headers
        ) as resp:
            return await _json(resp), fake.calls

    assert _serve(body) == ((415, {"error": "json_required"}), [])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"{not json", (400, {"error": "invalid_json"})),
        (b"\xff\xfe", (400, {"error": "invalid_json"})),
        (b'["name"]', (400, {"error": "invalid_json"})),
        (b'"name"', (400, {"error": "invalid_json"})),
        (b'{"name": "' + b"x" * 5000 + b'"}', (413, {"error": "body_too_large"})),
    ],
)
def test_malformed_and_oversized_bodies_are_refused(raw, expected):
    async def body(client, fake):
        async with client.post(
            "/app/api/receiver/nodes",
            data=raw,
            headers={**WRITE, "Content-Type": "application/json"},
        ) as resp:
            return await _json(resp), fake.calls

    assert _serve(body) == (expected, [])


# -- the node id is the only browser input that reaches a path ----------------


@pytest.mark.parametrize(
    "source_id",
    [
        "0123456789abcde",  # too short
        "0123456789abcdef0",  # too long
        "0123456789ABCDEF",  # the receiver issues lower case only
        "0123456789abcdeg",
        "..%2Fstatus",
        "%2E%2E%2F%2E%2E%2Fv1%2Fretention%2Frun",
        "0123456789abcdef%2Frotate",
        "0123456789abcdef%3Fx=1",
        "0123456789abcdef%0A",
        "retention",
    ],
)
def test_a_malformed_node_id_never_reaches_the_admin_socket(source_id):
    async def body(client, fake):
        seen = []
        async with client.post(
            f"/app/api/receiver/nodes/{source_id}/rotate", headers=WRITE
        ) as resp:
            seen.append(resp.status)
        async with client.patch(
            f"/app/api/receiver/nodes/{source_id}", json={"enabled": False}, headers=WRITE
        ) as resp:
            seen.append(resp.status)
        async with client.delete(f"/app/api/receiver/nodes/{source_id}", headers=WRITE) as resp:
            seen.append(resp.status)
        return seen, fake.calls

    seen, calls = _serve(body)
    assert set(seen) <= {404, 405}, seen
    assert calls == []


def test_the_ui_cannot_reach_other_admin_operations():
    # The receiver's API also has a retention run. Nothing here maps to it.
    async def body(client, fake):
        seen = []
        for method, path in (
            ("POST", "/app/api/receiver/retention/run"),
            ("POST", "/app/api/receiver/v1/retention/run"),
            ("GET", "/app/api/receiver/nodes"),
            ("GET", f"/app/api/receiver/nodes/{NODE}"),
            ("PUT", f"/app/api/receiver/nodes/{NODE}"),
        ):
            async with client.request(method, path, headers=WRITE) as resp:
                seen.append(resp.status)
        return seen, fake.calls

    seen, calls = _serve(body)
    assert set(seen) <= {404, 405}
    assert calls == []


# -- a cross-site page can change nothing -------------------------------------


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "missing_request_header"),
        ({WRITE_HEADER: "0"}, "missing_request_header"),
        ({WRITE_HEADER: "true"}, "missing_request_header"),
        ({"X-Requested-With": "XMLHttpRequest"}, "missing_request_header"),
        ({**WRITE, "Sec-Fetch-Site": "cross-site"}, "cross_site_request"),
        ({**WRITE, "Sec-Fetch-Site": "same-site"}, "cross_site_request"),
        ({**WRITE, "Sec-Fetch-Site": "none"}, "cross_site_request"),
    ],
)
def test_a_write_without_proof_of_same_origin_is_refused(headers, code):
    async def body(client, fake):
        seen = []
        for method, path, payload in (
            ("POST", "/app/api/receiver/nodes", {"name": "x"}),
            ("POST", f"/app/api/receiver/nodes/{NODE}/rotate", None),
            ("PATCH", f"/app/api/receiver/nodes/{NODE}", {"enabled": False}),
            ("DELETE", f"/app/api/receiver/nodes/{NODE}", None),
        ):
            async with client.request(method, path, json=payload, headers=headers) as resp:
                seen.append(await _json(resp))
                assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
        return seen, fake.calls, fake.sources

    seen, calls, sources = _serve(body)
    assert seen == [(403, {"error": code})] * 4
    assert calls == []
    assert sources[NODE]["enabled"] is True


def test_a_same_origin_write_and_every_read_pass_the_guard():
    async def body(client, fake):
        async with client.post(
            "/app/api/receiver/nodes",
            json={"name": "x"},
            headers={**WRITE, "Sec-Fetch-Site": "same-origin"},
        ) as resp:
            write = resp.status
        # Reads need no header, and a cross-site read changes nothing: the
        # browser's same-origin policy keeps the answer from the other page.
        async with client.get(
            "/app/api/receiver", headers={"Sec-Fetch-Site": "cross-site"}
        ) as resp:
            read = resp.status
        return write, read

    assert _serve(body) == (201, 200)


def test_the_front_end_sends_the_header_the_server_requires():
    # The request helpers every view uses live in ui.js.
    script = (Path(webui_app.__file__).parent / "static" / "ui.js").read_text(encoding="utf-8")
    assert f'headers["{WRITE_HEADER}"] = "1"' in script
    assert WRITE_HEADER == "X-Cookie-Jar-Request"


# -- the receiver's answers are not trusted -----------------------------------


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (404, {"error": "source_not_found"}, (404, {"error": "source_not_found"})),
        (409, {"error": "maximum_sources"}, (409, {"error": "maximum_sources"})),
        (409, {"error": "weak_token"}, (409, {"error": "request_refused"})),
        (400, {"error": "<script>alert(1)</script>"}, (400, {"error": "request_refused"})),
        (400, {"error": ["invalid_name"]}, (400, {"error": "request_refused"})),
        (418, {"error": "invalid_name"}, (400, {"error": "invalid_name"})),
        (500, {"error": "state_not_written"}, (502, {"error": "state_not_written"})),
        (500, {"error": "Traceback (most recent call last)"}, (502, {"error": "receiver_error"})),
        (503, {}, (502, {"error": "receiver_error"})),
    ],
)
def test_receiver_errors_are_mapped_to_known_codes(status, payload, expected):
    async def body(client, fake):
        fake.override = lambda: web.json_response(payload, status=status)
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(body) == expected


@pytest.mark.parametrize(
    "response",
    [
        lambda: web.Response(text="<html>proxy error</html>", content_type="text/html"),
        lambda: web.Response(body=b"\xff\xfe\x00", content_type="application/json"),
        lambda: web.json_response(["source_id", "token"]),
        lambda: web.json_response("a string"),
        lambda: web.Response(
            body=b"{" + b" " * (300 * 1024) + b"}", content_type="application/json"
        ),
    ],
)
def test_an_answer_that_is_not_a_small_json_object_is_an_outage(response):
    async def body(client, fake):
        fake.override = response
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            write = await _json(resp)
        async with client.get("/app/api/receiver") as resp:
            return write, await _json(resp)

    write, read = _serve(body)
    assert write == (503, {"error": "receiver_bad_response"})
    assert read == (200, {"enabled": True, "reachable": False, "stopped": {}, **NO_SWITCH})


@pytest.mark.parametrize(
    ("issue_id", "issue_token"),
    [
        (None, ""),
        (None, "short"),
        (None, "has spaces " + "a" * 40),
        (None, "<b>" + "a" * 40),
        (None, "a" * 257),
        (None, 12345),
        (None, None),
        (OTHER, TOKEN),  # a token for a different node than the one rotated
        ("not-an-id", TOKEN),
    ],
)
def test_an_implausible_credential_answer_is_not_passed_on(issue_id, issue_token):
    async def body(client, fake):
        fake.issue_id, fake.issue_token = issue_id, issue_token
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


@pytest.mark.parametrize(
    ("issue_id", "issue_token"),
    [("not-an-id", TOKEN), ("<script>", TOKEN), (NODE.upper(), TOKEN), (None, "short")],
)
def test_an_implausible_answer_to_a_registration_is_not_passed_on(issue_id, issue_token):
    async def body(client, fake):
        fake.issue_id, fake.issue_token = issue_id, issue_token
        async with client.post(
            "/app/api/receiver/nodes", json={"name": "x"}, headers=WRITE
        ) as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


@pytest.mark.parametrize("status", [204, 301, 302, 304])
def test_only_a_success_from_the_receiver_is_reported_as_one(status):
    # A PATCH answer carries nothing the UI needs, so nothing else would notice.
    async def body(client, fake):
        fake.override = lambda: web.json_response({"source_id": NODE}, status=status)
        async with client.patch(
            f"/app/api/receiver/nodes/{NODE}", json={"enabled": False}, headers=WRITE
        ) as resp:
            return await _json(resp)

    expected = (
        (200, {"source_id": NODE}) if status == 204 else (503, {"error": "receiver_bad_response"})
    )
    assert _serve(body) == expected


def test_a_valid_answer_padded_past_the_size_limit_is_an_outage():
    # Cut at the limit it would still parse: the length is what refuses it.
    async def body(client, fake):
        padded = json.dumps({"source_id": NODE, "token": TOKEN}).encode() + b" " * (300 * 1024)
        fake.override = lambda: web.Response(body=padded, content_type="application/json")
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_bad_response"})


def test_an_answer_is_read_up_to_the_limit_and_no_further():
    class Endless:
        def __init__(self) -> None:
            self.asked: list[int] = []

        async def read(self, n: int = -1) -> bytes:
            self.asked.append(n)
            assert n >= 0, "an unbounded read"
            return b"x" * min(n, 4)  # short reads, as a socket gives them

    stream = Endless()
    data = asyncio.run(read_limited(stream, 10))
    assert len(data) == 11  # one past the limit, so the caller can tell
    assert max(stream.asked) <= 11

    class Short:
        def __init__(self) -> None:
            self.parts = [b"ab", b"c", b""]

        async def read(self, n: int = -1) -> bytes:
            return self.parts.pop(0)

    assert asyncio.run(read_limited(Short(), 10)) == b"abc"


def test_a_receiver_that_does_not_answer_in_time_is_an_outage(monkeypatch):
    monkeypatch.setattr(receiver_admin, "_TIMEOUT_SECONDS", 0.2)

    async def body(client, fake):
        fake.delay = 2.0
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            return await _json(resp)

    assert _serve(body) == (503, {"error": "receiver_unavailable"})


def test_redirects_from_the_socket_are_not_followed():
    async def body(client, fake):
        fake.override = lambda: web.Response(status=307, headers={"Location": "/v1/retention/run"})
        async with client.post(f"/app/api/receiver/nodes/{NODE}/rotate", headers=WRITE) as resp:
            return await _json(resp), [path for _, path, _ in fake.calls]

    result, paths = _serve(body)
    assert result == (503, {"error": "receiver_bad_response"})
    assert paths == [f"/v1/sources/{NODE}/rotate"]


# -- the pure parts -----------------------------------------------------------


def test_names_are_collapsed_and_bounded():
    assert clean_name("  a \t b\n") == "a b"
    assert clean_name("x" * 64) == "x" * 64
    for bad in ("", " ", "x" * 65, None, 1, b"x", "a\x00b"):
        with pytest.raises(ReceiverError) as raised:
            clean_name(bad)
        assert (raised.value.status, raised.value.code) == (400, "invalid_name")


def test_quotas_are_whole_numbers_in_range():
    assert clean_quota(1) == 1 and clean_quota(10000) == 10000
    for bad in (0, 10001, -5, True, False, "5", 2.0, None):
        with pytest.raises(ReceiverError) as raised:
            clean_quota(bad)
        assert raised.value.code == "invalid_quota"


def test_node_ids_are_sixteen_lower_case_hex_digits():
    assert valid_source_id(NODE) == NODE
    for bad in ("", NODE.upper(), NODE + "0", NODE[:-1], NODE + "\n", "../" + NODE, None, 5):
        with pytest.raises(ReceiverError) as raised:
            valid_source_id(bad)
        assert (raised.value.status, raised.value.code) == (404, "source_not_found")


def test_projections_drop_what_they_do_not_recognise():
    assert project_status({"uploads": 3, "retention_days": True, "observations": "9", "x": 1}) == {
        "uploads": 3
    }
    # Of the last retention run, only whether it finished, and only if it says.
    run = {"ran_at": "2026-12-15T10:00:00+00:00", "uploads_purged": 4, "bytes_freed": 9}
    assert project_status({"last_retention_run": {**run, "complete": True}}) == {
        "retention_incomplete": 0
    }
    assert project_status({"last_retention_run": {**run, "complete": False}}) == {
        "retention_incomplete": 1
    }
    for unsaid in (None, run, {"complete": "no"}, {"complete": 0}, "complete", [True]):
        assert project_status({"last_retention_run": unsaid}) == {}
    # A top-level field of that name from the receiver is not taken as given.
    assert project_status({"retention_incomplete": 0}) == {}
    # What a newer release wrote: two whole numbers for each part it knows.
    both = {"found": 99, "known": 9}
    assert project_status({"newer": {"index": {**both, "path": "/data"}, "diary": both}}) == {
        "index_version": 99,
        "index_version_known": 9,
    }
    for unsaid in (
        None,
        [],
        {"nodes": 2},
        {"nodes": {"found": 2}},
        {"nodes": {**both, "known": "1"}},
    ):
        assert project_status({"newer": unsaid}) == {}
    assert project_sources(
        [
            {"source_id": NODE, "name": "a", "quota_per_hour": 1, "enabled": True},
            # A state that is not stated is not guessed.
            {"source_id": NODE, "name": "a", "quota_per_hour": 1},
            {"source_id": NODE, "name": "a", "quota_per_hour": 1, "enabled": "false"},
            {"source_id": NODE, "name": "a", "quota_per_hour": "1"},
            {"source_id": NODE, "name": 5, "quota_per_hour": 1},
            {"source_id": "x", "name": "a", "quota_per_hour": 1},
            "not a mapping",
        ]
    ) == [{"source_id": NODE, "name": "a", "enabled": True, "quota_per_hour": 1}]
    with pytest.raises(ReceiverUnavailable):
        project_sources(None)
    with pytest.raises(ReceiverUnavailable):
        project_sources({"sources": []})


# -- the counters alone (for the MQTT entities) --------------------------------


def _with_admin(body, *, running: bool = True):
    """Run ``body(admin, fake)`` with the client alone in front of a fake receiver."""

    async def main():
        root = Path(tempfile.mkdtemp(prefix="cj-"))
        socket_path = str(root / "admin.sock")
        fake = FakeReceiver()
        backend = web.AppRunner(fake.app())
        await backend.setup()
        if running:
            await web.UnixSite(backend, socket_path).start()
        try:
            return await body(ReceiverAdmin(socket_path), fake)
        finally:
            await backend.cleanup()
            shutil.rmtree(root, ignore_errors=True)

    return asyncio.run(main())


def test_the_counters_are_read_without_asking_for_the_node_list():
    async def body(admin, fake):
        return await admin.status(), fake.calls

    status, calls = _with_admin(body)
    # One request, and not the one whose answer carries node names.
    assert calls == [("GET", "/v1/status", None)]
    assert status == {
        "uptime_seconds": 12,
        "sources": 1,
        "uploads": 3,
        "observations": 40,
        "archive_bytes": 2048,
        "max_archive_bytes": 4096,
        "retention_days": 14,
        "quarantined": 0,
    }
    assert all(type(value) is int for value in status.values())


def test_reading_the_counters_from_a_receiver_that_is_down_is_a_quiet_outage(caplog):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.receiver_admin")

    async def body(admin, _fake):
        with pytest.raises(ReceiverUnavailable) as raised:
            await admin.status()
        polled = [(r.levelno, r.getMessage()) for r in caplog.records]
        caplog.clear()
        with pytest.raises(ReceiverUnavailable):
            await admin.overview()
        return raised.value, polled, [r.levelno for r in caplog.records]

    error, polled, asked_for = _with_admin(body, running=False)
    # The cause is carried for the one line the poller writes; this call is
    # made every few seconds while the receiver is down, so it does not warn.
    assert (error.status, error.code, error.cause) == (
        503,
        "receiver_unavailable",
        "FileNotFoundError",
    )
    assert polled == [(logging.DEBUG, "receiver admin socket: GET failed (FileNotFoundError)")]
    # A person opening the admin view is a different matter: that is logged.
    assert asked_for == [logging.WARNING]


def test_a_refusal_while_reading_the_counters_is_a_known_code_not_the_receivers_text():
    async def body(admin, fake):
        fake.override = lambda: web.json_response({"error": "<b>made up</b>"}, status=500)
        with pytest.raises(ReceiverError) as raised:
            await admin.status()
        return raised.value.code

    assert _with_admin(body) in receiver_admin._KNOWN_ERRORS | {"receiver_error"}


# -- configuration ------------------------------------------------------------

_BASE = '[privacy]\nmac_mode = "raw"\n\n[mqtt]\ntls = false\n'


def _config(tmp_path, section: str):
    path = tmp_path / "bridge.toml"
    path.write_text(_BASE + section, encoding="utf-8")
    return load(str(path))


def test_the_receiver_socket_is_off_unless_configured(tmp_path):
    assert _config(tmp_path, "").receiver.admin_socket is None
    cfg = _config(tmp_path, '[receiver]\nadmin_socket = "/run/wardrive-receiver/admin.sock"\n')
    assert cfg.receiver.admin_socket == "/run/wardrive-receiver/admin.sock"


@pytest.mark.parametrize("value", ['"run/admin.sock"', '""', "5", "true", '["/run/a.sock"]'])
def test_a_bad_receiver_socket_stops_the_start(tmp_path, value):
    with pytest.raises(ValueError, match=r"receiver\.admin_socket"):
        _config(tmp_path, f"[receiver]\nadmin_socket = {value}\n")
