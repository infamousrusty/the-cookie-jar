import assert from "node:assert/strict";
import test from "node:test";

import { paintSpectrum, shortened } from "./spectrum.js";

const COLOURS = ["ground", "line", "fill", "hold", "noise", "squelch", "tuned", "mark", "ink", "faint", "grid", "band", "saved", "one", "other"];

/**
 * Paper that writes down each line that was drawn on it, {colour: [[x, y], ...]}, and each
 * area and text. A letter is ten pixels wide.
 */
function paper(width, height) {
  const drawn = {};
  const filled = {};
  const texts = [];
  let path = [];
  const does = {
    beginPath: () => { path = []; },
    moveTo: (x, y) => path.push([x, y]),
    lineTo: (x, y) => path.push([x, y]),
    measureText: (text) => ({ width: 10 * [...text].length }),
    fillRect(...area) { (filled[this.fillStyle] ??= []).push(area); },
    fillText: (...text) => texts.push(text),
    stroke() { (drawn[this.strokeStyle] ??= []).push(...path.map(([x, y]) => [x, Math.round(y * 1e6) / 1e6])); },
  };
  const context = new Proxy({}, { get: (own, name) => own[name] ?? does[name] ?? (() => undefined) });
  const colours = Object.fromEntries(COLOURS.map((name) => [name, name]));
  return { drawn, filled, texts, context, width, height, scale: 1, unit: 1, colours };
}

test("each level is drawn at its height, and each frequency at its place", () => {
  const paint = paper(4, 120);
  const levels = Uint8Array.of(0, 100, 200, 100);
  const frame = { centre: 100_000, span: 4000, floor: -100, step: 0.5, noise: -90, levels };
  // A hundred decibels on a hundred pixels: what is left is for the frequencies.
  const range = { low: -100, high: 0 };
  // The first point is at the left edge, so each column begins in the middle between two.
  const view = { centre: 100_000 - 500, span: 4000 };
  const channel = { hz: 100_000, width: 1000 };
  paintSpectrum(paint, { frame, view, range, channel, squelch: -30, hold: { ...frame, levels: levels.map((level) => level + 20) } });
  assert.deepEqual(paint.drawn.line, [[0.5, 100], [1.5, 50], [2.5, 0], [3.5, 50]]);
  assert.deepEqual(paint.drawn.hold, [[0.5, 90], [1.5, 40], [2.5, -10], [3.5, 40]]);
  assert.deepEqual(paint.drawn.noise, [[0, 90], [4, 90]]);
  assert.deepEqual(paint.drawn.squelch, [[2, 30], [3, 30]]);
  assert.deepEqual(paint.drawn.tuned, [[2.5, 0], [2.5, 100]]);
});

test("a sideband is drawn on its side", () => {
  const paint = paper(100, 120);
  const what = { view: { centre: 100_000, span: 100_000 }, range: { low: -100, high: 0 }, squelch: -50 };
  paintSpectrum(paint, { ...what, channel: { hz: 100_000, width: 20_000, mode: "lsb" } });
  assert.deepEqual(paint.filled.band, [[30, 0, 20, 100]]);
  assert.deepEqual(paint.drawn.squelch, [[30, 50], [50, 50]]);
  assert.deepEqual(paint.drawn.tuned, [[50.5, 0], [50.5, 100]]);
});

test("bookmarks have a line each, and a name where there is room", () => {
  const paint = paper(400, 120);
  const bookmarks = [["A", 8], ["One", 100], ["Two", 104], ["Six", 300], ["B", 501]].map(([name, frequency_hz]) => ({ name, frequency_hz }));
  const names = paintSpectrum(paint, { view: { centre: 200, span: 400 }, range: { low: -100, high: 0 }, bookmarks });
  assert.deepEqual(paint.drawn.saved.map(([x]) => x), [8.5, 8.5, 100.5, 100.5, 104.5, 104.5, 300.5, 300.5]);
  assert.deepEqual(names.map(({ bookmark, left, right }) => [bookmark.name, left, right]), [["A", 0, 18], ["One", 81, 119], ["Six", 281, 319]]);
  assert.ok(names.every(({ top, bottom }) => top > 10 && bottom < 40));
  assert.deepEqual(paint.texts.filter(([, , y]) => y === 27).map(([text]) => text), ["A", "One", "Six"]);
});

test("the band plan takes a line of its own below the frequencies", () => {
  const range = { low: -100, high: 0 };
  const bands = [[0, 100, "Aircraft"], [100, 105, "B"], [150, 1000, "Everybody else"]].map(([low_hz, high_hz, name]) => ({ low_hz, high_hz, name }));
  const paint = paper(200, 138);
  paintSpectrum(paint, { view: { centre: 100, span: 200 }, range, bands, channel: { hz: 100, width: 10 } });
  assert.deepEqual(paint.filled.one, [[0, 120, 100, 18], [150, 120, 50, 18]]);
  assert.deepEqual(paint.filled.other, [[100, 120, 5, 18]]);
  assert.deepEqual(paint.texts.filter(([, , y]) => y === 129), [["Aircraft", 50, 129], ["Eve…", 175, 129]]);
  // The levels end above the frequencies, as they do without a plan.
  assert.deepEqual(paint.drawn.tuned, [[100.5, 0], [100.5, 100]]);
  const next = paper(200, 138);
  paintSpectrum(next, { view: { centre: 1100, span: 200 }, range, bands });
  assert.deepEqual([next.filled.one, next.filled.other], [undefined, undefined]);
});

test("a name is cut where it can still be read", () => {
  const context = { measureText: (text) => ({ width: 10 * [...text].length }) };
  assert.deepEqual([80, 79, 40, 39].map((room) => shortened(context, "Aircraft", room)), ["Aircraft", "Aircra…", "Air…", ""]);
  assert.equal(shortened(context, "Air craft", 50), "Air…");
  assert.equal(shortened(context, "ab", 10), "");
  // The longest that fits, for every width.
  const name = "Maritime mobile";
  for (let room = 40; room < 10 * name.length; room += 10) {
    const shown = shortened(context, name, room);
    const longer = name.slice(0, shown.length).trimEnd() + "…";
    assert.ok(10 * shown.length <= room && (10 * longer.length > room || longer === shown), `${room} ${shown}`);
  }
});

test("a thousand bands that are too narrow for a name cost little", () => {
  let measured = 0;
  const context = { measureText: (text) => ({ width: 10 * (measured += 1, [...text].length) }) };
  for (let at = 0; at < 1000; at += 1) assert.equal(shortened(context, "A very long name of a band that nobody reads", 3), "");
  assert.ok(measured <= 2000, `${measured}`);
});

test("where nothing was heard there is no line", () => {
  const paint = paper(4, 120);
  const frame = { centre: 100_000, span: 2000, floor: -100, step: 0.5, noise: -90, levels: Uint8Array.of(20, 20) };
  paintSpectrum(paint, { frame, view: { centre: 100_000, span: 8000 }, range: { low: -100, high: 0 } });
  const places = paint.drawn.line.map(([x]) => x);
  assert.ok(places.length > 0 && places.every((x) => x > 1 && x < 3), `${places}`);
});
