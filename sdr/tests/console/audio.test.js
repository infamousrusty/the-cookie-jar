import assert from "node:assert/strict";
import test from "node:test";

import { Player, Resampler, Timeline } from "./audio.js";

const tone = (hertz, rate, count, from = 0) => Float32Array.from({ length: count }, (_, n) => 0.5 * Math.sin((2 * Math.PI * hertz * (n + from)) / rate));

/** What is left of a sound when the nearest tone of this frequency is taken away, in decibels below it. */
function besides(sound, hertz, rate) {
  let [ss, cc, sc, xs, xc] = [0, 0, 0, 0, 0];
  const at = (n) => (2 * Math.PI * hertz * n) / rate;
  sound.forEach((x, n) => {
    const [s, c] = [Math.sin(at(n)), Math.cos(at(n))];
    ss += s * s; cc += c * c; sc += s * c; xs += x * s; xc += x * c;
  });
  const det = ss * cc - sc * sc;
  const [a, b] = [(xs * cc - xc * sc) / det, (xc * ss - xs * sc) / det];
  let [rest, all] = [0, 0];
  sound.forEach((x, n) => {
    const fit = a * Math.sin(at(n)) + b * Math.cos(at(n));
    rest += (x - fit) ** 2; all += fit ** 2;
  });
  return { left: 10 * Math.log10(rest / all), level: Math.hypot(a, b) };
}

/** The sound in pieces, as it comes. */
function pieces(from, to, hertz, { length = 720, count = 20, pull = 0 } = {}) {
  const way = new Resampler(from, to);
  const made = Array.from({ length: count }, (_, n) => way.feed(tone(hertz, from, length, n * length), pull));
  const all = new Float32Array(made.reduce((sum, one) => sum + one.length, 0));
  made.reduce((place, one) => (all.set(one, place), place + one.length), 0);
  return all;
}

test("a tone stays what it was at another rate, over the borders of the pieces", () => {
  for (const [from, to, hertz] of [[12_000, 48_000, 1_000], [12_000, 44_100, 3_400], [24_000, 48_000, 5_000], [48_000, 44_100, 15_000], [48_000, 48_000, 15_000], [48_000, 16_000, 3_000]]) {
    const all = pieces(from, to, hertz);
    assert.ok(Math.abs(all.length - (20 * 720 * to) / from) <= 2, `${from} to ${to}: ${all.length}`);
    const { left, level } = besides(all.subarray(400), hertz, to);
    assert.ok(left < -70, `${from} to ${to}: ${left} dB`);
    assert.ok(Math.abs(level - 0.5) < 0.005, `${from} to ${to}: ${level}`);
  }
});

test("what the new rate cannot hold is left out and not folded back", () => {
  const all = pieces(48_000, 16_000, 10_000);
  assert.ok(Math.max(...all.subarray(200).map(Math.abs)) < 0.001);
});

test("a pull makes it shorter by that much, and the tone higher", () => {
  const plain = pieces(12_000, 48_000, 1_000).length;
  const pulled = pieces(12_000, 48_000, 1_000, { pull: 0.005 });
  assert.ok(Math.abs(plain / pulled.length - 1.005) < 1e-4);
  assert.ok(besides(pulled.subarray(400), 1_005, 48_000).left < -70);
});

test("pieces of any length go on from each other", () => {
  const way = new Resampler(12_000, 44_100);
  const whole = [...new Resampler(12_000, 44_100).feed(tone(700, 12_000, 1_000))];
  const parts = [];
  for (let from = 0; from < 1_000; from += 7) parts.push(...way.feed(tone(700, 12_000, Math.min(7, 1_000 - from), from)));
  assert.equal(parts.length, whole.length);
  parts.forEach((value, n) => assert.ok(Math.abs(value - whole[n]) < 5e-5));
  // A piece that is shorter than what the filter needs gives nothing, and is not lost.
  way.reset();
  assert.equal(way.feed(new Float32Array(0)).length, 0);
});

const RATE = 48_000;
const PIECE = 0.06 * RATE;

test("the first piece begins a little later, and each other one where the last one ended", () => {
  const line = new Timeline(RATE);
  const first = line.next(1000.4);
  assert.deepEqual([first.start, first.fresh], [1001 + 0.2 * RATE, true]);
  line.add(PIECE);
  const second = line.next(1000 + PIECE);
  assert.deepEqual([second.start, second.fresh], [first.start + PIECE, false]);
  assert.equal(line.breaks, 0);
});

/** Pieces that come evenly by a clock that is `fast`, for so many seconds. */
function played(fast, seconds, late = () => 0) {
  const line = new Timeline(RATE);
  const ahead = [];
  for (let n = 0; n * 0.06 < seconds; n += 1) {
    const now = (n * PIECE) / (1 + fast) + late(n) * RATE;
    const { pull, start } = line.next(now);
    line.add(PIECE / (1 + pull));
    ahead.push((start - now) / RATE);
  }
  return { line, ahead };
}

test("a clock that runs a little differently is followed without a break", () => {
  // Without that a hundred parts in a million use up what is ahead in half an hour.
  for (const fast of [-2e-4, 2e-4]) {
    const { line, ahead } = played(fast, 7_200);
    assert.equal(line.breaks, 0);
    assert.ok(Math.abs(ahead.at(-1) - 0.2) < 0.02, String(ahead.at(-1)));
  }
  // And what comes unevenly does not disturb it.
  assert.equal(played(0, 60, (n) => (n % 5 ? 0 : 0.09)).line.breaks, 0);
});

test("after a break it begins anew, and says that something was missing", () => {
  const line = new Timeline(RATE);
  line.next(0);
  line.add(PIECE);
  // Everything was played by then.
  const late = line.next(RATE);
  assert.deepEqual([late.start, late.fresh, line.breaks], [1.2 * RATE, true, 1]);
  line.add(PIECE);
  assert.equal(line.next(RATE + PIECE).fresh, false);
  line.reset();
  assert.equal(line.next(5 * RATE).fresh, true);
  assert.equal(line.breaks, 1);
});

test("what a page has slept through is not made up for", () => {
  const line = new Timeline(RATE);
  let now = 0;
  const begun = [];
  for (let n = 0; n < 40; n += 1) {
    const { start, fresh } = line.next(now);
    if (fresh) begun.push([n, (start - now) / RATE]);
    line.add(PIECE);
    // All of them at once.
    now += 1;
  }
  assert.deepEqual(begun.map(([, ahead]) => Math.round(ahead * 10)), begun.map(() => 2));
  assert.ok(begun.length >= 4);
  assert.ok(begun[1][0] >= 7);
});

/** A sound card that only writes down. */
class Context {
  constructor() {
    this.state = "suspended";
    this.sampleRate = RATE;
    this.currentTime = 0;
    this.destination = {};
    this.played = [];
    this.closed = false;
  }
  async resume() { this.turn("running"); }
  async suspend() { this.turn("suspended"); }
  async close() { this.closed = true; }
  turn(state) {
    this.state = state;
    this.onstatechange?.();
  }
  createGain() {
    const plans = [];
    const gain = {
      value: 1, plans,
      setTargetAtTime(value) { this.value = value; },
      setValueAtTime: (value, at) => plans.push([value, at]),
      linearRampToValueAtTime: (value, at) => plans.push([value, at]),
      cancelScheduledValues(from) { plans.splice(0, Infinity, ...plans.filter(([, at]) => at < from)); },
    };
    const made = { gain, connect(to) { this.to = to; } };
    this.volume ??= made;
    return made;
  }
  createBuffer(channels, length, sampleRate) {
    return { channels, length, sampleRate, copyToChannel(data) { this.data = data; } };
  }
  createBufferSource() {
    const { played } = this;
    return { until: null, connect(to) { this.to = to; }, start(at) { this.at = at; played.push(this); }, stop(at) { this.until = at; } };
  }
}

/** What there is to hear of the pieces of one run at this time, from 0 to 1. */
function heardOf(gain, moment, first = 1) {
  let [before, at] = [first, -Infinity];
  for (const [value, when] of gain.plans) {
    if (moment < when) return before === value || at === -Infinity ? before : before + ((value - before) * (moment - at)) / (when - at);
    [before, at] = [value, when];
  }
  return before;
}

function loud() {
  const context = new Context();
  const player = new Player(() => context);
  return { context, player };
}

test("nothing is played before somebody has pressed something, and then without a gap", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { context, player } = loud();
  assert.equal(player.runs, false);
  assert.equal(player.play(tone(440, 12_000, 720), 12_000), false);
  assert.equal(context.played.length, 0);
  player.setVolume(0.5);
  player.start();
  assert.ok(player.runs);
  assert.equal(context.volume.gain.value, 0.5);
  for (let n = 0; n < 5; n += 1) {
    context.currentTime = 1 + n * 0.06;
    assert.equal(player.play(tone(440, 12_000, 720, n * 720), 12_000), false);
  }
  assert.equal(context.played.length, 5);
  assert.equal(context.played[0].at, 1.2);
  // It begins without a crack.
  assert.equal(context.played[0].buffer.data[0], 0);
  context.played.reduce((before, piece) => {
    assert.equal(Math.round(piece.at * RATE), Math.round(before.at * RATE) + before.buffer.length);
    return piece;
  });
  // And if nothing more comes, it ends without one, and only there.
  const { end, cut } = player.run;
  const over = context.played[4].at + context.played[4].buffer.length / RATE;
  assert.deepEqual([over - 0.0101, over - 0.005, over].map((at) => Math.round(heardOf(end.gain, at) * 100)), [100, 50, 0]);
  assert.equal(heardOf(end.gain, context.played[4].at), 1);
  assert.deepEqual([context.played[4].to, end.to, cut.to, context.volume.to], [end, cut, context.volume, context.destination]);

  context.played[0].onended();
  player.stop();
  // What waits is cut off, and that is not heard as a crack either.
  const stopped = context.played[1].until;
  assert.ok(stopped > context.currentTime && stopped < context.currentTime + 0.05);
  assert.ok(context.played.slice(1).every(({ until }) => until === stopped));
  assert.deepEqual([stopped - 0.0101, stopped].map((at) => heardOf(cut.gain, at)), [1, 0]);
  assert.equal(context.played[0].until, null);
  assert.equal(player.runs, true);
  t.mock.timers.tick(80);
  assert.equal(player.runs, false);
  player.start();
  // Whoever begins again at once is not cut off by the end before.
  player.stop();
  player.start();
  t.mock.timers.tick(80);
  assert.equal(player.runs, true);
  assert.equal(player.play(tone(440, 12_000, 720), 12_000), false);
  player.close();
  assert.equal(player.runs, false);
  assert.equal(context.closed, false);
  t.mock.timers.tick(80);
  assert.ok(context.closed);
  player.close();
});

test("what has faded away is heard again with the next piece, and stays so", () => {
  const { context, player } = loud();
  player.start();
  const play = (n) => {
    context.currentTime = 1 + n * 0.06;
    assert.equal(player.play(tone(440, 48_000, 2880, n * 2880), 48_000), false);
  };
  for (let n = 0; n < 5; n += 1) play(n);
  // The computer has much to do. The sound card is already past the end of what it was given,
  // and has dealt with all that was planned, when the page still takes it for some time away.
  const { gain } = player.run.end;
  gain.plans.length = 0;
  for (let n = 5; n < 10; n += 1) play(n);
  const heard = context.played.slice(5).map(({ at }) => heardOf(gain, at + 0.001, 0));
  assert.deepEqual(heard, [1, 1, 1, 1, 1]);
});

test("a break ends what still waits, and another rate begins anew", () => {
  const { context, player } = loud();
  player.start();
  const broken = [];
  for (let n = 0; n < 12; n += 1) broken.push(player.play(tone(440, 48_000, 2880), 48_000));
  // More than there is room for: the page has slept.
  assert.equal(broken.filter(Boolean).length, 1);
  assert.ok(context.played.slice(0, 7).every(({ until }) => until !== null));
  const last = context.played.at(-1);
  const { run, resampler } = player;
  assert.equal(player.play(tone(440, 12_000, 720), 12_000), false);
  assert.notEqual(player.resampler, resampler);
  // It follows the one before, and that one fades away while this one begins.
  const other = context.played.at(-1);
  assert.notEqual(player.run, run);
  assert.equal(Math.round(other.at * RATE), Math.round(last.at * RATE) + last.buffer.length);
  assert.deepEqual([last.until, heardOf(run.end.gain, other.at), other.buffer.data[0]], [null, 0, 0]);
});

test("a browser that holds the sound back is noticed", (t) => {
  let now = 1000;
  t.mock.method(performance, "now", () => now);
  const { context, player } = loud();
  context.resume = async () => { throw new Error("not allowed"); };
  let told = 0;
  player.changed = () => (told += 1);
  player.start();
  assert.equal(player.held, false);
  now += 501;
  assert.equal(player.held, true);
  context.turn("running");
  assert.equal(told, 1);
  assert.equal(player.held, false);
  player.play(tone(440, 12_000, 720), 12_000);
  // A call comes in on a telephone.
  context.turn("interrupted");
  assert.equal(player.held, true);
  player.play(tone(440, 12_000, 720), 12_000);
  assert.equal(context.played.length, 1);
});
