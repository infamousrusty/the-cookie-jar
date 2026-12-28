"""Who may connect to the web UI: the allow-list, its validation and its enforcement.

The UI has no login. Under Home Assistant, ingress authenticates the user and
is the only legitimate client, so the listener must refuse every other peer.
These tests run the real aiohttp application on a real socket: the peer
address under test is the one the kernel reports for the connection.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import webui  # noqa: E402
from biscuit_bridge.access import (  # noqa: E402
    INGRESS_GATEWAY,
    WRITE_HEADER,
    AccessError,
    check_listener,
    is_loopback_host,
    parse_peers,
    peer_allowed,
    write_refusal,
)
from biscuit_bridge.config import load  # noqa: E402
from biscuit_bridge.heard import HeardTable  # noqa: E402

INGRESS_ONLY = parse_peers([INGRESS_GATEWAY])
LOOPBACK_ONLY = parse_peers(["127.0.0.1"])
WRITE = {WRITE_HEADER: "1"}

# Every kind of route the application serves: the root (which leads to the
# interface), the shell, its API, its static files, and a path that is not one.
GET_PATHS = (
    "/",
    "/app/",
    "/app/api/overview",
    "/app/api/control/devices",
    "/app/assets/app.js",
    "/no/such/path",
)
# A request that changes state: the Devices view disconnecting this app's
# Biscuit. Accepted, it is queued on the runner and answered 202.
COMMAND_PATH = "/app/api/control/devices/local/command"
COMMAND = {"command": "disconnect"}


class StubRunner:
    def __init__(self) -> None:
        self.submitted: list[dict] = []
        self.heard = HeardTable()
        self.connected = ""
        self.heard_from = ""
        self.problem = ""

    def state_snapshot(self) -> dict:
        return {
            "name": "Cookie Jar Node 01",
            "transport": "ble",
            "devices": [],
            "connected": "",
            "scan_state": "idle",
            "min_rssi": -95,
            "counts": {"bt": 0, "ap": 0, "sta": 0},
        }

    async def submit_command(self, payload: dict, _caller=None, **_more) -> None:
        self.submitted.append(payload)


def _serve(allowed, body, host: str = "127.0.0.1"):
    """Run ``body(client, runner)`` against the app served on a real socket."""

    async def main():
        runner = StubRunner()
        client = TestClient(TestServer(webui.build_app(runner, allowed), host=host))
        try:
            # Inside the try: a host this machine cannot bind (no IPv6
            # loopback) fails here, and the client's session is still closed.
            await client.start_server()
            return await body(client, runner)
        finally:
            await client.close()

    return asyncio.run(main())


def _routable_address() -> str | None:
    """This machine's address on its default route, if it has one.

    Connecting a UDP socket sends nothing; it only makes the kernel choose a
    source address.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        address = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if is_loopback_host(address) else address


# -- the allow-list -----------------------------------------------------------


def test_peers_are_parsed_as_addresses_and_ranges():
    peers = parse_peers(["172.30.32.2", " 10.0.0.0/24 ", "fd00::/8"])
    assert peers == (
        ipaddress.ip_network("172.30.32.2/32"),
        ipaddress.ip_network("10.0.0.0/24"),
        ipaddress.ip_network("fd00::/8"),
    )
    assert parse_peers([]) == ()


@pytest.mark.parametrize(
    "value",
    [
        "172.30.32.2",  # a bare string would otherwise be iterated per character
        None,
        {"a": 1},
        [172],
        ["172.30.32.2", None],
        ["not-an-address"],
        ["core-mosquitto"],
        ["172.30.32.2/33"],
        [""],
    ],
)
def test_a_malformed_allow_list_is_refused(value):
    with pytest.raises(AccessError):
        parse_peers(value)


@pytest.mark.parametrize("everyone", ["0.0.0.0/0", "::/0", "0.0.0.0/0.0.0.0"])
def test_an_allow_list_that_admits_everyone_is_refused(everyone):
    with pytest.raises(AccessError, match="every address"):
        parse_peers(["172.30.32.2", everyone])


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("::1", True),
        ("localhost", True),
        (" LOCALHOST ", True),
        ("0.0.0.0", False),
        ("::", False),
        ("192.168.1.10", False),
        ("homeassistant.local", False),
        ("128.0.0.1", False),
        ("126.255.255.255", False),
        ("::2", False),
        ("::ffff:127.0.0.1", False),  # not a loopback bind: an allow-list is required
        ("", False),
    ],
)
def test_loopback_hosts_are_recognised(host, loopback):
    assert is_loopback_host(host) is loopback


def test_a_network_listener_needs_an_allow_list():
    check_listener("127.0.0.1", ())
    check_listener("0.0.0.0", INGRESS_ONLY)
    for host in ("0.0.0.0", "::", "192.168.1.10", "homeassistant.local"):
        with pytest.raises(AccessError, match="allowed_peers is empty"):
            check_listener(host, ())


@pytest.mark.parametrize(
    ("peer", "allowed"),
    [
        ("172.30.32.2", True),
        ("::ffff:172.30.32.2", True),  # an IPv4 client seen through a dual-stack socket
        ("172.30.32.1", False),
        ("172.30.32.3", False),
        ("172.30.33.2", False),
        ("127.0.0.1", False),
        ("::1", False),
        ("::ffff:172.30.32.3", False),
        ("fe80::1%eth0", False),
        ("172.30.32.2 ", False),
        ("172.30.32.2, 10.0.0.1", False),
        ("not-an-address", False),
        ("", False),
        (None, False),
    ],
)
def test_only_the_listed_peer_is_allowed(peer, allowed):
    assert peer_allowed(peer, INGRESS_ONLY) is allowed


def test_ranges_and_ipv6_peers_match():
    allowed = parse_peers(["10.1.0.0/16", "fd00:1::/64"])
    assert peer_allowed("10.1.200.7", allowed)
    assert not peer_allowed("10.2.0.1", allowed)
    assert peer_allowed("fd00:1::9", allowed)
    assert peer_allowed("fd00:1::9%eth0", allowed)
    assert not peer_allowed("fd00:2::9", allowed)


def test_an_empty_allow_list_does_not_filter():
    # Only reachable on a loopback bind: check_listener refuses the rest.
    assert peer_allowed("203.0.113.9", ())
    assert peer_allowed(None, ())


# -- configuration ------------------------------------------------------------

_BASE = '[privacy]\nmac_mode = "raw"\n\n[mqtt]\ntls = false\n'


def _config(tmp_path, webui_section: str):
    path = tmp_path / "bridge.toml"
    path.write_text(_BASE + webui_section, encoding="utf-8")
    return load(str(path))


def test_the_default_listener_is_loopback_with_no_allow_list(tmp_path):
    cfg = _config(tmp_path, "")
    assert cfg.webui.enabled is True
    assert cfg.webui.host == "127.0.0.1"
    assert cfg.webui.allowed_peers == ()


def test_a_network_bind_without_an_allow_list_stops_the_start(tmp_path):
    with pytest.raises(AccessError, match="allowed_peers is empty"):
        _config(tmp_path, '[webui]\nhost = "0.0.0.0"\n')


def test_a_network_bind_with_an_allow_list_loads(tmp_path):
    cfg = _config(tmp_path, '[webui]\nhost = "0.0.0.0"\nallowed_peers = ["172.30.32.2"]\n')
    assert cfg.webui.host == "0.0.0.0"
    assert cfg.webui.allowed_peers == INGRESS_ONLY


@pytest.mark.parametrize(
    "peers", ['"172.30.32.2"', '["0.0.0.0/0"]', '["ingress"]', "[172]", "true"]
)
def test_a_bad_allow_list_stops_the_start(tmp_path, peers):
    with pytest.raises(AccessError):
        _config(tmp_path, f'[webui]\nhost = "0.0.0.0"\nallowed_peers = {peers}\n')


def test_a_disabled_ui_has_no_listener_to_check(tmp_path):
    cfg = _config(tmp_path, '[webui]\nenabled = false\nhost = "0.0.0.0"\n')
    assert cfg.webui.enabled is False


def test_start_refuses_a_network_listener_without_an_allow_list():
    async def main():
        with pytest.raises(AccessError):
            await webui.start(StubRunner(), "0.0.0.0", 0)

    asyncio.run(main())


def _start_and_get(allowed) -> int:
    async def main():
        runner = await webui.start(StubRunner(), "127.0.0.1", 0, allowed)
        try:
            port = runner.addresses[0][1]
            async with (
                aiohttp.ClientSession() as session,
                session.get(f"http://127.0.0.1:{port}/app/api/overview") as resp,
            ):
                return resp.status
        finally:
            await runner.cleanup()

    return asyncio.run(main())


def test_start_serves_on_loopback_and_reports_who_may_connect(caplog):
    with caplog.at_level(logging.INFO):
        assert _start_and_get(LOOPBACK_ONLY) == 200
    assert "peers allowed: 127.0.0.1/32" in caplog.text
    # No line per request: a refused peer must not be able to fill the log.
    assert not [r for r in caplog.records if r.name.startswith("aiohttp.access")]


def test_start_applies_the_allow_list_it_was_given():
    assert _start_and_get(INGRESS_ONLY) == 403


# -- enforcement on a real connection -----------------------------------------


def test_a_listed_peer_reaches_every_route():
    async def body(client, runner):
        statuses = {}
        for path in GET_PATHS:
            async with client.get(path) as resp:
                statuses[path] = resp.status
        async with client.post(COMMAND_PATH, json=COMMAND, headers=WRITE) as resp:
            statuses["POST " + COMMAND_PATH] = resp.status
        return statuses, runner.submitted

    statuses, submitted = _serve(LOOPBACK_ONLY, body)
    assert statuses.pop("/no/such/path") == 404
    assert statuses.pop("POST " + COMMAND_PATH) == 202
    # "/" is followed to the interface.
    assert set(statuses.values()) == {200}, statuses
    assert submitted == [COMMAND]


def test_an_unlisted_peer_is_refused_on_every_route_before_any_handler():
    async def body(client, runner):
        seen = {}
        for path in GET_PATHS:
            async with client.get(path, allow_redirects=False) as resp:
                seen[path] = (resp.status, await resp.text(), resp.headers.get("Location"))
        async with client.post(COMMAND_PATH, json=COMMAND, headers=WRITE) as resp:
            seen["POST " + COMMAND_PATH] = (resp.status, await resp.text(), None)
        return seen, runner.submitted

    # The test client connects from 127.0.0.1, which is not the ingress gateway.
    seen, submitted = _serve(INGRESS_ONLY, body)
    assert {status for status, _, _ in seen.values()} == {403}, seen
    # An unknown path is refused the same way: no route map for a stranger,
    # and the root does not tell one where the interface is.
    assert seen["/no/such/path"][0] == 403
    assert {text for _, text, _ in seen.values()} == {"Forbidden\n"}
    assert {location for _, _, location in seen.values()} == {None}
    assert submitted == []


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-For": INGRESS_GATEWAY},
        {"X-Real-IP": INGRESS_GATEWAY},
        {"Forwarded": f"for={INGRESS_GATEWAY};proto=https"},
        {
            "X-Forwarded-For": f"{INGRESS_GATEWAY}, 127.0.0.1",
            "X-Ingress-Path": "/api/hassio_ingress/x",
        },
        {"Host": INGRESS_GATEWAY},
    ],
)
def test_request_headers_cannot_claim_the_gateway_address(headers):
    async def body(client, runner):
        async with client.post(COMMAND_PATH, json=COMMAND, headers={**WRITE, **headers}) as resp:
            return resp.status, runner.submitted

    assert _serve(INGRESS_ONLY, body) == (403, [])


def test_refusals_are_logged_once_per_interval_with_a_count(caplog, monkeypatch):
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(webui, "time", SimpleNamespace(monotonic=lambda: clock.now))

    async def body(client, runner):
        for _ in range(25):
            async with client.get("/app/api/overview"):
                pass
        clock.now += webui._REFUSAL_LOG_INTERVAL_SECONDS
        async with client.get("/app/api/overview"):
            pass
        for _ in range(3):
            async with client.get("/app/api/overview"):
                pass
        clock.now += webui._REFUSAL_LOG_INTERVAL_SECONDS
        async with client.get("/app/api/overview"):
            pass

    with caplog.at_level(logging.WARNING, logger="biscuit_bridge.webui"):
        _serve(INGRESS_ONLY, body)
    messages = [r.getMessage() for r in caplog.records if r.name == "biscuit_bridge.webui"]
    assert len(messages) == 3, messages
    assert "from 127.0.0.1" in messages[0] and "(0 more refused" in messages[0]
    assert "(24 more refused" in messages[1]
    # The count is since the last report, not since the start.
    assert "(3 more refused" in messages[2]


def test_the_peer_is_the_connection_address_not_the_bind_address():
    address = _routable_address()
    if address is None:
        pytest.skip("this machine has no non-loopback IPv4 address")

    async def body(client, runner):
        # Same server, two source addresses: via loopback and via the
        # machine's own routable address.
        port = client.server.port
        results = {}
        async with aiohttp.ClientSession() as session:
            for name, host in (("loopback", "127.0.0.1"), ("routable", address)):
                async with session.get(f"http://{host}:{port}/app/api/overview") as resp:
                    results[name] = resp.status
        return results

    assert _serve(parse_peers([address]), body, host="0.0.0.0") == {
        "loopback": 403,
        "routable": 200,
    }
    assert _serve(LOOPBACK_ONLY, body, host="0.0.0.0") == {"loopback": 200, "routable": 403}


def test_an_ipv6_peer_is_matched():
    if not socket.has_ipv6:
        pytest.skip("no IPv6 support")

    async def body(client, runner):
        async with client.get("/app/api/overview") as resp:
            return resp.status

    try:
        assert _serve(parse_peers(["::1"]), body, host="::1") == 200
        assert _serve(INGRESS_ONLY, body, host="::1") == 403
    except OSError:
        pytest.skip("IPv6 loopback is not available")


@pytest.mark.parametrize(
    ("peername", "expected"),
    [
        (("172.30.32.2", 51234), "172.30.32.2"),
        (("::ffff:172.30.32.2", 51234, 0, 0), "::ffff:172.30.32.2"),
        (["10.0.0.1", 1], "10.0.0.1"),
        (None, None),
        ("", None),  # a Unix-domain peer has no address
        ((), None),
        ((51234,), None),
    ],
)
def test_the_peer_address_comes_from_the_transport(peername, expected):
    transport = SimpleNamespace(
        get_extra_info=lambda name: peername if name == "peername" else None
    )
    assert webui._peer(SimpleNamespace(transport=transport)) == expected


def test_a_request_whose_connection_is_gone_has_no_peer():
    assert webui._peer(SimpleNamespace(transport=None)) is None


def test_the_guard_is_the_outermost_middleware():
    # A sub-app or a later middleware must not be able to answer first.
    app = webui.build_app(StubRunner(), INGRESS_ONLY)
    assert app.middlewares[0].__qualname__ == "_peer_guard.<locals>.guard"
    assert isinstance(app, web.Application)


# -- a page on another site cannot send a command -----------------------------


@pytest.mark.parametrize("method", ["GET", "HEAD", "get"])
def test_reading_needs_no_proof_of_origin(method):
    assert write_refusal(method, None, None) is None
    assert write_refusal(method, None, "cross-site") is None


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "post", "X"])
def test_anything_else_needs_the_header_and_must_not_be_cross_site(method):
    assert write_refusal(method, "1", None) is None
    assert write_refusal(method, "1", "same-origin") is None
    for marker in (None, "", "0", "true", " 1", "11"):
        assert write_refusal(method, marker, "same-origin") == "missing_request_header"
    for site in ("cross-site", "same-site", "none", "", "SAME-ORIGIN"):
        assert write_refusal(method, "1", site) == "cross_site_request"


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "missing_request_header"),
        ({WRITE_HEADER: "0"}, "missing_request_header"),
        ({"X-Requested-With": "XMLHttpRequest"}, "missing_request_header"),
        ({**WRITE, "Sec-Fetch-Site": "cross-site"}, "cross_site_request"),
        ({**WRITE, "Sec-Fetch-Site": "same-site"}, "cross_site_request"),
    ],
)
def test_a_command_a_cross_site_page_could_send_is_refused(headers, code):
    async def body(client, runner):
        async with client.post(COMMAND_PATH, json=COMMAND, headers=headers) as resp:
            return resp.status, await resp.json(), runner.submitted

    assert _serve(LOOPBACK_ONLY, body) == (403, {"error": code}, [])


def test_a_form_post_from_another_site_is_refused():
    # The classic shape: a hidden form with a text/plain body that happens to be
    # JSON, which a browser sends cross-site without asking anyone.
    async def body(client, runner):
        async with client.post(
            COMMAND_PATH,
            data='{"command": "disconnect", "x": "="}',
            headers={"Content-Type": "text/plain", "Sec-Fetch-Site": "cross-site"},
        ) as resp:
            return resp.status, runner.submitted

    assert _serve(LOOPBACK_ONLY, body) == (403, [])


def test_the_interface_sends_the_header_with_its_writes():
    # One helper makes every request of the interface (ui.js `api` and
    # `downloadFile`, through `headersFor`); it adds the header to all but GET.
    script = (Path(webui.webui_app.__file__).parent / "static" / "ui.js").read_text("utf-8")
    assert 'if (method !== "GET") headers["' + WRITE_HEADER + '"] = "1";' in script
    assert WRITE_HEADER == "X-Cookie-Jar-Request"


def test_a_refused_peer_is_not_told_why_a_write_would_fail():
    async def body(client, runner):
        async with client.post(COMMAND_PATH, json=COMMAND) as resp:
            return resp.status, await resp.text()

    assert _serve(INGRESS_ONLY, body) == (403, "Forbidden\n")
