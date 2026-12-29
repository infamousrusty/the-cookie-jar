import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { Stream, missingBetween, readFrame } from "./stream.js";

/** Frames that the platform has made (test_console.py). */
const frames = Object.fromEntries(
  Object.entries(JSON.parse(readFileSync("frames.json", "utf-8"))).map(([name, hex]) => [name, Uint8Array.from(Buffer.from(hex, "hex")).buffer]),
);

test("a spectrum is read as the platform wrote it", () => {
  const { levels, ...frame } = readFrame(frames.spectrum);
  assert.deepEqual(frame, {
    subscription: 7, sequence: 4_294_967_295, time: 1_798_372_800.25, centre: 5_800_000_001, run: 3, revision: 4,
    interval: 0.1, lost: 512, analysed: 0.5, span: 80_000_000, floor: -140, step: 0.5, noise: -95.5, pointWidth: 878.90625,
    gap: true, overload: false, uncalibrated: true, simulated: false,
  });
  assert.deepEqual([...levels], Array.from({ length: 1024 }, (_, at) => at % 256));
});

test("sound is read as the platform wrote it", () => {
  const { samples, ...frame } = readFrame(frames.sound);
  assert.deepEqual(frame, {
    subscription: 9, sequence: 5, time: 1_798_372_800.25, centre: 5_800_000_000, run: 3, revision: 4,
    interval: 0.1, lost: 512, analysed: 0.5, rate: 48_000, level: -20.25, squelched: true,
    gap: false, overload: true, uncalibrated: false, simulated: false,
  });
  assert.deepEqual([...samples], [0, 1 / 32768, -1, 32767 / 32768]);
});

const spoiltOne = (frame) => (at, value) => {
  const copy = frame.slice(0);
  new Uint8Array(copy)[at] = value;
  return readFrame(copy);
};

test("anything else is no sound", () => {
  assert.equal(readFrame(frames["two channels"]), null);
  const spoilt = spoiltOne(frames.sound);
  assert.ok(spoilt(95, 1));
  // The kind, the number of values, the channels, the encoding, and no rate at all.
  for (const [at, value] of [[5, 1], [60, 3], [60, 0], [68, 2], [69, 0]]) assert.equal(spoilt(at, value), null, `byte ${at}`);
  // Its rate decides how much there is to do for it.
  const at = (rate) => {
    const copy = frames.sound.slice(0);
    new DataView(copy).setUint32(56, rate, true);
    return readFrame(copy);
  };
  for (const rate of [0, 1, 7_999, 50_001, 4_294_967_295]) assert.equal(at(rate), null, String(rate));
  for (const rate of [8_000, 50_000]) assert.equal(at(rate).rate, rate);
  const long = (count) => {
    const copy = new Uint8Array(96 + 2 * count);
    copy.set(new Uint8Array(frames.sound, 0, 96));
    new DataView(copy.buffer).setUint32(60, count, true);
    return readFrame(copy.buffer);
  };
  assert.equal(long(12_000).samples.length, 12_000);
  assert.equal(long(12_001), null);
  assert.equal(readFrame(frames.sound.slice(0, -1)), null);
  // Nothing in it.
  const empty = frames.sound.slice(0, 96);
  new DataView(empty).setUint32(60, 0, true);
  assert.equal(readFrame(empty), null);
});

test("anything else is no spectrum", () => {
  assert.equal(readFrame("text"), null);
  const spoilt = spoiltOne(frames.spectrum);
  assert.ok(spoilt(95, 0));
  // Another mark, version, kind, length of the header and encoding.
  for (const [at, value] of [[0, 1], [4, 2], [5, 2], [6, 95], [6, 100], [6, 104], [80, 1]]) assert.equal(spoilt(at, value), null, `byte ${at}`);
  // Lengths that fit together, but the levels would begin at an odd place.
  const askew = frames.spectrum.slice(0);
  const head = new DataView(askew);
  head.setUint16(6, 104, true);
  head.setUint32(60, 1016, true);
  assert.equal(readFrame(askew).levels.length, 1016);
  head.setUint16(6, 100, true);
  head.setUint32(60, 1020, true);
  assert.equal(readFrame(askew), null);
  assert.equal(readFrame(frames.spectrum.slice(0, -1)), null);
  assert.equal(readFrame(frames.spectrum.slice(0, 95)), null);
  assert.equal(readFrame(new ArrayBuffer(0)), null);
});

test("what is missing is counted, also where the numbers begin again", () => {
  assert.equal(missingBetween(null, 5), 0);
  assert.equal(missingBetween(5, 6), 0);
  assert.equal(missingBetween(5, 9), 3);
  assert.equal(missingBetween(2 ** 32 - 1, 0), 0);
  assert.equal(missingBetween(2 ** 32 - 2, 1), 2);
  // A new view counts from nought, and nothing was lost by that.
  assert.equal(missingBetween(253, 0), 0);
  assert.equal(missingBetween(253, 253), 0);
});

/** A line whose other end is the test. */
class Socket {
  static all = [];
  constructor(address) {
    this.address = address;
    this.sent = [];
    this.closed = false;
    Socket.all.push(this);
  }
  send(text) { this.sent.push(JSON.parse(text)); }
  close() {
    this.closed = true;
    queueMicrotask(() => this.onclose());
  }
  say(message) { this.onmessage({ data: message instanceof ArrayBuffer ? message : JSON.stringify(message) }); }
}

function begin(t, signedIn = async () => true) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  Socket.all = [];
  const heard = [];
  const stream = new Stream("ws://radio/stream", signedIn, (address) => new Socket(address));
  for (const what of ["line", "radios", "scans", "signals", "frame", "peaks", "refused", "sound", "silent", "unheard", "strange", "out"]) stream.on[what] = (value) => heard.push([what, value]);
  stream.start();
  return { stream, heard, tick: (ms) => t.mock.timers.tick(ms), rest: () => new Promise(setImmediate) };
}
const radio = (id, name = "One") => ({ type: "radio", radio: { device: { device_id: id, name }, status: { device_id: id }, lease: null, capabilities: { a: 1 } } });
const ALL = { type: "all_told" };
const scan = (job_id, ended_at = null) => ({ type: "scan", job: { job_id, ended_at } });

test("every radio is known as it is now", (t) => {
  const { stream, heard } = begin(t);
  const [socket] = Socket.all;
  assert.equal(socket.binaryType, "arraybuffer");
  socket.onopen();
  socket.say(radio("a"));
  socket.say(radio("b"));
  socket.say({ type: "status", status: { device_id: "a", state: "in_use" }, lease: { holder_name: "alex" } });
  assert.equal(stream.radios.get("a").status.state, "in_use");
  assert.equal(stream.radios.get("a").lease.holder_name, "alex");
  assert.deepEqual(stream.radios.get("a").capabilities, { a: 1 });
  socket.say({ type: "status", status: { device_id: "a", state: "ready" } });
  assert.equal(stream.radios.get("a").lease, null);
  socket.say({ type: "status", status: { device_id: "nobody" } });
  socket.say({ type: "removed", device_id: "b" });
  assert.deepEqual([...stream.radios.keys()], ["a"]);
  // Once for the line, and once for everything that is new.
  assert.equal(heard.filter(([what]) => what === "radios").length, 6);
  assert.equal(stream.complete, false);
  socket.say(ALL);
  assert.equal(stream.complete, true);
  assert.deepEqual(heard.slice(-2), [["radios", undefined], ["scans", undefined]]);
  const before = heard.length;
  socket.say(ALL); // every two seconds, and nothing is new
  assert.equal(heard.length, before);
  let beats = 0;
  stream.on.beat = () => { beats += 1; };
  socket.say({ type: "peaks", subscription: 1 });
  socket.say(frames.spectrum);
  assert.deepEqual(heard.slice(-2).map(([what]) => what), ["peaks", "frame"]);
  assert.equal(beats, 2);
  // What nobody here can read is said once, and not twenty-five times a second.
  socket.say(frames.audio);
  socket.say(frames.audio);
  socket.onmessage({ data: "{" });
  assert.deepEqual(heard.slice(-2), [["frame", heard.at(-2)[1]], ["strange", "bad_frame"]]);
});

test("a frame of a newer platform is told from one that is broken", (t) => {
  const { heard } = begin(t);
  Socket.all[0].onopen();
  const newer = frames.spectrum.slice(0);
  new Uint8Array(newer)[4] = 2;
  Socket.all[0].say(newer);
  assert.deepEqual(heard.at(-1), ["strange", "newer_schema"]);
});

test("after a break the page watches again, and only what is told again is there", async (t) => {
  const { stream, heard, tick, rest } = begin(t);
  assert.equal(stream.watch("a", { size: 1024 }), 1);
  const [first] = Socket.all;
  assert.deepEqual(first.sent, []);
  first.onopen();
  assert.deepEqual(first.sent, [{ type: "watch", subscription: 1, device_id: "a", view: { size: 1024 } }]);
  stream.drawn({ subscription: 1, sequence: 9 });
  assert.deepEqual(first.sent[1], { type: "drawn", subscription: 1, sequence: 9 });
  first.say(radio("a"));
  first.say(radio("b"));
  first.say(ALL);
  first.onclose();
  await rest();
  assert.equal(stream.radios.size, 2);
  tick(2000);
  const [, second] = Socket.all;
  // Another view has another number, so nothing of the old one is taken for it.
  stream.unwatch(1);
  assert.equal(stream.watch("a", { size: 4096 }), 2);
  second.onopen();
  assert.deepEqual(second.sent.map(({ subscription, view }) => [subscription, view]), [[2, { size: 4096 }]]);
  second.say(radio("b"));
  // Until all are told, nobody knows whether the other one is still there.
  assert.deepEqual([...stream.radios.keys()], ["a", "b"]);
  second.say(ALL);
  assert.deepEqual([...stream.radios.keys()], ["b"]);
  // The old one has nothing to say any more.
  first.say(radio("ghost"));
  first.onclose();
  assert.deepEqual([...stream.radios.keys()], ["b"]);
  assert.deepEqual(heard.filter(([what]) => what === "line"), [["line", ""], ["line", ""], ["line", ""]]);
  stream.unwatch(2);
  stream.unwatch(2);
  assert.equal(second.sent.length, 2);
});

test("the last radio can be forgotten during a break, too", async (t) => {
  const { stream, heard, tick, rest } = begin(t);
  Socket.all[0].onopen();
  Socket.all[0].say(radio("a"));
  Socket.all[0].say(ALL);
  Socket.all[0].onclose();
  await rest();
  tick(2000);
  Socket.all[1].onopen();
  Socket.all[1].say(ALL);
  assert.equal(stream.radios.size, 0);
  assert.deepEqual(heard.at(-2), ["radios", undefined]);
});

test("scans are known until they end", async (t) => {
  const { stream, heard, tick, rest } = begin(t);
  Socket.all[0].onopen();
  for (const id of ["one", "two", "three"]) Socket.all[0].say(scan(id));
  Socket.all[0].say(ALL);
  assert.deepEqual([...stream.scans.keys()], ["one", "two", "three"]);
  const { job } = scan("one", "2026-12-27T00:00:00Z");
  Socket.all[0].say({ type: "scan", job });
  assert.deepEqual([...stream.scans.keys()], ["two", "three"]);
  assert.deepEqual(heard.at(-1), ["scans", job]);
  const signals = { type: "signals", events: [], missed: true };
  Socket.all[0].say(signals);
  assert.deepEqual(heard.at(-1), ["signals", signals]);

  // One that has ended during a break is not told of again.
  Socket.all[0].onclose();
  await rest();
  tick(2000);
  Socket.all[1].onopen();
  Socket.all[1].say(scan("three"));
  assert.deepEqual([...stream.scans.keys()], ["two", "three"]);
  Socket.all[1].say(ALL);
  assert.deepEqual([...stream.scans.keys()], ["three"]);
  assert.deepEqual(heard.at(-1), ["scans", undefined]);
  stream.stop();
  assert.equal(stream.scans.size, 0);
});

test("a view that is refused is not asked for again after a break", async (t) => {
  const { stream, heard, tick, rest } = begin(t);
  Socket.all[0].onopen();
  stream.watch("a", {});
  const other = stream.watch("b", {});
  Socket.all[0].say({ type: "refused", subscription: 1, code: "too_many" });
  assert.equal(heard.at(-1)[1].code, "too_many");
  Socket.all[0].onclose();
  await rest();
  tick(2000);
  Socket.all[1].onopen();
  assert.deepEqual(Socket.all[1].sent.map(({ subscription }) => subscription), [other]);
});

test("a channel is listened to, changed under its number, and refused by itself", async (t) => {
  const { stream, heard, tick, rest } = begin(t);
  Socket.all[0].onopen();
  const seen = stream.watch("a", {});
  const number = stream.listen("a", { frequency_hz: 1 });
  stream.retune(number, "a", { frequency_hz: 2 });
  assert.notEqual(number, seen);
  const last = Socket.all[0].sent.at(-1);
  assert.deepEqual(last, { type: "listen", subscription: number, device_id: "a", channel: { frequency_hz: 2 } });
  Socket.all[0].say(frames.sound);
  assert.equal(heard.at(-1)[0], "sound");
  Socket.all[0].say(frames.spectrum);
  assert.equal(heard.at(-1)[0], "frame");
  Socket.all[0].say({ type: "silent", subscription: number, code: "out_of_range", detail: "frequency_hz" });
  assert.deepEqual([heard.at(-1)[0], heard.at(-1)[1].code], ["silent", "out_of_range"]);
  // After a break it is asked for as it was last.
  Socket.all[0].onclose();
  await rest();
  tick(2000);
  Socket.all[1].onopen();
  assert.deepEqual(Socket.all[1].sent.at(-1), last);
  Socket.all[1].say({ type: "refused", subscription: number, code: "not_for_everyone" });
  assert.equal(heard.at(-1)[0], "unheard");
  Socket.all[1].say({ type: "refused", subscription: seen, code: "too_many" });
  assert.equal(heard.at(-1)[0], "refused");
  assert.equal(stream.watches.size, 0);
});

test("why the platform ends the line is told, and it is tried ever more slowly", async (t) => {
  const { heard, tick, rest } = begin(t);
  for (let count = 0; count < 5; count += 1) {
    const socket = Socket.all[count];
    socket.onopen();
    socket.say({ type: "ended", code: "too_many", detail: "open pages" });
    socket.onclose();
    assert.deepEqual(heard.findLast(([what]) => what === "line"), ["line", "too_many"]);
    await rest();
    // By now it waits for more than six seconds.
    tick(count < 4 ? 10_000 : 5_000);
    assert.equal(Socket.all.length, count < 4 ? count + 2 : 5);
    if (count < 4) assert.equal(Socket.all[count + 1].closed, false);
  }
});

test("a line that has fallen silent is given up, and tried again ever more slowly", async (t) => {
  const { heard, tick, rest } = begin(t);
  Socket.all[0].onopen();
  tick(5900);
  Socket.all[0].say(ALL); // also without any radio
  tick(5900);
  assert.equal(Socket.all[0].closed, false);
  tick(200);
  assert.equal(Socket.all[0].closed, true);
  assert.deepEqual(heard.slice(-3), [["line", ""], ["radios", undefined], ["scans", undefined]]);
  const waits = [];
  for (let count = 1; count < 8; count += 1) {
    await rest();
    let waited = 0;
    while (Socket.all.length === count) {
      tick(50);
      waited += 50;
      assert.ok(waited < 12_000);
    }
    waits.push(waited);
    // This one never opens, and nobody says so.
    tick(6000);
  }
  [500, 1000, 2000, 4000, 8000, 8000, 8000].forEach((wait, at) => assert.ok(waits[at] >= wait * 0.75 && waits[at] <= wait * 1.25 + 50, `${waits}`));

  // Once something has come, the next break is a new one.
  await rest();
  while (Socket.all.length === 8) tick(50);
  Socket.all.at(-1).onopen();
  Socket.all.at(-1).say(radio("a"));
  const count = Socket.all.length;
  Socket.all.at(-1).close();
  await rest();
  tick(700);
  assert.equal(Socket.all.length, count + 1);
});

test("whoever is signed out is not connected again", async (t) => {
  const { stream, heard, tick, rest } = begin(t, async () => false);
  Socket.all[0].onopen();
  Socket.all[0].onclose();
  await rest();
  tick(60_000);
  assert.equal(Socket.all.length, 1);
  assert.deepEqual(heard.at(-1)[0], "out");
  stream.start();
  assert.equal(Socket.all.length, 2);
  stream.stop();
  await rest();
  tick(60_000);
  assert.equal(Socket.all.length, 2);
});
