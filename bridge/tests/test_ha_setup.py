"""What is left to do before Home Assistant can reach a Biscuit (ADR-0034).

Subjects: that the one next step is named, from what the installer wrote down
and what Home Assistant answers; that a restart is offered to an administrator
who confirms it, and to nobody else; that a restart that is due is also said in
Home Assistant's notifications, once; that a system which does not hold the app
to its AppArmor profile is named as well, and so is a copy that somebody had
changed and the app kept; and that what the installer wrote, which
other processes in the container could have written too, is only ever read as
one of the known words.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from test_ha_devices import DEVICE_ID, WRITE, StubRunner, run  # noqa: E402

from biscuit_bridge import __main__ as entry_point  # noqa: E402
from biscuit_bridge import ha_setup, handshake  # noqa: E402
from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER  # noqa: E402
from biscuit_bridge.config import BridgeConfig, load  # noqa: E402
from biscuit_bridge.ha_setup import (  # noqa: E402
    CHANGED_ID,
    NOTIFICATION_ID,
    UNCONFINED,
    UNCONFINED_ID,
    HaSetup,
    host_findings,
)
from biscuit_bridge.webui import build_app  # noqa: E402

VERSION = "1.1.0"
RESTART = "/app/api/control/homeassistant/restart"


@pytest.fixture
def status(tmp_path):
    """Writes the installer's outcome; returns the file."""
    path = tmp_path / "integration.json"

    def write(outcome: object, reason: object = ""):
        path.write_text(json.dumps({"outcome": outcome, "version": VERSION, "reason": reason}))
        return str(path)

    return write


# -- which step comes next -----------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "loaded", "found", "entries", "biscuits", "step"),
    [
        # A new install: put in place, restarted, a Biscuit added.
        ("installed", None, False, False, 0, "restart"),
        ("current", VERSION, False, False, 0, "add"),
        ("current", VERSION, True, False, 0, "add"),
        ("current", VERSION, True, False, 1, "ready"),
        # It was added, and is still starting, disabled or in trouble.
        ("current", VERSION, False, "added", 0, "idle"),
        ("current", VERSION, True, "added", 0, "idle"),
        ("current", VERSION, True, "added", 1, "ready"),
        ("elsewhere", "1.0.0", False, "added", 0, "idle"),
        # An update of the app, with Home Assistant still running the one before.
        ("updated", "1.0.0", True, False, 1, "restart"),
        ("current", "1.0.0", True, False, 1, "restart"),
        # Coming from Biscuit Recon.
        ("installed", None, True, True, 1, "restart"),
        ("current", VERSION, True, True, 1, "renew"),
        ("current", VERSION, False, True, 0, "renew"),
        ("current", VERSION, True, False, 0, "add"),
        ("elsewhere", "1.0.0", True, True, 1, "renew"),
        # A copy from the Marketplace, HACS or by hand.
        ("elsewhere", None, False, False, 0, "restart"),
        ("elsewhere", "1.0.0", False, False, 0, "add"),
        ("elsewhere", "1.0.0", True, False, 1, "differs"),
        ("elsewhere", VERSION, True, False, 1, "ready"),
        ("left", None, False, False, 0, "absent"),
        ("left", None, True, True, 1, "absent"),
        ("removed", None, False, False, 0, "absent"),
        # Taken away, and still in use until the restart.
        ("removed", VERSION, False, False, 0, "unload"),
        ("removed", VERSION, True, "added", 1, "unload"),
        ("removed", "1.0.0", True, False, 1, "unload"),
        # Nothing installs it here, or it could not be installed.
        ("", None, False, False, 0, "absent"),
        ("failed", None, False, False, 0, "failed"),
        ("failed", "1.0.0", True, False, 1, "failed"),
        ("failed", VERSION, True, False, 1, "ready"),
    ],
)
def test_the_next_step(status, outcome, loaded, found, entries, biscuits, step):
    async def scenario(fake, client, _server):
        if loaded is not None:
            fake.loaded["the_cookie_jar"] = loaded
        # Those of the old name (True) or of the new one; an ignored one never counts.
        fake.left_behind = [{"source": "user"}] * (entries is True) + [{"source": "ignore"}]
        fake.added = [{"source": "user"}] * (entries == "added") + [{"source": "ignore"}]
        setup = HaSetup(client, status(outcome, "no_space"), VERSION)
        answer = await setup.next_step(found=found, biscuits=biscuits)
        assert answer == {
            "step": step,
            "loaded": loaded or "",
            "installer": outcome,
            "reason": "no_space" if outcome == "failed" else "",
            "fits": "",
            "changed": "",
        }

    run(scenario)


@pytest.mark.parametrize(
    ("outcome", "loaded", "entries", "step"),
    [
        # The app's own copy is there and only has to be loaded.
        ("updated", "1.0.0", "added", "restart"),
        # Somebody else looks after it: it is theirs to update, Biscuit or none.
        ("elsewhere", "1.0.0", "added", "differs"),
        ("left", "1.0.0", False, "differs"),
        # Whatever it is called: what it says of itself counts.
        ("elsewhere", VERSION, "added", "differs"),
        ("failed", "1.0.0", "added", "failed"),
        # A changed copy of the app's own version: Home Assistant runs it until it is
        # restarted, although the app's own is back in its place, or could not be put there.
        ("updated", VERSION, "added", "restart"),
        ("current", VERSION, "added", "restart"),
        ("failed", VERSION, "added", "failed"),
    ],
)
def test_an_integration_too_old_for_the_app_is_what_comes_next(
    status, outcome, loaded, entries, step
):
    async def scenario(fake, client, _server):
        fake.api = None
        fake.loaded["the_cookie_jar"] = loaded
        fake.added = [{"source": "user"}] * (entries == "added")
        # Taking over what is left of the earlier form needs one that fits first.
        fake.left_behind = [{"source": "user"}]
        setup = HaSetup(client, status(outcome), VERSION)
        app = build_app(StubRunner(), ha_devices=client, ha_setup=setup)
        async with TestClient(TestServer(app)) as page:
            resp = await page.get("/app/api/control/devices")
            answer = (await resp.json())["homeassistant"]
        assert (answer["reachable"], answer["error"]) == (False, "integration_outdated")
        assert (answer["setup"]["step"], answer["setup"]["fits"]) == (step, "older")

    run(scenario)


def test_an_app_the_integration_has_given_up_is_told_so(status):
    async def scenario(fake, client, _server):
        fake.api = fake.oldest = 9
        fake.loaded["the_cookie_jar"] = "9.0.0"
        setup = HaSetup(client, status("elsewhere"), VERSION)
        app = build_app(StubRunner(), ha_devices=client, ha_setup=setup)
        async with TestClient(TestServer(app)) as page:
            answer = (await (await page.get("/app/api/control/devices")).json())["homeassistant"]
            heard = await page.get(f"/app/api/control/devices/ha/{DEVICE_ID}/heard")
            assert (heard.status, (await heard.json())["error"]) == (503, "app_outdated")
        assert (answer["reachable"], answer["error"]) == (False, "app_outdated")
        assert (answer["setup"]["step"], answer["setup"]["fits"]) == ("differs", "behind")

    run(scenario)


def test_an_integration_ahead_of_the_app_is_used_and_named(status):
    async def scenario(fake, client, _server):
        fake.api = 2
        fake.loaded["the_cookie_jar"] = "2.0.0"
        await client.devices()
        answer = await HaSetup(client, status("elsewhere"), VERSION).next_step(
            found=True, biscuits=1
        )
        assert (answer["step"], answer["fits"]) == ("differs", "newer")

    run(scenario)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{",
        '{"outcome": "<b>"}',
        '{"outcome": ["installed"]}',
        '{"outcome": null}',
        "\xff",
    ],
)
def test_a_status_that_is_not_one_is_none(tmp_path, text):
    path = tmp_path / "integration.json"
    path.write_bytes(text.encode("latin-1"))
    assert HaSetup(None, str(path)).installed() == ("", "")


def test_no_status_is_none(tmp_path):
    assert HaSetup(None, str(tmp_path / "missing.json")).installed() == ("", "")
    assert HaSetup(None).installed() == ("", "")


def test_only_a_known_reason_is_passed_on(status):
    assert HaSetup(None, status("failed", "no_access")).installed() == ("failed", "no_access")
    assert HaSetup(None, status("failed", "/etc/passwd")).installed() == ("failed", "")
    assert HaSetup(None, status("failed", ["no_access"])).installed() == ("failed", "")
    assert HaSetup(None, status("current", "no_access")).installed() == ("current", "")


@pytest.fixture
def unconfined(tmp_path):
    """Writes the outcome of an installer that ran without its AppArmor profile."""

    def write(outcome: str):
        path = tmp_path / "integration.json"
        path.write_text(json.dumps({"outcome": outcome, "version": VERSION, "confined": False}))
        return str(path)

    return write


def test_a_system_that_does_not_enforce_the_profile_is_a_finding(unconfined):
    (finding,) = host_findings(unconfined("current"))
    assert finding.code == UNCONFINED == "HOST-01"
    assert "AppArmor" in finding.problem and "Home Assistant OS" in finding.fix
    # The page adds "then restart the app": nothing looks again by itself.
    assert finding.rechecked is False


@pytest.mark.parametrize("said", [True, None, 0, "", "false", []])
def test_only_a_plain_no_is_a_finding(tmp_path, said):
    path = tmp_path / "integration.json"
    path.write_text(json.dumps({"outcome": "current", "confined": said}))
    assert host_findings(str(path)) == ()


def test_nothing_is_said_of_a_system_nothing_is_known_about(tmp_path, status):
    assert host_findings("") == ()
    assert host_findings(str(tmp_path / "missing.json")) == ()
    assert host_findings(status("current")) == ()


def test_the_finding_is_shown_with_the_others(unconfined):
    from biscuit_bridge.config import BridgeConfig
    from biscuit_bridge.runner import Runner

    class Publisher:
        findings = ()
        is_connected = False
        profile = tier = ""
        shared_account = False

    found = host_findings(unconfined("current"))
    runner = Runner(BridgeConfig(), Publisher(), host_findings=found)
    assert runner.state_snapshot()["setup"] == [found[0].as_dict()]
    assert Runner(BridgeConfig(), Publisher()).state_snapshot()["setup"] == []


# -- the notification -----------------------------------------------------------------


@pytest.fixture
def impatient(monkeypatch):
    monkeypatch.setattr(ha_setup, "_PATIENCE", (0, 0.01, 0.01))
    monkeypatch.setattr(ha_setup, "_NOW_AND_THEN", 0.01)


@pytest.mark.parametrize(
    ("outcome", "loaded", "says"),
    [
        ("current", None, "has put its integration"),
        ("current", "1.0.0", "to version 1.1.0"),
        ("removed", VERSION, "has taken its integration out"),
    ],
)
def test_a_restart_that_is_due_is_said_once(status, impatient, outcome, loaded, says):
    async def scenario(fake, client, _server):
        if loaded:
            fake.loaded["the_cookie_jar"] = loaded
        await HaSetup(client, status(outcome), VERSION).remind()
        (call,) = [m for m in fake.received if m["type"] == "call_service"]
        assert (call["domain"], call["service"]) == ("persistent_notification", "create")
        assert call["service_data"]["notification_id"] == NOTIFICATION_ID
        assert says in call["service_data"]["message"]
        assert "Restart Home Assistant" in call["service_data"]["message"]

    run(scenario)


@pytest.mark.parametrize(
    ("outcome", "loaded"),
    [
        ("current", VERSION),
        ("left", None),
        ("elsewhere", None),
        ("removed", None),
        ("failed", None),
    ],
)
def test_nothing_is_said_when_no_restart_is_due(status, impatient, outcome, loaded):
    async def scenario(fake, client, _server):
        if loaded:
            fake.loaded["the_cookie_jar"] = loaded
        await HaSetup(client, status(outcome), VERSION).remind()
        assert not [m for m in fake.received if m["type"] == "call_service"]

    run(scenario)


def test_a_home_assistant_that_is_still_starting_is_asked_again(status, impatient):
    async def scenario(fake, client, _server):
        fake.close_after_auth = True
        waiting = asyncio.create_task(HaSetup(client, status("installed"), VERSION).remind())
        while not fake.connections:
            await asyncio.sleep(0)
        fake.close_after_auth = False
        await waiting
        assert [m["type"] for m in fake.asked] == ["manifest/get", "call_service"]

    run(scenario)


@pytest.mark.parametrize("outcome", ["current", "left", "failed", "elsewhere"])
def test_a_system_that_does_not_enforce_the_profile_is_said_once(unconfined, impatient, outcome):
    async def scenario(fake, client, _server):
        fake.loaded["the_cookie_jar"] = VERSION
        await HaSetup(client, unconfined(outcome), VERSION).remind()
        (call,) = [m for m in fake.received if m["type"] == "call_service"]
        assert (call["domain"], call["service"]) == ("persistent_notification", "create")
        assert call["service_data"]["notification_id"] == UNCONFINED_ID
        assert call["service_data"]["message"].startswith("This system does not hold the app")
        assert "Run The Cookie Jar on Home Assistant OS" in call["service_data"]["message"]

    run(scenario)


def test_a_restart_and_the_missing_profile_are_two_notifications(unconfined, impatient):
    async def scenario(fake, client, _server):
        await HaSetup(client, unconfined("installed"), VERSION).remind()
        calls = [m for m in fake.received if m["type"] == "call_service"]
        ids = {call["service_data"]["notification_id"] for call in calls}
        assert (len(calls), ids) == (2, {NOTIFICATION_ID, UNCONFINED_ID})

    run(scenario)


KEPT = ".the_cookie_jar/changed-2-0a1b2c"
EARLIER = ".the_cookie_jar/changed-1-9f8e7d"


@pytest.mark.parametrize(
    ("outcome", "replaced"), [("updated", True), ("current", True), ("removed", False)]
)
def test_a_changed_copy_is_named_with_the_step_and_in_a_notification(
    tmp_path, impatient, outcome, replaced
):
    path = tmp_path / "integration.json"
    path.write_text(json.dumps({"outcome": outcome, "version": VERSION, "changed": [KEPT]}))

    async def scenario(fake, client, _server):
        if replaced:
            fake.loaded["the_cookie_jar"] = VERSION
        setup = HaSetup(client, str(path), VERSION)
        assert (await setup.next_step(found=True, biscuits=1))["changed"] == KEPT
        await setup.remind()
        (call,) = [m for m in fake.received if m["type"] == "call_service"]
        assert call["service_data"]["notification_id"] == CHANGED_ID
        said = call["service_data"]["message"]
        assert f"under {KEPT}." in said
        # Home Assistant may have loaded it before the app put its own back.
        assert ("The app's own is back in its place" in said) is replaced
        assert ("If Home Assistant has not been restarted since then" in said) is replaced

    run(scenario)


@pytest.mark.parametrize(
    "said",
    [
        ["/etc"],
        [".the_cookie_jar/changed-"],
        [".the_cookie_jar/changed-2"],
        [".the_cookie_jar/changed-02-0a1b2c"],
        [".the_cookie_jar/changed-2-0A1B2C"],
        [f"{KEPT}/../x"],
        [f"{KEPT}\n"],
        ["<b>", 3, None, [KEPT]],
        KEPT,
        3,
        None,
        {KEPT: KEPT},
    ],
)
def test_only_the_installers_own_folder_is_passed_on(tmp_path, said):
    path = tmp_path / "integration.json"
    path.write_text(json.dumps({"outcome": "updated", "changed": said}))
    assert HaSetup(None, str(path)).changed() == ""


def test_two_copies_are_both_named(tmp_path):
    path = tmp_path / "integration.json"
    path.write_text(json.dumps({"outcome": "current", "changed": [EARLIER, "/etc", KEPT]}))
    assert HaSetup(None, str(path)).changed() == f"{EARLIER} and {KEPT}"


@pytest.fixture
def start(tmp_path, impatient):
    """Starts the app after the installer named these copies; what the operator was told."""
    status, marker = tmp_path / "integration.json", tmp_path / "reported"

    def started(*kept: str, reachable: bool = True, marker: Path | None = marker) -> list[str]:
        status.write_text(json.dumps({"outcome": "current", "version": VERSION, "changed": kept}))
        told = []

        async def scenario(fake, client, _server):
            fake.loaded["the_cookie_jar"] = VERSION
            if not reachable:
                fake.accept_token = False
            setup = HaSetup(client, str(status), VERSION, changed_marker=str(marker or ""))
            on_the_page = setup.changed()
            await setup.remind()
            # The page says it for as long as the app runs.
            assert setup.changed() == on_the_page
            for call in fake.received:
                if call["type"] == "call_service":
                    assert f"under {on_the_page}." in call["service_data"]["message"]
                    told.append(on_the_page)

        run(scenario)
        return told

    started.marker = marker
    return started


def test_a_kept_copy_is_reported_once(start):
    assert start(KEPT) == [KEPT]
    assert start(KEPT) == []
    assert start() == []
    # And one that is new, by itself.
    assert start(EARLIER, KEPT) == [EARLIER]
    assert start(EARLIER, KEPT) == []


def test_a_kept_copy_is_reported_until_home_assistant_has_been_told(start, caplog):
    assert start(EARLIER, reachable=False) == []
    assert not start.marker.exists()
    assert start(EARLIER, KEPT) == [f"{EARLIER} and {KEPT}"]
    assert start(EARLIER, KEPT) == []
    # Nothing to remember it in, or something in it that the app did not write.
    assert start(KEPT, marker=None) == start(KEPT, marker=None) == [KEPT]
    for damaged in ("", "[", "[]", '{"changed": 3}', '{"changed": [[1], "x"]}'):
        start.marker.write_text(damaged)
        assert start(KEPT) == [KEPT]
        assert start(KEPT) == []
    caplog.clear()
    nowhere = start.marker / "below-a-file"
    assert start(KEPT, marker=nowhere) == start(KEPT, marker=nowhere) == [KEPT]
    assert "so it is said again" in caplog.text


@pytest.mark.parametrize("key", ["integration_status", "changed_marker"])
def test_where_the_files_are_is_a_path_and_nothing_by_default(tmp_path, key):
    path = tmp_path / "bridge.toml"
    privacy = "[privacy]\nmac_mode = 'truncated'\n"
    path.write_text(f"{privacy}[homeassistant]\ndevices = true\n", encoding="utf-8")
    assert getattr(load(str(path)).homeassistant, key) == ""
    path.write_text(f"{privacy}[homeassistant]\n{key} = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        load(str(path))


def test_the_bridge_reports_a_kept_copy_and_remembers_it(tmp_path, monkeypatch):
    """From the configuration to the file, with Home Assistant's half replaced."""
    status, marker = tmp_path / "integration.json", tmp_path / "reported"
    status.write_text(json.dumps({"outcome": "left", "changed": [KEPT]}))
    said, asked = [], []

    class HomeAssistant:
        fit = None

        async def notify(self, notification, _title, _text):
            said.append(notification)

        async def devices(self):
            asked.append(self)
            return []

        async def close(self):
            pass

    class Runner:
        def __init__(self, *_a, **_k) -> None:
            self.also = []

        def look_after(self, name, loop):
            self.also.append((name, loop))

        async def run(self) -> int:
            [(_name, introduce)] = self.also
            introducing = asyncio.create_task(introduce())
            async with asyncio.timeout(5):
                while not (marker.exists() and asked):
                    await asyncio.sleep(0.01)
            introducing.cancel()
            return 0

    monkeypatch.setattr(entry_point, "Runner", Runner)
    monkeypatch.setattr("biscuit_bridge.ha_devices.HaDevices", lambda _access: HomeAssistant())
    monkeypatch.setenv("SUPERVISOR_TOKEN", "made-up")
    cfg = BridgeConfig()
    cfg.webui.enabled = False
    cfg.homeassistant.devices = True
    cfg.homeassistant.integration_status = str(status)
    cfg.homeassistant.changed_marker = str(marker)
    assert asyncio.run(entry_point._amain(cfg)) == 0
    assert said == [CHANGED_ID]
    assert asked  # the integration has heard of the app as well
    assert json.loads(marker.read_text()) == {"changed": [KEPT]}


def test_a_fault_in_one_of_the_notes_leaves_the_others(status, impatient, caplog):
    """Nobody waits for them to be sent, so a fault is logged where it happens."""

    async def scenario(fake, client, _server):
        setup = HaSetup(client, status("installed"), VERSION)
        setup.changed = lambda: 1 / 0
        fake.loaded["the_cookie_jar"] = "0.9.0"
        await setup.remind()
        assert [m["type"] for m in fake.asked].count("call_service") == 1

    run(scenario)
    assert "a fault in the app: Home Assistant was not told where a changed copy" in caplog.text
    assert "ZeroDivisionError" in caplog.text


def test_it_gives_up_on_one_that_never_answers(status, impatient, caplog):
    async def scenario(fake, client, _server):
        fake.close_after_auth = True
        with caplog.at_level(logging.WARNING, logger="biscuit_bridge.ha_setup"):
            await HaSetup(client, status("installed"), VERSION).remind()
        assert not fake.asked
        assert fake.connections <= 3  # no more tries than it has

    run(scenario)
    assert "could not be told" in caplog.text


def test_the_integration_hears_of_the_app_without_anyone_opening_it(status, impatient):
    """So its note in Home Assistant's Repairs comes and goes with the versions."""

    async def scenario(fake, client, _server):
        async def until(fits):
            async with asyncio.timeout(10):
                while client.fit not in fits:
                    await asyncio.sleep(0.001)

        fake.loaded["the_cookie_jar"] = VERSION
        fake.close_on = "the_cookie_jar/devices"  # still starting
        running = asyncio.create_task(HaSetup(client, status("current"), VERSION).introduce())
        while not fake.received:
            await asyncio.sleep(0)
        fake.close_on = ""
        await until({"yes"})
        said = [m for m in fake.received if m["type"] == "the_cookie_jar/devices"]
        assert said[-1]["api"] == handshake.API
        # Home Assistant was restarted, and has forgotten its note. It has another
        # integration since, which appears after its earlier form.
        await client.close()
        fake.integration, fake.api, fake.oldest = "biscuit_recon", 9, 9
        await until({""})
        fake.integration = "the_cookie_jar"
        await until({"behind"})
        running.cancel()

    run(scenario)


def test_how_often_the_integration_is_told_the_apps_version(monkeypatch):
    """Often until it has heard it, now and then from there on, and so again if it goes."""
    waits = []

    class HomeAssistant:
        fit = None
        then = iter([None, "", "yes", "yes", "older", "behind", None, None, "newer", None])

        async def devices(self):
            self.fit = next(self.then)
            if self.fit != "yes":
                raise ha_setup.HaDevicesError("ha_unavailable")

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) > 10:
            raise asyncio.CancelledError

    monkeypatch.setattr(ha_setup, "asyncio", SimpleNamespace(sleep=sleep))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(HaSetup(HomeAssistant()).introduce())
    now_and_then = ha_setup._NOW_AND_THEN
    first, second, third, *_ = ha_setup._PATIENCE
    assert waits == [
        *(first, second, third),
        *[now_and_then] * 4,
        *(first, second),
        now_and_then,
        first,
    ]
    assert first == 0 < second < third < now_and_then
    # And one that never comes is not asked for in ever shorter intervals.
    HomeAssistant.then = iter([None] * 99)
    waits[:] = []

    async def longer(seconds):
        waits.append(seconds)
        if len(waits) > len(ha_setup._PATIENCE) + 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(ha_setup, "asyncio", SimpleNamespace(sleep=longer))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(HaSetup(HomeAssistant()).introduce())
    assert waits == [*ha_setup._PATIENCE, *[now_and_then] * 3]


# -- through the interface ----------------------------------------------------------------


def routes(scenario, status_file: str = "", *, with_ha: bool = True):
    async def inner(fake, client, _server):
        setup = HaSetup(client, status_file, VERSION) if with_ha else None
        app = build_app(StubRunner(), ha_devices=client if with_ha else None, ha_setup=setup)
        async with TestClient(TestServer(app)) as http:
            return await scenario(fake, http)

    return run(inner)


def test_the_view_carries_the_next_step(status):
    async def scenario(fake, http):
        fake.integration = ""
        body = await (await http.get("/app/api/control/devices")).json()
        assert body["homeassistant"]["error"] == "integration_missing"
        assert body["homeassistant"]["setup"]["step"] == "restart"
        # Restarted: set up in Biscuit Recon still, so that is what it answers by.
        fake.integration, fake.loaded = "biscuit_recon", {"the_cookie_jar": VERSION}
        fake.left_behind = [{"source": "user"}]
        body = await (await http.get("/app/api/control/devices")).json()
        assert body["homeassistant"]["reachable"] is True
        assert body["homeassistant"]["setup"]["step"] == "renew"
        fake.integration, fake.left_behind = "the_cookie_jar", []
        body = await (await http.get("/app/api/control/devices")).json()
        assert body["homeassistant"]["setup"]["step"] == "ready"

    routes(scenario, status("installed"))


def test_a_home_assistant_that_does_not_answer_has_no_next_step(status):
    async def scenario(fake, http):
        fake.accept_token = False
        body = await (await http.get("/app/api/control/devices")).json()
        assert "setup" not in body["homeassistant"]

    routes(scenario, status("installed"))


def test_an_unknown_next_step_does_not_take_the_list_away(status):
    async def scenario(fake, http):
        fake.loaded = {"the_cookie_jar": VERSION}
        real, HaSetup.next_step = HaSetup.next_step, _refuse
        try:
            body = await (await http.get("/app/api/control/devices")).json()
        finally:
            HaSetup.next_step = real
        assert len(body["homeassistant"]["devices"]) == 1
        assert "setup" not in body["homeassistant"]

    routes(scenario, status("installed"))


async def _refuse(*_args, **_kwargs):
    raise ha_setup.HaDevicesError("ha_unavailable")


def _restarts(fake) -> list:
    return [m for m in fake.received if m.get("service") == "restart"]


def test_a_confirmed_restart_is_asked_for_once():
    async def scenario(fake, http):
        resp = await http.post(RESTART, json={"confirm": "restart"}, headers=WRITE)
        assert (resp.status, await resp.json()) == (200, {"restarting": True})
        (sent,) = _restarts(fake)
        assert (sent["domain"], sent["service_data"]) == ("homeassistant", {})

    routes(scenario)


def test_a_connection_lost_to_the_restart_is_the_restart():
    async def scenario(fake, http):
        fake.close_on = "call_service"
        resp = await http.post(RESTART, json={"confirm": "restart"}, headers=WRITE)
        assert (resp.status, await resp.json()) == (200, {"restarting": True})
        assert len(_restarts(fake)) == 1  # and it is not asked for again

    routes(scenario)


def test_a_home_assistant_that_is_not_there_is_not_restarted():
    async def scenario(fake, http):
        fake.accept_token = False
        resp = await http.post(RESTART, json={"confirm": "restart"}, headers=WRITE)
        assert (resp.status, await resp.json()) == (503, {"error": "ha_unauthorized"})
        assert not fake.received

    routes(scenario)


def test_a_restart_home_assistant_refuses_is_reported():
    async def scenario(fake, http):
        fake.answers["call_service"] = {
            "type": "result",
            "success": False,
            "error": {"code": "home_assistant_error", "message": "the configuration is not valid"},
        }
        resp = await http.post(RESTART, json={"confirm": "restart"}, headers=WRITE)
        assert (resp.status, await resp.json()) == (409, {"error": "restart_refused"})

    routes(scenario)


@pytest.mark.parametrize("body", [{}, {"confirm": True}, {"confirm": "yes"}, {"confirm": None}])
def test_a_restart_without_its_confirmation_is_refused(body):
    async def scenario(fake, http):
        resp = await http.post(RESTART, json=body, headers=WRITE)
        assert resp.status == 400
        assert not fake.received

    routes(scenario)


def test_a_restart_takes_no_other_field():
    async def scenario(fake, http):
        body = {"confirm": "restart", "service": "stop"}
        resp = await http.post(RESTART, json=body, headers=WRITE)
        assert resp.status == 400
        assert not fake.received

    routes(scenario)


def test_a_restart_is_for_administrators_in_this_interface():
    async def scenario(fake, http):
        body = {"confirm": "restart"}
        assert (await http.post(RESTART, json=body)).status == 403
        user = {**WRITE, REMOTE_USER_GROUPS_HEADER: "system-users"}
        assert (await http.post(RESTART, json=body, headers=user)).status == 403
        assert not fake.received

    routes(scenario)


def test_there_is_no_restart_without_home_assistant():
    async def scenario(_fake, http):
        resp = await http.post(RESTART, json={"confirm": "restart"}, headers=WRITE)
        assert resp.status == 404

    routes(scenario, with_ha=False)
