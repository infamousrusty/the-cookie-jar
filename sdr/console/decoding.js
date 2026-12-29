// SDR console: decoders, and what they understood, in words.
//
// Nothing here knows a decoder. The platform says of each what it can tell, and the name of
// a field says what it is and in which unit, so a new decoder needs no new page. All of it is
// tested without a browser (sdr/tests/console/decoding.test.js).

"use strict";

import { errorText } from "./errors.js";
import { formatFrequency, formatLevel } from "./scale.js";

/** The end of the name of a field, and its unit. The longer ones come first. */
const UNITS = [
  ["_ug_m3", "µg/m³"], ["_ft_min", "ft/min"], ["_percent", "%"], ["_mm_h", "mm/h"], ["_m_s", "m/s"], ["_dbfs", "dBFS"],
  ["_hpa", "hPa"], ["_lux", "lx"], ["_ppm", "ppm"], ["_deg", "°"], ["_khz", "kHz"], ["_hz", "Hz"], ["_db", "dB"], ["_mm", "mm"],
  ["_km", "km"], ["_kn", "kn"], ["_ft", "ft"], ["_c", "°C"], ["_m", "m"], ["_v", "V"], ["_s", "s"],
];
/** Parts of names that are written in a way of their own. */
const WRITTEN = { uv: "UV", co2: "CO₂", pm2: "PM2", pm10: "PM10", ok: "OK" };
/** How a decoder is, in words, and the look of it. */
const STATES = {
  stopped: ["off", ""],
  starting: ["starts", ""],
  running: ["works", "ok"],
  paused: ["waits", "warn"],
  restarting: ["starts again", "warn"],
  failed: ["does not work", "warn"],
};
/** Why a decoder is as it is, besides the codes of errors.js. */
const REASONS = {
  taken_by_person: "A person has the radio, and it is tuned to another place. The decoder goes on by itself.",
  taken_by_decoder: "Another decoder has the radio, and one radio cannot hear both places at once.",
  no_decoder: "The program for this does not run on the machine with the radio.",
  no_room: "The machine with the radio decodes this for as many radios as it can. It goes on as soon as another one is switched off.",
  too_slow: "The program does not keep up with the radio, or it hangs.",
  too_many_restarts: "The program has ended too often within an hour. Start it again when you know why.",
  decoder_ended: "The program has ended by itself, and is started again.",
  decoder_missing: "The program is not installed on the machine with the radio.",
  cannot_start: "The program could not be started.",
  notice_needed: "Nobody has accepted the notice about decoding, so it does nothing.",
};
/** What one thing said longer ago than this is not put beside what it says now. */
const TOGETHER_MS = 10 * 60_000;

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

/** A word of the platform to read: "weather_station" is "Weather station". */
export const wordsOf = (slug) => capital(slug.split("_").map((part) => WRITTEN[part] ?? part).join(" "));

/** The name of a field, and its unit: "wind_from_deg" is ["Wind from", "°"]. */
export function fieldName(name) {
  const [end, unit] = UNITS.find(([suffix]) => name.length > suffix.length && name.endsWith(suffix)) ?? ["", ""];
  // "2_5" is a number.
  const rest = name.slice(0, name.length - end.length).replace(/(\d)_(\d)/g, "$1.$2");
  return [capital(rest.split("_").map((part) => part.replace(/^[a-z]+\d*/, (word) => WRITTEN[word] ?? word)).join(" ")), unit];
}

/** A number with as many digits as it has, but no more than four after the point. */
const figure = (value) => value.toLocaleString([], { maximumFractionDigits: 4 }).replace("-", "−");

function valueText(value, unit) {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value !== "number") return String(value).replaceAll("_", " ").trim();
  return figure(value) + (unit === "" ? "" : unit === "°" ? "°" : " " + unit);
}

/** "51.5010° N, 0.1416° W" */
export function whereText(latitude, longitude) {
  const part = (value, plus, minus) => Math.abs(value).toFixed(4) + "° " + (value < 0 ? minus : plus);
  return part(latitude, "N", "S") + ", " + part(longitude, "E", "W");
}

/** What is told, as pairs to read. Both halves of a position are one. */
export function fieldTexts(fields) {
  const pairs = [];
  const { latitude, longitude } = fields;
  const placed = typeof latitude === "number" && typeof longitude === "number";
  if (placed) pairs.push(["Position", whereText(latitude, longitude)]);
  for (const [name, value] of Object.entries(fields)) {
    if (placed && (name === "latitude" || name === "longitude")) continue;
    const [label, unit] = fieldName(name);
    pairs.push([label, valueText(value, unit)]);
  }
  return pairs;
}

export const decoderState = ({ state }) => STATES[state] ?? [state, ""];

/** Why it is like that, or nothing. */
export function decoderReason({ enabled, reason, error }) {
  const code = reason ?? error;
  if (!code || !enabled) return "";
  return Object.hasOwn(REASONS, code) ? REASONS[code] : errorText(code);
}

/** The place of a decoder by the name that its kind has for it. */
export function placeName(kind, hz) {
  return kind?.places.find((place) => place.frequency_hz === hz)?.name ?? formatFrequency(hz);
}

/** Whether a decoder of this kind tells where something is, so that an area makes sense. */
export const tellsPlaces = (kind) => Boolean(kind?.subjects.some(({ fields }) => fields.includes("latitude")));

/** "50 km round 51.5010° N, 0.1416° W" */
export const areaText = (area) => (area ? figure(area.radius_km) + " km round " + whereText(area.latitude, area.longitude) : "");

/** From what was typed, an area, or null if nothing was. */
export function readArea({ latitude, longitude, radius }) {
  const typed = [latitude, longitude, radius].map((text) => text.trim());
  if (typed.every((text) => text === "")) return null;
  const [north, east, km] = typed.map((text) => (text === "" ? NaN : Number(text.replace(",", "."))));
  if (!(Math.abs(north) <= 90 && Math.abs(east) <= 180 && km > 0 && km <= 1000)) {
    throw new Error("An area needs a latitude, a longitude and a distance of up to 1,000 km. For everything, leave all three empty.");
  }
  return { latitude: north, longitude: east, radius_km: km };
}

/** More than this part of the messages near the limit of the radio means too much gain. */
const TOO_MANY_STRONG = 0.05;
/** With fewer messages than this the share of anything says little. */
const ENOUGH = 50;

/** How well a decoder receives, in words, or nothing if its program does not say. */
export function receptionText(reception) {
  if (!reception) return "";
  const { seconds, messages, positions, senders, signal_dbfs: signal, noise_dbfs: noise, too_strong: strong } = reception;
  const parts = [figure(messages) + " messages in " + figure(Math.round(seconds)) + " s, " + figure(positions) + " with a position", figure(senders) + (senders === 1 ? " sender" : " senders")];
  if (typeof signal === "number") parts.push("level " + formatLevel(signal) + (typeof noise === "number" ? ", " + figure(Math.round((signal - noise) * 10) / 10) + " dB above the noise" : ""));
  const share = strong / messages;
  if (messages >= ENOUGH && share > TOO_MANY_STRONG) parts.push(figure(Math.round(share * 100)) + " % are too strong, and with a lower gain more may be heard");
  return parts.join("; ");
}

/** How strong something was, and how clear if that was measured. */
export function strengthText({ level_dbfs: level, snr_db: clear }) {
  if (typeof level !== "number") return "";
  return formatLevel(level) + (typeof clear === "number" ? ", " + figure(Math.round(clear * 10) / 10) + " dB above the noise" : "");
}

// --- things ---

/**
 * What tells one thing from another. Some have no name of their own that could be told, only
 * that there was one of its sort; these are one thing as long as they say the same.
 */
export function thingOf(result) {
  return JSON.stringify([result.decoder_id, result.subject_kind, result.subject || result.fields]);
}

/** What a thing is called here. */
export function nameOf({ subject_kind: kind, subject, id_mode: mode, fields }) {
  if (mode === "plain") return String(fields.call_sign ?? fields.name ?? "").replaceAll("_", " ").trim() || subject.toUpperCase();
  const model = fields.model ?? wordsOf(kind);
  // Enough of the code to tell two of the same model apart.
  return subject ? model + " · " + subject.slice(0, 4) : model;
}

/**
 * The things that the decoders hear, each once, with the newest of everything that it said.
 * No more than `most` of them are kept.
 */
export class Things {
  constructor(most = 500) {
    this.most = most;
    this.known = new Map();
  }

  clear() {
    this.known.clear();
  }

  /** The results may come in any order, and more than once. */
  add(results) {
    for (const result of results) {
      const key = thingOf(result);
      const before = this.known.get(key);
      if (!before) {
        this.known.set(key, { key, last: result, fields: result.fields });
        continue;
      }
      if (before.last.result_id === result.result_id) continue;
      const [older, newer] = before.last.result_id < result.result_id ? [before, { last: result, fields: result.fields }] : [{ last: result, fields: result.fields }, before];
      const near = Date.parse(newer.last.heard_at) - Date.parse(older.last.heard_at) <= TOGETHER_MS;
      this.known.set(key, { key, last: newer.last, fields: near ? { ...older.fields, ...newer.fields } : newer.fields });
    }
    if (this.known.size <= this.most) return;
    const oldest = [...this.known.values()].sort((a, b) => (a.last.result_id < b.last.result_id ? -1 : 1));
    for (const { key } of oldest.slice(0, this.known.size - this.most)) this.known.delete(key);
  }

  /** What a decoder that is gone has said stays stored, and is not shown here. */
  without(isThere) {
    for (const [key, { last }] of this.known) if (!isThere(last.decoder_id)) this.known.delete(key);
  }

  /** By sort and name, so that a line stays where it is while it changes. */
  list() {
    const by = (one) => [one.last.subject_kind, nameOf({ ...one.last, fields: one.fields }), one.key].join("\0");
    return [...this.known.values()].map((one) => [by(one), one]).sort(([a], [b]) => (a < b ? -1 : 1)).map(([, one]) => one);
  }
}
