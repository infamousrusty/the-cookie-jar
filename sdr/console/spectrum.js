// SDR console: the spectrum, drawn on its canvas.
//
// Everything on it is also there as text: the scale in the frequency field, the levels
// and the strongest signals below the picture (live.js).

"use strict";

import { bandsIn, placed } from "./catalogue.js";
import {
  NOTHING, columns, formatFrequency, formatLevel, frequencyMarks, levelMarks, levelOf, onto, passband, pointAt, raise, rounded, samePoints, xOf,
} from "./scale.js";
import { crisp, label } from "./surface.js";

/** Room for the frequencies below the picture, for text of 12 pixels. */
const SCALE = 20;
/** Room for the band plan below that. */
const PLAN = 18;
/** How far from the top the names of the bookmarks stand. Those of the markers are above them. */
const NAMES = 27;

/** The highest level of each point since the last reset. */
export class PeakHold {
  constructor() {
    this.line = null;
  }

  /** Take in a frame. One with other points, after a zoom or a move, goes on from here. */
  add(frame) {
    if (!this.line || this.line.step !== frame.step) {
      const { centre, span, floor, step, levels } = frame;
      this.line = { centre, span, floor, step, levels: Uint8Array.from(levels) };
      return;
    }
    if (!samePoints(this.line, frame)) this.line = onto(this.line, frame);
    raise(this.line, frame);
  }

  reset() {
    this.line = null;
  }
}

/**
 * Draw all of it. `what` is {frame, hold, view, range, channel, squelch, markers, bookmarks,
 * bands, peaks, pointer}. Everything but the view and the range can be missing. Gives where
 * the names of the bookmarks are, as {bookmark, left, right, top, bottom}.
 */
export function paintSpectrum(paper, what) {
  const { context, width, height, colours, scale, unit } = paper;
  const { view, range } = what;
  const scaled = height - (what.bands?.length ? PLAN * unit : 0);
  const bottom = scaled - SCALE * unit;
  const yOf = (level) => (1 - (level - range.low) / (range.high - range.low)) * bottom;
  const place = { paper, view, range, bottom, scaled, yOf, x: (hz) => xOf(hz, view, width) };

  context.globalAlpha = 1;
  context.fillStyle = colours.ground;
  context.fillRect(0, 0, width, height);
  grid(place);
  if (what.channel) shade(place, passband(what.channel));
  context.save();
  context.beginPath();
  context.rect(0, 0, width, bottom);
  context.clip();
  if (what.hold) outline(place, what.hold, colours.hold, null);
  if (what.frame) {
    outline(place, what.frame, colours.line, colours.fill);
    dashed(place, 0, width, what.frame.noise, colours.noise);
  }
  if (what.channel && what.squelch !== null && what.squelch !== undefined) {
    const { hz, width: wide } = passband(what.channel);
    dashed(place, place.x(hz - wide / 2), place.x(hz + wide / 2), what.squelch, colours.squelch);
  }
  context.restore();
  for (const peak of what.peaks || []) triangle(place, peak);
  levels(place);
  const shown = names(place, what.bookmarks || []);
  (what.markers || []).forEach((marker) => {
    if (Math.abs(marker.hz - view.centre) > view.span / 2) return;
    upright(place, marker.hz, colours.mark, bottom);
    label(paper, marker.name, place.x(marker.hz), 10 * paper.unit, { align: "centre", ink: colours.mark });
  });
  if (what.channel) upright(place, what.channel.hz, colours.tuned, bottom);
  if (what.pointer !== null && what.pointer !== undefined) hover(place, what.pointer, what.frame);
  context.strokeStyle = colours.faint;
  context.lineWidth = 1 / scale;
  context.beginPath();
  context.moveTo(0, crisp(bottom, scale));
  context.lineTo(width, crisp(bottom, scale));
  context.stroke();
  if (what.bands?.length) plan(place, what.bands);
  return shown;
}

function grid({ paper, view, bottom, scaled, range, yOf, x }) {
  const { context, width, colours, scale, unit } = paper;
  context.strokeStyle = colours.faint;
  context.lineWidth = 1 / scale;
  context.beginPath();
  for (const level of levelMarks(range.low, range.high, bottom, 28 * unit)) {
    const y = crisp(yOf(level), scale);
    context.moveTo(0, y);
    context.lineTo(width, y);
  }
  const low = view.centre - view.span / 2;
  const marks = frequencyMarks(low, low + view.span, width, 84 * unit);
  for (const { hz } of marks) {
    const at = crisp(x(hz), scale);
    context.moveTo(at, 0);
    context.lineTo(at, bottom);
  }
  context.stroke();
  context.fillStyle = colours.ink;
  context.textAlign = "center";
  for (const { hz, label: text } of marks) {
    const half = context.measureText(text).width / 2;
    if (x(hz) - half >= 0 && x(hz) + half <= width) context.fillText(text, x(hz), (bottom + scaled) / 2);
  }
}

/** The levels stand in the picture, at its left edge: beside it they would take room from it. */
function levels({ paper, range, bottom, yOf }) {
  const { context, colours, unit } = paper;
  context.textAlign = "left";
  for (const level of levelMarks(range.low, range.high, bottom, 28 * unit)) {
    const y = yOf(level);
    if (y > 8 * unit && y < bottom - 8 * unit) label(paper, String(level).replace("-", "−"), 0, y, { ink: colours.ink });
  }
}

function shade({ paper, bottom, x }, { hz, width: wide }) {
  const { context, colours } = paper;
  const left = x(hz - wide / 2);
  context.fillStyle = colours.band;
  // Also a very narrow one can be seen.
  context.fillRect(left, 0, Math.max(1, x(hz + wide / 2) - left), bottom);
}

function outline({ paper, view, yOf, bottom }, line, stroke, fill) {
  const { context, width, scale } = paper;
  const across = Math.round(width * scale);
  const found = columns(line, view, new Int16Array(across));
  context.beginPath();
  let drawn = false;
  let begun = 0;
  const close = (x) => {
    if (!fill || !drawn) return;
    context.lineTo(x, bottom);
    context.lineTo(begun, bottom);
  };
  // The line itself first, and what is below it after that, from the same path.
  const trace = () => {
    drawn = false;
    for (let column = 0; column < across; column += 1) {
      const x = (column + 0.5) / scale;
      if (found[column] === NOTHING) {
        close(x);
        drawn = false;
        continue;
      }
      const y = yOf(levelOf(line, found[column]));
      if (drawn) context.lineTo(x, y);
      else context.moveTo(x, y);
      if (!drawn) begun = x;
      drawn = true;
    }
  };
  if (fill) {
    trace();
    close(width);
    context.fillStyle = fill;
    context.fill();
    fill = null;
    context.beginPath();
  }
  trace();
  context.strokeStyle = stroke;
  context.lineWidth = Math.max(1, Math.round(1.25 * scale)) / scale;
  context.lineJoin = "round";
  context.stroke();
}

function dashed({ paper, yOf }, from, to, level, colour) {
  const { context, scale } = paper;
  context.strokeStyle = colour;
  context.lineWidth = Math.round(1.5 * scale) / scale;
  context.setLineDash([6, 4]);
  context.beginPath();
  context.moveTo(from, yOf(level));
  context.lineTo(to, yOf(level));
  context.stroke();
  context.setLineDash([]);
}

/** The bookmarks: a short line at the top for each, and its name where there is room. */
function names({ paper, view, x }, bookmarks) {
  const { context, unit, width, colours } = paper;
  const half = view.span / 2;
  const marks = bookmarks
    .filter((one) => Math.abs(one.frequency_hz - view.centre) <= half)
    .map((bookmark) => ({ bookmark, x: x(bookmark.frequency_hz), wide: context.measureText(bookmark.name).width + 8 * unit }));
  const lefts = placed(marks, width);
  return marks.map((mark, at) => {
    upright({ paper, x }, mark.bookmark.frequency_hz, colours.saved, (NAMES - 8) * unit);
    const left = lefts[at];
    if (left === null) return null;
    label(paper, mark.bookmark.name, left, NAMES * unit, { ink: colours.saved });
    return { bookmark: mark.bookmark, left, right: left + mark.wide, top: (NAMES - 9) * unit, bottom: (NAMES + 9) * unit };
  }).filter(Boolean);
}

/** The band plan, at the bottom: a block for each band, with its name where there is room. */
function plan({ paper, view, scaled, x }, bands) {
  const { context, unit, width, height, colours, scale } = paper;
  for (const { band, at } of bandsIn(bands, view)) {
    const left = Math.max(0, x(band.low_hz));
    const right = Math.min(width, x(band.high_hz));
    // Neighbours differ by their place in the plan, so a band looks the same wherever it is.
    context.fillStyle = at % 2 ? colours.other : colours.one;
    context.fillRect(left, scaled, Math.max(1 / scale, right - left), height - scaled);
    const text = shortened(context, band.name, right - left - 6 * unit);
    if (!text) continue;
    context.fillStyle = colours.ink;
    context.textAlign = "center";
    context.fillText(text, (left + right) / 2, (scaled + height) / 2);
  }
}

/** As much of a text as there is room for, or nothing if that is too little to be read. */
export function shortened(context, text, room) {
  const fits = (part) => context.measureText(part).width <= room;
  if (fits(text)) return text;
  const signs = [...text];
  const part = (end) => signs.slice(0, end).join("").trimEnd() + "…";
  let shown = 3;
  // There can be thousands of bands without room for a name, and each picture asks again.
  if (signs.length <= shown || !fits(part(shown))) return "";
  for (let more = signs.length; more - shown > 1; ) {
    const middle = (shown + more) >> 1;
    if (fits(part(middle))) shown = middle;
    else more = middle;
  }
  return part(shown);
}

function upright({ paper, x }, hz, colour, to) {
  const { context, scale } = paper;
  context.strokeStyle = colour;
  context.lineWidth = Math.max(1, Math.round(scale)) / scale;
  context.beginPath();
  context.moveTo(crisp(x(hz), scale), 0);
  context.lineTo(crisp(x(hz), scale), to);
  context.stroke();
}

function triangle({ paper, view, yOf, x, bottom }, peak) {
  if (Math.abs(peak.hz - view.centre) > view.span / 2) return;
  const { context, unit, colours } = paper;
  const at = x(peak.hz);
  const y = Math.max(12 * unit, Math.min(bottom, yOf(peak.level)) - 6 * unit);
  context.fillStyle = colours.ink;
  context.beginPath();
  context.moveTo(at, y);
  context.lineTo(at - 4 * unit, y - 7 * unit);
  context.lineTo(at + 4 * unit, y - 7 * unit);
  context.fill();
}

/** What lies under the pointer: its frequency, and how strong it is there. */
function hover({ paper, view, x, bottom }, hz, frame) {
  const { colours, unit } = paper;
  const point = frame ? pointAt(frame, hz) : null;
  const level = point === null ? "" : "  " + formatLevel(levelOf(frame, frame.levels[point]));
  upright({ paper, x }, hz, colours.faint, bottom);
  label(paper, formatFrequency(rounded(hz, view.span / paper.width)) + level, x(hz), bottom - 12 * unit, { align: "centre" });
}
