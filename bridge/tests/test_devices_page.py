"""How the Devices page sends a command, run as shipped in Node.

The whole interface is started, as a browser starts it (``tests/page``).
Subjects: that one press sends a scan and a stop; that nothing which changes a
Biscuit for good, and no attack, is sent before its question has been answered
with a second press; that the question names the command and the Biscuit, and is
not spent on another choice; and that the page says what came of it.

The server refuses such a command without its confirmation too
(``test_webui_control.py``). It cannot know whether anybody was asked.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app
from biscuit_bridge.catalogue import CATALOGUE, MANAGING

_STATIC = Path(webui_app.__file__).parent / "static"
_PAGE = Path(__file__).parent / "page"
_NODE = shutil.which("node")
_IMPORTS = """
import {
  all, app, assert, biscuit, button, card, choose, click, later, open, order, picker, question,
  said, sent, settle,
} from "./devices.mjs";
"""
# Class ``managing``, and nothing is changed for good: these end something, or read.
_CHANGES_NOTHING = {"portal_stop", "karma_stop", "portal_list"}


@pytest.fixture
def page(tmp_path):
    """Runs a script against the interface."""
    if _NODE is None:
        # As in test_webui_confirm_button.py: GitHub's runners have Node, and
        # there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for path in [*_STATIC.glob("*.js"), *_PAGE.glob("*.mjs")]:
        shutil.copyfile(path, tmp_path / path.name)
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")

    def run(script: str) -> None:
        test = tmp_path / "test.js"
        test.write_text(_IMPORTS + script, encoding="utf-8")
        done = subprocess.run(
            [_NODE, str(test)], capture_output=True, text=True, timeout=60, check=False
        )
        assert done.returncode == 0, done.stderr

    return run


def test_every_command_that_manages_a_biscuit_says_whether_it_asks_first():
    """A new one belongs to one side or the other, and not to neither by accident."""
    managing = {spec.key for spec in CATALOGUE if spec.kind is MANAGING}
    asks = {spec.key for spec in CATALOGUE if spec.permanent}
    assert asks == managing - _CHANGES_NOTHING
    assert managing >= _CHANGES_NOTHING


def test_a_scan_and_a_stop_take_one_press(page):
    page("""
    await open();
    click(button("Kitchen", "stopscan"));
    await settle();
    choose(picker("Shed"), "scan_ap");
    click(button("Shed", "run"));
    await settle();
    assert.deepEqual(sent, [
      order(1, "stopscan", "", ""),
      order(2, "scan_ap", "", ""),
    ]);
    """)


def test_what_cannot_be_undone_takes_two_and_the_question_names_the_biscuit(page):
    page("""
    await open();
    choose(picker("Shed"), "fw_updateall");
    const about = /Other firmware is installed\\. This cannot be undone/;
    assert.ok(said("Shed").some((text) => about.test(text)));
    const run = button("Shed", "run");
    click(run);
    await settle();
    assert.deepEqual(sent, [], "sent on one press");
    assert.equal(run.textContent, "Confirm for Shed: Update firmware");
    assert.match(question.textContent, /^Confirm for Shed: Update firmware\\./);
    // As long as it takes, whatever is refreshed meanwhile.
    for (let i = 0; i < 20; i += 1) await later();
    assert.equal(button("Shed", "run"), run);
    click(run);
    await settle();
    assert.deepEqual(sent, [order(2, "fw_updateall", "", "fw_updateall")]);
    assert.ok(said("Shed").includes("Sent to Shed: Update firmware."));
    assert.equal(run.textContent, "Run");
    """)


def test_a_question_is_not_spent_on_another_choice(page):
    page("""
    await open();
    const run = button("Kitchen", "run");
    choose(picker("Kitchen"), "fw_updateall");
    click(run);
    choose(picker("Kitchen"), "portal_delete");
    assert.equal(run.textContent, "Run");
    const file = picker("Kitchen", "Command arguments");
    file.focus();
    file.value = "file=a.html";
    file.fire("input");
    click(run);
    assert.equal(run.textContent, "Confirm for Kitchen: Delete portal (file=a.html)");
    // Another file: another question.
    file.value = "file=b.html";
    file.fire("input");
    assert.equal(run.textContent, "Run");
    click(run);
    app.refusal = { status: 504, error: "biscuit_unreachable" };
    click(run);
    await settle();
    assert.deepEqual(sent, [
      order(1, "portal_delete", "file=b.html", "portal_delete"),
    ]);
    assert.ok(said("Kitchen").some((text) => /could not reach that Biscuit/.test(text)));
    assert.ok(!said("Kitchen").some((text) => /^Sent/.test(text)));
    """)


def test_an_attack_is_offered_where_its_switch_is_on_and_takes_two_presses(page):
    page("""
    app.homeassistant.devices[1] = biscuit("2", "Shed", { attacks_enabled: true });
    await open();
    const fires = (el) => (el.dataset.focusKey || "").endsWith(":attack");
    assert.deepEqual(all(card("Kitchen"), fires), []);
    const fire = button("Shed", "attack");
    click(fire);
    await settle();
    assert.deepEqual(sent, []);
    assert.equal(fire.textContent, "Confirm for Shed: Rickroll");
    fire.fire("click", { detail: 2 });
    await settle();
    assert.deepEqual(sent, [], "a double click started it");
    click(fire);
    await settle();
    assert.deepEqual(sent, [order(2, "atk_rickroll", "", "atk_rickroll")]);
    """)


def test_the_apps_own_biscuit_is_named_too(page):
    page("""
    const address = "02:00:00:00:00:0a";
    app.homeassistant = { enabled: false };
    app.local = {
      ...app.local, transport: "ble", connected: address,
      devices: [{ address, name: "Hall", rssi: -50 }],
      scan_state: "idle", counts: { bt: 0, ap: 0, sta: 0 }, problem: "", attacks_enabled: false,
    };
    await open();
    const own = (is) => all(document.body, is)[0];
    choose(own((el) => el.getAttribute("aria-label") === "Command"), "fw_updateall");
    const run = own((el) => el.dataset.focusKey === "local:" + address + ":run");
    click(run);
    assert.equal(run.textContent, "Confirm for Hall: Update firmware");
    click(run);
    await settle();
    const asked = { command: "run", key: "fw_updateall", args: "", confirm: "fw_updateall" };
    assert.deepEqual(sent, [["local/command", { ...asked, address }]]);
    // Somebody connects the app to another one while the question stands.
    click(run);
    app.local = { ...app.local, connected: "02:00:00:00:00:0b" };
    await later();
    assert.equal(run.textContent, "Run");
    assert.equal(question.textContent, "");
    assert.equal(sent.length, 1);
    """)


def test_a_question_ends_with_the_link_of_the_apps_own_biscuit(page):
    page("""
    const address = "02:00:00:00:00:0a";
    const link = { state: "connected", address, released_for: 0, restores: true };
    app.homeassistant = { enabled: false };
    app.local = {
      ...app.local, transport: "ble", connected: address, link,
      scan_state: "idle", attacks_enabled: false,
    };
    await open();
    const find = (is) => all(document.body, is)[0];
    const start = (el) => el.dataset.focusKey === "local:" + address + ":run";
    choose(find((el) => el.getAttribute("aria-label") === "Command"), "fw_updateall");
    click(find(start));
    assert.match(find(start).textContent, /^Confirm for /);
    app.local = { ...app.local, connected: "", link: { ...link, state: "reconnecting" } };
    await later();
    // Restored: it has to be asked again.
    app.local = { ...app.local, connected: address, link };
    await later();
    const again = find(start);
    assert.ok(!again || !/^Confirm for /.test(again.textContent));
    assert.deepEqual(sent, []);
    """)
