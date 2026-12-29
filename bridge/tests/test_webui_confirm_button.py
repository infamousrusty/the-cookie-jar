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
    this.listeners = new Map();
    this.textContent = "";
    this.className = "";
    this.children = [];
    this.style = {};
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
  heard(type) { return this.listeners.get(type) || []; }
  addEventListener(type, listener) { this.listeners.set(type, [...this.heard(type), listener]); }
  removeEventListener(type, listener) {
    this.listeners.set(type, this.heard(type).filter((one) => one !== listener));
  }
  getBoundingClientRect() { return { width: 8 * this.textContent.length, height: 30 }; }
  fire(type, event = {}) {
    for (const listener of this.heard(type)) listener({ currentTarget: this, ...event });
  }
  focus() {
    const before = document.activeElement;
    document.activeElement = this;
    if (before && before !== this) before.fire("blur");
  }
  append(...nodes) { this.children.push(...nodes); }
  click() { this.fire("click"); }
}
const question = new FakeElement("p");
const page = new FakeElement("html");
globalThis.document = {
  addEventListener: (type, listener) => page.addEventListener(type, listener),
  removeEventListener: (type, listener) => page.removeEventListener(type, listener),
  activeElement: null,
  createElement: (tag) => new FakeElement(tag),
  getElementById: (id) => (id === "question" ? question : null),
};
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


def test_a_question_waits_until_it_is_answered_or_left(tmp_path):
    """No time limit: reading a question takes some people longer (WCAG 2.2.1)."""
    run_js(
        tmp_path,
        """
        let runs = 0;
        const el = confirmButton("Delete", "Confirm delete", async () => { runs += 1; });
        const elsewhere = document.createElement("button");
        // A browser may give a button that is clicked no focus: it takes it.
        el.click();
        assert.equal(document.activeElement, el);
        mock.timers.tick(10 * 60 * 1000);
        assert.equal(el.textContent, "Confirm delete");
        // A screen reader hears the question, and the ways to answer it.
        assert.match(question.textContent, /^Confirm delete\\. Press again .* Escape/);
        elsewhere.focus();
        assert.equal(el.textContent, "Delete", "left, and still armed");
        assert.equal(question.textContent, "");
        // Nothing beside it moves before the press that took the focus is a click.
        const as_wide = 8 * "Confirm delete".length + "px";
        mock.timers.tick(1000);
        assert.equal(el.style.minWidth, as_wide);
        page.fire("pointerup");
        assert.equal(el.style.minWidth, as_wide);
        mock.timers.tick(1);
        assert.deepEqual(el.style, { minWidth: "", minHeight: "" });
        assert.ok([...page.listeners.values()].every((left) => left.length === 0));
        el.click();
        el.fire("keydown", { key: "Tab" });
        assert.ok(el.classList.contains("armed"));
        el.fire("keydown", { key: "Escape" });
        assert.equal(el.textContent, "Delete");
        el.click();
        assert.equal(runs, 0);
        el.click();
        assert.equal(runs, 1);
        assert.equal(question.textContent, "");
        """,
    )


def test_a_choice_that_needs_no_question_acts_at_once(tmp_path):
    run_js(
        tmp_path,
        """
        let runs = 0;
        let ask = "";
        const el = confirmButton("Run", () => ask, async () => { runs += 1; });
        el.click();
        assert.equal(runs, 1);
        await settle();
        ask = "Confirm: update";
        el.click();
        assert.equal(runs, 1);
        assert.equal(el.textContent, "Confirm: update");
        // Whatever became of the choice since: the second press answers the question.
        el.click();
        assert.equal(runs, 2);
        """,
    )


def test_it_disarms_when_told_to(tmp_path):
    run_js(
        tmp_path,
        """
        let runs = 0;
        let choice = "one";
        const el = confirmButton("Run", () => "Confirm: " + choice, async () => { runs += 1; });
        el.click();
        assert.equal(el.textContent, "Confirm: one");
        // The choice it was confirmed for has changed.
        choice = "two";
        el.disarm();
        el.click();
        assert.equal(runs, 0, "a confirmation was spent on another choice");
        assert.equal(el.textContent, "Confirm: two");
        """,
    )
