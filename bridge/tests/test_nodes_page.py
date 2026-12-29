"""Pages of the interface, run as shipped in Node, for each answer of the receiver.

``tests/page`` holds the stand-in for the document. ``app.js`` starts itself on its last
line, which needs the whole page, so the copy that is run here offers the view instead.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app
from biscuit_bridge.receiver_admin import STORED_PARTS

_STATIC = Path(webui_app.__file__).parent / "static"
_NODE = shutil.which("node")
_PAGE = Path(__file__).parent / "page"
_START = "\nmain();\n"
_SCRIPT = """
import assert from "node:assert/strict";
import { all, visible } from "./dom.mjs";

const [status, says, locked, nodes] = JSON.parse(process.argv[2]);
const answer = {
  enabled: true,
  reachable: true,
  status: {
    retention_days: 14, archive_bytes: 2 ** 20, index_bytes: 2 ** 21, max_archive_bytes: 2 ** 33,
    ...status,
  },
  sources: nodes ? [{ source_id: "n1", name: "Gate", enabled: true, quota_per_hour: 60 }] : [],
};
globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => answer });
const { nodesView } = await import("./app.js");
const page = document.createElement("main");
document.body.replaceChildren(page);
await nodesView(page);

const buttons = all(page, (e) => e.tagName === "BUTTON" && visible(e)).map((e) => e.textContent);
// The form is always there. What is in the way of it is said, and it is locked meanwhile.
assert.ok(buttons.includes("Register"));
const [register] = all(page, (e) => e.tagName === "BUTTON" && e.textContent === "Register");
assert.equal(Boolean(register.disabled), locked);
for (const name of ["Rotate token", "Disable", "Revoke"]) {
  assert.equal(buttons.includes(name), nodes && !locked, name);
}
const text = page.textContent;
assert.equal(text.includes("refusing uploads"), Boolean(says));
assert.ok(text.includes(says), text);
assert.ok(text.includes("3.0 MiB of 8.00 GiB"), text);
// Nothing is deleted without knowing the index, which says what is due.
assert.equal(text.includes("nothing is deleted now"), Boolean(status.index_version));
assert.equal(text.includes("14 days"), !status.index_version);
// Registering one would not help, and is not possible.
assert.equal(text.includes("Until one is registered"), !nodes && !locked);
assert.equal(text.includes("No nodes can be shown or registered"), !nodes && locked);
"""

NEWER = "A newer release of this app"
# What the receiver says, what the page says then, and whether nodes cannot be changed.
ANSWERS = {
    "nothing": ({}, "", False),
    **{
        f"newer_{part}": (
            {f"{part}_version": 99, f"{part}_version_known": 9},
            NEWER if part in ("index", "nodes") else "",
            part in ("index", "nodes"),
        )
        for part in STORED_PARTS
    },
    "index_damaged": ({"index_damaged": 1}, "It can be made anew on the Dashboard page", True),
    "index_being_rebuilt": ({"index_being_rebuilt": 1}, "The index is being made anew", True),
    "disk_full": ({"disk_full": 1}, "too little room on the disk", False),
    "quota_reached": ({"quota_reached": 1}, "take all the room that they may", False),
    "backup_running": ({"backup_running": 1}, "A backup of this app is being made", False),
}


@pytest.mark.parametrize("nodes", [True, False], ids=["a_node", "no_node"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_the_page_offers_what_the_receiver_can_do(tmp_path, answer, nodes):
    _run(tmp_path, _SCRIPT, [*ANSWERS[answer], nodes])


def _run(tmp_path, script, asked):
    if _NODE is None:
        # As in test_live_page.py: on GitHub this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for module in _STATIC.glob("*.js"):
        shutil.copyfile(module, tmp_path / module.name)
    shutil.copyfile(_PAGE / "dom.mjs", tmp_path / "dom.mjs")
    whole = (tmp_path / "app.js").read_text(encoding="utf-8")
    assert whole.endswith(_START)
    (tmp_path / "app.js").write_text(
        whole.removesuffix(_START) + "\nexport { nodesView };\n", encoding="utf-8"
    )
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "test.js").write_text(script, encoding="utf-8")
    done = subprocess.run(
        [_NODE, str(tmp_path / "test.js"), json.dumps(asked)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_the_dashboard_makes_a_damaged_index_anew(tmp_path):
    _run(tmp_path, (_PAGE / "dashboard.mjs").read_text(encoding="utf-8"), None)


def test_the_review_form_says_which_observation_it_means(tmp_path):
    _run(tmp_path, (_PAGE / "review.mjs").read_text(encoding="utf-8"), None)


def test_the_export_page_asks_for_what_it_says(tmp_path):
    _run(tmp_path, (_PAGE / "export.mjs").read_text(encoding="utf-8"), None)
