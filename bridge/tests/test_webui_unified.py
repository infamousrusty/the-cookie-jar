"""Tests for the unified admin UI sub-app (no BLE/MQTT needed).

Same self-contained style as test_webui.py: drive an aiohttp TestServer inside
asyncio.run, so the suite needs only pytest + aiohttp.

Covers the Stage-1 invariants that matter for security review:
  * the shell is served behind /app/ with a strict, inline-free CSP;
  * the CSP is scoped to the sub-app and does NOT leak onto the legacy index;
  * the overview endpoint exposes only an allow-listed projection of state;
  * the shipped frontend contains no unsafe DOM/eval sinks.
"""

import asyncio
import json
import re
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import biscuit_bridge.webui_app as webui_app  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402

_STATIC = Path(webui_app.__file__).parent / "static"


class StubRunner:
    def state_snapshot(self):
        return {
            "node_id": "node-01",
            "name": "Biscuit Recon Node 01",
            "transport": "ble",
            # Fields the overview projection must NOT surface:
            "devices": [{"address": "AA:BB:CC:DD:EE:FF", "name": "Biscuit"}],
            "connected": "AA:BB:CC:DD:EE:FF",
            "scan_state": "wifi",
            "mqtt_connected": True,
            "setup": [
                {
                    "code": "MQTT-03",
                    "problem": "mqtt_ca_cert is /ssl/mqtt-ca.crt, which does not exist",
                    "fix": "Copy the CA certificate there",
                    "rechecked": "yes",  # only a real true counts
                    # Not part of a finding: must not reach the page.
                    "detail": "secret-internal-detail",
                }
            ],
            "connection": {
                "profile": "homeassistant",
                "tier": "local",
                "shared_account": True,
                # Not part of the projection: must not reach the page.
                "password": "secret-internal-detail",
            },
            "min_rssi": -95,
            "last_error": "secret-internal-detail",
            "attacks_enabled": True,
            "counts": {"bt": 1, "ap": 2, "sta": 3},
        }

    async def submit_command(self, payload):  # pragma: no cover - unused here
        raise AssertionError("the Stage-1 shell must not submit commands")


def _run(coro):
    return asyncio.run(coro)


async def _with_client(coro_fn):
    server = TestServer(build_app(StubRunner()))
    client = TestClient(server)
    await client.start_server()
    try:
        return await coro_fn(client)
    finally:
        await client.close()


def test_shell_index_served():
    async def body(client):
        resp = await client.get("/app/")
        assert resp.status == 200
        assert resp.content_type == "text/html"
        text = await resp.text()
        assert "The Cookie Jar" in text
        # No inline script/style/handlers in the shipped HTML.
        assert "<script>" not in text
        assert "onclick=" not in text and "onload=" not in text
        assert "style=" not in text

    _run(_with_client(body))


def test_shell_csp_is_strict():
    async def body(client):
        resp = await client.get("/app/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "default-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "base-uri 'none'" in csp
        assert "require-trusted-types-for 'script'" in csp
        assert "unsafe-inline" not in csp
        assert "unsafe-eval" not in csp
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert resp.headers.get("Referrer-Policy") == "no-referrer"

    _run(_with_client(body))


def test_static_asset_served_with_csp():
    async def body(client):
        resp = await client.get("/app/assets/app.js")
        assert resp.status == 200
        assert "require-trusted-types-for 'script'" in resp.headers.get(
            "Content-Security-Policy", ""
        )

    _run(_with_client(body))


def test_legacy_index_not_csp_scoped():
    """The strict CSP must apply only to the sub-app, so the legacy inline-script
    index at / keeps working (no regression)."""

    async def body(client):
        resp = await client.get("/")
        assert resp.status == 200
        assert "Content-Security-Policy" not in resp.headers

    _run(_with_client(body))


def test_overview_projection_is_allowlisted():
    async def body(client):
        resp = await client.get("/app/api/overview")
        assert resp.status == 200
        data = await resp.json()
        assert set(data) == {
            "name",
            "transport",
            "connected",
            "scan_state",
            "mqtt_connected",
            "setup",
            "connection",
            "attacks_enabled",
            "counts",
        }
        assert data["mqtt_connected"] is True
        assert data["setup"] == [
            {
                "code": "MQTT-03",
                "problem": "mqtt_ca_cert is /ssl/mqtt-ca.crt, which does not exist",
                "fix": "Copy the CA certificate there",
                "rechecked": False,
            }
        ]
        assert data["connection"] == {
            "profile": "homeassistant",
            "tier": "local",
            "shared_account": True,
        }
        assert "secret-internal-detail" not in json.dumps(data)
        assert set(data["counts"]) == {"bt", "ap", "sta"}
        assert data["attacks_enabled"] is True
        assert data["counts"]["sta"] == 3
        # Internal fields are not leaked through the UI surface.
        assert "last_error" not in data
        assert "devices" not in data
        assert "min_rssi" not in data

    _run(_with_client(body))


def test_frontend_has_no_unsafe_sinks():
    """Guard the safe-DOM invariant at the source level, in every script.

    Scans executable lines only (``//`` comments stripped) so a file can still
    document the banned sinks by name.
    """
    scripts = sorted(_STATIC.glob("*.js"))
    assert {path.name for path in scripts} >= {"app.js", "ui.js", "data.js", "changes.js"}
    for path in scripts:
        code = []
        for line in path.read_text(encoding="utf-8").splitlines():
            head = line.split("//", 1)[0]
            code.append(head)
        js = "\n".join(code)
        for sink in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            'setAttribute("style"',
            'setAttribute("on',
        ):
            assert sink not in js, f"unsafe sink {sink!r} present in {path.name}"


def test_frontend_modules_load_only_from_this_origin():
    """Every import is a relative path to a file served from this sub-app."""
    found = 0
    for path in sorted(_STATIC.glob("*.js")):
        source = path.read_text(encoding="utf-8")
        # Import statements only: ``import ... from "x";`` on one line, or the
        # closing ``} from "x";`` of one that spans several.
        targets = re.findall(r'(?m)^(?:import\s[^;]*?|\}\s*)from\s+"([^"]+)";', source)
        # No module is loaded any other way.
        assert "import(" not in source, path.name
        found += len(targets)
        for target in targets:
            assert target.startswith("./") and target.endswith(".js"), (path.name, target)
            assert (_STATIC / target[2:]).is_file(), (path.name, target)
    # app.js imports ui.js and data.js; data.js imports ui.js and map.js.
    assert found >= 4, "imports were not found: update this test"
