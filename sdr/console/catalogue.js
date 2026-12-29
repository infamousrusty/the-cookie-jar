// SDR console: bookmarks and band plans, as far as they need no page.
//
// Nothing but arithmetic and text, so all of it is tested without a browser
// (sdr/tests/console/catalogue.test.js).

"use strict";

import { formatFrequency, formatLevel, formatWidth, readFrequency } from "./scale.js";

/** How a channel is received: its name, and the width that it usually has. */
export const MODES = {
  nfm: ["Narrow FM", 12_500],
  wfm: ["Broadcast FM", 200_000],
  am: ["AM", 9_000],
  usb: ["Upper sideband", 2_800],
  lsb: ["Lower sideband", 2_800],
  cw: ["Morse", 500],
};
/** The widths that are in use, and by whom. */
export const WIDTHS = [
  [500, "Morse"], [2_800, "single sideband"], [6_000, "airband"], [9_000, "broadcast AM"],
  [12_500, "narrow FM"], [25_000, "FM"], [200_000, "broadcast FM"],
];
/** What a plan says about who a band is meant for. It is a note, and no legal advice. */
export const RECEPTION = {
  general: "for everybody",
  unsettled: "not settled who may listen",
  private: "not for the public",
};
/** What a list of choices for the mode begins with where none is needed. */
export const modeChoices = (none) => [...(none ? [["", none]] : []), ...Object.entries(MODES).map(([mode, [name]]) => [mode, name])];

/** How a bookmark is received: "Narrow FM, 12.5 kHz, squelch −60.0 dBFS". */
export function channelText({ mode, bandwidth_hz: width, squelch_dbfs: squelch }) {
  const parts = [mode && MODES[mode][0], width && formatWidth(width)];
  if (squelch !== null && squelch !== undefined) parts.push("squelch " + formatLevel(squelch));
  return parts.filter(Boolean).join(", ");
}

// --- finding ---

/** The bookmarks that have every word of `text` in their name, a tag, the note, the mode or the frequency. */
export function found(bookmarks, text) {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return bookmarks;
  return bookmarks.filter((one) => {
    const where = [one.name, ...one.tags, one.note, MODES[one.mode][0], formatFrequency(one.frequency_hz)].join("\n").toLowerCase();
    return words.every((word) => where.includes(word));
  });
}

/** The first band that ends above this frequency. */
function firstAbove(bands, hz) {
  let low = 0;
  let high = bands.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (bands[middle].high_hz > hz) high = middle;
    else low = middle + 1;
  }
  return low;
}

/** The band of a plan that a frequency lies in, or `null`. */
export function bandAt(bands, hz) {
  const band = bands[firstAbove(bands, hz)];
  return band && band.low_hz <= hz ? band : null;
}

/** The bands that a view {centre, span} shows a part of, each with its place in the plan. */
export function bandsIn(bands, { centre, span }) {
  const shown = [];
  for (let at = firstAbove(bands, centre - span / 2); at < bands.length && bands[at].low_hz < centre + span / 2; at += 1) {
    shown.push({ band: bands[at], at });
  }
  return shown;
}

/**
 * The bands with `band` among them, in place of `before` if there is one. Gives
 * {bands}, or {clash} with one that is there already.
 */
export function withBand(bands, band, before = null) {
  const others = bands.filter((one) => one !== before);
  const clash = others.find((one) => one.low_hz < band.high_hz && band.low_hz < one.high_hz);
  return clash ? { clash } : { bands: [...others, band].sort((a, b) => a.low_hz - b.low_hz) };
}

// --- what somebody types ---

/** Tags from a text with commas: small letters, each once. */
export function readTags(text) {
  return [...new Set(text.split(",").map((tag) => tag.trim().replace(/\s+/g, " ").toLowerCase()).filter(Boolean))];
}

/** The first part of `text` that is no tag, or `null`. */
export function wrongTag(tags) {
  if (tags.length > 16) return tags[16];
  return tags.find((tag) => !/^[a-z0-9][a-z0-9 _-]{0,31}$/.test(tag)) ?? null;
}

// --- names on the spectrum ---

/**
 * Which names there is room for, from left to right. `marks` are {x, wide} in that order.
 * Gives the left edge of each, or `null` where the one before it is in the way.
 */
export function placed(marks, width) {
  let taken = -Infinity;
  return marks.map(({ x, wide }) => {
    const left = Math.max(0, Math.min(width - wide, x - wide / 2));
    if (left < taken) return null;
    taken = left + wide;
    return left;
  });
}

// --- files ---

const COLUMNS = ["name", "frequency_hz", "mode", "bandwidth_hz", "squelch_dbfs", "tags", "note", "bookmark_id"];
const NEEDED = ["name", "frequency_hz", "mode"];
/**
 * A spreadsheet takes a cell that begins like this for a formula, and runs it. In many
 * countries it begins a new cell at each semicolon, quotation marks or not.
 */
const RUNS = "[\"\\s]*[=+\\-@＝＋－＠']";
const COMMAND = new RegExp("(^|;)(?=" + RUNS + ")", "g");
const HARMLESS = new RegExp("(^|;)'(?=" + RUNS + ")", "g");

/** A cell that a spreadsheet shows and does not run (CWE-1236). `plainText` takes the signs away again. */
function cell(value) {
  let text = String(value ?? "");
  if (typeof value === "string") text = text.replace(COMMAND, "$1'");
  return /[",;\r\n\t]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

const plainText = (text) => text.replace(HARMLESS, "$1");

/** Bookmarks as a table for a spreadsheet, a line for each (RFC 4180). */
export function toTable(bookmarks) {
  const line = (cells) => cells.map(cell).join(",") + "\r\n";
  // The mark in front tells a spreadsheet that this is UTF-8.
  return "\ufeff" + line(COLUMNS) + bookmarks.map((one) => line(COLUMNS.map((name) => (name === "tags" ? one.tags.join(", ") : one[name])))).join("");
}

/** The rows of a table. `null` if a quote is not closed. */
function rowsOf(text, between) {
  const rows = [];
  let row = [];
  let at = 0;
  while (at < text.length) {
    let value = "";
    if (text[at] === '"') {
      for (at += 1; ; at += 1) {
        const end = text.indexOf('"', at);
        if (end < 0) return null;
        value += text.slice(at, end);
        at = end + 1;
        if (text[at] !== '"') break;
        value += '"';
      }
    }
    const from = at;
    while (at < text.length && text[at] !== between && text[at] !== "\n" && text[at] !== "\r") at += 1;
    row.push(value + text.slice(from, at));
    if (text[at] === between) {
      at += 1;
      if (at < text.length) continue;
      row.push("");
    }
    if (text[at] === "\r" && text[at + 1] === "\n") at += 1;
    at += 1;
    rows.push(row);
    row = [];
  }
  return rows;
}

/** Why a file cannot be read, for the person in front of it. */
export class Unreadable extends Error {}

/**
 * The bookmarks of a table with the names of `COLUMNS` in its first row. They can be in any
 * order, others are left out, and a spreadsheet may have put semicolons or tabs between them.
 */
export function fromTable(text) {
  const plain = text.replace(/^\ufeff/, "");
  const head = plain.split(/[\r\n]/, 1)[0];
  const between = [",", ";", "\t"].sort((a, b) => head.split(b).length - head.split(a).length)[0];
  const rows = rowsOf(plain, between);
  if (!rows?.length) throw new Unreadable(rows ? "The file is empty." : "The table has a quotation mark that is not closed.");
  const names = rows[0].map((name) => name.trim().toLowerCase());
  const missing = NEEDED.filter((name) => !names.includes(name));
  if (missing.length) throw new Unreadable("The first row must name the columns. Missing: " + missing.join(", ") + ".");
  const bookmarks = [];
  rows.slice(1).forEach((row, index) => {
    if (row.every((value) => value.trim() === "")) return;
    const wrong = (column, value) => new Unreadable("Row " + (index + 2) + " has no " + column + " that can be read: " + (value || "nothing") + ".");
    const get = (name) => plainText((row[names.indexOf(name)] ?? "").trim());
    const number = (name, whole) => {
      const value = get(name);
      if (value === "") return null;
      const read = Number(value);
      if (!Number.isFinite(read) || (whole && !Number.isSafeInteger(read))) throw wrong(name, value);
      return read;
    };
    const mode = get("mode").toLowerCase();
    if (!Object.hasOwn(MODES, mode)) throw wrong("mode", get("mode"));
    const one = { name: get("name"), frequency_hz: number("frequency_hz", true), mode, bandwidth_hz: number("bandwidth_hz", true) ?? MODES[mode][1] };
    if (!one.name) throw wrong("name", "");
    if (one.frequency_hz === null) throw wrong("frequency_hz", "");
    const squelch = number("squelch_dbfs", false);
    if (squelch !== null) one.squelch_dbfs = squelch;
    one.tags = readTags(get("tags"));
    one.note = get("note");
    if (get("bookmark_id")) one.bookmark_id = get("bookmark_id");
    bookmarks.push(one);
  });
  return bookmarks;
}

/** The text of a file. Nobody would notice a name with a wrong sign among a thousand. */
export function textOf(bytes) {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw new Unreadable("The file is not written in UTF-8, so its names could be wrong. In a spreadsheet, save it as “CSV UTF-8”.");
  }
}

const KINDS = ["bookmarks", "band_plans", "scan_profiles"];

/** The records of a file of either kind, as {bookmarks, band_plans, scan_profiles}. */
export function readFile(text) {
  if (!/^\ufeff?\s*[{[]/.test(text)) return { bookmarks: fromTable(text), band_plans: [], scan_profiles: [] };
  let data;
  try {
    data = JSON.parse(text.replace(/^\ufeff/, ""));
  } catch {
    throw new Unreadable("The file is damaged: it is no whole JSON.");
  }
  const lists = KINDS.filter((kind) => Array.isArray(data?.[kind]));
  if (!lists.length) throw new Unreadable("There are no bookmarks, band plans or scan profiles in this file.");
  return Object.fromEntries(KINDS.map((kind) => [kind, lists.includes(kind) ? data[kind] : []]));
}

/** "12 bookmarks, 1 band plan", or "nothing". */
export function countText(counts) {
  const names = { bookmarks: "bookmark", band_plans: "band plan", scan_profiles: "scan profile" };
  const parts = KINDS.filter((kind) => counts[kind]).map((kind) => counts[kind].toLocaleString() + " " + names[kind] + (counts[kind] === 1 ? "" : "s"));
  return parts.join(", ") || "nothing";
}

/** Where in the file something is that the platform has refused, from its own words. */
export function placeInFile(detail) {
  const match = /\$\.(bookmarks|band_plans|scan_profiles)\[(\d+)\]/.exec(detail);
  return match ? { bookmarks: "bookmark", band_plans: "band plan", scan_profiles: "scan profile" }[match[1]] + " number " + (Number(match[2]) + 1) : "";
}

/** What a band is, as it was typed. Throws `Unreadable` with what is wrong. */
export function readBand({ low, high, name, service, mode, width, reception }) {
  const [low_hz, high_hz] = [low, high].map(readFrequency);
  if (low_hz === null || high_hz === null) throw new Unreadable("Write its ends as frequencies, such as 118 and 137, or 7000 kHz.");
  if (high_hz <= low_hz) throw new Unreadable("A band must end above its beginning.");
  if (!name.trim()) throw new Unreadable("It needs a name.");
  const band = { low_hz, high_hz, name: name.trim(), service: service.trim(), reception };
  if (mode) band.mode = mode;
  if (width.trim() !== "") {
    const hz = Math.round(Number(width) * 1000);
    if (!(hz >= 1)) throw new Unreadable("The width is no number of kilohertz.");
    band.bandwidth_hz = hz;
  }
  return band;
}
