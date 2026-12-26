"""The interface's confirm button, run as shipped.

One click must never delete an upload, revoke a node or start an attack. The
server cannot hold that for the page: what the page sends for a confirmed
action is the same whether the operator was asked or not. So this runs the
real ``ui.js`` in Node with the few document functions a button needs, instead
of looking for words in its source.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app

_STATIC = Path(webui_app.__file__).parent / "static"
_NODE = shutil.which("node")

# Just enough of a document for ``h`` and what is made with it.
_DOCUMENT = """
globalThis.Node = class {};
class FakeElement extends Node {
  constructor(tag) {
    super();
    this.tag = tag;
    this.attributes = new Map();
    this.listeners = [];
    this.textContent = "";
    this.className = "";
    this.children = [];
    const classes = new Set();
    this.classList = {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name),
    };
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  removeAttribute(name) { this.attributes.delete(name); }
  addEventListener(_type, listener) { this.listeners.push(listener); }
  append(...nodes) { this.children.push(...nodes); }
  click() { for (const listener of this.listeners) listener({ currentTarget: this }); }
}
globalThis.document = { createElement: (tag) => new FakeElement(tag) };
"""


def run_js(
    tmp_path: Path, script: str, imports: str = 'import { confirmButton } from "./ui.js";'
) -> None:
    """Run ``script`` in Node beside the interface's own modules, as shipped."""
    if _NODE is None:
        # The app's image and a developer's machine may have no Node. GitHub's
        # runners do, and there this must never pass by being skipped.
        # (``addon_smoke.sh`` sets CI, not GITHUB_ACTIONS, in the image.)
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for path in _STATIC.glob("*.js"):
        shutil.copyfile(path, tmp_path / path.name)
    # The shipped files sit in no npm package; here Node has to be told.
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    test = tmp_path / "test.js"
    test.write_text(
        'import assert from "node:assert/strict";\n'
        'import { mock } from "node:test";\n'
        + imports
        + _DOCUMENT
        + 'mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000_000 });\n'
        + "const settle = () => new Promise((resolve) => setImmediate(resolve));\n"
        + script,
        encoding="utf-8",
    )
    done = subprocess.run(
        [_NODE, str(test)], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr


def test_every_run_takes_its_own_two_clicks(tmp_path):
    run_js(
        tmp_path,
        """
        let runs = 0;
        const el = confirmButton("Run", "Confirm", async () => { runs += 1; });
        for (let round = 1; round <= 3; round += 1) {
          el.click();
          assert.equal(runs, round - 1, "the first click must only arm the button");
          assert.equal(el.textContent, "Confirm");
          assert.ok(el.classList.contains("armed"));
          el.click();
          assert.equal(runs, round);
          assert.equal(el.textContent, "Run", "it must not still ask to be confirmed");
          assert.ok(!el.classList.contains("armed"));
          await settle();
        }
        """,
    )


def test_an_action_that_failed_has_to_be_confirmed_again(tmp_path):
    run_js(
        tmp_path,
        """
        process.on("unhandledRejection", () => {});
        let runs = 0;
        const el = confirmButton("Delete", "Confirm", async () => {
          runs += 1;
          throw new Error("no");
        });
        el.click(); el.click();
        await settle();
        assert.equal(runs, 1);
        el.click();
        assert.equal(runs, 1, "one click repeated an action that had failed");
        """,
    )


def test_it_ignores_clicks_while_its_action_is_running(tmp_path):
    run_js(
        tmp_path,
        """
        let runs = 0;
        let finish;
        const el = confirmButton("Run", "Confirm", () => {
          runs += 1;
          return new Promise((resolve) => { finish = resolve; });
        });
        el.click(); el.click();
        assert.equal(el.getAttribute("aria-disabled"), "true");
        el.click(); el.click(); el.click();
        assert.equal(runs, 1);
        finish();
        await settle();
        assert.equal(el.getAttribute("aria-disabled"), null);
        """,
    )


def test_it_disarms_by_itself_and_when_told_to(tmp_path):
    run_js(
        tmp_path,
        """
        let runs = 0;
        let choice = "one";
        const el = confirmButton("Run", () => "Confirm: " + choice, async () => { runs += 1; });
        el.click();
        assert.equal(el.textContent, "Confirm: one");
        mock.timers.tick(5000);
        assert.equal(el.textContent, "Run");
        // The choice it was confirmed for has changed.
        el.click();
        choice = "two";
        el.disarm();
        el.click();
        assert.equal(runs, 0, "a confirmation was spent on another choice");
        assert.equal(el.textContent, "Confirm: two");
        // Disarmed and armed again: the first timer must not end the second.
        mock.timers.tick(4000);
        el.disarm();
        el.click();
        mock.timers.tick(4000);
        assert.ok(el.classList.contains("armed"));
        """,
    )
