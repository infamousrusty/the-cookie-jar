"""The page Upload nodes, run as shipped in Node, for each answer of the receiver.

``tests/page`` holds the stand-in for the document. ``app.js`` starts itself on its last
line, which needs the whole page, so the copy that is run here offers the view instead.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app
from biscuit_bridge.receiver_admin import STORED_PARTS

_STATIC = Path(webui_app.__file__).parent / "static"
_NODE = shutil.which("node")
_START = "\nmain();\n"
_SCRIPT = """
import assert from "node:assert/strict";
import { all, visible } from "./dom.mjs";

const [part, refused, nodes] = JSON.parse(process.argv[2]);
const newer = part ? { [`${part}_version`]: 99, [`${part}_version_known`]: 9 } : {};
const answer = {
  enabled: true,
  reachable: true,
  status: { retention_days: 14, ...newer },
  sources: nodes ? [{ source_id: "n1", name: "Gate", enabled: true, quota_per_hour: 60 }] : [],
};
globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => answer });
const { nodesView } = await import("./app.js");
const page = document.createElement("main");
document.body.replaceChildren(page);
await nodesView(page);

const buttons = all(page, (e) => e.tagName === "BUTTON" && visible(e)).map((e) => e.textContent);
assert.equal(buttons.includes("Register"), !refused);
for (const name of ["Rotate token", "Disable", "Revoke"]) {
  assert.equal(buttons.includes(name), nodes && !refused, name);
}
const says = (words) => page.textContent.includes(words);
assert.equal(says("refusing uploads"), refused);
assert.equal(says("A newer release of this app"), refused);
// Nothing is deleted without the index, which says what is due.
assert.equal(says("nothing is deleted now"), part === "index");
assert.equal(says("14 days"), part !== "index");
// Registering one would not help, and is not possible.
assert.equal(says("Until one is registered"), !nodes && !refused);
assert.equal(says("No nodes can be shown or registered"), !nodes && refused);
"""


@pytest.mark.parametrize("nodes", [True, False], ids=["a_node", "no_node"])
@pytest.mark.parametrize("part", ["", *STORED_PARTS], ids=lambda part: part or "nothing")
def test_the_page_offers_what_the_receiver_can_do(tmp_path, part, nodes):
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
        whole.removesuffix(_START) + "\nexport { nodesView };\n", encoding="utf-8"
    )
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "test.js").write_text(_SCRIPT, encoding="utf-8")
    asked = f'["{part}", {str(part in ("index", "nodes")).lower()}, {str(nodes).lower()}]'
    done = subprocess.run(
        [_NODE, str(tmp_path / "test.js"), asked],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
