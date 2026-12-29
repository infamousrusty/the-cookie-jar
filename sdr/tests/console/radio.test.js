import assert from "node:assert/strict";
import test from "node:test";

import { allHeld, held, hold, letGo } from "./notes.js";
import { Control, Controls, decidesGain, homeOf, nearestCentre, ratesOf, settingsFor, usualWay, waysOf } from "./radio.js";
import { Refused } from "./server.js";

const STICK = {
  frequency: [{ low_hz: 24_000_000, high_hz: 1_766_000_000, verified: true }],
  tuning_step_hz: 1,
  modes: [{
    delivery: "stream", spectrum_sizes: [], experimental: false,
    sample_rate: [{ low_sps: 225_001, high_sps: 300_000, reliable: true }, { low_sps: 900_001, high_sps: 2_560_000, reliable: true }, { low_sps: 2_560_001, high_sps: 3_200_000, reliable: false }],
  }],
  gain: { unit: "db", values: [0, 0.9, 1.4, 20.7, 49.6], automatic: true },
};
/** One that hears whole channels and sends finished spectra. */
const CHIP = {
  frequency: [{ low_hz: 2_412_000_000, high_hz: 2_472_000_000, verified: true }],
  tuning_step_hz: 5_000_000,
  modes: [{ delivery: "spectrum", spectrum_sizes: [128, 256], experimental: true, sample_rate: [{ low_sps: 20_000_000, high_sps: 20_000_000, reliable: true }] }],
  gain: { unit: "index", values: [0, 1, 2, 3, 4], automatic: false },
};

/** A board that hears wide bands now and then, and a narrow one without a break. */
const BOARD = {
  frequency: [{ low_hz: 1_850_000_000, high_hz: 2_750_000_000, verified: true }, { low_hz: 100_000_000, high_hz: 6_000_000_000, verified: false }],
  tuning_step_hz: 1_000,
  modes: [
    { delivery: "burst", spectrum_sizes: [], experimental: false, continuous_capture: false, sample_rate: [{ low_sps: 80_000_000, high_sps: 80_000_000, reliable: true }] },
    { delivery: "spectrum", spectrum_sizes: [256, 2048], experimental: false, continuous_capture: true, sample_rate: [{ low_sps: 80_000_000, high_sps: 80_000_000, reliable: true }] },
    { delivery: "stream", spectrum_sizes: [], experimental: false, continuous_capture: true, sample_rate: [{ low_sps: 125_000, high_sps: 125_000, reliable: true }] },
    { delivery: "stream", spectrum_sizes: [], experimental: false, continuous_capture: true, sample_rate: [{ low_sps: 250_000, high_sps: 250_000, reliable: true }] },
  ],
  gain: null,
};

test("only what a radio offers is offered", () => {
  assert.deepEqual(waysOf(STICK), [{ delivery: "stream", size: null, experimental: false }]);
  assert.deepEqual(waysOf(CHIP).map(({ size }) => size), [128, 256]);
  const rates = ratesOf(STICK, "stream", null);
  assert.deepEqual(rates[0], { sps: 250_000, reliable: true });
  assert.deepEqual(rates.at(-1), { sps: 3_200_000, reliable: false });
  assert.ok(rates.every(({ sps }, at) => at === 0 || sps > rates[at - 1].sps));
  assert.deepEqual(ratesOf(CHIP, "spectrum", 128), [{ sps: 20_000_000, reliable: true }]);
  assert.deepEqual(ratesOf(CHIP, "stream", null), []);
});

test("a radio is started with what it takes, as near as it can to what was wished for", () => {
  assert.deepEqual(settingsFor(null, { centre_hz: 5 }), { centre_hz: 5, sample_rate_sps: 2_048_000 });
  assert.deepEqual(settingsFor(STICK, { centre_hz: 1 }), {
    centre_hz: 24_000_000, sample_rate_sps: 2_048_000, delivery: "stream", correction_ppm: 0, automatic_gain: true,
  });
  const wished = { centre_hz: 145_000_000, sample_rate_sps: 1_234_567, gain: 20.7, correction_ppm: -3 };
  assert.deepEqual(settingsFor(STICK, wished), { ...wished, delivery: "stream" });
  assert.equal(settingsFor(STICK, { gain: 21 }).automatic_gain, true);
  assert.equal(settingsFor(STICK, { sample_rate_sps: 600_000 }).sample_rate_sps, 2_048_000);
  assert.deepEqual(settingsFor(CHIP, { centre_hz: 100_000_000, delivery: "spectrum", spectrum_size: 256 }), {
    centre_hz: 2_415_000_000, sample_rate_sps: 20_000_000, delivery: "spectrum", correction_ppm: 0, spectrum_size: 256, gain: 2,
  });
  assert.equal(nearestCentre(CHIP, 9e9), 2_470_000_000);
  assert.equal(nearestCentre(CHIP, 2_441_000_000), 2_440_000_000);
});

test("a radio with several ways begins with the one that shows most, and where it hears something", () => {
  assert.deepEqual(waysOf(BOARD).map(({ delivery, size }) => delivery + " " + size), ["burst null", "spectrum 256", "spectrum 2048", "stream null"]);
  assert.deepEqual(ratesOf(BOARD, "stream", null).map(({ sps }) => sps), [125_000, 250_000]);
  assert.deepEqual([usualWay(BOARD).delivery, usualWay(BOARD).size], ["spectrum", 2048]);
  assert.equal(usualWay({ ...BOARD, modes: BOARD.modes.toSpliced(1, 1) }).delivery, "burst");
  assert.equal(usualWay(STICK).delivery, "stream");
  assert.equal(homeOf(BOARD), 2_300_000_000);
  assert.equal(homeOf(STICK), 100_000_000);
  assert.deepEqual(settingsFor(BOARD), {
    centre_hz: 2_300_000_000, sample_rate_sps: 80_000_000, delivery: "spectrum", correction_ppm: 0, spectrum_size: 2048,
  });
  // What somebody has chosen counts, also where nobody has tried it.
  assert.equal(settingsFor(BOARD, { centre_hz: 868_000_000, delivery: "stream" }).centre_hz, 868_000_000);
});

test("without a word about its gain a radio decides for itself, if it can", () => {
  assert.equal(decidesGain(STICK, { automatic_gain: true, gain: null }), true);
  assert.equal(decidesGain(STICK, { automatic_gain: false, gain: null }), true);
  assert.equal(decidesGain(STICK, { automatic_gain: false, gain: 0 }), false);
  assert.equal(decidesGain(CHIP, { automatic_gain: false, gain: null }), false);
});

class Store {
  constructor() { this.kept = new Map(); }
  getItem(name) { return this.kept.get(name) ?? null; }
  setItem(name, text) { this.kept.set(name, text); }
  removeItem(name) { this.kept.delete(name); }
}

/** A page in front of one radio. `answers` has functions for the requests, in their order. */
function page(t, record, ...answers) {
  globalThis.sessionStorage = new Store();
  t.after(() => delete globalThis.sessionStorage);
  const sent = [];
  const troubles = [];
  const options = {
    read: (id) => (id === "d" ? record : undefined),
    me: () => ({ user: { user_id: "me" } }),
    ask: async (method, path, body, patience) => {
      sent.push([method, path.replace("/devices/d", ""), body, patience]);
      const answer = answers.shift();
      return typeof answer === "function" ? answer(body) : answer;
    },
  };
  const control = new Control("d", options);
  control.trouble = (refusal) => troubles.push(refusal.code);
  return { control, sent, troubles, options };
}
const no = (code) => () => { throw new Refused(code); };
const running = (more) => ({ status: { session_id: "s", configuration: { run: 1, revision: 1, centre_hz: 100, ...more } }, lease: { holder_id: "me", lease_id: "l_1" }, capabilities: STICK });

test("who has the radio", (t) => {
  const record = { lease: null };
  const { control } = page(t, record);
  assert.equal(control.holder, null);
  record.lease = { holder_id: "somebody", lease_id: "l_1" };
  hold("d", "l_1");
  assert.equal(control.holder, "other");
  record.lease = { holder_id: "me", lease_id: "l_1" };
  assert.equal(control.holder, "here");
  // Another tab of the same person has taken it since.
  record.lease = { holder_id: "me", lease_id: "l_2" };
  assert.equal(control.holder, "elsewhere");
  letGo("d");
  assert.equal(control.holder, "elsewhere");
  hold("e", "l_2");
  assert.equal(control.holder, "elsewhere");
  // Several can be held at once, and a damaged note is none.
  hold("d", "l_2");
  assert.deepEqual(allHeld(), [["e", "l_2"], ["d", "l_2"]]);
  sessionStorage.setItem("sdr.console.1", '{"d":5}');
  assert.equal(held("d"), null);
  assert.deepEqual(allHeld(), []);
});

test("a radio that was never open is asked what it takes, once", async (t) => {
  const record = { capabilities: null, lease: null, status: {} };
  const { control, sent } = page(t, record, { lease_id: "l_1" }, no("out_of_range"), { capabilities: CHIP }, { configuration: { run: 1, revision: 1 } });
  await control.start({ centre_hz: 100_000_000 });
  assert.deepEqual(sent.map(([method, path]) => method + " " + path), ["POST /lease", "POST /session", "GET ", "POST /session"]);
  assert.equal(sent[3][2].centre_hz, 2_415_000_000);
  assert.equal(held("d"), "l_1");
  // To open one can take longer than any other request.
  assert.ok(sent[1][3] > 15_000);
  assert.equal(control.opening, false);
  // One that says what it takes and refuses all the same is not asked again.
  const second = page(t, { capabilities: STICK, lease: null, status: {} }, { lease_id: "l_1" }, no("out_of_range"));
  await assert.rejects(second.control.start({}), { code: "out_of_range" });
  assert.equal(second.sent.length, 2);
});

test("a radio that was opened a moment ago can be tuned before the stream has said so", async (t) => {
  const record = { capabilities: STICK, lease: null, status: {} };
  const { control, sent } = page(t, record, { lease_id: "l_1" }, { configuration: { run: 1, revision: 1 } }, { run: 1, revision: 2 }, {});
  await assert.rejects(control.change({ centre_hz: 5 }), { code: "not_running" });
  await control.start({});
  assert.equal(control.settings, null);
  await control.change({ centre_hz: 145_000_000 });
  assert.deepEqual(sent.at(-1)[2], { run: 1, revision: 1, centre_hz: 145_000_000 });
  // After Stop it is closed, whatever the stream says.
  await control.stop();
  await assert.rejects(control.change({ centre_hz: 5 }), { code: "not_running" });
});

test("a slider that is dragged sends its last place, not every one on the way", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const record = running();
  let answer;
  const { control, sent } = page(t, record, () => new Promise((resolve) => { answer = resolve; }), { run: 1, revision: 3 });
  const all = [1, 2, 3, 4].map((gain) => control.change({ gain }));
  control.change({ correction_ppm: 5 });
  assert.equal(sent.length, 1);
  answer({ run: 1, revision: 2 });
  await new Promise(setImmediate);
  t.mock.timers.tick(60);
  await new Promise(setImmediate);
  t.mock.timers.tick(60);
  await Promise.all(all);
  assert.deepEqual(sent.map(([, , body]) => body), [
    { run: 1, revision: 1, gain: 1 },
    { run: 1, revision: 2, gain: 4, correction_ppm: 5 },
  ]);
  // The answer was ahead of the stream, and is still what holds.
  assert.equal(control.settings.revision, 3);
  record.status.configuration = { run: 2, revision: 1 };
  assert.equal(control.settings.run, 2);
});

test("a change that meets another one is made once more, and then refused", async (t) => {
  const { control, sent } = page(
    t, running(),
    no("changed_meanwhile"), { status: { configuration: { run: 1, revision: 5 } } }, { run: 1, revision: 6 },
  );
  await control.change({ gain: 1.4 });
  assert.deepEqual(sent.at(-1)[2], { run: 1, revision: 5, gain: 1.4 });
  const stubborn = page(t, running(), no("changed_meanwhile"), { status: { configuration: { run: 1, revision: 5 } } }, no("changed_meanwhile"), { run: 1, revision: 8 });
  await assert.rejects(stubborn.control.change({ gain: 1.4 }), { code: "changed_meanwhile" });
  // Any other refusal is one, and what was changed in the meantime is newer than what is sent again.
  const wrong = page(t, running(), no("out_of_range"), { run: 1, revision: 2 });
  await assert.rejects(wrong.control.change({ gain: 99 }), { code: "out_of_range" });
  assert.equal(wrong.sent.length, 1);
  let refuse;
  const quick = page(
    t, running(),
    () => new Promise((_, reject) => { refuse = () => reject(new Refused("changed_meanwhile")); }),
    { status: { configuration: { run: 1, revision: 5 } } }, { run: 1, revision: 6 },
  );
  const first = quick.control.change({ gain: 1.4 });
  quick.control.change({ gain: 2.7 });
  refuse();
  await first;
  assert.deepEqual(quick.sent.at(-1)[2], { run: 1, revision: 5, gain: 2.7 });
  // The stream still has the run before, while the platform has said that there is another.
  const slow = page(t, running(), no("changed_meanwhile"), { status: { configuration: { run: 2, revision: 1 } } }, { run: 2, revision: 2 });
  await slow.control.change({ gain: 1.4 });
  assert.deepEqual(slow.sent.at(-1)[2], { run: 2, revision: 1, gain: 1.4 });
  const closed = page(t, running(), no("changed_meanwhile"), { status: { configuration: null } });
  await assert.rejects(closed.control.change({ gain: 1.4 }), { code: "not_running" });
  // What was refused is not sent again with the next change.
  await stubborn.control.change({ correction_ppm: 1 });
  assert.equal("gain" in stubborn.sent.at(-1)[2], false);
});

test("a reservation is renewed in time, and nothing but its end ends it", async (t) => {
  const record = running();
  const { control, sent, troubles } = page(t, record, {}, {}, no(""), no("too_many_requests"), no("unavailable"), {}, no("no_lease"));
  await control.keep(100_000);
  assert.equal(sent.length, 0); // it is not ours
  hold("d", "l_1");
  await control.keep(100_000);
  // Only this one is renewed. If it has ended, no other one is made.
  assert.deepEqual(sent[0].slice(0, 3), ["POST", "/lease", { renew: "l_1" }]);
  await control.keep(109_000);
  assert.equal(sent.length, 1);
  await control.keep(110_000);
  assert.equal(sent.length, 2);
  // No answer, or not now: it is ours all the same, and tried again after a moment.
  for (const [now, count] of [[120_000, 3], [121_900, 3], [122_000, 4], [124_000, 5], [126_000, 6], [135_900, 6]]) {
    await control.keep(now);
    assert.equal(sent.length, count, String(now));
    assert.equal(control.holder, "here");
  }
  assert.deepEqual(troubles, []);
  await control.keep(136_000);
  assert.equal(control.holder, "elsewhere");
  assert.deepEqual(troubles, ["no_lease"]);
  assert.equal(held("d"), null);
});

test("what the stream says about the reservation is looked into at once, but not at every word", async (t) => {
  const record = running();
  const { control, sent, troubles } = page(t, record, {}, {}, no("no_lease"));
  hold("d", "l_1");
  await control.keep(100_000);
  record.lease = { holder_id: "me", lease_id: "l_2" };
  await control.keep(101_000);
  assert.equal(sent.length, 1);
  await control.keep(102_000);
  await control.keep(103_000);
  assert.equal(sent.length, 2);
  await control.keep(104_000);
  assert.deepEqual([sent.length, troubles], [3, ["no_lease"]]);
  // While nobody looks at the radio, that is kept for whoever does.
  const second = page(t, running(), no("in_use"));
  second.control.trouble = null;
  hold("d", "l_1");
  await second.control.keep(100_000);
  assert.equal(second.control.missed.code, "in_use");
});

test("a radio is given back, also when it is not known whether it still was ours", async (t) => {
  const { control, sent } = page(t, running(), no("unavailable"), no("no_lease"));
  hold("d", "l_1");
  // Refused for a moment: it is still ours, and can be stopped again.
  await assert.rejects(control.stop(), { code: "unavailable" });
  assert.equal(control.holder, "here");
  await control.stop();
  assert.equal(held("d"), null);
  assert.deepEqual(sent.map(([method, path]) => method + path), ["DELETE/lease", "DELETE/lease"]);
  // While it is being closed it is not renewed: the refusal of that would be news of nothing.
  let answer;
  const slow = page(t, running(), () => new Promise((resolve) => { answer = resolve; }));
  hold("d", "l_1");
  const stopped = slow.control.stop();
  await slow.control.keep(1e9);
  answer(null);
  await stopped;
  assert.equal(slow.sent.length, 1);
});

test("a refusal that comes too late is no news", async (t) => {
  const later = () => new Promise((_, reject) => { refuse = () => reject(new Refused("no_lease")); });
  let refuse;
  // It was on its way when the radio was given back.
  const stopping = page(t, running(), later, () => new Promise(() => {}));
  hold("d", "l_1");
  const renewed = stopping.control.keep(100_000);
  stopping.control.stop();
  refuse();
  await renewed;
  assert.deepEqual(stopping.troubles, []);
  // Or when this tab took the radio anew.
  const taken = page(t, running(), later, { lease_id: "l_2" });
  hold("d", "l_1");
  const second = taken.control.keep(100_000);
  await taken.control.take({ over: true });
  refuse();
  await second;
  assert.deepEqual([held("d"), taken.troubles], ["l_2", []]);
});

/** The other end of a BroadcastChannel is the test. */
function line() {
  return { sent: [], closed: false, postMessage(data) { this.sent.push(data); }, close() { this.closed = true; } };
}

test("radios are held whatever page is open, and given back when they are reserved for nothing", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const record = running();
  const { options, sent } = page(t, record, {}, null);
  hold("d", "l_1");
  const controls = new Controls(options, line());
  controls.keep();
  await new Promise(setImmediate);
  assert.deepEqual(sent.map(([method]) => method), ["POST"]);
  // It is open no longer, and somebody looks at it, or is just about to open it.
  record.status = {};
  const control = controls.of("d");
  control.trouble = () => {};
  assert.equal(control.idle, false);
  control.trouble = null;
  control.opening = true;
  assert.equal(control.idle, false);
  control.opening = false;
  controls.keep();
  await new Promise(setImmediate);
  assert.deepEqual(sent.map(([method]) => method), ["POST", "DELETE"]);
  assert.equal(held("d"), null);

  const last = page(t, running(), null, null);
  const all = new Controls(last.options, line());
  hold("d", "l_1");
  hold("e", "l_2");
  await all.stopAll();
  assert.deepEqual(last.sent.map(([method, path]) => method + " " + path), ["DELETE /lease", "DELETE /devices/e/lease"]);
  hold("d", "l_1");
  all.end();
  assert.deepEqual(allHeld(), []);
  assert.equal(all.line.closed, true);
});

test("of two tabs with the same notes the first one keeps its radio", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { options } = page(t, running());
  hold("d", "l_1");
  const first = new Controls(options, line(), 0.5);
  assert.deepEqual(first.line.sent, [{ who: "l_1", by: 0.5 }]);
  // Nobody has answered, so this is the first one, and it says so from now on.
  t.mock.timers.tick(1000);
  first.line.onmessage({ data: { who: "l_1", by: 0.1 } });
  first.line.onmessage({ data: { who: "l_9", by: 0.9 } });
  assert.deepEqual(first.line.sent.slice(1), [{ mine: "l_1" }]);
  first.line.onmessage({ data: { mine: "l_1" } });
  assert.equal(held("d"), "l_1");
  // The copy hears that, and lets go.
  const copy = new Controls(options, line());
  copy.line.onmessage({ data: { mine: "l_9" } });
  assert.equal(held("d"), "l_1");
  copy.line.onmessage({ data: { mine: "l_1" } });
  assert.equal(held("d"), null);
});

test("of two tabs that a browser opens again at once, one keeps the radio", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  for (const [mine, other, kept] of [[0.2, 0.7, "l_1"], [0.7, 0.2, null]]) {
    const { options } = page(t, running());
    hold("d", "l_1");
    const controls = new Controls(options, line(), mine);
    controls.line.onmessage({ data: { who: "l_1", by: other } });
    assert.equal(held("d"), kept);
    assert.deepEqual(controls.line.sent.slice(1), kept ? [{ mine: "l_1" }] : []);
  }
});
