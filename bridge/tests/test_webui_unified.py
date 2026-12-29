"""Tests for the unified admin UI sub-app (no BLE/MQTT needed).

Same self-contained style as test_webui.py: drive an aiohttp TestServer inside
asyncio.run, so the suite needs only pytest + aiohttp.

Covers the invariants that matter for security review:
  * the shell is served behind /app/ with a strict, inline-free CSP;
  * the overview endpoint exposes only an allow-listed projection of state;
  * the shipped frontend contains no unsafe DOM/eval sinks;
  * every item in the navigation leads to a view that is built.
"""

import asyncio
import json
import re
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import biscuit_bridge  # noqa: E402
import biscuit_bridge.webui_app as webui_app  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402

_STATIC = Path(webui_app.__file__).parent / "static"
#: The radio's pages, which the image has beside the app (scripts/stage_addon.sh).
_CONSOLE = Path(__file__).resolve().parents[2] / "sdr" / "console"


class StubRunner:
    def state_snapshot(self):
        return {
            "node_id": "node-01",
            "name": "Cookie Jar Node 01",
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


def test_a_browser_asks_before_it_reuses_a_script_it_has_kept():
    """After an update the page must not go on running the old version's
    scripts; an unchanged file costs an empty answer."""

    async def body(client):
        for path in ("app.js", "ui.js", "app.css"):
            resp = await client.get(f"/app/assets/{path}")
            assert resp.status == 200
            assert resp.headers["Cache-Control"] == "no-cache", path
            again = await client.get(
                f"/app/assets/{path}", headers={"If-None-Match": resp.headers["ETag"]}
            )
            assert again.status == 304
            assert again.headers["Cache-Control"] == "no-cache", path

    _run(_with_client(body))


def test_a_tile_origin_in_the_sub_app_policy_is_not_replaced_by_the_listener():
    """The listener repeats the default headers on what it answers itself; a
    policy the sub-app has set, with the map's tile origin, must survive it."""
    from biscuit_bridge.map_tiles import MapSettings, parse_tile_server

    tiles = MapSettings(tiles=parse_tile_server("https://tiles.example.org/{z}/{x}/{y}.png"))

    async def body():
        client = TestClient(TestServer(build_app(StubRunner(), map_settings=tiles)))
        await client.start_server()
        try:
            shell = (await client.get("/app/")).headers["Content-Security-Policy"]
            root = (await client.get("/", allow_redirects=False)).headers
            return shell, root["Content-Security-Policy"]
        finally:
            await client.close()

    shell, root = _run(body())
    assert "img-src 'self' https://tiles.example.org" in shell
    # What the listener answers itself needs no tile origin.
    assert "img-src 'self';" in root and "tiles.example.org" not in root


def test_overview_projection_is_allowlisted():
    async def body(client):
        resp = await client.get("/app/api/overview")
        assert resp.status == 200
        data = await resp.json()
        assert set(data) == {
            "name",
            "version",
            "transport",
            "connected",
            "link",
            "scan_state",
            "min_rssi",
            "mqtt_connected",
            "setup",
            "connection",
            "radio",
            "attacks_enabled",
            "counts",
        }
        assert data["mqtt_connected"] is True
        assert data["radio"] == "none"
        assert data["version"] == biscuit_bridge.__version__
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
        # Shown beside the counts, which mean little without it.
        assert data["min_rssi"] == -95

    _run(_with_client(body))


def test_frontend_has_no_unsafe_sinks():
    """Guard the safe-DOM invariant at the source level, in every script.

    Scans executable lines only (``//`` comments stripped) so a file can still
    document the banned sinks by name.
    """
    scripts = sorted(_STATIC.glob("*.js"))
    assert {path.name for path in scripts} >= {
        "app.js",
        "ui.js",
        "live.js",
        "data.js",
        "changes.js",
    }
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
        # No module is loaded any other way, but for the radio's pages. They are fetched when
        # somebody opens one, by addresses that are written out.
        loaded = re.findall(r'\bimport\("\./radio/([a-z]+\.js)"\)', source)
        assert source.count("import(") == len(loaded), path.name
        assert bool(loaded) is (path.name == "radio.js"), path.name
        for name in loaded:
            assert (_CONSOLE / name).is_file(), name
        found += len(targets)
        for target in targets:
            assert target.startswith("./") and target.endswith(".js"), (path.name, target)
            assert (_STATIC / target[2:]).is_file(), (path.name, target)
    # app.js imports ui.js and data.js; data.js imports ui.js and map.js.
    assert found >= 4, "imports were not found: update this test"


def test_every_navigation_item_leads_to_a_view_that_is_built():
    """No menu item for a page that only says it is not built yet.

    Each entry of ``NAV`` in app.js names its view by reference: a function of
    this module, or a member of another module's view table. A view made on
    the spot from a title (the old ``stageView("…")`` placeholder) is a call,
    and is refused here.
    """
    source = (_STATIC / "app.js").read_text(encoding="utf-8")
    nav = source[source.index("const NAV = [") : source.index("const ROUTES = new Map();")]
    items = re.findall(r'\{ id: "([^"]+)", label: "([^"]+)", view: ([^}]+?) \}', nav)
    assert len(items) == nav.count("{ id: "), "a NAV item is not in the expected one-line form"
    assert len(items) >= 10
    # The other module's view table: each member names a function defined there.
    data = (_STATIC / "data.js").read_text(encoding="utf-8")
    table = data[data.index("export const DATA_VIEWS = {") :]
    data_views = dict(re.findall(r"(?m)^  (\w+): (\w+),$", table[: table.index("};")]))
    assert data_views
    for name, function in data_views.items():
        assert re.search(rf"(?m)^(async )?function {function}\(", data), (name, function)
    for route, _label, view in items:
        assert re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)?", view), (route, view)
        if "." not in view:
            assert re.search(rf"(?m)^(async )?function {view}\(", source) or re.search(
                rf"(?m)^import \{{[^}}]*\b{view}\b[^}}]*\}} from ", source
            ), (route, view)
        else:
            assert view.startswith("DATA_VIEWS."), (route, view)
            assert view.removeprefix("DATA_VIEWS.") in data_views, (route, view)
    assert "stageView" not in source and "later implementation stage" not in source


def test_every_bluetooth_error_code_has_words_in_the_devices_view():
    """The bridge reports short codes; the page must not show one as it stands.

    ``localProblem`` in biscuits.js also relies on how the bridge marks a failed
    search (``DISCOVER_FAILED``), so that is checked here too.
    """
    from biscuit_bridge import audit, ble_transport, runner
    from biscuit_bridge.stops import STOP_NOT_CONFIRMED

    codes = {
        ble_transport.NO_ADAPTER,
        ble_transport.BLUETOOTH_UNAVAILABLE,
        ble_transport.DEVICE_NOT_FOUND,
        ble_transport.CONNECT_TIMEOUT,
        ble_transport.BLUETOOTH_FAILED,
        runner.INTERNAL_ERROR,
        ble_transport.LINK_LOST,
        ble_transport.COMMAND_NOT_SENT,
        audit.AUDIT_UNAVAILABLE,
    }
    source = (_STATIC / "biscuits.js").read_text(encoding="utf-8")
    start = source.index("const LOCAL_PROBLEMS = {")
    table = source[start : source.index("};", start)]
    assert set(re.findall(r"(?m)^  (\w+): \"", table)) == codes
    assert f'problem.startsWith("{runner.DISCOVER_FAILED}")' in source
    # A Biscuit of either half can have been let go without its stop.
    assert f"  {STOP_NOT_CONFIRMED}: STOP_NOT_CONFIRMED," in table
    assert f'if (problem === "{STOP_NOT_CONFIRMED}") return STOP_NOT_CONFIRMED;' in source


def test_every_state_of_the_link_has_words():
    from biscuit_bridge.link import LinkState

    source = (_STATIC / "biscuits.js").read_text(encoding="utf-8")
    start = source.index("const LINK_STATES = {")
    table = source[start : source.index("};", start)]
    # "disconnected" is the word for everything else.
    assert set(re.findall(r"(?m)^  (\w+): \[", table)) | {"disconnected"} == set(LinkState)


def test_the_live_results_buttons_take_one_scan_each():
    """They are for everyday use: no turns, and never more than listening."""
    from biscuit_bridge.catalogue import INDEX, STOP_COMMANDS
    from biscuit_bridge.scans import turns

    source = (_STATIC / "listen.js").read_text(encoding="utf-8")
    start = source.index("const EVERYDAY = [")
    table = source[start : source.index("\n];", start)]
    choices = re.findall(r'(?m)^  \["[^"]+", (\[[^\]]+\])\],$', table)
    # The last one is for the boards that hear Zigbee, and not on a Biscuit's page.
    assert choices.pop() == json.dumps(["zigbee"])
    assert len(choices) == 3
    source = (_STATIC / "live.js").read_text(encoding="utf-8")
    # Each of those scans has words of its own for when it was started elsewhere.
    words = source[source.index("const SCANNING = {") :]
    for topics in choices:
        [scan] = turns(json.loads(topics))
        assert re.search(rf'(?m)^  {scan.key}: "', words[: words.index("};")]), scan.key
    [stop] = re.findall(r'(?m)^const STOP = "(\w+)";', source)
    assert INDEX[stop].command in STOP_COMMANDS


def test_the_overview_shows_the_set_up_findings():
    """``addon/README.md`` sends an operator to this card on the first page."""
    source = (_STATIC / "app.js").read_text(encoding="utf-8")
    start = source.index("async function overviewView(main) {")
    view = source[start : source.index("\n}\n", start)]
    assert "status.data.setup" in view and "setupCard(findings)" in view


def test_the_setup_card_names_what_each_kind_of_finding_stops():
    """Every finding code belongs to a part of the app the card can name, or to the system."""
    from biscuit_bridge import loops, preflight, receiver_entities, runner
    from biscuit_bridge.ha_setup import UNCONFINED

    codes = [v for v in vars(preflight).values() if isinstance(v, str) and v.startswith("MQTT-")]
    assert len(codes) >= 12
    source = (_STATIC / "app.js").read_text(encoding="utf-8")
    start = source.index("const FINDING_STOPS = [")
    prefixes = re.findall(
        r'\["([A-Z]+-)", "(?:Stops|Affects): ', source[start : source.index("];", start)]
    )
    others = [runner.BLUETOOTH_NOT_USABLE, loops.LOOP_ENDED, receiver_entities.NEWER_DATA]
    for code in [*codes, *others]:
        assert sum(code.startswith(prefix) for prefix in prefixes) == 1, code
    # That one stops nothing, and the card does not say that it does, nor that a
    # Biscuit reached through Home Assistant is none the worse for it.
    assert not any(UNCONFINED.startswith(prefix) for prefix in prefixes)
    assert '["HOST-", "Stops nothing, ' in source
    # HOST-02 does, so its row stands before the one for the rest.
    assert 0 < source.index('["HOST-02", "Closes: ') < source.index('["HOST-", "Stops nothing, ')
    assert "note.hidden = aboutHost || !viaHomeAssistant" in source
