// SDR console: the waterfall. What was heard, line by line, the newest on top.
//
// A line stands for a fixed time, and lies where its time is: if nothing came for five
// seconds, five seconds are empty. It shows the strongest of what was heard in its time,
// so a short burst is seen however long the history is. Each line keeps the frequencies
// that it was heard at, and stays there when the radio is tuned.

"use strict";

import { NOTHING, columns, passband, raise, samePoints, xOf } from "./scale.js";
import { crisp, label } from "./surface.js";

/** More lines than this are not kept: with the finest spectrum that is 42 MB. */
const MOST_LINES = 640;
/** Drawing everything again may take this long at a time. The rest follows with the next picture. */
const BUDGET_MS = 8;

/**
 * From the weakest to the strongest: darker to lighter, evenly, so that it is right also
 * without its colours. A test works out the lightness of each step.
 */
const STOPS = [
  [0, "#0b1018"], [0.2, "#152c55"], [0.4, "#1f5c9c"], [0.6, "#2b9ab0"], [0.8, "#8fd38a"], [1, "#fdf6b2"],
];

function rgb(hex) {
  return [1, 3, 5].map((from) => parseInt(hex.slice(from, from + 2), 16));
}

/** 256 colours, each as [red, green, blue]. */
export function shades() {
  const found = [];
  for (let index = 0; index < 256; index += 1) {
    const at = index / 255;
    const next = Math.max(1, STOPS.findIndex(([place]) => place >= at));
    const [from, before] = STOPS[next - 1];
    const [to, after] = STOPS[next];
    const share = (at - from) / (to - from);
    const [a, b] = [rgb(before), rgb(after)];
    found.push(a.map((part, i) => Math.round(part + (b[i] - part) * share)));
  }
  return found;
}

// A pixel as one number, in the order in which every browser's processor has its bytes.
const COLOURS = shades().map(([red, green, blue]) => ((255 << 24) | (blue << 16) | (green << 8) | red) >>> 0);

/** What was heard, by time. */
export class History {
  constructor() {
    this.count = 0;
    this.seconds = 0;
    this.lines = [];
    /** The number of the newest line: the time by the platform's clock, in lines. */
    this.newest = null;
  }

  /** The time that one line stands for, in seconds. */
  get lineTime() {
    return this.seconds / this.count;
  }

  /** So many lines for so many seconds. What is there already is kept as far as it fits. */
  shape(count, seconds) {
    if (count === this.count && seconds === this.seconds) return false;
    const [before, newest, time] = [this.lines, this.newest, this.lineTime];
    this.count = count;
    this.seconds = seconds;
    this.clear();
    if (newest === null) return true;
    for (let number = newest - before.length + 1; number <= newest; number += 1) {
      const line = before[number % before.length];
      if (line && line.number === number) this.put(line, number * time, (number + 1) * time);
    }
    return true;
  }

  clear() {
    this.lines = new Array(this.count).fill(null);
    this.newest = null;
  }

  /** The line with this number, or `null` if nothing was heard then. */
  line(number) {
    const line = this.lines[number % this.count];
    return line && line.number === number ? line : null;
  }

  /**
   * Take in a frame. Gives the numbers of the first and the last line that are different
   * now, and `null` if all of them are.
   */
  add(frame) {
    const before = this.newest;
    const [first, last] = this.put(frame, frame.time, frame.time + frame.interval);
    if (before === null || this.newest < before) return null;
    // Where nothing was heard since the line before, there is something else now: nothing.
    return [Math.min(first, before + 1), last];
  }

  /** Gives the numbers of the lines that this frame is in. */
  put(frame, begin, end) {
    const time = this.lineTime;
    const first = Math.floor(begin / time);
    const last = Math.max(first, Math.ceil(end / time) - 1);
    // The clock of the machine was set back. What is there is of another time.
    if (this.newest !== null && last < this.newest - 1) this.clear();
    for (let number = Math.max(first, last - this.count + 1); number <= last; number += 1) this.mark(frame, number);
    this.newest = Math.max(last, this.newest ?? last);
    return [first, last];
  }

  mark(frame, number) {
    const at = number % this.count;
    const there = this.lines[at];
    if (there && there.number === number && samePoints(there, frame)) {
      raise(there, frame);
      return;
    }
    // The room of a line that is gone is used again, so nothing has to be cleaned up.
    const levels = there && there.levels.length === frame.levels.length ? there.levels : new Uint8Array(frame.levels.length);
    levels.set(frame.levels);
    const { centre, span, floor, step } = frame;
    this.lines[at] = { number, centre, span, floor, step, levels };
  }
}

/** Draws a history on a canvas, and only what has changed. */
export class Waterfall {
  constructor() {
    this.history = new History();
    this.picture = document.createElement("canvas");
    this.context = this.picture.getContext("2d");
    this.view = null;
    this.range = null;
    /** The lines that are not in the picture yet, or not as they are now. */
    this.dirty = new Set();
    this.tables = new Map();
  }

  add(frame) {
    const changed = this.history.add(frame);
    if (!changed) return void this.all();
    const [first, last] = changed;
    for (let number = Math.max(first, last - this.history.count + 1); number <= last; number += 1) this.dirty.add(number);
  }

  clear() {
    this.history.clear();
    this.all();
  }

  all() {
    const { newest, count } = this.history;
    this.dirty.clear();
    this.context.clearRect(0, 0, this.picture.width, this.picture.height);
    if (newest === null) return;
    // The newest first, for the case that not all of it can be drawn at once.
    for (let number = newest; number > newest - count; number -= 1) this.dirty.add(number);
  }

  /** Draw it. Gives whether something is left for the next time. */
  paint(paper, { view, range, seconds, channel }) {
    const { canvas, context, width, height } = paper;
    const thick = Math.ceil(canvas.height / MOST_LINES);
    const count = Math.max(1, Math.floor(canvas.height / thick));
    const reshaped = this.history.shape(count, seconds);
    const resized = this.picture.width !== canvas.width || this.picture.height !== count;
    if (resized) {
      this.picture.width = canvas.width;
      this.picture.height = count;
      this.row = this.context.createImageData(canvas.width, 1);
      this.pixels = new Uint32Array(this.row.data.buffer);
      this.found = new Int16Array(canvas.width);
    }
    const moved = !this.view || this.view.centre !== view.centre || this.view.span !== view.span;
    const changed = !this.range || this.range.low !== range.low || this.range.high !== range.high;
    if (changed) this.tables.clear();
    this.view = { ...view };
    this.range = { ...range };
    if (reshaped || resized || moved || changed) this.all();
    this.draw();

    context.globalAlpha = 1;
    context.fillStyle = paper.colours.ground;
    context.fillRect(0, 0, width, height);
    if (this.history.newest !== null) {
      // The picture is a roll: the newest line is where the oldest was.
      const top = this.place(this.history.newest);
      const high = (rows) => (rows * thick * height) / canvas.height;
      context.imageSmoothingEnabled = false;
      context.drawImage(this.picture, 0, top, canvas.width, count - top, 0, 0, width, high(count - top));
      if (top) context.drawImage(this.picture, 0, 0, canvas.width, top, 0, high(count - top), width, high(top));
    }
    if (channel) this.tuned(paper, view, channel);
    this.times(paper, seconds);
    return this.dirty.size > 0;
  }

  place(number) {
    return this.history.count - 1 - (number % this.history.count);
  }

  draw() {
    const { history } = this;
    const began = performance.now();
    for (const number of this.dirty) {
      this.dirty.delete(number);
      if (number <= history.newest - history.count) continue;
      const line = history.line(number);
      if (line) {
        const table = this.table(line);
        columns(line, this.view, this.found);
        for (let x = 0; x < this.found.length; x += 1) {
          this.pixels[x] = this.found[x] === NOTHING ? 0 : table[this.found[x]];
        }
        this.context.putImageData(this.row, 0, this.place(number));
      } else {
        this.context.clearRect(0, this.place(number), this.picture.width, 1);
      }
      if (performance.now() - began > BUDGET_MS) return;
    }
  }

  /** The colour for each byte of a line. */
  table({ floor, step }) {
    const key = floor + " " + step;
    let table = this.tables.get(key);
    if (!table) {
      const { low, high } = this.range;
      table = Uint32Array.from({ length: 256 }, (_, byte) => {
        const share = (floor + step * byte - low) / (high - low);
        return COLOURS[Math.max(0, Math.min(255, Math.round(share * 255)))];
      });
      if (this.tables.size > 64) this.tables.clear();
      this.tables.set(key, table);
    }
    return table;
  }

  tuned({ context, width, height, scale, colours }, view, channel) {
    context.strokeStyle = colours.tuned;
    context.lineWidth = Math.max(1, Math.round(scale)) / scale;
    context.globalAlpha = 0.6;
    context.beginPath();
    const { hz: middle, width: wide } = passband(channel);
    for (const hz of [middle - wide / 2, middle + wide / 2]) {
      const x = crisp(xOf(hz, view, width), scale);
      context.moveTo(x, 0);
      context.lineTo(x, height);
    }
    context.stroke();
    context.globalAlpha = 1;
  }

  times(paper, seconds) {
    for (let part = 1; part < 5; part += 1) {
      label(paper, formatAgo((seconds * part) / 5), 0, (paper.height * part) / 5);
    }
  }
}

/** "12 s", "2 min". */
export function formatAgo(seconds) {
  return seconds < 120 ? Math.round(seconds) + " s" : +(seconds / 60).toFixed(1) + " min";
}
