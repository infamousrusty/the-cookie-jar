import assert from "node:assert/strict";
import test from "node:test";

import { Unreadable } from "./catalogue.js";
import {
  FRESH, formatDuration, formatMoment, heardText, isOver, isWanted, lastedText, lockoutOf, placeText, readLockouts, readNumber, readProfile, roundText,
  scanReason, scanState, signalText, stayText, stays, whatText, writeProfile,
} from "./scanning.js";

const JOB = { job_id: "j_1", state: "measuring", reason: null, event_id: null, windows: 4, heard_share: 0.1558, round_s: 0.6512, rounds: 3, signals: 1 };
const EVENT = {
  event_id: "e_1", job_id: "j_1", device_id: "d_1", frequency_hz: 100_600_437, bandwidth_hz: 12_340, peak_dbfs: -15.04, noise_dbfs: -70.3,
  started_at: "2026-12-27T10:00:00Z", last_heard_at: "2026-12-27T10:00:01.5Z", ended_at: "2026-12-27T10:00:01.5Z",
  heard_s: 1.48, cut_start: false, cut_end: false, overload: false,
};
const AIRBAND = { low_hz: 118_000_000, high_hz: 137_000_000, step_hz: 25_000, mode: "am", bandwidth_hz: 8330 };

test("a duration is as exact as somebody wants to know it", () => {
  assert.deepEqual([0, 0.0123, 0.6512, 1, 9.94, 9.96, 59.4, 59.6].map(formatDuration), ["0 s", "0.012 s", "0.65 s", "1 s", "9.9 s", "10 s", "59 s", "1 min"]);
  assert.deepEqual([61, 725, 3599.4, 3600, 11_430, 90_000].map(formatDuration), ["1 min 1 s", "12 min 5 s", "59 min 59 s", "1 h", "3 h 11 min", "25 h"]);
});

test("the day is said if it is another one", () => {
  const noon = new Date(2026, 11, 27, 12, 0, 5);
  const today = formatMoment(noon.toISOString(), new Date(2026, 11, 27, 23, 59));
  assert.match(today, /00.*05/);
  assert.doesNotMatch(today, /27/);
  assert.match(formatMoment(noon.toISOString(), new Date(2026, 11, 28)), /27.*, .*00.*05/);
});

test("a scan in words", () => {
  const word = (fields) => scanState({ ...JOB, ...fields })[0];
  // These three follow each other many times a second.
  assert.deepEqual(["tuning", "settling", "measuring", "resuming"].map((state) => word({ state })), Array(4).fill("scans"));
  assert.equal(word({ state: "holding", reason: "paused" }), "paused");
  assert.equal(word({ state: "holding", event_id: "e_1" }), "stays with a signal");
  assert.equal(word({ state: "signal_detected", event_id: "e_1" }), "stays with a signal");
  assert.equal(word({ state: "acquiring_receiver" }), "begins");
  assert.equal(word({ state: "acquiring_receiver", reason: "taken_by_person" }), "waits");
  assert.equal(word({ state: "completed", reason: "stopped" }), "over");
  assert.equal(word({ state: "failed", reason: "out_of_range" }), "cannot go on");
  assert.deepEqual([JOB, { state: "completed" }, { state: "failed" }].map(isOver), [false, true, true]);
  assert.equal(placeText({ ...JOB, position_hz: 100_299_998 }), "100.299998 MHz");
  assert.equal(placeText({ ...JOB, position_hz: 100_299_998, state: "holding", event_id: "e_1" }), "100.300 MHz");
  assert.equal(placeText({ ...JOB, position_hz: null }), "");
  // A pause at a signal is a pause.
  assert.equal(stays({ state: "holding", reason: "paused", event_id: "e_1" }), false);

  assert.equal(scanReason(JOB), "");
  assert.equal(scanReason({ ...JOB, reason: "priority" }), "");
  assert.match(scanReason({ ...JOB, state: "holding", reason: "priority" }), /priority channel/);
  assert.match(scanReason({ ...JOB, state: "failed", reason: "nothing_to_scan" }), /Nothing is left/);
});

test("a scan that moves is never said to hear everything", () => {
  const heard = (heard_share, windows = 4) => heardText({ heard_share, windows });
  assert.equal(heard(null), "not known before the first round is over");
  assert.equal(heard(0.1558), "15 % of all there was. The radio moves, and hears one place at a time");
  assert.match(heard(0.0457), /^4\.5 % /);
  assert.match(heard(0.0004), /^less than 0\.1 % /);
  assert.match(heard(0), /^0 % /);
  assert.match(heard(0.99999), /^99\.9 % /);
  assert.equal(heard(0.97, 1), "97 % of the time");
  assert.equal(heard(1, 1), "everything, without a break");
  assert.equal(roundText(JOB), "4 places in 0.65 s");
  assert.equal(roundText({ windows: 1, round_s: null }), "1 place");
  assert.equal(roundText({ windows: null, round_s: null }), "");
});

test("a signal in words", () => {
  const { began, ...text } = signalText(EVENT);
  assert.ok(began);
  assert.deepEqual(text, { lasted: "1.5 s", frequency: "100.600 MHz", width: "12 kHz", level: "−15.0 dBFS", above: "55.3 dB" });
  assert.equal(signalText({ ...EVENT, overload: true }).level, "−15.0 dBFS, overloaded");
  // As exact as a narrow one is known.
  assert.equal(signalText({ ...EVENT, bandwidth_hz: 90 }).frequency, "100.600437 MHz");
  assert.equal(signalText({ ...EVENT, bandwidth_hz: 1 }).width, "1 Hz");

  const lasted = (fields) => lastedText({ ...EVENT, ...fields });
  assert.equal(lasted({ cut_start: true }), "longer than 1.5 s");
  assert.equal(lasted({ cut_end: true }), "longer than 1.5 s");
  assert.equal(lasted({ ended_at: null }), "goes on");
  assert.equal(lasted({ ended_at: null, cut_start: true }), "goes on, and began earlier");
  assert.equal(lasted({ last_heard_at: "2026-12-27T10:01:00Z", ended_at: "2026-12-27T10:01:00Z" }), "1 min, heard for 1.5 s");
});

test("which signals are asked for", () => {
  const wanted = (query) => isWanted(EVENT, query);
  assert.ok(wanted({}));
  assert.ok(wanted({ device_id: "d_1", job_id: "j_1", low_hz: 100_600_437, high_hz: 100_600_437, since: "2027-01-01T00:00:00Z" }));
  for (const query of [{ device_id: "d_2" }, { job_id: "j_2" }, { low_hz: 100_600_438 }, { high_hz: 100_600_436 }, { high_hz: 0 }]) assert.equal(wanted(query), false);
});

test("a lockout covers the signal", () => {
  assert.deepEqual(lockoutOf(EVENT), { low_hz: 100_594_267, high_hz: 100_606_607 });
  assert.deepEqual(lockoutOf({ frequency_hz: 100 }), { low_hz: 100, high_hz: 100 });
  assert.deepEqual(lockoutOf({ frequency_hz: 100, bandwidth_hz: 1001 }), { low_hz: 0, high_hz: 601 });
});

test("lockouts as lines of text", () => {
  const all = [{ low_hz: 121_500_000, high_hz: 121_500_000 }, { low_hz: 118_000_000, high_hz: 119_200_000 }];
  assert.deepEqual(readLockouts("121.5\n\n 118 to 119.2 \n"), all);
  assert.deepEqual(readLockouts("121500 kHz\n118 MHz – 119.2MHz"), all);
  assert.deepEqual(readLockouts("118-119.2")[0], all[1]);
  assert.deepEqual(readLockouts(""), []);
  for (const wrong of ["guard", "118 to", "118 to 119 to 120", "119 to 118", "118, 119"]) assert.throws(() => readLockouts(wrong), Unreadable, wrong);
});

test("a number within its limits", () => {
  assert.equal(readNumber(" −61.5 ", "It", -200, 20), -61.5);
  assert.equal(readNumber("", "It", 0, 1, null), null);
  assert.throws(() => readNumber("", "It", 0, 1), { message: "It must be a number from 0 to 1." });
  assert.throws(() => readNumber("2", "It", -1, 1, null), { message: "It must be a number from −1 to 1, or nothing." });
  for (const wrong of ["x", "NaN", "Infinity", "1,5"]) assert.throws(() => readNumber(wrong, "It", 0, 100), Unreadable, wrong);
});

test("what a profile does, in words", () => {
  const profile = { ...FRESH, mode: "range", ranges: [AIRBAND] };
  assert.equal(whatText(profile), "118.000 MHz to 137.000 MHz in " + (761).toLocaleString() + " channels");
  const search = { ...FRESH, ranges: [AIRBAND, AIRBAND, AIRBAND, AIRBAND], priority: [{}] };
  assert.match(whatText(search), /^118\.000 MHz to 137\.000 MHz, 118.*, 2 more ranges, 1 priority channel$/);
  assert.equal(whatText({ ...FRESH, mode: "bookmarks", bookmarks: ["b_1", "b_2"] }), "2 bookmarks");
  const stay = (fields) => stayText({ ...FRESH.timing, ...fields });
  assert.equal(stay({}), "until it has been away for 2 s, 30 s at most");
  assert.equal(stay({ resume: "person", hold_limit_s: null }), "until somebody lets it go on");
  assert.equal(stay({ resume: "time" }), "2 s");
  assert.equal(stay({ resume: "time", hold_limit_s: 1 }), "1 s");
  assert.equal(stay({ resume: "time", resume_after_s: 0 }), "does not stay");
});

test("a profile comes out of its fields as it went in", () => {
  const some = {
    ...FRESH, name: "Airband", mode: "range", ranges: [AIRBAND], priority: [{ bookmark_id: "b_1", every_s: 5.5 }],
    lockouts: [{ low_hz: 121_500_000, high_hz: 121_500_000 }],
    detection: { ...FRESH.detection, threshold: "fixed", fixed_dbfs: -61.5, narrowest_hz: 100 },
    timing: { ...FRESH.timing, settle_s: 0.0335, measure_s: 0.12, hold_limit_s: null, resume: "time", resume_after_s: 0 },
    repeat: false,
  };
  assert.deepEqual(readProfile(writeProfile(some)), some);
  const marks = { ...some, mode: "bookmarks", ranges: [], bookmarks: ["b_2", "b_1"] };
  assert.deepEqual(readProfile(writeProfile(marks)), marks);
  const { step_hz: _, ...searched } = AIRBAND;
  assert.deepEqual(readProfile(writeProfile({ ...some, mode: "activity", ranges: [searched] })).ranges, [searched]);
  // What does not count is not asked for.
  assert.equal(readProfile({ ...writeProfile(some), above: "x", resume: "person", after: "x" }).timing.resume, "person");
});

test("what is wrong with a profile is said", () => {
  const typed = writeProfile({ ...FRESH, name: "Airband", mode: "range", ranges: [AIRBAND] });
  const says = (fields, text) => assert.throws(() => readProfile({ ...typed, ...fields }), (one) => one instanceof Unreadable && one.message.includes(text), text);
  says({ name: " " }, "a name");
  says({ ranges: [] }, "a range");
  says({ mode: "bookmarks" }, "one bookmark");
  says({ mode: "bookmarks", bookmarks: Array(1001).fill("b_1") }, "1,000");
  const [range] = typed.ranges;
  says({ ranges: [range, { ...range, low: "x" }] }, "Range 2: write its ends");
  says({ ranges: [{ ...range, high: "118" }] }, "Range 1 must end");
  says({ ranges: [{ ...range, step: "" }] }, "Range 1: the step");
  says({ ranges: [{ ...range, width: "0" }] }, "Range 1: the width");
  says({ priority: [{ bookmark_id: "", every: "5" }] }, "Choose a bookmark");
  says({ priority: [{ bookmark_id: "b_1", every: "0.1" }] }, "priority channel must be");
  says({ lockouts: "guard" }, "“guard”");
  says({ above: "0" }, "above the noise");
  says({ threshold: "fixed", level: "" }, "fixed level");
  says({ narrowest: "x" }, "narrowest");
  says({ measure: "5" }, "from 10 to 60000");
  says({ after: "" }, "goes on");
  says({ limit: "0" }, "longest stay");
});
