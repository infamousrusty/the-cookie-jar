import assert from "node:assert/strict";
import test from "node:test";

import { LONGEST, hasFile, isGoing, lengthText, recordingReason, recordingState, whatIsIn, wish } from "./recording.js";

const SOUND = { kind: "audio", state: "complete", frequency_hz: 95_800_000, bandwidth_hz: 200_000, mode: "wfm", length_s: 41, sample_rate_sps: 48_000, lost_samples: 0, size_bytes: 3_936_044 };

test("what is in a recording", () => {
  assert.equal(whatIsIn(SOUND), "95.800 MHz, Broadcast FM");
  assert.equal(whatIsIn({ ...SOUND, kind: "iq", mode: null, bandwidth_hz: 20_000 }), "95.800 MHz, samples of 20 kHz");
  // A scan does not know the place of a signal to the last hertz, and the page does not say so.
  assert.equal(whatIsIn({ ...SOUND, frequency_hz: 118_003_117, mode: "am" }), "118.003117 MHz, AM");
  assert.equal(whatIsIn({ ...SOUND, frequency_hz: 118_003_117, mode: "am", job_id: "j_1" }), "118.0031 MHz, AM");
});

test("how long it is, and what of that is missing", () => {
  assert.equal(lengthText(SOUND), "41 s");
  assert.equal(lengthText({ ...SOUND, lost_samples: 96_000 }), "41 s, 2 s of it missing");
  assert.equal(lengthText({ ...SOUND, lost_samples: 100 }), "41 s", "nobody hears two thousandths");
  assert.equal(lengthText({ length_s: 0, lost_samples: 0, sample_rate_sps: null }), "0 s");
});

test("how it is, and why", () => {
  assert.deepEqual(recordingState(SOUND), ["complete", ""]);
  assert.equal(recordingReason(SOUND), "");
  assert.equal(recordingReason({ reason: "not_running" }), "The radio was closed.");
  assert.match(recordingReason({ reason: "interrupted" }), /started again/);
  assert.ok(isGoing({ state: "writing" }));
  assert.ok(hasFile(SOUND) && hasFile({ ...SOUND, state: "partial" }));
  assert.ok(!hasFile({ ...SOUND, state: "writing" }) && !hasFile({ state: "partial", size_bytes: 0 }));
});

test("what is asked for", () => {
  const channel = { hz: 100_200_000, mode: "nfm", width: 12_500, squelch: null };
  const common = { device_id: "d_1", frequency_hz: 100_200_000, bandwidth_hz: 12_500, longest_s: 60 };
  assert.deepEqual(wish("d_1", channel, 60), { ...common, kind: "audio", mode: "nfm" });
  assert.deepEqual(wish("d_1", { ...channel, squelch: -60 }, 60), { ...common, kind: "audio", mode: "nfm", squelch_dbfs: -60 });
  assert.deepEqual(wish("d_1", { ...channel, squelch: -60 }, 60, "iq"), { ...common, kind: "iq" });
  assert.equal(wish("d_1", { ...channel, width: 500_000 }, 60, "iq").bandwidth_hz, 200_000);
  assert.equal(LONGEST.at(-1)[0], 6 * 3600);
});
