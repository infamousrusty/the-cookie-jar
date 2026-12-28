"""Capturing a Biscuit's lines from the interface, up to Home Assistant's door.

The stand-in for Home Assistant answers the integration's capture commands with
scripted pages; the tests go through the interface's routes, so they hold the
whole of the app's side: who may use it, what is asked of the integration, and
that no answer ever carries a raw line. ``tests/ha_integration`` runs the same
client against the real integration.
"""

from __future__ import annotations

import asyncio
import json

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from test_ha_devices import (  # noqa: E402
    DEVICE_ID,
    WRITE,
    _asked,
    biscuit,
    heard_answer,
    run,
)

from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER, REMOTE_USER_ID_HEADER  # noqa: E402
from biscuit_bridge.capture import CaptureService  # noqa: E402
from biscuit_bridge.capture import biscuit as biscuit_source  # noqa: E402
from biscuit_bridge.capture.biscuit import SCANS, BiscuitCapture  # noqa: E402
from biscuit_bridge.capture.service import MAX_LINES  # noqa: E402
from biscuit_bridge.catalogue import INDEX  # noqa: E402
from biscuit_bridge.config import load  # noqa: E402
from biscuit_bridge.ha_devices import CAPTURE_PAGE, HaDevicesError  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402
from biscuit_bridge.webui_app import build_shell_app  # noqa: E402

START = {"device_id": DEVICE_ID, "seconds": 30}
RAW = "DATA:AP:Smith home,AA:BB:CC:11:22:33,6,-50,OPEN"
ROUTES = [
    ("GET", "/app/api/capture"),
    ("POST", "/app/api/capture/start"),
    ("POST", "/app/api/capture/stop"),
    ("POST", "/app/api/capture/clear"),
    ("GET", "/app/api/capture/lines"),
    ("POST", "/app/api/capture/download"),
]


class StubRunner:
    devices = ()

    def state_snapshot(self):
        return {"transport": "ble", "counts": {}}


@pytest.fixture(autouse=True)
def short_tail(monkeypatch):
    monkeypatch.setattr(biscuit_source, "TAIL_SECONDS", 0.05)


class Window:
    """The integration's capture window, as the app sees it."""

    def __init__(self, fake, *lines: str) -> None:
        self.items = [
            {"seq": n, "ms": n * 10, "dir": "rx", "line": line} for n, line in enumerate(lines, 1)
        ]
        self.running = True
        self.reason = "stopped"
        self.cleared = 0
        for verb in ("start", "fetch", "stop", "clear"):
            fake.answers[f"the_cookie_jar/capture/{verb}"] = getattr(self, verb)

    @staticmethod
    def ok(result):
        return {"type": "result", "success": True, "result": result}

    def start(self, _message):
        return self.ok({"running": True})

    def fetch(self, message):
        items = self.items[message["since"] : message["since"] + message["limit"]]
        after = message["since"] + len(items)
        done = after >= len(self.items)
        reason = "" if self.running else self.reason
        return self.ok(
            {"items": items, "next": after, "done": done, "running": self.running, "reason": reason}
        )

    def stop(self, _message):
        self.running = False
        return self.ok({"running": False})

    def clear(self, _message):
        self.cleared += 1
        return self.ok({"running": False})


def scans(fake) -> list[str]:
    return [m["key"] for m in fake.received if m["type"] == "the_cookie_jar/command"]


def refuse(code: str):
    return {"type": "result", "success": False, "error": {"code": code, "message": "Smith"}}


def serve(scenario, *, enabled: bool = True):
    """Hand ``scenario`` the stand-in and a browser's client for the interface."""

    async def main(fake, ha, _server):
        capture = CaptureService() if enabled else None
        async with TestClient(
            TestServer(build_app(StubRunner(), (), None, ha, capture=capture))
        ) as client:

            async def call(method, path, body=None, *, api="/app/api/capture", **headers):
                async with client.request(
                    method, api + path, json=body, headers={**WRITE, **headers}
                ) as resp:
                    raw = await resp.read()
                    assert b"Smith" not in raw and b"BB:CC:11" not in raw
                    assert resp.status == 403 or resp.headers["Cache-Control"] == "no-store"
                    is_json = resp.content_type == "application/json"
                    return resp, json.loads(raw) if is_json else raw.decode()

            try:
                return await scenario(fake, call)
            finally:
                if capture is not None:
                    await capture.aclose()

    return run(main)


def test_a_capture_from_start_to_download(caplog):
    caplog.set_level("INFO")

    async def scenario(fake, call):
        window = Window(fake, *[RAW] * CAPTURE_PAGE, "HELLO Smith")
        start = {**START, "scan": "scan_all"}
        resp, status = await call("POST", "/start", start, **{REMOTE_USER_ID_HEADER: "ab" * 16})
        assert (resp.status, status["state"]) == (201, "running")
        assert fake.asked[0] == {
            "id": 2,
            "type": "the_cookie_jar/capture/start",
            "device_id": DEVICE_ID,
            "seconds": 40,  # the app closes it before: this is for when it cannot
            "lines": 5000,
            "user": "ab" * 16,
        }
        assert [m["user"] for m in fake.asked if m.get("key") == "scan_all"] == ["ab" * 16]
        _, status = await call("POST", "/stop")
        assert (status["state"], status["ended"]) == ("ready", "stopped")
        assert (status["lines"], status["flagged"]) == (CAPTURE_PAGE + 1, 1)
        assert window.cleared == 1  # nothing raw stays in Home Assistant
        # The scan ends with the window, whether or not the page is still open.
        assert scans(fake) == ["scan_all", "stopscan"]

        _, overview = await call("GET", "")
        assert overview == {"enabled": True, "max_seconds": 120, **status}

        _, answer = await call("GET", "/lines")
        last = answer["lines"][-1]
        assert last == {"ms": 210, "dir": "rx", "text": "XXXXX Xxxxx", "reasons": ["text"]}

        resp, text = await call(
            "POST", "/download", {"include": [0]}, **{REMOTE_USER_ID_HEADER: "someone"}
        )
        assert resp.status == 200
        assert resp.headers["Content-Disposition"].startswith("attachment; filename=")
        assert resp.headers["Content-Security-Policy"].startswith("sandbox")
        assert text.splitlines()[-1] == f"10\trx\t{answer['lines'][0]['text']}"

        _, status = await call("POST", "/clear")
        assert status["state"] == "idle"

    serve(scenario)
    assert f"capture started by user {'ab' * 16}" in caplog.text
    assert "capture downloaded (1 redacted lines) by user unknown" in caplog.text
    assert "capture stopped by" in caplog.text
    assert "capture discarded by" in caplog.text
    assert "Smith" not in caplog.text


def test_the_longest_capture_can_be_reviewed_and_downloaded_whole():
    line = "DATA:BT:,AA:BB:CC:11:22:33,-50,BLE"

    async def scenario(fake, call):
        window = Window(fake, *[line] * MAX_LINES)
        window.running, window.reason = False, "cap_reached"
        await call("POST", "/start", START)
        status = {"state": "running"}
        while status["state"] == "running":
            await asyncio.sleep(0.01)
            _, status = await call("GET", "")
        assert (status["ended"], status["lines"]) == ("cap_reached", MAX_LINES)
        resp, text = await call("POST", "/download", {"include": list(range(MAX_LINES))})
        assert resp.status == 200
        rows = text.splitlines()
        assert rows[1] == "# 5000 of 5000 lines, cut short at the size limit"
        assert len(rows) == MAX_LINES + 3

    serve(scenario)


def test_only_an_administrator_may_use_it():
    async def scenario(fake, call):
        for method, path in ROUTES:
            resp, answer = await call(
                method,
                path.removeprefix("/app/api/capture"),
                {},
                **{REMOTE_USER_GROUPS_HEADER: "system-users"},
            )
            assert (resp.status, answer) == (403, {"error": "admin_required"})
        assert fake.received == []

    serve(scenario)


def test_every_capture_route_is_on_the_list_above():
    found = {
        (route.method, "/app" + route.resource.canonical)
        for route in build_shell_app(StubRunner()).router.routes()
        if route.method != "HEAD"
        and route.resource is not None
        and route.resource.canonical.startswith("/api/capture")
    }
    assert found == set(ROUTES)


def test_nothing_works_unless_the_operator_turned_it_on(tmp_path, monkeypatch):
    async def scenario(fake, call):
        _, overview = await call("GET", "")
        assert overview == {"enabled": False}
        for method, path in ROUTES[1:]:
            resp, answer = await call(method, path.removeprefix("/app/api/capture"), START)
            assert (resp.status, answer) == (404, {"error": "capture_disabled"})
        assert fake.received == []

    serve(scenario, enabled=False)

    monkeypatch.setenv("MAC_HASH_KEY", "ab" * 16)
    path = tmp_path / "bridge.toml"
    for text, expected in (("", False), ("[capture]\nenabled = true\n", True)):
        path.write_text(text)
        assert load(str(path)).capture.enabled is expected
    path.write_text('[capture]\nenabled = "yes"\n')
    with pytest.raises(ValueError, match=r"capture\.enabled"):
        load(str(path))


@pytest.mark.parametrize(
    ("path", "body", "status", "code"),
    [
        ("/start", {}, 400, "bad_request"),
        ("/start", {**START, "seconds": True}, 400, "bad_request"),
        ("/start", {**START, "seconds": "30"}, 400, "bad_request"),
        ("/start", {**START, "device_id": "../x"}, 400, "bad_request"),
        ("/start", {**START, "lines": 5}, 400, "unknown_field"),
        ("/start", {**START, "scan": 1}, 400, "bad_request"),
        ("/start", {**START, "scan": "atk_rickroll"}, 400, "bad_request"),
        ("/download", {"include": "all"}, 400, "bad_selection"),
        ("/download", {"include": [True]}, 400, "bad_selection"),
        ("/download", {"include": [0] * (MAX_LINES + 1)}, 400, "bad_selection"),
        ("/download", {"include": [0]}, 409, "not_ready"),
    ],
)
def test_a_malformed_request_is_refused(path, body, status, code):
    async def scenario(fake, call):
        resp, answer = await call("POST", path, body)
        assert (resp.status, answer) == (status, {"error": code})
        assert fake.received == []

    serve(scenario)


@pytest.mark.parametrize(
    ("said", "status", "code"),
    [
        ("already_running", 409, "capture_busy"),
        ("unknown_command", 503, "integration_missing"),
        ("not_found", 404, "ha_device_not_found"),
        ("something_else", 502, "ha_bad_response"),
    ],
)
def test_a_refusal_by_home_assistant_is_reported(said, status, code):
    async def scenario(fake, call):
        Window(fake)
        fake.answers["the_cookie_jar/capture/start"] = refuse(said)
        resp, answer = await call("POST", "/start", START)
        assert (resp.status, answer) == (status, {"error": code})
        _, overview = await call("GET", "")
        assert overview["state"] == "idle"

    serve(scenario)


def test_without_home_assistant_there_is_nothing_to_capture():
    async def main():
        app = build_app(StubRunner(), capture=CaptureService())
        async with (
            TestClient(TestServer(app)) as client,
            client.post("/app/api/capture/start", json=START, headers=WRITE) as resp,
        ):
            assert (resp.status, await resp.json()) == (404, {"error": "ha_not_enabled"})

    asyncio.run(main())


@pytest.mark.parametrize(
    ("scan", "refusal", "status", "go_on"),
    [
        # A scan of its own takes the place of the one whose turn it is.
        ("scan_all", None, 201, False),
        # Without one it only listens to what the Biscuit is doing already.
        ("", None, 201, True),
        # Refused, so nothing was sent to the Biscuit.
        ("scan_all", "already_running", 409, True),
        ("atk_rickroll", None, 400, True),
    ],
)
def test_a_capture_ends_the_turns_of_its_biscuit_when_it_runs_a_scan(scan, refusal, status, go_on):
    biscuit = f"/app/api/control/devices/ha/{DEVICE_ID}"

    async def scenario(fake, call):
        Window(fake)
        if refusal is not None:
            fake.answers["the_cookie_jar/capture/start"] = refuse(refusal)
        fake.answers["the_cookie_jar/observations"] = heard_answer(scan_state="sniff_probe")
        listen = {"listen": ["probes", "frames"], "seconds": 300}
        resp, _ = await call("POST", "/scan", listen, api=biscuit)
        assert resp.status == 201
        resp, _ = await call("POST", "/start", {**START, "scan": scan})
        assert resp.status == status
        _, heard = await call("GET", "/heard", api=biscuit)
        assert (heard["rota"] is not None) is go_on
        assert scans(fake) == ["sniff_probe"] + ([] if go_on else [scan])

    serve(scenario)


@pytest.mark.parametrize(
    ("since", "sent"),
    [
        ("", ["scan_all", "stopscan"]),
        # Somebody has started something else, which is not the capture's to stop.
        ("/scan", ["scan_all", "sniff_probe"]),
    ],
)
def test_the_end_of_a_capture_stops_its_own_scan_only(since, sent):
    biscuit = f"/app/api/control/devices/ha/{DEVICE_ID}"

    async def scenario(fake, call):
        Window(fake)
        resp, _ = await call("POST", "/start", {**START, "scan": "scan_all"})
        assert resp.status == 201
        if since:
            listen = {"listen": ["probes", "frames"], "seconds": 300}
            resp, _ = await call("POST", since, listen, api=biscuit)
            assert resp.status == 201
        resp, answer = await call("POST", "/stop")
        assert (resp.status, answer["state"], answer["released"]) == (200, "ready", True)
        assert scans(fake) == sent
        fake.answers["the_cookie_jar/observations"] = heard_answer(scan_state="sniff_probe")
        _, heard = await call("GET", "/heard", api=biscuit)
        assert (heard["rota"] is not None) is bool(since)

    serve(scenario)


@pytest.mark.parametrize(
    ("runs", "stopped"),
    [
        ({"scan_state": "scan_all"}, True),
        ({"scan_state": "sniff_probe"}, False),  # started in Home Assistant since
        # Idle can also mean that the link was made anew, and then nobody knows.
        ({"scan_state": "idle", "scan_known": False}, True),
        ({"scan_state": "sniff_probe", "scan_known": False}, True),
        ({"device_id": "f" * 32, "scan_state": "sniff_probe"}, True),
        (None, True),  # Home Assistant does not say
    ],
)
def test_the_end_of_a_capture_leaves_a_scan_that_is_known_to_be_another(runs, stopped):
    async def scenario(fake, call):
        Window(fake)
        resp, _ = await call("POST", "/start", {**START, "scan": "scan_all"})
        assert resp.status == 201
        if runs is None:
            fake.answers["the_cookie_jar/devices"] = refuse("unauthorized")
        else:
            fake.devices = [biscuit(**runs)]
        resp, answer = await call("POST", "/stop")
        assert (answer["state"], answer["released"]) == ("ready", True)
        assert scans(fake) == ["scan_all"] + ["stopscan"] * stopped

    serve(scenario)


def test_a_scan_whose_start_was_not_confirmed_is_stopped_whatever_runs_now():
    """It can still be on its way, and take the place of what runs."""

    async def scenario(fake, call):
        Window(fake)
        fake.devices = [biscuit(scan_state="sniff_probe")]
        fake.answers["the_cookie_jar/command"] = refuse("unreachable")
        resp, _ = await call("POST", "/start", {**START, "scan": "scan_all"})
        assert resp.status == 504
        assert scans(fake) == ["scan_all", "stopscan"]

    serve(scenario)


# -- the source: what Home Assistant may do while a window is open --------------


async def collect(source) -> list[str]:
    return [item.text async for item in source.lines()]


def test_the_window_going_away_ends_the_capture_as_interrupted():
    # The integration was reloaded: it knows of no window any more.
    async def scenario(fake, ha, _server):
        window = Window(fake)
        window.running, window.reason = False, ""
        source = BiscuitCapture(ha, DEVICE_ID)
        assert await collect(source) == []
        assert source.ended == "interrupted"

    run(scenario)


@pytest.mark.parametrize(("lost", "recovers"), [(3, True), (4, False)])
def test_a_page_lost_on_the_way_is_asked_for_again(lost, recovers):
    async def scenario(fake, ha, _server):
        window = Window(fake, "one")
        window.running = False
        source = BiscuitCapture(ha, DEVICE_ID, poll=0)
        fetch, left = ha.capture_fetch, [lost]

        async def flaky(*args):
            if left[0]:
                left[0] -= 1
                raise HaDevicesError("ha_unavailable")
            return await fetch(*args)

        ha.capture_fetch = flaky
        if recovers:
            assert await collect(source) == ["one"]
        else:
            with pytest.raises(HaDevicesError):
                await collect(source)

    run(scenario)


@pytest.mark.parametrize("reachable", [True, False])
def test_a_lost_answer_to_start_does_not_leave_a_window_open(reachable):
    async def scenario(fake, ha, _server):
        window = Window(fake)

        async def lost(*_args, **_kwargs):
            raise HaDevicesError("ha_unavailable")

        ha.capture_start = lost
        if not reachable:
            ha.capture_clear = lost
        with pytest.raises(HaDevicesError, match="ha_unavailable"):
            await BiscuitCapture(ha, DEVICE_ID).start(5, 5)
        assert window.cleared == int(reachable)

    run(scenario)


@pytest.mark.parametrize("cleared", [True, False])
def test_a_scan_that_does_not_start_leaves_nothing_open(cleared):
    async def scenario(fake, ha, _server):
        window = Window(fake)
        fake.answers["the_cookie_jar/command"] = refuse("unreachable")
        if not cleared:
            fake.answers["the_cookie_jar/capture/clear"] = refuse("not_found")
        with pytest.raises(HaDevicesError, match="biscuit_unreachable"):
            await BiscuitCapture(ha, DEVICE_ID, scan="scan_all").start(5, 5)
        # Its answer may only have been lost, so it is stopped all the same.
        assert scans(fake) == ["scan_all", "stopscan"]
        assert window.cleared == int(cleared)

    run(scenario)


class Biscuit(Window):
    """A window on a Biscuit that answers a stop, and goes quiet or does not."""

    def __init__(self, fake, *, obeys: bool = True) -> None:
        super().__init__(fake)
        self.obeys = obeys
        self.calls: list[str] = []
        fake.answers["the_cookie_jar/command"] = self.command

    def add(self, *lines: str) -> None:
        if not self.running:  # like the integration, which records nothing then
            return
        for line in lines:
            self.items.append({"seq": len(self.items) + 1, "ms": 1, "dir": "rx", "line": line})

    def command(self, message):
        self.calls.append(message["key"])
        self.add("RSP:stopscan:OK" if message["key"] == "stopscan" else "RSP:scanall:OK")
        return self.ok({"sent": message["key"]})

    def fetch(self, message):
        scanning = self.calls[-1:] == ["scan_all"] or not self.obeys
        if self.running and scanning:
            self.add(f"line after {self.calls[-1]}")
        return super().fetch(message)

    def stop(self, message):
        self.calls.append("window closed")
        return super().stop(message)


@pytest.mark.parametrize("obeys", [True, False])
@pytest.mark.parametrize(("asked", "why"), [(True, "stopped"), (False, "time_limit")])
def test_a_capture_shows_whether_the_biscuit_stops(asked, why, obeys):
    async def scenario(fake, ha, _server):
        window = Biscuit(fake, obeys=obeys)
        source = BiscuitCapture(ha, DEVICE_ID, scan="scan_all", poll=0.01)
        await source.start(30 if asked else 0, 100)
        task = asyncio.create_task(collect(source))
        if asked:
            await asyncio.sleep(0.03)
            await source.stop()
        lines = await task
        await source.close()
        assert window.calls == ["scan_all", "stopscan", "window closed"]
        assert source.ended == why
        after = lines[lines.index("RSP:stopscan:OK") + 1 :]
        assert set(after) == (set() if obeys else {"line after stopscan"})

    run(scenario)


def test_the_end_is_waited_for_without_asking_all_the_time():
    async def scenario(fake, ha, _server):
        Biscuit(fake)
        source = BiscuitCapture(ha, DEVICE_ID, scan="scan_all", poll=1)
        await source.start(30, 100)
        await source.stop()
        await collect(source)
        asked = [m for m in fake.received if m["type"] == "the_cookie_jar/capture/fetch"]
        assert len(asked) == 2  # after the stop, and when the window was closed

    run(scenario)


# The next page is asked for before the stop has returned, or only after it.
@pytest.mark.parametrize("poll", [0.001, 5])
def test_a_stop_at_once_leaves_the_end_out_but_stops_the_scan(poll):
    async def scenario(fake, ha, _server):
        window = Biscuit(fake)
        source = BiscuitCapture(ha, DEVICE_ID, scan="scan_all", poll=poll)
        await source.start(30, 100)
        task = asyncio.create_task(collect(source))
        await asyncio.sleep(0.03)
        await source.stop(now=True)
        assert "RSP:stopscan:OK" not in await task
        await source.close()
        assert window.calls == ["scan_all", "window closed", "stopscan"]
        assert source.ended == "stopped"

    run(scenario)


def test_the_size_limit_is_still_why_a_capture_ended():
    async def scenario(fake, ha, _server):
        window = Biscuit(fake)
        source = BiscuitCapture(ha, DEVICE_ID, scan="scan_all", poll=0.01)
        await source.start(30, 100)
        await source.stop()
        window.running, window.reason = False, "cap_reached"
        await collect(source)
        assert source.ended == "cap_reached"

    run(scenario)


def test_a_window_that_cannot_be_closed_is_waited_for():
    async def scenario(fake, ha, _server):
        window = Biscuit(fake)
        source = BiscuitCapture(ha, DEVICE_ID, scan="scan_all", poll=0.01)
        await source.start(0, 100)
        fake.answers["the_cookie_jar/capture/stop"] = refuse("unreachable")
        task = asyncio.create_task(collect(source))
        async with asyncio.timeout(10):
            while "the_cookie_jar/capture/stop" not in [m["type"] for m in fake.received]:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert not task.done()
        window.running, window.reason = False, "time_limit"  # by itself, later
        assert "RSP:stopscan:OK" in await task
        assert source.ended == "time_limit"

    run(scenario)


def test_a_failed_stop_does_not_lose_the_lines_and_is_reported():
    async def scenario(fake, call):
        window = Window(fake, RAW)
        resp, _ = await call("POST", "/start", {**START, "scan": "scan_all"})
        assert resp.status == 201
        fake.answers["the_cookie_jar/command"] = refuse("unreachable")
        _, status = await call("POST", "/stop")
        assert (status["state"], status["ended"], status["lines"]) == ("ready", "stopped", 1)
        assert status["released"] is False
        assert scans(fake) == ["scan_all", "stopscan", "stopscan"]
        assert window.cleared == 1

    serve(scenario)


def test_a_stop_calls_off_the_scan_of_a_recording_that_is_being_started():
    """Home Assistant may take a while to open the window, and somebody presses Stop."""

    async def scenario(fake, call):
        Window(fake)
        opens = fake.held["the_cookie_jar/capture/start"] = asyncio.Event()
        starting = asyncio.create_task(call("POST", "/start", {**START, "scan": "scan_all"}))
        await _asked(fake, 1)
        control = f"/app/api/control/devices/ha/{DEVICE_ID}"
        stop, _ = await call("POST", "/command", {"key": "stopscan"}, api=control)
        assert stop.status == 200
        opens.set()
        started, answer = await starting
        assert (started.status, answer["error"]) == (409, "stopped_meanwhile")
        assert "scan_all" not in scans(fake)

    serve(scenario)


def test_a_scan_that_cannot_be_stopped_is_reported_and_the_lines_still_dropped():
    async def scenario(fake, ha, _server):
        window = Window(fake)
        source = BiscuitCapture(ha, DEVICE_ID, scan="sniffbt_all")
        await source.start(5, 5)
        fake.answers["the_cookie_jar/command"] = refuse("unreachable")
        with pytest.raises(HaDevicesError, match="biscuit_unreachable"):
            await source.close()
        assert window.cleared == 1

    run(scenario)


def test_only_a_passive_scan_may_be_run():
    for spec in (INDEX[key] for key in SCANS):
        assert not (spec.attack or spec.active or spec.capture)
    with pytest.raises(ValueError, match="scan"):
        BiscuitCapture(object(), DEVICE_ID, scan="atk_rickroll")


def test_lines_that_arrive_later_are_waited_for():
    async def scenario(fake, ha, _server):
        window = Window(fake)
        source = BiscuitCapture(ha, DEVICE_ID, poll=0.01)
        task = asyncio.create_task(collect(source))
        await asyncio.sleep(0.05)
        window.items = [{"seq": 1, "ms": 1, "dir": "rx", "line": "late"}]
        window.running, window.reason = False, "time_limit"
        assert await task == ["late"]
        assert source.ended == "time_limit"

    run(scenario)


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"items": None},
        {"items": ["x"]},
        {"items": [{"dir": "both", "line": "x"}], "next": 1},
        {"items": [{"dir": "rx", "line": 5}], "next": 1},
        # A cursor that does not move would ask for the same page for ever.
        {"items": [{"dir": "rx", "line": "x"}], "next": 0},
    ],
)
def test_a_page_that_is_not_understood_is_refused(answer):
    async def scenario(fake, ha, _server):
        fake.answers["the_cookie_jar/capture/fetch"] = Window.ok(answer)
        with pytest.raises(HaDevicesError, match="ha_bad_response"):
            await ha.capture_fetch(DEVICE_ID, 0)

    run(scenario)
