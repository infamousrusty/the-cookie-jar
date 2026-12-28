// SDR console: recordings in words, and what is asked for to make one.
//
// Nothing but arithmetic and text, so all of it is tested without a browser
// (sdr/tests/console/recording.test.js).

"use strict";

import { MODES } from "./catalogue.js";
import { errorText } from "./errors.js";
import { formatFrequency, formatWidth, rounded } from "./scale.js";
import { formatDuration } from "./scanning.js";

/** Why one broke off, besides the codes of errors.js. The platform has the same (contracts/activity.py). */
const REASONS = {
  nothing_came: "Nothing came from the radio for a while. Its machine may have been away.",
  other_rate: "The radio was set to another rate, and a file has only one.",
  largest_file: "The file has reached the largest size that there is.",
};
/** What the codes mean here, where they are not about a request but about what happened. */
const MEANINGS = {
  not_running: "The radio was closed.",
  out_of_range: "The radio was tuned to another place.",
  not_offered: "The radio delivers something now that cannot be recorded.",
  not_allowed: "The one who has started it may not use the radios any more.",
  notice_needed: "A notice was withdrawn that recording needs.",
  not_for_everyone: "The band plan does not say any more that this is meant for everyone.",
  radio_lost: "The radio was gone.",
  storage_full: "There was no room for more.",
};

/** The widest channel whose samples are recorded, as the platform has it. */
const WIDEST_HZ = 200_000;
/** How long it can last, in seconds, and in words. */
export const LONGEST = [[60, "1 minute"], [600, "10 minutes"], [3600, "1 hour"], [21_600, "6 hours"]];

export const isGoing = ({ state }) => state === "writing";
export const isSound = ({ kind }) => kind === "audio";
/** Whether there is a file that can be fetched. */
export const hasFile = ({ state, size_bytes: size }) => (state === "complete" || state === "partial") && size > 0;

/** How it is, in words, and the look of it. */
export function recordingState({ state }) {
  return { writing: ["records", "ok"], complete: ["complete", ""], partial: ["broke off", "warn"], deleted: ["deleted", ""] }[state] ?? [state, ""];
}

/** Why it ended before its time, or nothing. */
export function recordingReason({ reason }) {
  if (!reason) return "";
  for (const known of [REASONS, MEANINGS]) if (Object.hasOwn(known, reason)) return known[reason];
  return errorText(reason);
}

/** "95.800 MHz, Broadcast FM" for sound, "100.200 MHz, samples of 20 kHz" for the others. */
export function whatIsIn({ frequency_hz: hz, bandwidth_hz: width, mode, job_id: scan }) {
  // What a scan has found is not known to the last hertz.
  const where = formatFrequency(scan ? rounded(hz, 100) : hz);
  return where + ", " + (mode ? MODES[mode][0] : "samples of " + formatWidth(width));
}

/** How long it is, and what of that nobody has heard. */
export function lengthText({ length_s: length, lost_samples: lost, sample_rate_sps: rate }) {
  const missing = rate ? lost / rate : 0;
  return formatDuration(length) + (missing >= 0.05 ? ", " + formatDuration(missing) + " of it missing" : "");
}

/** What the platform is asked for, from the channel of a console. `kind` is "audio" or "iq". */
export function wish(deviceId, { hz, mode, width, squelch }, longest, kind = "audio") {
  const channel = { device_id: deviceId, kind, frequency_hz: hz, bandwidth_hz: width, longest_s: longest };
  if (kind !== "audio") return { ...channel, bandwidth_hz: Math.min(width, WIDEST_HZ) };
  return { ...channel, mode, ...(squelch === null || squelch === undefined ? {} : { squelch_dbfs: squelch }) };
}
