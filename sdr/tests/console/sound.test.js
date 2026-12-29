import assert from "node:assert/strict";
import test from "node:test";

import { Sound } from "./sound.js";

const RADIO = "d_1";
const WORKS = { session_id: "s_1", state: "running", error: null };
const station = (hz) => ({ frequency_hz: hz, mode: "nfm", bandwidth_hz: 12_500, squelch_dbfs: null });
const frame = (subscription, sequence, more = {}) => ({
  subscription, sequence, gap: false, squelched: false, level: -20, samples: new Float32Array(720), rate: 12_000, ...more,
});

/** The sound of a page without the bar, and a platform and a loudspeaker that only write down. */
class Bare extends Sound {
  build() {
    this.percent = 100;
    this.muted = false;
    this.news = { textContent: "" };
  }
  show() {
    if (!this.wish) return;
    const { text, trouble = false, begins = false } = this.how();
    this.say(begins ? "" : text, trouble);
  }
}

function begin(t) {
  let now = 10_000;
  t.mock.method(performance, "now", () => now);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const stream = {
    up: true, told: null, asked: [], last: 0,
    radios: new Map([[RADIO, { device: { name: "Stick" }, status: { ...WORKS } }]]),
    scans: new Map(),
    listen(id, channel) {
      this.last += 1;
      this.asked.push([this.last, channel.frequency_hz]);
      return this.last;
    },
    retune(number, id, channel) { this.asked.push([number, channel.frequency_hz]); },
    unwatch(number) { this.asked.push([number, null]); },
    drawn() {},
  };
  const player = {
    runs: true, held: false, broken: false,
    start() {}, stop() {}, anew() {}, setVolume() {},
    play() { return this.broken; },
  };
  const sound = new Bare({ stream, me: { role: "administrator" } }, null, player);
  const wait = (ms) => {
    now += ms;
    t.mock.timers.tick(ms);
    sound.follow();
  };
  return { sound, stream, player, wait };
}

test("a refusal that can be about the channel before is not taken for one of this", (t) => {
  const { sound, stream, wait } = begin(t);
  sound.listen(RADIO, station(1));
  wait(100);
  sound.tune(RADIO, station(2));
  // The one for the first channel has been on its way.
  sound.refused({ subscription: 1, code: "not_for_everyone", detail: "" });
  assert.equal(sound.how().text, "Begins.");
  wait(100);
  assert.deepEqual(stream.asked, [[1, 1], [1, 2], [2, 2]]);
  sound.heard(frame(2, 0));
  assert.equal(sound.how().text, "You hear it.");

  // What comes for the number before is about nothing that is wanted.
  sound.refused({ subscription: 1, code: "too_many", detail: "" });
  sound.told({ subscription: 1, code: "out_of_range", detail: "frequency_hz" });
  assert.equal(sound.how().text, "You hear it.");
  sound.tune(RADIO, station(3));
  sound.refused({ subscription: 2, code: "not_for_everyone", detail: "" });
  wait(100);
  sound.refused({ subscription: 3, code: "not_for_everyone", detail: "" });
  assert.match(sound.how().text, /meant for everyone/);
  assert.deepEqual(stream.asked.slice(3), [[2, 3], [3, 3]]);

  // After a break of the line only the last one was asked for again.
  sound.tune(RADIO, station(4));
  wait(100);
  sound.tune(RADIO, station(5));
  stream.up = false;
  wait(100);
  stream.up = true;
  sound.refused({ subscription: 4, code: "not_for_everyone", detail: "" });
  assert.match(sound.how().text, /meant for everyone/);
});

test("what was refused is asked for again, and says why until it is heard", (t) => {
  const { sound, stream, wait } = begin(t);
  sound.listen(RADIO, station(1));
  sound.refused({ subscription: 1, code: "notice_needed", detail: "listening" });
  assert.equal(sound.how().help, "Read the notice");
  wait(2_900);
  assert.equal(stream.asked.length, 1);
  wait(200);
  assert.deepEqual(stream.asked.at(-1), [2, 1]);
  assert.equal(sound.how().help, "Read the notice");
  sound.refused({ subscription: 2, code: "not_for_everyone", detail: "correction_ppm" });
  assert.match(sound.how().text, /corrected/);
  wait(3_100);
  sound.heard(frame(3, 0));
  assert.equal(sound.how().text, "You hear it.");
  wait(1_000);
  assert.equal(stream.asked.length, 3);

  // It is allowed now, and the radio gives nothing yet.
  sound.refused({ subscription: 3, code: "notice_needed", detail: "" });
  wait(3_100);
  wait(1_600);
  assert.equal(sound.how().text, "Begins.");
  // What was refused is not said of another channel.
  sound.refused({ subscription: 4, code: "notice_needed", detail: "" });
  sound.tune(RADIO, station(2));
  assert.equal(sound.how().text, "Begins.");
});

test("one interruption is counted once, and what this page did not take is none", (t) => {
  const { sound, stream, player, wait } = begin(t);
  sound.listen(RADIO, station(1));
  sound.heard(frame(1, 5, { gap: true }));
  sound.heard(frame(1, 6));
  assert.equal(sound.breaks, 0);
  player.broken = true;
  sound.heard(frame(1, 80));
  assert.equal(sound.breaks, 1);
  player.broken = false;
  sound.heard(frame(1, 81));
  sound.heard(frame(1, 82, { gap: true }));
  assert.equal(sound.breaks, 2);
  // It comes late, and nothing is missing.
  player.broken = true;
  sound.heard(frame(1, 83));
  assert.equal(sound.breaks, 3);
  player.broken = false;

  player.runs = false;
  for (let n = 84; n < 92; n += 1) sound.heard(frame(1, n));
  player.runs = true;
  sound.heard(frame(1, 300));
  assert.equal(sound.breaks, 3);
  sound.heard(frame(1, 302));
  assert.equal(sound.breaks, 4);

  // A break of the line is one, and another channel is none.
  stream.up = false;
  wait(100);
  stream.up = true;
  player.broken = true;
  sound.heard(frame(1, 0));
  assert.equal(sound.breaks, 5);
  sound.stop();
  sound.listen(RADIO, station(1));
  sound.heard(frame(2, 900));
  assert.equal(sound.breaks, 0);
});

test("the bar says that it is heard only as long as something arrives", (t) => {
  const { sound, stream, player, wait } = begin(t);
  const says = () => [sound.how().text, sound.how().heard ?? false];
  sound.listen(RADIO, station(1));
  assert.deepEqual(says(), ["Begins.", false]);
  sound.heard(frame(1, 0));
  assert.deepEqual(says(), ["You hear it.", true]);
  sound.heard(frame(1, 1, { squelched: true }));
  assert.deepEqual(says(), ["Silent: the channel is below its squelch.", true]);
  sound.muted = true;
  assert.deepEqual(says(), ["Muted.", true]);
  wait(1_600);
  assert.deepEqual(says(), ["No sound arrives.", false]);
  sound.muted = false;
  sound.heard(frame(1, 2));
  assert.deepEqual(says(), ["You hear it.", true]);

  const { status } = stream.radios.get(RADIO);
  status.error = "driver_failed";
  assert.deepEqual(says(), ["You hear it.", true]);
  wait(1_600);
  assert.deepEqual(says(), ["The driver has stopped, and is started again.", false]);
  sound.heard(frame(1, 3));
  Object.assign(status, { state: "lost", error: "node_offline" });
  assert.deepEqual(says(), ["The machine with this radio is not connected.", false]);
  status.error = null;
  assert.deepEqual(says(), ["The radio is gone. Check its plug.", false]);
  status.session_id = null;
  assert.deepEqual(says(), ["The radio is not at work.", false]);
  stream.radios.clear();
  assert.deepEqual(says(), ["The radio is not at work.", false]);
  stream.up = false;
  assert.deepEqual(says(), ["There is no connection to the platform.", false]);
  stream.up = true;
  player.held = true;
  assert.deepEqual([...says(), sound.how().help], ["This browser holds the sound back.", false, "Let it sound"]);
});

test("a scan that stays with one signal after the other does not talk over them", (t) => {
  const { sound, stream, wait } = begin(t);
  const said = [];
  const { news } = sound;
  let text = "";
  Object.defineProperty(news, "textContent", { get: () => text, set: (value) => { text = value; if (value) said.push(value); } });
  const job = { job_id: "j_1", device_id: RADIO, channel: null };
  stream.scans.set("j_1", job);
  sound.along(job);
  const signal = (hz, seconds) => {
    job.channel = station(hz);
    wait(0);
    for (let n = 0; n < seconds * 4; n += 1) {
      wait(250);
      sound.heard(frame(sound.number, n, { squelched: n % 8 > 5 }));
      sound.show();
    }
    job.channel = null;
    for (let n = 0; n < 6; n += 1) wait(250);
  };
  for (let n = 1; n < 5; n += 1) signal(n, 3);
  assert.deepEqual(said, ["You hear it."]);
  // Something is wrong for a moment, and that is over before anybody had to know.
  const { status } = stream.radios.get(RADIO);
  status.session_id = null;
  job.channel = station(9);
  wait(500);
  status.session_id = "s_1";
  wait(0);
  wait(2_000);
  assert.deepEqual(said, ["You hear it."]);
  status.session_id = null;
  for (let n = 0; n < 9; n += 1) wait(500);
  assert.deepEqual(said.slice(1), ["The radio is not at work."]);
  status.session_id = "s_1";
  signal(10, 3);
  signal(11, 3);
  assert.deepEqual(said.slice(1), ["The radio is not at work.", "You hear it."]);
  // The scan has ended, and so has everything that was to be said.
  stream.scans.clear();
  status.session_id = null;
  wait(500);
  wait(2_000);
  assert.equal(sound.wish, null);
  assert.deepEqual([said.length, text], [3, ""]);
  sound.listen(RADIO, station(1));
  wait(1_100);
  assert.equal(said.at(-1), "The radio is not at work.");
});
