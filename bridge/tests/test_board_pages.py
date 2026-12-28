"""The boards in the Live results view, next to the Biscuits.

The page's own modules run in Node, as in ``test_live_page``.
"""

from __future__ import annotations

import pytest
import test_live_page

page = test_live_page.page
_BOARDS = """
import { boxesOf, labels, text, withBoards } from "./live.mjs";
withBoards();
const offered = () => boxesOf(picker()).map((el) => el.id.slice("f-listen-".length));
const stop = { key: "stopscan", args: "", confirm: "" };
"""


@pytest.fixture
def boards(page):
    return lambda script: page(_BOARDS + script)


def test_a_board_is_listened_to_like_a_biscuit(boards):
    boards("""
await open("board:attic");
assert.equal(biscuits().value, "board:attic");
assert.deepEqual(pills(), ["connected", "idle"]);
// Only what this board can hear is offered, and nothing is said to be out of date.
assert.deepEqual(offered(), ["networks", "bluetooth"]);
assert.deepEqual(labels().filter((label) => /^Scan/.test(label)), ["Scan Bluetooth", "Scan both"]);
assert.ok(!/older/.test(text()));
press("Scan Bluetooth");
await settle();
assert.deepEqual(sent.pop(), ["attic", "scan", { listen: ["bluetooth"], seconds: 60 }]);
app.heard.attic = heard({ scan_state: "listening", rota: rota(["bluetooth"]) });
await later();
assert.deepEqual(pills(), ["connected", "listening"]);
assert.ok(text().includes("What the board hears appears here"));
assert.equal(app.planned, "?boards=attic&listen=bluetooth");
press("Stop");
await settle();
assert.deepEqual(sent.pop(), ["attic", "command", stop]);
""")


def test_a_zigbee_sniffer_shows_what_it_hears(boards):
    boards("""
const lamp = item("z", {
  kind: "zigbee", id: "1A62/4F3C", network: "1A62", detail: "encrypted", channel: 15, last_age: 300,
});
app.heard.hall = heard({ items: [lamp], total: 1 });
await open("board:hall");
assert.deepEqual(names(), ["1A62/4F3C"]);
assert.ok(text().includes("In network 1A62, encrypted"));
assert.ok(labels().includes("Zigbee and Thread 1"));
assert.equal(all(document.body, (el) => el.classList.contains("live-quiet")).length, 0);
assert.deepEqual(labels().filter((label) => /^Scan/.test(label)), ["Scan Zigbee and Thread"]);
// Somebody with a Biscuit only never reads of it.
choose(biscuits(), "ha:a");
await settle();
assert.ok(!labels().some((label) => label.includes("Zigbee")));
""")


def test_boards_listen_together(boards):
    boards("""
app.plan = { shared: [
  { board_id: "attic", name: "Biscuit tin", turns: [["networks"], ["bluetooth"]] },
  { board_id: "hall", name: "Hall", turns: [["zigbee"]] },
], unheard: [] };
await open("boards");
picker().open = true;
["networks", "bluetooth", "zigbee"].forEach((id) => tick("f-listen-" + id));
await settle();
assert.equal(app.planned, "?boards=attic,hall&listen=networks,bluetooth,zigbee");
assert.ok(text().includes("Biscuit tin: Networks, then Bluetooth devices"));
press("Start listening");
await settle();
assert.deepEqual(sent.pop(), ["boards", "scan", {
  listen: ["networks", "bluetooth", "zigbee"], seconds: 60,
  boards: ["attic", "hall"], everyone: false,
}]);
const part = { turns: [["networks"]], waiting: "", left_out: false, problem: "" };
app.heard.boards = heard({
  scan_state: "listening", unheard: ["bluetooth"],
  rota: rota(["networks"], { chosen: ["networks", "bluetooth"] }),
  parts: [
    { ...part, device_id: "attic", name: "Biscuit tin" },
    { ...part, device_id: "hall", name: "Hall", waiting: "device_not_ready", left_out: true },
  ],
});
await later();
assert.ok(text().includes("Biscuit tin: Networks."));
assert.ok(text().includes("Hall: not started. The board is not ready."));
assert.ok(text().includes("None of these boards can listen for: Bluetooth devices."));
""")


def test_a_board_can_be_left_out_of_the_group(boards):
    boards("""
await open("boards");
const [group] = all(document.body, (el) => el.classList.contains("live-together"));
const [, hall, everyone] = boxesOf(group);
tick(hall.id, false);
await settle();
assert.deepEqual(offered(), ["networks", "bluetooth"]); // nobody is left who hears Zigbee
tick(everyone.id);
press("Scan both");
await settle();
assert.deepEqual(sent.pop()[2], {
  listen: ["networks", "bluetooth"], seconds: 60, boards: ["attic"], everyone: true,
});
choose(biscuits(), "ha:a");
assert.ok(!visible(group));
""")


def test_one_that_is_switched_off_is_not_offered_and_one_makes_no_group(boards):
    boards("""
app.boards.devices[1].enabled = false;
await open("ha:a");
assert.deepEqual(biscuits().options, ["ha:a", "ha:b", "board:attic"]);
""")


def test_what_goes_wrong_is_said_of_a_board_and_its_name_is_left_alone(boards):
    boards("""
app.heard.attic = heard({
  connected: false, scan_known: false,
  rota: rota(["networks"], { waiting: "device_not_ready", now: null }),
});
await open("board:attic");
assert.ok(text().includes("To be listened for: Networks. The board is not ready."));
app.refusal = { status: 504, error: "board_link_lost" };
press("Stop");
await settle();
assert.ok(text().includes("The board could not be told to stop. The board could not be reached."));
choose(biscuits(), "ha:a");
await settle();
app.refusal = null;
app.heard.attic = heard({ problem: "unreadable" });
choose(biscuits(), "board:attic");
await later();
assert.ok(text().includes("cannot make sense of what the board sends"));
app.boards = { ...app.boards, devices: [app.boards.devices[1]] };
await later(5);
assert.ok(text().includes("shown here before is not available at the moment."));
""")
