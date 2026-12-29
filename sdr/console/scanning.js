// SDR console: scans and signals in words, and scan profiles as somebody types them.
//
// Nothing but arithmetic and text, so all of it is tested without a browser
// (sdr/tests/console/scanning.test.js).

"use strict";

import { Unreadable } from "./catalogue.js";
import { errorText } from "./errors.js";
import { formatFrequency, formatLevel, formatWidth, megahertz, readFrequency, rounded } from "./scale.js";

/** What a scan goes through. */
export const SCAN_MODES = {
  activity: "Search for any signal",
  range: "Channel by channel",
  bookmarks: "Bookmarks",
};
/** What ends a stay with a signal. */
export const RESUMES = {
  silence: "When the signal has been away for a while",
  time: "After a while, whether it is over or not",
  person: "When somebody lets the scan go on",
};
/** Why a scan is as it is, besides the codes of errors.js. */
const REASONS = {
  taken_by_person: "A person has the radio. The scan goes on by itself when it is free again.",
  taken_by_decoder: "A decoder has the radio. The scan goes on by itself when it is free again.",
  paused: "Somebody has paused it.",
  stopped: "Stopped by a person.",
  priority: "It looks at a priority channel.",
  no_scanner: "The scanner does not run. The scan goes on by itself when it does.",
};
/** What a profile holds that nobody has changed. The platform has the same (contracts/scanning.py). */
const DETECTION = { threshold: "above_noise", above_noise_db: 10, fixed_dbfs: null, hysteresis_db: 3, noise_time_s: 5, narrowest_hz: null };
const TIMING = { settle_s: 0.02, measure_s: 0.1, hold_limit_s: 30, resume_after_s: 2, resume: "silence" };
export const FRESH = { name: "", mode: "activity", ranges: [], bookmarks: [], priority: [], lockouts: [], detection: DETECTION, timing: TIMING, repeat: true };

/** How long, to read: "0.65 s", "41 s", "12 min 5 s", "3 h 10 min". */
export function formatDuration(seconds) {
  if (seconds < 9.95) return Number(seconds.toPrecision(2)) + " s";
  const whole = Math.round(seconds);
  if (whole < 60) return whole + " s";
  if (whole < 3600) return Math.floor(whole / 60) + " min" + (whole % 60 ? " " + (whole % 60) + " s" : "");
  const minutes = Math.round(whole / 60);
  return Math.floor(minutes / 60) + " h" + (minutes % 60 ? " " + (minutes % 60) + " min" : "");
}

const count = (number, one, many = one + "s") => number.toLocaleString() + " " + (number === 1 ? one : many);

// --- scans ---

/** Whether the scan stays with a signal at this moment. */
export const stays = ({ state, reason, event_id: signal }) => ["signal_detected", "holding"].includes(state) && reason !== "paused" && Boolean(signal);
export const isPaused = ({ state, reason }) => state === "holding" && reason === "paused";
export const isOver = ({ state }) => state === "completed" || state === "failed";

/** How a scan is, in words, and the look of it. */
export function scanState(job) {
  if (isPaused(job)) return ["paused", "warn"];
  if (stays(job)) return ["stays with a signal", "ok"];
  if (job.state === "idle" || job.state === "loading_profile") return ["begins", ""];
  // Every scan asks for its radio at the start, and mostly has it at once.
  if (job.state === "acquiring_receiver") return job.reason ? ["waits", "warn"] : ["begins", ""];
  if (job.state === "completed") return ["over", ""];
  if (job.state === "failed") return ["cannot go on", "warn"];
  return ["scans", "ok"];
}

/** Why it is like that, or nothing. */
export function scanReason({ reason, state }) {
  // Priority channels come and go faster than anybody reads.
  if (!reason || (reason === "priority" && state !== "holding")) return "";
  return Object.hasOwn(REASONS, reason) ? REASONS[reason] : errorText(reason);
}

/** A share without ever making a whole of what is not one. */
function percent(share) {
  const value = share * 100;
  if (value > 0 && value < 0.1) return "less than 0.1 %";
  return (value < 10 || value > 99 ? Math.floor(value * 10) / 10 : Math.floor(value)) + " %";
}

/**
 * How much of all there was it has listened to. A radio that moves from place to place
 * misses what happens elsewhere, and nothing here may say otherwise.
 */
export function heardText({ heard_share: share, windows }) {
  if (share === null || share === undefined) return "not known before the first round is over";
  if (share === 1) return "everything, without a break";
  if (share === 0) return "0 % that is certain. Perhaps nobody has shown that such a radio receives there";
  if (windows === 1) return percent(share) + " of the time";
  return percent(share) + " of all there was. The radio moves, and hears one place at a time";
}

/** Where the radio is. A signal is not known to the last hertz. */
export function placeText(job) {
  if (job.position_hz === null || job.position_hz === undefined) return "";
  return formatFrequency(stays(job) ? rounded(job.position_hz, 100) : job.position_hz);
}

/** "4 places in 0.65 s". */
export function roundText({ windows, round_s: seconds }) {
  if (!windows) return "";
  return count(windows, "place") + (seconds === null || seconds === undefined ? "" : " in " + formatDuration(seconds));
}

// --- signals ---

/** The time of day, with the day if it is another one than today. */
export function formatMoment(text, today = new Date()) {
  const at = new Date(text);
  const time = at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return at.toDateString() === today.toDateString() ? time : at.toLocaleDateString([], { day: "numeric", month: "short" }) + ", " + time;
}

/** How long a signal has lasted, as far as anybody knows. */
export function lastedText({ started_at: begin, ended_at: end, heard_s: heard, cut_start: cutStart, cut_end: cutEnd }) {
  // While it goes on the platform says so once a minute, so any figure would be an old one.
  if (!end) return cutStart ? "goes on, and began earlier" : "goes on";
  const seconds = Math.max(0, (Date.parse(end) - Date.parse(begin)) / 1000);
  const text = (cutStart || cutEnd ? "longer than " : "") + formatDuration(seconds);
  // The scan was elsewhere in between, so it can have been away.
  return heard < 0.9 * seconds - 0.1 ? text + ", heard for " + formatDuration(heard) : text;
}

/** The parts of a signal to read, each by its name. */
export function signalText(event) {
  const { frequency_hz: hz, bandwidth_hz: width, peak_dbfs: peak, noise_dbfs: noise, overload } = event;
  return {
    began: formatMoment(event.started_at),
    lasted: lastedText(event),
    frequency: formatFrequency(rounded(hz, Math.max(1, width / 10))),
    width: formatWidth(rounded(width, Math.max(1, width / 10))),
    level: formatLevel(peak) + (overload ? ", overloaded" : ""),
    above: formatLevel(peak - noise, "dB"),
  };
}

/** Whether a signal is one of those that were asked for with `{device_id, job_id, low_hz, high_hz}`. */
export function isWanted(event, query) {
  return (
    (!query.device_id || event.device_id === query.device_id) &&
    (!query.job_id || event.job_id === query.job_id) &&
    (query.low_hz === undefined || event.frequency_hz >= query.low_hz) &&
    (query.high_hz === undefined || event.frequency_hz <= query.high_hz)
  );
}

/** What to pass over so that this signal does not come again. */
export function lockoutOf({ frequency_hz: hz, bandwidth_hz: width = 0 }) {
  const half = Math.ceil(width / 2);
  return { low_hz: Math.max(0, hz - half), high_hz: hz + half };
}

/** "118.000 MHz to 137.000 MHz", or the one frequency. */
export const spanText = ({ low_hz: low, high_hz: high }) => (low === high ? formatFrequency(low) : formatFrequency(low) + " to " + formatFrequency(high));

// --- profiles ---

/** What a profile goes through: "118.000 MHz to 137.000 MHz in 2,280 channels". */
export function whatText({ mode, ranges, bookmarks, priority }) {
  const parts = ranges.slice(0, 2).map((one) => {
    if (mode !== "range") return spanText(one);
    return spanText(one) + " in " + count(Math.floor((one.high_hz - one.low_hz) / one.step_hz) + 1, "channel");
  });
  if (ranges.length > 2) parts.push(count(ranges.length - 2, "more range"));
  if (bookmarks.length) parts.push(count(bookmarks.length, "bookmark"));
  if (priority.length) parts.push(count(priority.length, "priority channel"));
  return parts.join(", ");
}

/** How long it stays with a signal. */
export function stayText({ resume, resume_after_s: after, hold_limit_s: limit }) {
  if (resume === "time") return after === 0 ? "does not stay" : formatDuration(Math.min(after, limit ?? after));
  const most = limit === null || limit === undefined ? "" : ", " + formatDuration(limit) + " at most";
  return (resume === "person" ? "until somebody lets it go on" : "until it has been away for " + formatDuration(after)) + most;
}

/** Lockouts as lines of text, and back. */
export const writeLockouts = (lockouts) => lockouts.map(({ low_hz: low, high_hz: high }) => megahertz(low) + (low === high ? "" : " to " + megahertz(high))).join("\n");

export function readLockouts(text) {
  return text.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
    const ends = line.split(/\s+to\s+|\s*[–-]\s*/i).map(readFrequency);
    if (ends.length > 2 || ends.includes(null)) throw new Unreadable("“" + line + "” cannot be locked out. Write a frequency, or two with “to” between them.");
    const [low_hz, high_hz = low_hz] = ends;
    if (high_hz < low_hz) throw new Unreadable("“" + line + "” ends below its beginning.");
    return { low_hz, high_hz };
  });
}

/** A number as it was typed. `empty` is what nothing stands for; without it there must be one. */
export function readNumber(text, what, low, high, empty) {
  const typed = text.trim().replace("−", "-");
  if (typed === "" && empty !== undefined) return empty;
  const value = typed === "" ? NaN : Number(typed);
  if (!(low <= value && value <= high)) {
    const limit = [low, high].map((one) => String(one).replace("-", "−"));
    throw new Unreadable(what + " must be a number from " + limit[0] + " to " + limit[1] + (empty === undefined ? "." : ", or nothing."));
  }
  return value;
}

/** A range as it was typed: `{low, high, step, width, mode}`. */
function readRange(typed, at, scan) {
  const which = "Range " + (at + 1);
  const [low_hz, high_hz] = [typed.low, typed.high].map(readFrequency);
  if (low_hz === null || high_hz === null) throw new Unreadable(which + ": write its ends as frequencies, such as 118 and 137, or 7000 kHz.");
  if (high_hz <= low_hz) throw new Unreadable(which + " must end above its beginning.");
  const hertz = (text, what) => Math.round(readNumber(text, which + ": the " + what, 0.001, 1_000_000) * 1000);
  const range = { low_hz, high_hz, mode: typed.mode, bandwidth_hz: hertz(typed.width, "width") };
  return scan === "range" ? { ...range, step_hz: hertz(typed.step, "step") } : range;
}

/** The profile that somebody has typed. Throws `Unreadable` with what is wrong. */
export function readProfile(typed) {
  const name = typed.name.trim();
  if (!name) throw new Unreadable("It needs a name.");
  const { mode } = typed;
  const profile = { name, mode, ranges: [], bookmarks: [], repeat: typed.repeat };
  if (mode === "bookmarks") {
    if (!typed.bookmarks.length) throw new Unreadable("Tick at least one bookmark.");
    if (typed.bookmarks.length > 1000) throw new Unreadable("A scan goes through 1,000 bookmarks at most.");
    profile.bookmarks = typed.bookmarks;
  } else {
    if (!typed.ranges.length) throw new Unreadable("It needs a range.");
    profile.ranges = typed.ranges.map((one, at) => readRange(one, at, mode));
  }
  profile.priority = typed.priority.map(({ bookmark_id, every }) => {
    if (!bookmark_id) throw new Unreadable("Choose a bookmark for each priority channel, or remove it.");
    return { bookmark_id, every_s: readNumber(every, "The time between two looks at a priority channel", 0.5, 3600) };
  });
  profile.lockouts = readLockouts(typed.lockouts);
  const fixed = typed.threshold === "fixed";
  const narrowest = readNumber(typed.narrowest, "The narrowest signal", 0.001, 1_000_000, null);
  profile.detection = {
    threshold: typed.threshold,
    above_noise_db: fixed ? DETECTION.above_noise_db : readNumber(typed.above, "The level above the noise", 1, 100),
    fixed_dbfs: fixed ? readNumber(typed.level, "The fixed level", -200, 20) : null,
    hysteresis_db: readNumber(typed.hysteresis, "How far a signal may fall", 0, 40),
    noise_time_s: readNumber(typed.noiseTime, "The time of the noise", 0.1, 600),
    narrowest_hz: narrowest === null ? null : Math.round(narrowest * 1000),
  };
  const person = typed.resume === "person";
  profile.timing = {
    settle_s: readNumber(typed.settle, "The wait after tuning", 0, 5000) / 1000,
    measure_s: readNumber(typed.measure, "The time for each place", 10, 60_000) / 1000,
    resume: typed.resume,
    resume_after_s: person ? TIMING.resume_after_s : readNumber(typed.after, "The time before the scan goes on", 0, 3600),
    hold_limit_s: readNumber(typed.limit, "The longest stay", 0.1, 86_400, null),
  };
  return profile;
}

/** What stands in the fields for a profile: the other way round. */
export function writeProfile(profile) {
  const { detection, timing } = profile;
  const kilohertz = (hz) => (hz === null || hz === undefined ? "" : String(hz / 1000));
  const milliseconds = (seconds) => String(Math.round(seconds * 1e6) / 1000);
  const text = (value) => (value === null || value === undefined ? "" : String(value));
  return {
    name: profile.name,
    mode: profile.mode,
    ranges: profile.ranges.map((one) => ({ low: megahertz(one.low_hz), high: megahertz(one.high_hz), step: kilohertz(one.step_hz), width: kilohertz(one.bandwidth_hz), mode: one.mode })),
    bookmarks: profile.bookmarks,
    priority: profile.priority.map(({ bookmark_id, every_s: every }) => ({ bookmark_id, every: String(every) })),
    lockouts: writeLockouts(profile.lockouts),
    threshold: detection.threshold,
    above: String(detection.above_noise_db),
    level: text(detection.fixed_dbfs),
    hysteresis: String(detection.hysteresis_db),
    noiseTime: String(detection.noise_time_s),
    narrowest: kilohertz(detection.narrowest_hz),
    settle: milliseconds(timing.settle_s),
    measure: milliseconds(timing.measure_s),
    resume: timing.resume,
    after: String(timing.resume_after_s),
    limit: text(timing.hold_limit_s),
    repeat: profile.repeat,
  };
}
