"""The controls of one Biscuit on the page Devices, run as shipped in Node.

``tests/page`` holds the stand-in for the document. ``app.js`` starts itself on its last
line, which needs the whole page, so the copy that is run here offers the controls instead.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app
from biscuit_bridge.webui_app.server import _catalogue

_STATIC = Path(webui_app.__file__).parent / "static"
_NODE = shutil.which("node")
_START = "\nmain();\n"
_SCRIPT = """
import assert from "node:assert/strict";
import { all } from "./dom.mjs";

const { deviceControls } = await import("./app.js");
const sent = [], answers = [];
const send = (key) => new Promise((done) => { sent.push(key); answers.push(done); });
const page = document.createElement("main");
document.body.replaceChildren(page);
const catalogue = JSON.parse(process.argv[2]);
const armed = { name: "B", attacks_enabled: true };
page.append(...deviceControls(armed, catalogue, send, () => {}, "b", new Map()));
const settle = () => new Promise((done) => setTimeout(done));
const press = (text) =>
  all(page, (e) => e.tagName === "BUTTON" && e.textContent.startsWith(text))[0].fire("click");

press("Stop");
press("Stop"); // the first one is on its way
assert.deepEqual(sent, ["stopscan"]);
// Whatever is asked for after it can be stopped, though it has no answer yet.
for (const ask of [["BT scan"], ["Run"], ["Run attack", "Confirm for B: "]]) {
  const before = sent.length;
  ask.forEach(press);
  assert.equal(sent.length, before + 1, ask[0]);
  press("Stop");
  press("Stop");
  assert.deepEqual(sent.slice(before + 1), ["stopscan"], ask[0]);
}
// The answer to the first Stop does not free the button while the last one waits.
answers[0]({ ok: true });
await settle();
const before = sent.length;
press("Stop");
assert.equal(sent.length, before);
answers.at(-1)({ ok: true });
await settle();
press("Stop");
assert.equal(sent.length, before + 1);
"""


def test_what_is_asked_for_after_a_stop_can_be_stopped(tmp_path):
    if _NODE is None:
        # As in test_live_page.py: on GitHub this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for script in _STATIC.glob("*.js"):
        shutil.copyfile(script, tmp_path / script.name)
    shutil.copyfile(Path(__file__).parent / "page" / "dom.mjs", tmp_path / "dom.mjs")
    whole = (tmp_path / "app.js").read_text(encoding="utf-8")
    assert whole.endswith(_START)
    (tmp_path / "app.js").write_text(
        whole.removesuffix(_START) + "\nexport { deviceControls };\n", encoding="utf-8"
    )
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "test.js").write_text(_SCRIPT, encoding="utf-8")
    done = subprocess.run(
        [_NODE, str(tmp_path / "test.js"), json.dumps(_catalogue())],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
