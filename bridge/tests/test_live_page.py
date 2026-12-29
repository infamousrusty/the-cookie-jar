"""How the Live results page behaves, run as shipped in Node (ADR-0035).

``tests/page`` holds a stand-in for the document and for the app behind the page.
Subjects: that a choice of what to listen for belongs to one Biscuit, and is not
taken away while it is being made; that the page says why a scan did not start,
where the operator is, and until something else is done; that the keyboard focus
is not lost or moved away; that a device a scan looked for is found under its
kind and under the detections; that turns can be followed, and stopped, while
Home Assistant is starting; and that a screen reader hears what changed once.

How the page looks is checked in a browser (docs/testing.md).
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app

_STATIC = Path(webui_app.__file__).parent / "static"
_PAGE = Path(__file__).parent / "page"
_NODE = shutil.which("node")
_IMPORTS = """
import {
  all, announced, app, assert, biscuit, biscuits, choose, heard, item, later, line, names,
  open, picker, pills, press, rota, sent, settle, tick, ticked, visible,
} from "./live.mjs";
"""


@pytest.fixture
def page(tmp_path):
    """Runs a script against the page."""
    if _NODE is None:
        # As in test_webui_confirm_button.py: GitHub's runners have Node, and
        # there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for name in ("ui", "biscuits", "setup", "heard", "listen", "boards", "live"):
        shutil.copyfile(_STATIC / f"{name}.js", tmp_path / f"{name}.js")
    for helper in _PAGE.glob("*.mjs"):
        shutil.copyfile(helper, tmp_path / helper.name)
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")

    def run(script: str) -> None:
        test = tmp_path / "test.js"
        test.write_text(_IMPORTS + script, encoding="utf-8")
        done = subprocess.run(
            [_NODE, str(test)], capture_output=True, text=True, timeout=60, check=False
        )
        assert done.returncode == 0, done.stderr

    return run


def test_what_is_ticked_is_listened_for(page):
    page("""
    await open();
    picker().open = true;
    tick("f-listen-airtag");
    tick("f-listen-probes");
    await settle();
    const order = line("listen-order");
    assert.ok(visible(order));
    assert.deepEqual(order.children.map((each) => each.textContent), ["Looking", "AirTags"]);
    choose(all(picker(), (el) => el.tagName === "SELECT")[0], "120");
    press("Start listening");
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await settle();
    assert.deepEqual(sent, [["a", "scan", { listen: ["probes", "airtag"], seconds: 120 }]]);
    // Out of the way of the results, and the focus is where the picker was.
    assert.equal(picker().open, false);
    assert.equal(document.activeElement.textContent, "Choose what to listen for");
    const turns = line("live-turns").firstChild;
    assert.equal(turns.textContent, "Taking turns. Now: Looking (40 s left). Next: AirTags.");
    assert.deepEqual(pills(), ["connected", "taking turns"]);
    // For one scan there is no turn to choose.
    picker().open = true;
    tick("f-listen-airtag", false);
    await settle();
    assert.ok(!visible(order));
    """)


def test_why_a_scan_did_not_start_is_said_next_to_the_button(page):
    page("""
    await open();
    picker().open = true;
    tick("f-listen-airtag");
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    const why = (text) => /could not reach that Biscuit/.test(text);
    const said = () => announced().filter(why);
    press("Start listening");
    await settle();
    assert.equal(said().length, 1);
    assert.equal(all(picker(), (el) => el.changes.some(why)).length, 1);
    assert.ok(picker().open);
    assert.equal(document.activeElement.textContent, "Start listening");
    // It was about that choice, and that attempt.
    tick("f-listen-probes");
    assert.deepEqual(said(), []);
    press("Start listening");
    await settle();
    assert.equal(said().length, 1);
    app.refusal = null;
    press("Scan Wi-Fi");
    await settle();
    assert.deepEqual(said(), []);
    """)


def test_the_focus_is_left_where_the_operator_has_gone(page):
    page("""
    await open();
    picker().open = true;
    tick("f-listen-airtag");
    let started;
    app.slow.a = new Promise((done) => { started = done; });
    press("Start listening");
    await settle();
    const [search] = all(document.body, (el) => el.getAttribute("type") === "search");
    search.focus();
    started();
    await settle();
    assert.equal(document.activeElement, search);
    assert.ok(picker().open);
    """)


def test_each_biscuit_has_its_own_choice(page):
    page("""
    await open();
    picker().open = true;
    tick("f-listen-airtag");
    tick("f-listen-probes");
    choose(all(picker(), (el) => el.tagName === "SELECT")[0], "300");
    choose(biscuits(), "ha:b");
    await settle();
    assert.deepEqual(ticked(), []);
    assert.equal(all(picker(), (el) => el.tagName === "SELECT")[0].value, "60");
    tick("f-listen-networks");
    choose(biscuits(), "ha:a");
    await settle();
    assert.deepEqual(ticked(), ["probes", "airtag"]);
    assert.equal(all(picker(), (el) => el.tagName === "SELECT")[0].value, "300");
    choose(biscuits(), "ha:b");
    await settle();
    assert.deepEqual(ticked(), ["networks"]);
    """)


def test_what_is_running_is_ticked_but_not_while_something_is_being_chosen(page):
    page("""
    app.heard.a = heard({ scan_state: "sniffbt", rota: rota(["airtag"]) });
    await open();
    assert.deepEqual(ticked(), ["airtag"]);
    picker().open = true;
    tick("f-listen-probes");
    // Started from another window meanwhile.
    app.heard.a = heard({ scan_state: "scan_ap", rota: rota(["networks"]) });
    await later();
    assert.deepEqual(ticked(), ["probes", "airtag"]);
    // With nothing ticked, there is no choice to lose.
    press("Untick all");
    app.heard.a = heard({ scan_state: "sniffbt", rota: rota(["bluetooth"]) });
    await later();
    assert.deepEqual(ticked(), ["bluetooth"]);
    """)


def test_unticking_all_keeps_the_focus(page):
    page("""
    await open();
    picker().open = true;
    tick("f-listen-airtag");
    const none = press("Untick all");
    await settle();
    assert.deepEqual(ticked(), []);
    assert.equal(document.activeElement, none);
    assert.equal(none.disabled, false);
    assert.ok(announced().includes("Nothing is ticked yet."));
    assert.throws(() => press("Start listening"), /disabled/);
    """)


def test_an_older_integration_says_what_to_update(page):
    page("""
    app.homeassistant.devices[0] = biscuit("a", "Kitchen", { topics: ["networks"] });
    await open();
    picker().open = true;
    assert.throws(() => tick("f-listen-airtag"), /cannot tick/);
    tick("f-listen-networks");
    const [older] = all(picker(), (el) => el.classList.contains("notice"));
    assert.ok(visible(older));
    assert.match(older.textContent, /greyed out\\. Devices says what to do/);
    """)


def test_a_device_that_a_scan_looked_for_is_under_its_kind_and_the_detections(page):
    page("""
    const items = [
      item("t", { name: "Tag", found_by: "airtag" }), item("s", { name: "Speaker" }),
      item("c", { kind: "find", what: "flock", detail: "OUI", name: "Camera" }),
    ];
    app.heard.a = heard({ items, total: 3 });
    await open();
    press("Detections 2");
    assert.deepEqual(names().sort(), ["Camera", "Tag"]);
    press("Bluetooth 2");
    assert.deepEqual(names().sort(), ["Speaker", "Tag"]);
    press("All 3");
    assert.equal(names().length, 3);
    """)


def test_a_list_that_is_cut_short_says_what_is_left_out(page):
    page("""
    app.heard.a = heard({ items: [item("s")], total: 640, full: ["devices", "searched"] });
    const { textContent } = await open();
    const cut = "Showing 1 of 640: what was found, and the devices heard most recently.";
    assert.ok(textContent.includes(cut));
    assert.match(textContent, /no room for more devices, or devices that a search reported/);
    """)


def test_that_the_turns_ended_is_announced_once(page):
    """Its age changes every few seconds, and would be read out each time."""
    page("""
    app.heard.a = heard({ scan_state: "sniffbt", rota: rota(["probes", "airtag"]) });
    await open();
    assert.equal(line("live-ended").classList.contains("notice"), false);
    for (const age of [1, 30, 200, 260]) {
      const ended = { ended: "taken_over", ended_age: age };
      app.heard.a = heard({ rota: rota(["probes", "airtag"], ended) });
      await later();
    }
    const [over, since] = line("live-ended").children[0].children;
    assert.deepEqual(over.changes, [over.textContent]);
    assert.match(over.textContent, /^The scans no longer take turns\\./);
    assert.ok(announced().includes(over.textContent));
    assert.equal(since.textContent, "That was 4 min ago.");
    assert.ok(line("live-ended").classList.contains("notice"));
    """)


def test_a_scan_the_biscuit_refuses_is_named_until_it_runs(page):
    page("""
    const turns = rota(["probes", "airtag"], { refused: [{ turn: 1, why: "not_taken" }] });
    app.heard.a = heard({ scan_state: "sniff_probe", rota: turns });
    await open();
    const said = () => announced().filter((text) => text.startsWith("Not listened for:"));
    const why = "The Biscuit answered that it does not run it.";
    assert.deepEqual(said(), ["Not listened for: AirTags. " + why]);
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await later();
    assert.deepEqual(said(), []);
    """)


@pytest.mark.parametrize("already_open", [True, False])
@pytest.mark.parametrize("early", range(5))  # rounds since the Biscuits were last asked for
def test_turns_can_be_followed_and_stopped_while_home_assistant_is_starting(
    page, already_open, early
):
    page(
        f"const alreadyOpen = {json.dumps(already_open)}, early = {early};"
        + """
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    if (alreadyOpen) await open();
    const error = "integration_missing";
    const waiting = [{ device_id: "a", name: "Kitchen" }, { device_id: "b", name: "Shed" }];
    app.homeassistant = { enabled: true, reachable: false, error, devices: [] };
    app.homeassistant.taking_turns = waiting;
    app.heard.a = { status: 503, error, rota: rota(["probes", "airtag"], { waiting: error }) };
    if (!alreadyOpen) await open();
    await later(5); // so that it has asked for the Biscuits too
    assert.deepEqual(biscuits().children.map((each) => each.textContent), ["Kitchen", "Shed"]);
    const turns = () => line("live-turns").firstChild.textContent;
    assert.match(turns(), /^Taking turns\\. This scan could not be started: AirTags\\./);
    assert.deepEqual(pills(), ["not connected", "taking turns"]);
    assert.ok(announced().some((text) => /If Home Assistant is starting/.test(text)));
    await later(early);
    app.refusal = { status: 503, error, rota: null };
    app.heard.a = { status: 503, error, rota: null };
    app.homeassistant.taking_turns = waiting.slice(1);
    press("Stop");
    await settle();
    const stop = ["a", "command", { key: "stopscan", args: "", confirm: "" }];
    assert.deepEqual(sent, [stop]);
    assert.equal(turns(), "");
    // It did what matters, and the page does not only call it a failure. It may
    // be running still, so that is said, of this Biscuit, until something is done.
    for (let round = 0; round < 6; round += 1) {
      const said = announced().filter((text) => !/If Home Assistant is starting/.test(text));
      assert.equal(said.length, 1);
      assert.match(said[0], /^No more scans are started, but the Biscuit could not be told/);
      assert.equal(biscuits().value, "ha:a");
      const listed = biscuits().children.map((each) => each.textContent);
      assert.deepEqual(listed.sort(), ["Kitchen", "Shed"]);
      await later();
    }
    press("Stop");
    await settle();
    assert.deepEqual(sent, [stop, stop]);
    """
    )


@pytest.mark.parametrize("turning", [False, True])
@pytest.mark.parametrize("others", [0, 1])
def test_the_page_stays_with_a_biscuit_that_is_taken_over(page, others, turning):
    """The Cookie Jar takes them over from Biscuit Recon, each under a new id (ADR-0034)."""
    page(
        f"const [others, turning] = {json.dumps([others, turning])};"
        + """
    const kitchen = biscuit("a", "Kitchen", { address: "02:00:00:00:00:01" });
    const rest = [biscuit("b", "Shed", { address: "02:00:00:00:00:02" })].slice(1 - others);
    const chosen = turning ? rota(["probes", "airtag"]) : null;
    app.homeassistant.devices = [kitchen, ...rest];
    app.heard.a = heard({ rota: chosen, scan_state: "sniff_probe" });
    await open();
    // It could not be stopped just before that.
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    press("Stop");
    await settle();
    app.refusal = null;
    // While it changes sides, neither integration has it.
    app.homeassistant.devices = rest;
    app.heard.a = { status: 404, error: "ha_device_not_found", rota: null };
    await later(5);
    app.homeassistant.devices = [...rest, { ...kitchen, device_id: "c" }];
    const ended = turning ? { ...chosen, ended: "restarted", ended_age: 1 } : null;
    app.heard.c = heard({ rota: ended, items: [item("x", { name: "Tag" })], total: 1 });
    await later(5);
    assert.equal(biscuits().value, "ha:c");
    assert.equal(biscuits().children.length, 1 + others);
    assert.equal(history.url, "#/control/live?device=ha%3Ac");
    assert.deepEqual(pills(), ["connected", "idle"]);
    assert.deepEqual(names(), ["Tag"]);
    const said = announced();
    assert.ok(!said.some((text) => text.includes("not available at the moment")));
    // Nobody stopped it since. That is said of the Biscuit that is shown.
    assert.ok(said.some((text) => text.startsWith("The Biscuit could not be told to stop.")));
    assert.equal(said.some((text) => text.startsWith("The scans no longer take turns.")), turning);
    sent.length = 0;
    press("Stop");
    await settle();
    assert.deepEqual(sent.map(([id]) => id), ["c"]);
    """
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [("02:00:00:00:00:01", "02:00:00:00:00:02"), ("", ""), ("", None)],
)
def test_another_biscuit_is_not_taken_for_the_one_that_is_gone(page, before, after):
    """Nor one without an address that is known. The last is on the app's own Bluetooth."""
    page(
        f"const [before, after] = {json.dumps([before, after])};"
        + """
    app.homeassistant.devices = [biscuit("a", "Kitchen", { address: before })];
    app.heard.local = heard();
    await open();
    app.homeassistant.devices = [biscuit("b", "Shed", { address: after })];
    if (after === null) {
      app.homeassistant.devices = [];
      Object.assign(app.local, { connected: "Shed", topics: ["networks"] });
    }
    await later(5);
    assert.equal(biscuits().value, after === null ? "local" : "ha:b");
    const words = "The Biscuit shown here before is not available at the moment. This is Shed.";
    assert.ok(announced().includes(words));
    """
    )


@pytest.mark.parametrize("others", [0, 1])
def test_a_page_opened_while_a_biscuit_changes_sides_stays_with_it(page, others):
    """Neither integration has it then. The app does, for as long as its scans take turns."""
    page(
        f"const others = {others};"
        + """
    const address = "02:00:00:00:00:01";
    const rest = [biscuit("b", "Shed", { address: "02:00:00:00:00:02" })].slice(1 - others);
    app.homeassistant.devices = rest;
    app.homeassistant.taking_turns = [{ device_id: "a", name: "Kitchen", address }];
    app.heard.a = { status: 404, error: "ha_device_not_found", rota: rota(["probes", "airtag"]) };
    await open();
    assert.equal(biscuits().value, "ha:a");
    app.homeassistant.devices = [...rest, biscuit("c", "Kitchen", { address })];
    app.homeassistant.taking_turns = [];
    app.heard.c = heard();
    await later(5);
    assert.equal(biscuits().value, "ha:c");
    assert.ok(!announced().some((text) => text.includes("not available at the moment")));
    """
    )


def test_what_is_ticked_stays_ticked_for_a_biscuit_that_is_taken_over(page):
    page("""
    const kitchen = biscuit("a", "Kitchen", { address: "02:00:00:00:00:01" });
    app.homeassistant.devices = [kitchen];
    await open();
    picker().open = true;
    tick("f-listen-probes");
    tick("f-listen-airtag");
    await settle();
    app.homeassistant.devices = [{ ...kitchen, device_id: "c" }];
    app.heard.c = heard();
    await later(5);
    assert.equal(biscuits().value, "ha:c");
    assert.deepEqual(ticked(), ["probes", "airtag"]);
    press("Start listening");
    await settle();
    assert.deepEqual(sent, [["c", "scan", { listen: ["probes", "airtag"], seconds: 60 }]]);
    """)


def test_the_page_does_not_turn_away_from_one_it_could_not_stop_under_its_old_id(page):
    """It was taken over since, and Home Assistant sets it up again just then."""
    page("""
    const kitchen = biscuit("a", "Kitchen", { address: "02:00:00:00:00:01" });
    app.homeassistant.devices = [biscuit("b", "Shed"), kitchen];
    await open();
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    press("Stop");
    await settle();
    app.homeassistant.devices = [biscuit("b", "Shed"), { ...kitchen, device_id: "c" }];
    app.heard.c = heard();
    await later(5);
    app.homeassistant.devices = [biscuit("b", "Shed")];
    await later(5);
    assert.equal(biscuits().value, "ha:c");
    const said = announced();
    assert.ok(said.some((text) => text.startsWith("The Biscuit could not be told to stop.")));
    """)


def test_a_biscuit_that_was_there_is_kept_while_home_assistant_is_starting(page):
    """What was heard stays in view, and its connection is not said to be there."""
    page("""
    await open();
    const error = "integration_missing";
    app.homeassistant = { enabled: true, reachable: false, error, devices: [], taking_turns: [] };
    app.heard.a = { status: 503, error, rota: null };
    await later(5);
    assert.deepEqual(biscuits().children.map((each) => each.textContent), ["Kitchen", "Shed"]);
    assert.equal(biscuits().value, "ha:a");
    assert.equal(pills()[0], "not connected");
    """)


def test_the_page_stays_with_a_biscuit_that_it_could_not_stop(page):
    """Home Assistant answers and has the other one only: this one is being loaded anew."""
    page("""
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await open();
    app.homeassistant.devices.shift();
    app.homeassistant.taking_turns = [{ device_id: "a", name: "Kitchen" }];
    await later(5);
    const error = "ha_device_not_found";
    app.refusal = { status: 404, error, rota: null };
    app.heard.a = { status: 404, error, rota: null };
    app.homeassistant.taking_turns = [];
    const said = () => announced().filter((text) => text.includes("could not be told to stop"));
    const why = " Home Assistant no longer has that Biscuit.";
    const over = "No more scans are started, but the Biscuit could not be told to stop"
      + " the one it runs.";
    for (const words of [over + why, "The Biscuit could not be told to stop." + why]) {
      press("Stop");
      await settle();
      await later(11);
      assert.deepEqual(said(), [words]);
      assert.equal(biscuits().value, "ha:a");
      assert.deepEqual(pills(), ["not connected"]);
    }
    assert.deepEqual(sent.map(([id]) => id), ["a", "a"]);
    // Until the operator goes on to something else.
    choose(biscuits(), "ha:b");
    await later(5);
    assert.deepEqual(biscuits().children.map((each) => each.textContent), ["Shed"]);
    assert.deepEqual(said(), []);
    """)


def test_nobody_is_said_to_listen_for_a_biscuit_that_is_gone(page):
    page("""
    const empty = () => all(document.body, (el) => el.classList.contains("placeholder"))
      .filter(visible).map((el) => el.textContent);
    app.heard.a = heard({ scan_state: "scan_all", items: [item("x")], total: 1 });
    await open();
    const error = "ha_device_not_found";
    app.homeassistant.devices.shift();
    app.refusal = app.heard.a = { status: 404, error, rota: null };
    press("Stop");
    await settle();
    await later(905);
    assert.equal(biscuits().value, "ha:a");
    assert.deepEqual(empty(), ["Nothing heard yet. Start a scan above."]);
    """)


def test_a_biscuit_that_is_gone_after_a_failed_stop_is_not_said_to_be_connected(page):
    page("""
    app.heard.a = heard({ scan_state: "scan_all" });
    await open();
    app.refusal = { status: 504, error: "biscuit_unreachable", rota: null };
    press("Stop");
    app.homeassistant.devices.shift();
    await later(5);
    assert.equal(biscuits().value, "ha:a");
    assert.equal(pills()[0], "not connected");
    assert.equal(announced().length, 1);
    """)


def test_what_is_said_of_a_biscuit_goes_with_it_when_the_page_changes_by_itself(page):
    page("""
    await open();
    const [kitchen] = app.homeassistant.devices;
    let answers;
    app.slow.a = new Promise((done) => { answers = done; });
    app.refusal = { status: 504, error: "biscuit_unreachable", rota: null };
    press("Stop");
    app.homeassistant.devices.shift();
    await later(5);
    assert.equal(biscuits().value, "ha:b");
    answers();
    await later(5);
    const said = (words) => announced().filter((text) => text.startsWith(words)).length;
    assert.equal(said("Kitchen: The Biscuit could not be told to stop. Home Assistant"), 1);
    app.homeassistant.devices.unshift(kitchen);
    await later(5);
    assert.equal(biscuits().value, "ha:a");
    assert.equal(said("The Biscuit could not be told to stop. Home Assistant"), 1);
    """)


@pytest.mark.parametrize(
    ("first", "second"),
    [("Stop", "Scan Wi-Fi"), ("Scan Wi-Fi", "Stop"), ("Scan both", "Scan Wi-Fi")],
)
def test_only_what_was_asked_last_is_said_to_have_failed(page, first, second):
    """The app does one after the other. The first takes ten seconds to fail."""
    page(
        f"const [first, second] = {json.dumps([first, second])};"
        + """
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await open();
    const answered = [];
    for (const text of [first, second]) {
      app.slow.a = new Promise((done) => { answered.push(done); });
      press(text);
      await settle();
    }
    const buttons = (text) =>
      all(document.body, (el) => el.tagName === "BUTTON" && el.textContent === text);
    const busy = (text) => buttons(text)[0].getAttribute("aria-disabled") === "true";
    // Whatever is asked for after a Stop can be stopped, though that one has no answer yet.
    assert.deepEqual([busy(first), busy(second)], [first !== "Stop", true]);
    app.refusal = { status: 504, error: "biscuit_unreachable", rota: null };
    answered[0]();
    await settle();
    // The other one is still on its way, and is not to be pressed again.
    assert.deepEqual([busy(first), busy(second)], [false, true]);
    press(second);
    assert.equal(sent.length, 2);
    app.refusal = null;
    answered[1]();
    await later(3);
    assert.deepEqual(announced(), []);
    assert.deepEqual([busy(first), busy(second)], [false, false]);
    """
    )


def test_nothing_waits_for_the_rest_when_a_command_has_failed(page):
    """Home Assistant hangs, so every question to it takes ten seconds."""
    page("""
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await open();
    app.heard.a = new Promise(() => {});
    app.refusal = { status: 503, error: "ha_unavailable", rota: null };
    press("Stop");
    await settle();
    assert.equal(line("live-turns").firstChild.textContent, "");
    assert.ok(announced().some((text) => text.startsWith("No more scans are started, but")));

    // The same for the other two that start something.
    app.heard.b = heard({ rota: rota(["probes", "airtag"], { ended: "restarted", ended_age: 5 }) });
    choose(biscuits(), "ha:b");
    await settle();
    app.refusal = { status: 503, error: "ha_unavailable", rota: app.heard.b.rota };
    app.heard.b = new Promise(() => {});
    picker().open = true;
    tick("f-listen-airtag");
    await settle();
    for (const text of ["Listen again", "Listen again", "Start listening", "Start listening"]) {
      const before = sent.length;
      press(text);
      await settle();
      assert.equal(sent.length, before + 1);
    }
    """)


def test_what_was_asked_before_a_command_is_not_shown_after_it(page):
    page("""
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await open();
    const old = app.heard.a;
    let arrives;
    app.heard.a = new Promise((done) => { arrives = () => done(old); });
    await later();
    app.heard.a = heard();
    press("Stop");
    await settle();
    arrives();
    await settle();
    assert.deepEqual(pills(), ["connected", "idle"]);
    """)


def test_the_list_grows_old_while_home_assistant_does_not_answer(page):
    page("""
    const items = [
      item("x", { name: "Old", last_age: 1700 }), item("y", { name: "New", last_age: 0 }),
    ];
    app.heard.a = heard({ items, total: 5, scan_state: "scan_all", rota: rota(["networks"]) });
    await open();
    assert.equal(line("live-turns").firstChild.textContent, "Listening for: Networks.");
    app.homeassistant = { enabled: true, reachable: false, error: "ha_unavailable", devices: [] };
    app.heard.a = { status: 503, error: "ha_unavailable", rota: rota(["networks"]) };
    await later(30);
    const ages = () => all(document.body, (el) => el.classList.contains("live-heard"))
      .map((el) => el.firstChild.textContent);
    assert.deepEqual([names(), ages()], [["Old", "New"], ["29 min ago", "60 s ago"]]);
    await later(30);
    assert.deepEqual([names(), ages()], [["New"], ["2 min ago"]]);
    assert.ok(all(document.body, (el) => el.textContent.startsWith("Showing 1 of 4:")).length);
    """)


@pytest.mark.parametrize("silent", [0, 700])
def test_home_assistant_is_not_taken_to_be_starting_for_ever(page, silent):
    """The integration is gone. What to do is said once a start would have been over."""
    page(
        f"const silent = {silent};"
        + """
    const items = [item("x")];
    app.heard.a = heard({ items, total: 1, scan_state: "scan_all", rota: rota(["networks"]) });
    await open();
    const failing = async (error) => {
      app.homeassistant = { enabled: true, reachable: false, error, devices: [] };
      app.heard.a = app.heard.b = { status: 503, error, rota: null };
      await later(5);
    };
    // However long it was away before it began to start.
    await failing("ha_unavailable");
    await later(silent);
    await failing("integration_missing");
    const passes = () => announced()
      .some((text) => text.includes("If Home Assistant is starting, this passes by itself."));
    assert.ok(passes());
    // Nobody knows what it does, without a link.
    assert.deepEqual(pills(), ["not connected"]);
    assert.equal(line("live-turns").firstChild.textContent, "");
    // The other one was there a moment ago as well.
    choose(biscuits(), "ha:b");
    await later();
    assert.ok(passes());
    await later(310);
    assert.ok(!passes());
    assert.ok(document.body.textContent.includes("No Biscuit to listen to"));
    assert.ok(document.body.textContent.includes("Devices says what to do"));
    """
    )


def test_turns_that_go_on_after_a_failed_stop_are_not_said_to_be_over(page):
    page("""
    const going = rota(["probes", "airtag"]);
    app.heard.a = heard({ scan_state: "sniff_probe", rota: going });
    await open();
    const refused = { status: 422, error: "command_refused", reason: "x", rota: going };
    for (const refusal of [refused, { status: 403, error: "forbidden" }]) {
      app.refusal = refusal;
      press("Stop");
      await settle();
      assert.ok(announced().length > 0);
      assert.ok(!announced().some((text) => text.includes("No more scans are started")));
    }
    """)


def test_a_stop_for_one_biscuit_does_not_wait_for_another(page):
    """Home Assistant may look for one that is far away for ten seconds."""
    page("""
    await open();
    let answers;
    app.slow.a = new Promise((done) => { answers = done; });
    press("Stop");
    press("Stop"); // one at a time for the same Biscuit
    await settle();
    choose(biscuits(), "ha:b");
    await settle();
    press("Stop");
    await settle();
    assert.deepEqual(sent.map(([id]) => id), ["a", "b"]);
    // That the first one failed is said under its name.
    assert.ok(!announced().some((text) => text.startsWith("Kitchen: ")));
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    answers();
    await settle();
    const failed = announced().filter((text) => text.startsWith("Kitchen: "));
    assert.equal(failed.length, 1);
    assert.match(failed[0], /could not reach that Biscuit/);
    """)


def test_what_is_asked_for_after_a_stop_can_be_stopped(page):
    """Home Assistant may take half a minute to answer the first Stop."""
    page("""
    await open();
    app.slow.a = new Promise(() => {});
    press("Stop");
    press("Scan Wi-Fi");
    press("Stop");
    await settle();
    const asked = sent.map(([, what, body]) => body.key || what);
    assert.deepEqual(asked, ["stopscan", "scan", "stopscan"]);
    """)


def test_an_answer_for_the_biscuit_before_does_not_free_a_button_that_is_waiting(page):
    page("""
    await open();
    const answers = {};
    for (const id of ["a", "b"]) app.slow[id] = new Promise((done) => { answers[id] = done; });
    press("Stop");
    choose(biscuits(), "ha:b");
    await settle();
    press("Stop");
    answers.a();
    await settle();
    press("Stop");
    await settle();
    assert.deepEqual(sent.map(([id]) => id), ["a", "b"]);
    answers.b();
    await settle();
    press("Stop");
    await settle();
    assert.deepEqual(sent.map(([id]) => id), ["a", "b", "b"]);
    """)


def test_making_a_choice_for_a_biscuit_is_choosing_it(page):
    """The one before was only gone for a moment. The choice must not move to it."""
    page("""
    app.heard.a = heard({ scan_state: "sniffbt_all", rota: rota(["bluetooth"]) });
    await open();
    assert.deepEqual(ticked(), ["bluetooth"]);
    const both = app.homeassistant;
    app.homeassistant = { ...both, devices: both.devices.slice(1) };
    await later(5);
    assert.ok(announced().some((text) => text.endsWith("at the moment. This is Shed.")));
    picker().open = true;
    tick("f-listen-airtag");
    app.homeassistant = both;
    await later(5);
    assert.deepEqual(ticked(), ["airtag"]);
    press("Start listening");
    await settle();
    assert.deepEqual(sent.map(([id, , body]) => [id, body.listen]), [["b", ["airtag"]]]);
    """)


def test_scans_that_ended_can_be_started_again(page):
    page("""
    const over = { ended: "restarted", ended_age: 5, seconds: 120 };
    app.heard.a = heard({ rota: rota(["probes", "airtag"], over) });
    await open();
    const [again] = all(line("live-ended"), (el) => el.tagName === "BUTTON");
    assert.ok(visible(again));
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    press("Listen again");
    await settle();
    assert.deepEqual(sent, [["a", "scan", { listen: ["probes", "airtag"], seconds: 120 }]]);
    assert.ok(!visible(again));
    assert.equal(document.activeElement.textContent, "Choose what to listen for");
    """)


def test_listening_again_can_be_tried_again(page):
    page("""
    const over = { ended: "restarted", ended_age: 5 };
    app.heard.a = heard({ rota: rota(["probes", "airtag"], over) });
    await open();
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    for (let i = 0; i < 2; i += 1) {
      press("Listen again");
      await settle();
      assert.equal(document.activeElement.textContent, "Listen again");
      assert.ok(announced().some((text) => /could not reach that Biscuit/.test(text)));
    }
    const again = ["probes", "airtag"];
    assert.deepEqual(sent.map(([, , body]) => body.listen), [again, again]);
    """)


def test_listening_again_is_not_offered_for_what_the_integration_cannot_do(page):
    """It was put back to an older version, and its answers say nothing of those."""
    page("""
    const over = { ended: "restarted", ended_age: 5 };
    app.heard.a = heard({ rota: rota(["probes", "airtag"], over) });
    app.homeassistant.devices[0].topics = ["networks", "airtag"];
    await open();
    assert.ok(announced().some((text) => text.startsWith("The scans no longer take turns.")));
    assert.throws(() => press("Listen again"), /no button/);
    app.homeassistant.devices[0].topics = ["airtag", "probes"];
    await later(5);
    press("Listen again");
    """)


def test_why_a_stop_failed_is_said_at_once_and_of_its_biscuit(page):
    """What the page asks for itself afterwards can take long, when Home Assistant is slow."""
    page("""
    await open();
    const quick = app.heard.a;
    let arrives;
    app.heard.a = new Promise((done) => { arrives = () => done(quick); });
    app.refusal = { status: 504, error: "biscuit_unreachable", rota: null };
    press("Stop");
    await settle();
    const failed = () => announced().filter((text) => /could not reach that Biscuit/.test(text));
    assert.equal(failed().length, 1);
    // It can be tried again meanwhile, and is not said over what was done since.
    press("Stop");
    await settle();
    assert.equal(sent.length, 2);
    app.refusal = null;
    press("Scan Wi-Fi");
    await settle();
    assert.equal(sent.length, 3);
    assert.deepEqual(failed(), []);
    arrives();
    await settle();
    assert.deepEqual(failed(), []);
    // Nor of another Biscuit.
    app.refusal = { status: 504, error: "biscuit_unreachable", rota: null };
    app.heard.a = new Promise((done) => { arrives = () => done(quick); });
    press("Stop");
    await settle();
    assert.equal(failed().length, 1);
    choose(biscuits(), "ha:b");
    arrives();
    await settle();
    assert.deepEqual(failed(), []);
    """)


def test_that_a_stop_ended_the_turns_is_said_of_its_biscuit(page):
    page("""
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await open();
    let answers;
    app.slow.a = new Promise((done) => { answers = done; });
    app.refusal = { status: 504, error: "biscuit_unreachable", rota: null };
    press("Stop");
    await settle();
    choose(biscuits(), "ha:b");
    await settle();
    answers();
    await settle();
    const [said] = announced().filter((text) => text.startsWith("Kitchen: "));
    assert.match(said, /^Kitchen: No more scans are started, but .* could not reach that Biscuit/);
    """)


def test_a_stop_without_an_answer_is_not_said_to_have_failed(page):
    page("""
    app.heard.a = heard({ scan_state: "sniff_probe", rota: rota(["probes", "airtag"]) });
    await open();
    app.refusal = { status: 504, error: "outcome_unknown", rota: null };
    press("Stop");
    await settle();
    const [said] = announced().filter((text) => /did not say in time/.test(text));
    assert.match(said, /^No more scans are started. Home Assistant did not say in time/);
    assert.match(said, /may still carry it out/);
    """)


@pytest.mark.parametrize(
    ("link", "shown"),
    [
        ({"connected": True, "available": True}, "connected"),
        # An integration from before said that of one that had been silent for a while.
        ({"connected": True, "available": False}, "connected"),
        ({"connected": False, "available": True, "released_for": 0}, "connection lost"),
        ({"connected": False, "available": False}, "not connected"),
        ({"connected": False, "available": False, "pending": True, "released_for": 541}, "pending"),
        ({"connected": False, "available": False, "pending": True, "released_for": 0}, "pending"),
    ],
)
def test_the_state_of_the_link_in_words(page, link, shown):
    page(f"""
    app.homeassistant.devices[0] = biscuit("a", "Kitchen", {json.dumps(link)});
    await open();
    assert.equal(pills()[0], {json.dumps(shown)});
    """)


def test_that_a_list_was_not_cleared_is_said_whatever_is_shown(page):
    """Somebody who believes it was may leave other people's data on the page."""
    page("""
    await open();
    app.refusal = { status: 503, error: "ha_unavailable" };
    press("Clear list");
    await settle();
    assert.ok(announced().some((text) => text.startsWith("Home Assistant is not answering")));
    let answers;
    app.slow.a = new Promise((done) => { answers = done; });
    press("Clear list");
    await settle();
    choose(biscuits(), "ha:b");
    await settle();
    answers();
    await settle();
    const why = "Kitchen: Home Assistant is not answering";
    assert.ok(announced().some((text) => text.startsWith(why)));
    """)


def test_why_a_scan_did_not_start_is_said_when_the_picker_was_folded_meanwhile(page):
    page("""
    await open();
    picker().open = true;
    tick("f-listen-airtag");
    let answers;
    app.slow.a = new Promise((done) => { answers = done; });
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    press("Start listening");
    await settle();
    picker().open = false;
    answers();
    await settle();
    assert.equal(announced().filter((text) => /could not reach that Biscuit/.test(text)).length, 1);
    """)


def test_one_scan_is_not_said_to_run_after_a_new_connection(page):
    """The Biscuit was off and on: nobody has told it anything since."""
    page("""
    app.heard.a = heard({ scan_state: "scan_ap", rota: rota(["networks"]) });
    await open();
    const text = () => line("live-turns").textContent;
    assert.equal(text(), "Listening for: Networks.");
    app.heard.a = heard({ scan_known: false, rota: rota(["networks"]) });
    await later();
    assert.equal(text(), "");
    """)


def test_what_a_biscuit_said_when_it_refused_a_scan_stays_while_others_run(page):
    """The app takes it back with every command, and a screen reader would read it each round."""
    page("""
    const refused = { refused: [{ turn: 1, why: "not_taken" }] };
    const scans = ["probes", "airtag"];
    const turns = (more) => heard({ scan_state: "sniff_probe", rota: rota(scans, more) });
    app.heard.a = { ...turns(refused), problem: "wifi_busy" };
    await open();
    const said = "The Biscuit reported an error: wifi_busy";
    const [notice] = all(document.body, (el) => el.changes.includes(said));
    for (const problem of ["", "", "wifi_busy", ""]) {
      app.heard.a = { ...turns(refused), problem };
      await later();
    }
    assert.deepEqual(notice.changes, [said]);
    app.heard.a = turns();
    await later();
    assert.equal(notice.textContent, "");
    """)


@pytest.mark.parametrize(
    "why",
    [
        "integration_missing",
        "integration_outdated",
        "app_outdated",
        "ha_unavailable",
        "ha_unauthorized",
        "ha_device_not_found",
    ],
)
def test_what_ended_the_turns_is_past_when_the_biscuit_is_there_again(page, why):
    """Nobody is sent to Devices for something that has been put right."""
    page(
        f"const ended = {json.dumps(why)};"
        + """
    app.heard.a = heard({ rota: rota(["probes", "airtag"], { ended, ended_age: 4000 }) });
    await open();
    const [over] = line("live-ended").children[0].children;
    assert.equal(over.textContent, "The scans no longer take turns."
      + " The app could not use the Biscuit through Home Assistant for a while.");
    """
    )


@pytest.mark.parametrize(
    ("why", "words"),
    [
        ("ha_unavailable", "Home Assistant is not answering."),
        ("ha_unauthorized", "Home Assistant refused this app's access."),
    ],
)
def test_what_ended_the_turns_is_not_past_while_it_goes_on(page, why, words):
    page(
        f"const [ended, words] = {json.dumps([why, words])};"
        + """
    const turns = rota(["probes", "airtag"]);
    app.heard.a = heard({ rota: turns });
    await open();
    app.heard.a = { status: 503, error: ended, rota: { ...turns, ended, ended_age: 1 } };
    await later();
    const [over] = line("live-ended").children[0].children;
    assert.ok(over.textContent.startsWith("The scans no longer take turns. " + words));
    app.heard.a = heard({ rota: app.heard.a.rota });
    await later();
    assert.ok(over.textContent.endsWith(" for a while."));
    """
    )


def test_why_the_turns_ended_is_not_said_twice(page):
    page("""
    app.homeassistant = { enabled: false };
    app.local = { transport: "ble", connected: "", heard_from: "02:00:00:00:00:01" };
    app.local.link = { state: "reconnecting" };
    const over = rota(["probes", "airtag"], { ended: "link_lost", ended_age: 4000 });
    app.heard.local = heard({ connected: false, problem: "link_lost", rota: over });
    await open("local");
    const said = announced().filter((text) => /connection to the Biscuit was lost/.test(text));
    assert.equal(said.length, 1);
    assert.ok(said[0].startsWith("The scans no longer take turns."));
    // It cannot be started again without a connection.
    assert.throws(() => press("Listen again"), /no button/);
    """)


def test_nothing_is_said_of_a_scan_that_is_not_known(page):
    page("""
    app.heard.a = heard({ scan_known: false });
    await open();
    assert.deepEqual(pills(), ["connected"]);
    app.heard.a = heard();
    await later();
    assert.deepEqual(pills(), ["connected", "idle"]);
    """)


def test_what_a_biscuit_reports_is_announced_without_its_code(page):
    page("""
    app.heard.a = heard({ problem: "wifi_busy" });
    await open();
    assert.ok(announced().includes("The Biscuit reported an error: wifi_busy"));
    app.heard.a = heard({ problem: "biscuit_error" });
    await later();
    assert.ok(announced().includes("The Biscuit reported an error and did not say which."));
    """)


def test_the_answer_for_one_biscuit_is_not_shown_under_another(page):
    page("""
    const kitchen = heard({ items: [item("k", { name: "Kitchen speaker" })], total: 1 });
    app.heard.a = kitchen;
    app.heard.b = heard({ items: [item("s", { name: "Shed sensor" })], total: 1 });
    await open();
    assert.deepEqual(names(), ["Kitchen speaker"]);
    // The next answer is still on its way when the other one is chosen.
    let arrives;
    app.heard.a = new Promise((done) => { arrives = () => done(kitchen); });
    await later();
    choose(biscuits(), "ha:b");
    assert.deepEqual(names(), []);
    await settle();
    arrives();
    await settle();
    assert.deepEqual(names(), ["Shed sensor"]);
    assert.equal(history.url, "#/control/live?device=ha%3Ab");
    """)


@pytest.mark.parametrize(
    ("error", "why", "setup", "says"),
    [
        (
            "app_outdated",
            "This app is too old for The Cookie Jar's integration",
            {"step": "differs", "fits": "behind", "loaded": "9.0.0", "installer": "elsewhere"},
            "does not work with an app this old",
        ),
        (
            "integration_outdated",
            "Home Assistant's side is older than this app and cannot do this. Devices says",
            {"step": "restart", "fits": "older", "loaded": "0.9.0", "installer": "updated"},
            "is loaded when Home Assistant restarts",
        ),
    ],
)
def test_a_list_goes_when_the_integration_and_the_app_come_apart(page, error, why, setup, says):
    """Home Assistant is back with an integration that this app cannot use (ADR-0034)."""
    remote = {"enabled": True, "reachable": False, "error": error, "devices": [], "setup": setup}
    page(
        f"const [error, why, says, apart] = {json.dumps([error, why, says, remote])};"
        + """
    app.heard.a = heard({ items: [item("x", { name: "Tag" })], total: 1, scan_state: "scan_all" });
    await open();
    const [before, list] = [app.homeassistant, app.heard.a];
    const shown = () => all(document.body, (el) => !el.children.length && visible(el))
      .map((el) => el.textContent).join(" ");
    assert.ok(!shown().includes(says));
    app.homeassistant = apart;
    app.heard.a = app.heard.b = { status: 503, error, rota: null };
    await later();
    assert.ok(shown().includes(why));
    assert.match(shown(), /What is shown may be out of date/);
    // Whether there is a Biscuit to listen to at all is asked next, and not later.
    await later();
    assert.doesNotMatch(shown(), /Tag|scanning Wi-Fi|out of date|undefined|null/);
    assert.match(shown(), /No Biscuit to listen to/);
    assert.ok(shown().includes(says));
    // It carries on by itself with one it can use again.
    app.homeassistant = before;
    app.heard.a = list;
    await later();
    assert.match(shown(), /Tag/);
    assert.ok(!shown().includes(says));
    """
    )


def test_a_list_is_kept_and_called_old_while_home_assistant_is_away(page):
    page("""
    app.heard.a = heard({ items: [item("x", { name: "Tag" })], total: 1 });
    await open();
    app.homeassistant = { enabled: true, reachable: false, error: "ha_unavailable", devices: [] };
    app.heard.a = { status: 503, error: "ha_unavailable", rota: null };
    for (let round = 0; round < 6; round += 1) {
      await later();
      assert.deepEqual(names(), ["Tag"]);
      assert.ok(announced().some((text) => /not answering. What is shown may be out/.test(text)));
    }
    """)


@pytest.mark.parametrize("scans", [False, True])
def test_a_biscuit_whose_integration_keeps_no_list_stays(page, scans):
    """Biscuit Recon has the Biscuit, and an early one has not the list."""
    page(
        f"const running = {json.dumps(scans)} ? rota(['networks']) : null;"
        + """
    app.heard.a = { status: 503, error: "integration_outdated", rota: running };
    await open();
    for (let round = 0; round < 6; round += 1) {
      assert.ok(announced().some((text) => text.includes("Home Assistant's side is older")));
      // Of what is shown, there is only what was chosen.
      assert.equal(announced().some((text) => text.includes("out of date")), Boolean(running));
      assert.equal(biscuits().value, "ha:a");
      await later();
    }
    // Nor are the Biscuits asked for more often than otherwise.
    app.listed = 0;
    await later(10);
    assert.equal(app.listed, 2);
    """
    )
