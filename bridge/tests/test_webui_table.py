"""The interface's tables, run as shipped.

On a phone the stylesheet turns each row into a block of named values. It can
only do that with what ``table()`` in ``ui.js`` writes on every cell: which one
is the row's title, what each value is called, and which cells hold nothing.
The roles are for a screen reader, for which a table that is laid out as
something else stops being one.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app

_UI_JS = Path(webui_app.__file__).parent / "static" / "ui.js"
_NODE = shutil.which("node")

# Just enough of a document for ``h`` and ``table``.
_DOCUMENT = """
globalThis.Node = class {
  constructor(tag, text = "") {
    this.tagName = tag.toUpperCase();
    this.className = "";
    this.children = [];
    this.own = text;
    this.attributes = {};
  }
  get textContent() { return this.own + this.children.map((kid) => kid.textContent).join(""); }
  set textContent(value) { this.own = value; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  append(...kids) { this.children.push(...kids); }
  all(tag) {
    return this.children.flatMap((kid) => (kid.tagName === tag ? [kid] : []).concat(kid.all(tag)));
  }
};
globalThis.document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => new Node("#text", text),
};
"""


def _run(tmp_path: Path, script: str) -> None:
    if _NODE is None:
        # As in test_webui_confirm_button.py: GitHub's runners have Node, and
        # there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    shutil.copyfile(_UI_JS, tmp_path / "ui.mjs")
    test = tmp_path / "test.mjs"
    test.write_text(
        'import assert from "node:assert/strict";\n'
        'import { h, reveal, stat, table } from "./ui.mjs";\n' + _DOCUMENT + script,
        encoding="utf-8",
    )
    done = subprocess.run(
        [_NODE, str(test)], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr


def test_each_cell_says_what_it_is(tmp_path):
    _run(
        tmp_path,
        """
        const button = h("button", { text: "Show" });
        const two = [h("button", { text: "Allow" }), h("button", { text: "Revoke" })];
        const buttons = h("div", { class: "row" }, two);
        const box = table(
          ["Observed", "Name", "Vendor", "", ""],
          [["today", "Printer", "—", button, buttons], ["", h("span", { text: "—" }), 0, null, ""]],
          "Observations",
          { lead: 1 },
        );
        const cells = box.all("TD").map((cell) => [cell.className, cell.attributes["data-label"]]);
        assert.deepEqual(cells, [
          ["", "Observed"], ["lead", "Name"], ["none", "Vendor"],
          ["act", undefined], ["whole", undefined],
          // The title is never left out, and a nought is a value.
          ["none", "Observed"], ["lead", "Name"], ["", "Vendor"],
          ["none", undefined], ["none", undefined],
        ]);
        assert.equal(box.all("CAPTION")[0].textContent, "Observations");
        """,
    )


def test_what_has_no_words_may_still_say_something(tmp_path):
    _run(
        tmp_path,
        """
        const filledLater = h("span", {}, [h("span")]);
        const row = ["a", h("span"), h("span", { text: "" }), h("meter"), h("input"), filledLater];
        const box = table(["Name", "One", "Two", "Three", "Four", "Five"], [row]);
        const classes = box.all("TD").map((cell) => cell.className);
        assert.deepEqual(classes, ["lead", "none", "none", "", "", ""]);
        """,
    )


def test_a_date_or_words_in_a_tile_are_smaller_than_a_figure(tmp_path):
    _run(
        tmp_path,
        """
        const size = (value) => stat("Label", value).children[1].className;
        assert.deepEqual(["7", "1,234", "365 days", "—"].map(size), Array(4).fill("stat-value"));
        const words = ["24/12/2026, 10:26:49", "not connected"];
        assert.deepEqual(words.map(size), Array(2).fill("stat-value long"));
        """,
    )


def test_a_panel_taller_than_the_window_opens_at_its_beginning(tmp_path):
    _run(
        tmp_path,
        """
        globalThis.window = { innerHeight: 800 };
        document.documentElement = {};
        let header = "auto";
        globalThis.getComputedStyle = () => ({ scrollPaddingTop: header });
        const where = (offsetHeight) => {
          let block;
          reveal({ offsetHeight, scrollIntoView: (wish) => (block = wish.block) });
          return block;
        };
        assert.deepEqual([300, 780, 801].map(where), ["nearest", "nearest", "start"]);
        // Under a header that stays there is less room.
        header = "60px";
        assert.deepEqual([740, 780].map(where), ["nearest", "start"]);
        """,
    )


def test_it_stays_a_table_to_a_screen_reader(tmp_path):
    _run(
        tmp_path,
        """
        const box = table(["One", "Two"], [["1", "2"]]);
        const roles = (tag) => [...new Set(box.all(tag).map((el) => el.attributes.role))];
        assert.deepEqual(roles("TABLE"), ["table"]);
        assert.deepEqual([...roles("THEAD"), ...roles("TBODY")], ["rowgroup", "rowgroup"]);
        assert.deepEqual(roles("TR"), ["row"]);
        assert.deepEqual(roles("TH"), ["columnheader"]);
        assert.deepEqual(roles("TD"), ["cell"]);
        """,
    )


def test_more_columns_ask_for_more_room(tmp_path):
    _run(
        tmp_path,
        """
        const room = (columns) => table(Array(columns).fill("A"), []).className;
        assert.deepEqual([1, 3, 4, 6, 7, 9].map(room), [
          "table-wrap slim", "table-wrap slim",
          "table-wrap", "table-wrap",
          "table-wrap wide", "table-wrap wide",
        ]);
        """,
    )
