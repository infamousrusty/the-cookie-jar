import assert from "node:assert/strict";
import test from "node:test";

import { allHeld, between, held, hold, letGo, oneOf, orNull, recall, remember } from "./notes.js";

const NAME = "sdr.console.1";

/** The two stores of a browser: one that stays, and one for each tab. */
function stores(t) {
  for (const name of ["localStorage", "sessionStorage"]) {
    const kept = new Map();
    const store = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => void kept.set(key, String(value)) };
    Object.defineProperty(globalThis, name, { value: store, configurable: true });
    t.after(() => delete globalThis[name]);
  }
}

const USUAL = { width: 12_500, look: "plain", squelch: null };
const FITS = { width: between(50, 5e6), look: oneOf(["plain", "fine"]), squelch: orNull(between(-200, 20)) };

test("what was remembered is there again, each under its name", (t) => {
  stores(t);
  remember("one", { ...USUAL, width: 200_000, squelch: -70 });
  remember("two", { ...USUAL, look: "fine" });
  assert.deepEqual(recall("one", USUAL, FITS), { width: 200_000, look: "plain", squelch: -70 });
  assert.deepEqual(recall("two", USUAL, FITS), { width: 12_500, look: "fine", squelch: null });
  assert.deepEqual(recall("three", USUAL, FITS), USUAL);
});

test("a damaged note does no harm, and what is whole of it is kept", (t) => {
  stores(t);
  for (const text of ["{", "null", "[1]", "7", '{"one": 7}', '{"one": null}', '{"one": [1, 2]}']) {
    localStorage.setItem(NAME, text);
    assert.deepEqual(recall("one", USUAL, FITS), USUAL, text);
  }
  const wrong = [
    { width: "12500" }, { width: null }, { width: 49 }, { width: 6e6 }, { look: "x" }, { look: null }, { squelch: true }, { squelch: 21 },
  ];
  for (const part of wrong) {
    remember("one", part);
    assert.deepEqual(recall("one", USUAL, FITS), USUAL, JSON.stringify(part));
  }
  remember("one", { width: -1, look: "fine", squelch: 0, more: "x", __proto__: { width: 60 } });
  assert.deepEqual(recall("one", USUAL, FITS), { width: 12_500, look: "fine", squelch: 0 });
});

test("a browser that keeps nothing is no trouble", () => {
  Object.defineProperty(globalThis, "localStorage", { get: () => { throw new Error("not allowed"); }, configurable: true });
  try {
    remember("one", { width: 60 });
    assert.deepEqual(recall("one", USUAL, FITS), USUAL);
  } finally {
    delete globalThis.localStorage;
  }
});

test("a reservation belongs to this tab until it is let go", (t) => {
  stores(t);
  hold("d_1", "l_1");
  hold("d_2", "l_2");
  hold("d_1", "l_3");
  assert.deepEqual([held("d_1"), held("d_2"), held("d_3")], ["l_3", "l_2", null]);
  assert.deepEqual(allHeld(), [["d_1", "l_3"], ["d_2", "l_2"]]);
  letGo("d_1");
  letGo("d_1");
  assert.deepEqual(allHeld(), [["d_2", "l_2"]]);
  assert.equal(localStorage.getItem(NAME), null);
  // From a page of an earlier version.
  sessionStorage.setItem(NAME, '{"d_1": true, "d_2": "l_2"}');
  assert.deepEqual([held("d_1"), allHeld()], [null, [["d_2", "l_2"]]]);
});
