"""Live results while the app and its integration come apart, run as shipped.

The page asks every two seconds for as long as it is open, also through a restart
of Home Assistant. Subjects: that it does not go on showing a list as current when
the integration behind it can no longer be used, and that it says instead what
comes next; that a list is kept, and called old, while Home Assistant does not
answer; and that it carries on by itself.
"""

from __future__ import annotations

import json

import pytest
from test_ha_devices import DEVICE_ID, heard_answer, heard_item
from test_webui_confirm_button import run_js

_IMPORTS = 'import { liveView } from "./live.js";\n'

# What the page needs of a document beyond what a button does.
_PAGE = """
Object.defineProperty(FakeElement.prototype, "hidden", {
  get() { return this.attributes.has("hidden"); },
  set(on) { if (on) this.attributes.set("hidden", ""); else this.attributes.delete("hidden"); },
});
Object.defineProperty(FakeElement.prototype, "dataset", { get() { return (this.data ??= {}); } });
FakeElement.prototype.isConnected = true;
FakeElement.prototype.value = "";
FakeElement.prototype.replaceChildren = function (...nodes) { this.children = nodes; };
FakeElement.prototype.remove = function () { this.gone = true; };
FakeElement.prototype.insertBefore = function (node, before) {
  const others = this.children.filter((child) => child !== node && !child.gone);
  const at = before ? others.indexOf(before) : others.length;
  this.children = [...others.slice(0, at), node, ...others.slice(at)];
};
const plainElement = document.createElement;
document.createElement = (tag) => {
  const el = plainElement(tag);
  el.classList.toggle = (name, on) => (on ? el.classList.add(name) : el.classList.remove(name));
  return el;
};
document.createTextNode = (textContent) =>
  Object.assign(document.createElement("#text"), { textContent });
document.getSelection = () => null;
globalThis.history = { replaceState() {} };

// What can be seen: nothing below what is hidden or was taken out.
const seen = (el) =>
  (el.hidden || el.gone ? "" : [el.textContent, ...el.children.map(seen)].join(" "));
const list = { status: 200, body: DEVICES };
const heard = { status: 200, body: HEARD };
let asked = [];
globalThis.fetch = async (url) => {
  asked.push(url);
  const answer = url.endsWith("/heard") ? heard : list;
  return new Response(JSON.stringify(answer.body), {
    status: answer.status, headers: { "Content-Type": "application/json" },
  });
};
const page = document.createElement("main");
const pass = async (ms) => {
  mock.timers.tick(ms);
  for (let turn = 0; turn < 20; turn += 1) await settle();
};
const [biscuit] = DEVICES.homeassistant.devices;
await liveView(page, new URLSearchParams("device=ha:" + biscuit.device_id));
await pass(0);
assert.match(seen(page), /Net/);
assert.match(seen(page), /scanning Wi-Fi/);
"""

_DEVICES = {
    "version": "1.1.0",
    "local": {},
    "homeassistant": {
        "enabled": True,
        "reachable": True,
        "devices": [
            {
                "device_id": DEVICE_ID,
                "name": "Cookie C5",
                "online": True,
                "connected": True,
                "reachability": "connectable",
            }
        ],
    },
    "catalogue": [],
}


def _run(tmp_path, script: str) -> None:
    known = f"const DEVICES = {json.dumps(_DEVICES)};\n"
    known += f"const HEARD = {json.dumps(heard_answer(heard_item())['result'])};\n"
    run_js(tmp_path, known + _PAGE + script, _IMPORTS)


@pytest.mark.parametrize(
    ("error", "why", "step", "fits", "says"),
    [
        (
            "app_outdated",
            "This app is too old for The Cookie Jar's integration",
            "differs",
            "behind",
            "does not work with an app this old",
        ),
        (
            "integration_outdated",
            "The Cookie Jar's integration in Home Assistant is too old for this app",
            "restart",
            "older",
            "is loaded when Home Assistant restarts",
        ),
        (
            "integration_missing",
            "Home Assistant has not loaded The Cookie Jar's integration",
            "idle",
            "",
            "it is still starting",
        ),
    ],
)
def test_a_list_that_can_no_longer_be_asked_for_goes(tmp_path, error, why, step, fits, says):
    setup = {"step": step, "fits": fits, "loaded": "9.0.0", "installer": "elsewhere"}
    remote = {"enabled": True, "reachable": False, "error": error, "devices": [], "setup": setup}
    _run(
        tmp_path,
        f"""
        const said = {json.dumps(says)};
        assert.ok(!seen(page).includes(said));
        // Home Assistant is back with another integration.
        Object.assign(heard, {{ status: 503, body: {{ error: {json.dumps(error)} }} }});
        list.body = {{ ...DEVICES, homeassistant: {json.dumps(remote)} }};
        await pass(2000);
        assert.match(seen(page), /What is shown may be out of date/);
        assert.ok(seen(page).includes({json.dumps(why)}), seen(page));
        await pass(2000);
        assert.doesNotMatch(seen(page), /Net|scanning Wi-Fi|out of date|undefined|null/);
        assert.ok(seen(page).includes(said), seen(page));
        // And with one it can use again.
        Object.assign(heard, {{ status: 200, body: HEARD }});
        list.body = DEVICES;
        await pass(2000);
        assert.match(seen(page), /Net/);
        assert.ok(!seen(page).includes(said));
        """,
    )


def test_a_list_is_kept_and_called_old_while_home_assistant_is_away(tmp_path):
    _run(
        tmp_path,
        """
        Object.assign(heard, { status: 503, body: { error: "ha_unavailable" } });
        const away = { enabled: true, reachable: false, error: "ha_unavailable", devices: [] };
        list.body = { ...DEVICES, homeassistant: away };
        for (let round = 0; round < 6; round += 1) {
          await pass(2000);
          assert.match(seen(page), /Net/);
          assert.match(seen(page), /not answering. What is shown may be out of date/);
        }
        """,
    )


def test_an_integration_that_keeps_no_list_is_not_asked_for_its_biscuits_all_the_time(tmp_path):
    """Biscuit Recon: it has the Biscuit, and an early one has not the list."""
    _run(
        tmp_path,
        """
        Object.assign(heard, { status: 503, body: { error: "integration_outdated" } });
        const again = document.createElement("main");
        page.isConnected = false;
        await liveView(again, new URLSearchParams());
        await pass(2000);
        assert.match(seen(again), /too old for this app/);
        assert.doesNotMatch(seen(again), /out of date/);
        asked = [];
        for (let round = 0; round < 5; round += 1) await pass(2000);
        assert.equal(asked.filter((url) => !url.endsWith("/heard")).length, 1);
        """,
    )
