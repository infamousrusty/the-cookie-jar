import assert from "node:assert/strict";
import test from "node:test";

import { PeakHold } from "./spectrum.js";
import { History, Waterfall, formatAgo, shades } from "./waterfall.js";

const frame = (time, level, more = {}) => ({
  time, interval: 0.04, centre: 100e6, span: 1000, floor: -100, step: 0.5, levels: new Uint8Array(8).fill(level), ...more,
});
/** The highest level of each line, the newest first. */
const seen = (history) => Array.from({ length: history.count }, (_, ago) => history.line(history.newest - ago)?.levels[0] ?? null);

test("darker is weaker, evenly, so that the picture is right without its colours", () => {
  const linear = (part) => (part <= 10.31475 ? part / 3294.6 : ((part / 255 + 0.055) / 1.055) ** 2.4);
  const lightness = ([red, green, blue]) => {
    const light = 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue);
    return light > 0.008856 ? 116 * Math.cbrt(light) - 16 : 903.3 * light;
  };
  const found = shades().map(lightness);
  assert.equal(found.length, 256);
  const even = (found.at(-1) - found[0]) / 255;
  found.slice(1).forEach((light, at) => {
    const step = light - found[at];
    assert.ok(step > -0.35, `falls at ${at}`);
    assert.ok(step < 3 * even, `leaps at ${at}`);
  });
  for (let at = 16; at < 256; at += 1) assert.ok(found[at] > found[at - 16], `not lighter at ${at}`);
  assert.ok(found[0] < 8 && found.at(-1) > 92);
});

test("a line lies where its time is, and a silence stays empty", () => {
  const history = new History();
  history.shape(10, 10);
  history.add(frame(1000, 5));
  history.add(frame(1003.5, 7));
  assert.deepEqual(seen(history), [7, null, null, 5, null, null, null, null, null, null]);
  history.add(frame(1011, 9));
  // The first is older than ten seconds, and is not taken for the line that has its place now.
  assert.deepEqual(seen(history), [9, null, null, null, null, null, null, null, 7, null]);
});

test("a short burst is seen in a long history", () => {
  const history = new History();
  history.shape(600, 600);
  for (let at = 0; at < 75; at += 1) history.add(frame(1000 + at * 0.04, at === 40 ? 200 : 10));
  assert.deepEqual(seen(history).slice(0, 4), [10, 200, 10, null]);
});

test("a line that stands for longer than one of the history fills them all", () => {
  const history = new History();
  history.shape(10, 1);
  assert.equal(history.add(frame(1000, 5, { interval: 0.5 })), null); // the first one: everything is new
  assert.deepEqual(seen(history), [5, 5, 5, 5, 5, null, null, null, null, null]);
  history.add(frame(2000, 6, { interval: 100 }));
  assert.ok(seen(history).every((level) => level === 6));
});

test("what is different after a frame is known, silence included", () => {
  const history = new History();
  history.shape(10, 10);
  history.add(frame(1000, 5));
  assert.deepEqual(history.add(frame(1000.5, 5)), [1000, 1000]);
  assert.deepEqual(history.add(frame(1001, 5)), [1001, 1001]);
  assert.deepEqual(history.add(frame(1005, 5)), [1002, 1005]);
  assert.deepEqual(history.add(frame(1004, 5)), [1004, 1004]);
  assert.equal(history.add(frame(500, 5)), null);
});

/** A canvas of which only the rows are kept: the first pixel of each, or 0 for an empty one. */
class Canvas {
  constructor() {
    this.width = 0;
    this.height = 0;
  }
  set height(rows) { this.rows = new Array((this.size = rows)).fill(0); }
  get height() { return this.size; }
  getContext() { return this; }
  createImageData(width) { return { data: new Uint8ClampedArray(width * 4) }; }
  putImageData({ data }, x, y) { this.rows[y] = data[2]; }
  clearRect(x, y, width, height) { this.rows.fill(0, y, y + height); }
}

test("the picture has what the history has, and nothing from before", (t) => {
  globalThis.document = { createElement: () => new Canvas() };
  t.after(() => delete globalThis.document);
  const water = new Waterfall();
  const nothing = new Proxy({}, { get: (_, name) => (name === "canvas" ? { width: 4, height: 10 } : () => ({ width: 1 })), set: () => true });
  const paper = { context: nothing, canvas: { width: 4, height: 10 }, width: 4, height: 10, colours: {}, scale: 1, unit: 1 };
  const range = { low: -100, high: 0 };
  let view = { centre: 100e6, span: 1000 };
  /** The rows on the canvas, the newest first, as they are painted: dark, light or empty. */
  const painted = () => {
    while (water.paint(paper, { view, range, seconds: 10 }));
    const { newest } = water.history;
    return Array.from({ length: 10 }, (_, ago) => water.picture.rows[water.place(newest - ago)] > 0);
  };
  const kept = () => seen(water.history).map((level) => level !== null);
  water.add(frame(1000, 100));
  for (let at = 1; at < 25; at += 1) {
    water.add(frame(1000 + at, 100, { interval: 1 }));
    assert.deepEqual(painted(), kept());
  }
  assert.ok(painted().every(Boolean));
  // Four seconds of silence are four empty rows, and not the picture of ten seconds ago.
  water.add(frame(1029, 100, { interval: 1 }));
  assert.deepEqual(painted(), [true, false, false, false, false, true, true, true, true, true]);
  assert.deepEqual(painted(), kept());
  // Longer than the whole picture.
  water.add(frame(1100, 100, { interval: 1 }));
  assert.deepEqual(painted(), [true, ...new Array(9).fill(false)]);
  // A clock that is set back.
  water.add(frame(1101, 100, { interval: 9 }));
  assert.ok(painted().slice(0, 9).every(Boolean));
  water.add(frame(300, 100, { interval: 1 }));
  assert.deepEqual(painted(), [true, ...new Array(9).fill(false)]);
  // Another part of the band: nothing was heard there.
  view = { centre: 200e6, span: 1000 };
  assert.ok(!painted().some(Boolean));
  // If there is no time to draw it all at once, what is old is gone all the same.
  view = { centre: 100e6, span: 1000 };
  water.add(frame(309, 100, { interval: 10 }));
  assert.ok(painted().every(Boolean));
  let now = 0;
  t.mock.method(performance, "now", () => (now += 100));
  water.add(frame(200, 100, { interval: 9 }));
  assert.ok(water.paint(paper, { view, range, seconds: 10 }));
  assert.equal(water.picture.rows.filter((row) => row > 0).length, 1);
});

test("the edges of the channel lie where it is received", (t) => {
  globalThis.document = { createElement: () => new Canvas() };
  t.after(() => delete globalThis.document);
  const edges = [];
  const does = { canvas: { width: 100, height: 10 }, moveTo: (x) => edges.push(x), measureText: () => ({ width: 1 }) };
  const context = new Proxy({}, { get: (_, name) => does[name] ?? (() => undefined), set: () => true });
  const paper = { context, canvas: does.canvas, width: 100, height: 10, colours: {}, scale: 1, unit: 1 };
  const view = { centre: 100e6, span: 100 };
  const drawn = (mode) => {
    edges.length = 0;
    new Waterfall().paint(paper, { view, range: { low: -100, high: 0 }, seconds: 10, channel: { hz: 100e6, width: 20, mode } });
    return [...edges];
  };
  assert.deepEqual(drawn("am"), [40.5, 60.5]);
  assert.deepEqual(drawn("usb"), [50.5, 70.5]);
  assert.deepEqual(drawn("lsb"), [30.5, 50.5]);
});

test("another length keeps what was heard", () => {
  const history = new History();
  history.shape(10, 10);
  for (let at = 0; at < 10; at += 1) history.add(frame(1000 + at, at + 1, { interval: 1 }));
  history.shape(10, 20);
  assert.deepEqual(seen(history), [10, 8, 6, 4, 2, null, null, null, null, null]);
  history.shape(20, 20);
  assert.deepEqual(seen(history).slice(0, 11), [10, 10, 8, 8, 6, 6, 4, 4, 2, 2, null]);
  assert.equal(history.shape(20, 20), false);
});

test("each line keeps the frequencies that it was heard at", () => {
  const history = new History();
  history.shape(10, 10);
  history.add(frame(1000, 5));
  history.add(frame(1000.5, 3, { centre: 200e6 }));
  history.add(frame(1001, 4, { centre: 200e6 }));
  assert.deepEqual([0, 1].map((ago) => history.line(history.newest - ago).centre), [200e6, 200e6]);
  // Of two bands in one line the later one is shown whole, and no mixture.
  assert.equal(history.line(1000).levels[0], 3);
});

test("a clock that is set back starts a new history, and a frame that comes late does not", () => {
  const history = new History();
  history.shape(10, 10);
  history.add(frame(1000, 5));
  history.add(frame(1005, 6));
  history.add(frame(1004, 7));
  assert.deepEqual(seen(history).slice(0, 6), [6, 7, null, null, null, 5]);
  history.add(frame(500, 8));
  assert.deepEqual(seen(history), [8, ...new Array(9).fill(null)]);
});

test("ten minutes at 25 frames a second take no more room than their lines", () => {
  const history = new History();
  history.shape(640, 600);
  const rooms = new Set();
  for (let at = 0; at < 40_000; at += 1) {
    history.add(frame(1000 + at * 0.04, at % 256));
    rooms.add(history.line(history.newest).levels);
  }
  assert.equal(rooms.size, 640);
});

test("the peaks are held until they are let go", () => {
  const hold = new PeakHold();
  const first = frame(0, 10);
  hold.add(first);
  first.levels.fill(99);
  hold.add(frame(1, 7));
  hold.add(frame(2, 7, { floor: -99 }));
  const level = () => hold.line.floor + hold.line.levels[0] * 0.5;
  assert.equal(level(), -95);
  hold.add(frame(3, 30));
  hold.add(frame(4, 3));
  assert.equal(level(), -85);
  // Another band has other peaks.
  hold.add(frame(5, 20, { centre: 5 }));
  assert.equal(level(), -90);
  hold.reset();
  assert.equal(hold.line, null);
  // Levels that are written in other steps cannot be compared byte by byte.
  hold.add(frame(6, 50));
  hold.add(frame(7, 2, { step: 1 }));
  assert.deepEqual([hold.line.step, hold.line.levels[0]], [1, 2]);
});

test("a peak is still held after the picture was made closer or wider", () => {
  const hold = new PeakHold();
  const spectrum = (points, at, more) => {
    const levels = new Uint8Array(points).fill(10);
    if (at !== null) levels[at] = 200;
    return { time: 0, interval: 0.04, centre: 100e6, span: 1024, floor: -100, step: 0.5, levels, ...more };
  };
  const high = () => [...hold.line.levels].flatMap((level, at) => (level === 200 ? [at] : []));
  hold.add(spectrum(16, 5));
  // Four points where there was one: the peak is somewhere in them, and as high.
  hold.add(spectrum(64, null));
  assert.deepEqual(high(), [18, 19, 20, 21]);
  // Back and forth does not make it wider.
  for (let count = 0; count < 5; count += 1) {
    hold.add(spectrum(16, null));
    assert.deepEqual(high(), [5]);
    hold.add(spectrum(64, null));
    assert.deepEqual(high(), [18, 19, 20, 21]);
  }
  // A radio that is tuned a little higher still hears a part of it.
  hold.add(spectrum(64, null, { centre: 100e6 + 160 }));
  assert.deepEqual(high(), [8, 9, 10, 11]);
  hold.add(spectrum(64, null, { centre: 100e6 + 5000 }));
  assert.deepEqual(high(), []);
});

test("a time is said as people say it", () => {
  assert.deepEqual([6, 90, 120, 150, 480].map(formatAgo), ["6 s", "90 s", "2 min", "2.5 min", "8 min"]);
});
