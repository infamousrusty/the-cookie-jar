import assert from "node:assert/strict";
import test from "node:test";

import * as scale from "./scale.js";

const near = (a, b, by) => assert.ok(Math.abs(a - b) <= by, `${a} is not ${b}`);
/** A line whose points are 1 kHz apart, around 100 MHz. */
const line = (levels, more = {}) => ({
  centre: 100_000_000, span: levels.length * 1000, floor: -120, step: 0.5, noise: -90, pointWidth: 2000,
  levels: Uint8Array.from(levels), ...more,
});

test("a frequency is read as people write it, and nothing is guessed", () => {
  const right = {
    "100.1": 100_100_000, " 433.92 MHz ": 433_920_000, "7074k": 7_074_000, "7 074 khz": 7_074_000, "50 Hz": 50,
    "1.2G": 1_200_000_000, ".5": 500_000, "118.008333": 118_008_333, 0: 0, "5.": 5_000_000,
  };
  for (const [text, hz] of Object.entries(right)) assert.equal(scale.readFrequency(text), hz, text);
  for (const text of ["", "MHz", "100,1", "1.2.3", "-5", "1e6", "0x10", "100 m Hz", "9".repeat(20)]) {
    assert.equal(scale.readFrequency(text), null, text);
  }
});

test("what is shown can be typed again, and loses no hertz", () => {
  for (const hz of [0, 1, 999_999, 1_000_000, 100_000_000, 118_008_333, 433_920_000, 5_800_000_001]) {
    assert.equal(scale.readFrequency(scale.megahertz(hz)), hz);
    assert.equal(scale.readFrequency(scale.formatFrequency(hz)), hz);
  }
  assert.equal(scale.formatFrequency(433_920_000), "433.920 MHz");
  assert.equal(scale.formatFrequency(118_008_333), "118.008333 MHz");
  assert.equal(scale.bandOf({ centre_hz: 100_750_000, sample_rate_sps: 2_400_000 }), "99.550 MHz to 101.950 MHz");
  assert.equal(scale.bandOf({ centre_hz: 500_000, sample_rate_sps: 2_400_000 }), "0 kHz to 1.700 MHz");
  assert.equal(scale.formatFrequency(198_000), "198 kHz");
  assert.equal(scale.formatWidth(12_500), "12.5 kHz");
  assert.equal(scale.formatWidth(8_330), "8.33 kHz");
  assert.equal(scale.formatWidth(500), "500 Hz");
  assert.equal(scale.formatWidth(2_400_000, "S/s"), "2.4 MS/s");
  assert.equal(scale.formatWidth(10_000_000, "S/s"), "10 MS/s");
  assert.equal(scale.formatLevel(-61.04), "−61.0 dBFS");
});

test("a frequency has no more digits than are true", () => {
  assert.equal(scale.rounded(99_599_992, 100), 99_600_000);
  assert.equal(scale.rounded(100_123_456, 99), 100_123_460);
  assert.equal(scale.rounded(100_123_456, 0.3), 100_123_456);
});

test("the marks of the scales are round, in the picture and apart from each other", () => {
  for (const [low, high] of [[99e6, 101e6], [100.0001e6, 100.0123e6], [0, 28.8e6], [5.7e9, 5.78e9]]) {
    const marks = scale.frequencyMarks(low, high, 800, 84);
    assert.ok(marks.length >= 3, `${marks.length} marks`);
    marks.forEach(({ hz, label }, at) => {
      assert.ok(low <= hz && hz <= high);
      near(Number(label) * 1e6, hz, 0.5);
      if (at) assert.ok(((hz - marks[at - 1].hz) / (high - low)) * 800 >= 83.9);
    });
    assert.equal(new Set(marks.map(({ label }) => label)).size, marks.length);
  }
  assert.deepEqual(scale.levelMarks(-85, 0, 260, 28), [-80, -70, -60, -50, -40, -30, -20, -10, 0]);
});

test("the view stays within the band, and a zoom keeps what it is about in its place", () => {
  const band = { low: 99e6, high: 101e6 };
  assert.deepEqual(scale.within({ centre: 90e6, span: 1e6 }, band), { centre: 99.5e6, span: 1e6 });
  assert.deepEqual(scale.within({ centre: 100e6, span: 9e6 }, band), { centre: 100e6, span: 2e6 });
  assert.deepEqual(scale.within({ centre: 100e6, span: 1 }, band, 5000), { centre: 100e6, span: 5000 });
  const view = { centre: 100e6, span: 2e6 };
  const at = 100.4e6;
  const closer = scale.zoomed(view, 4, at);
  assert.equal(closer.span, 0.5e6);
  near(scale.xOf(at, closer, 800), scale.xOf(at, view, 800), 1e-6);
  near(scale.hzAt(scale.xOf(at, view, 800), view, 800), at, 1e-3);
});

test("no signal is lost between two columns, and each is where it belongs", () => {
  const one = line(new Array(4096).fill(10));
  for (const point of [0, 1, 777, 2048, 4095]) {
    one.levels.fill(10);
    one.levels[point] = 200;
    for (const across of [300, 999, 4096, 9000]) {
      const view = { centre: one.centre, span: one.span };
      const found = scale.columns(one, view, new Int16Array(across));
      const at = found.findIndex((level) => level === 200);
      assert.ok(at >= 0, `point ${point} in ${across} columns`);
      // The middle of what is lit is the frequency of the point.
      const last = found.lastIndexOf(200);
      const middle = scale.xOf(scale.frequencyOf(one, point), view, across);
      if (point) near((at + last + 1) / 2, middle, 1 + across / 4096);
    }
  }
});

test("where the radio hears nothing there is nothing", () => {
  const one = line(new Array(1000).fill(50));
  const found = [...scale.columns(one, { centre: one.centre + 500_000, span: 1_000_000 }, new Int16Array(100))];
  assert.ok(found.slice(0, 49).every((level) => level === 50));
  assert.ok(found.slice(51).every((level) => level === scale.NOTHING));
  const beside = scale.columns(one, { centre: 0, span: 1000 }, new Int16Array(10));
  assert.ok(beside.every((level) => level === scale.NOTHING));
});

test("the higher of two levels stays, also if their bytes mean something else", () => {
  const low = line([10, 100, 0], { floor: -120 });
  scale.raise(low, line([20, 40, 0], { floor: -100 }));
  // In decibels: -115 or -90, -70 or -80, -120 or -100.
  assert.deepEqual([...low.levels].map((byte) => scale.levelOf(low, byte)), [-90, -70, -100]);
  const high = line([20, 40, 0], { floor: -100 });
  scale.raise(high, line([10, 100, 0], { floor: -120 }));
  assert.deepEqual([...high.levels].map((byte) => scale.levelOf(high, byte)), [-90, -70, -100]);
  assert.ok(scale.samePoints(low, high));
  assert.ok(!scale.samePoints(low, line([1, 2, 3], { centre: 1 })));
  assert.ok(!scale.samePoints(low, line([1, 2])));
  assert.ok(!scale.samePoints(low, line([1, 2, 3], { step: 1 })));
});

test("the highest levels move to other points without becoming wider", () => {
  // Eight points of 1 kHz from 99.996 MHz: the peak is at 99.998 MHz.
  const held = { centre: 100_000_000, span: 8000, floor: -120, step: 0.5, levels: Uint8Array.of(1, 2, 200, 3, 4, 5, 6, 7) };
  const same = scale.onto(held, { ...held, levels: new Uint8Array(8) });
  assert.deepEqual([...same.levels], [...held.levels]);
  assert.ok(scale.samePoints(same, held) && same.floor === held.floor);
  // Two points in place of each, and back.
  const finer = scale.onto(held, { ...held, levels: new Uint8Array(16) });
  assert.equal(finer.levels.filter((level) => level === 200).length, 2);
  assert.ok(Math.abs(scale.frequencyOf(finer, finer.levels.indexOf(200)) - 99_998_000) <= 500);
  assert.deepEqual([...scale.onto(finer, held).levels].filter((level) => level === 200), [200]);
  // Tuned 4 kHz higher, half of it is still there, and beyond it nothing has been heard.
  const higher = scale.onto(held, { ...held, centre: 100_004_000 });
  assert.deepEqual([...higher.levels], [4, 5, 6, 7, 0, 0, 0, 0]);
});

test("the power in a channel is what was put into it", () => {
  // One signal of -40 dBFS, seen by three points: by the window its power is in each of
  // them in part, and the sum over the points counts it `pointWidth / step` times.
  const levels = new Array(1000).fill(0);
  const power = 1e-4;
  const parts = [0.5, 1, 0.5].map((part) => part * power);
  parts.forEach((part, at) => {
    levels[500 + at - 1] = Math.round((10 * Math.log10(part) + 120) / 0.5);
  });
  const found = scale.channelPower(line(levels), 100_000_000, 12_500);
  near(found.level, -40, 0.3);
  // Noise of -90 dBFS in 2 kHz is so much in 12.5 kHz.
  near(found.noise, -90 + 10 * Math.log10(12.5 / 2), 1e-9);
  assert.equal(scale.channelPower(line(levels), 100_499_000, 12_500), null);
  assert.equal(scale.channelPower(line(levels), 99_500_000, 12_500), null);
});

test("the levels shown reach from below the noise to above the strongest signal", () => {
  const { low, high } = scale.fittingRange(line([60, 60, 220, 60]));
  assert.deepEqual([low, high + 0], [-105, 0]);
  const quiet = scale.fittingRange(line([60, 60, 60]));
  assert.equal(quiet.high - quiet.low, 40);
});

test("a point is found by its frequency", () => {
  const one = line(new Array(10).fill(0));
  assert.equal(scale.pointAt(one, 100_000_000), 5);
  assert.equal(scale.pointAt(one, scale.frequencyOf(one, 9)), 9);
  assert.equal(scale.pointAt(one, scale.frequencyOf(one, 10)), null);
  assert.equal(scale.pointAt(one, 0), null);
});

test("a sideband lies on one side of its frequency, and only its far edge is moved", () => {
  const channel = { hz: 7_100_000, width: 2_800 };
  const edges = (mode) => {
    const { hz, width } = scale.passband({ ...channel, mode });
    return [hz - width / 2, hz + width / 2].map((edge) => edge - channel.hz);
  };
  assert.deepEqual(["am", "cw", "usb", "lsb"].map(edges), [[-1400, 1400], [-1400, 1400], [0, 2800], [-2800, 0]]);
  for (const [mode, edge] of [["am", 7_101_500], ["am", 7_098_500], ["usb", 7_103_000], ["lsb", 7_097_000]]) {
    assert.equal(scale.widthTo(edge, { ...channel, mode }), 3000, mode);
  }
  // Past the frequency there is no width, and the page has its least one then.
  assert.ok(scale.widthTo(7_099_000, { ...channel, mode: "usb" }) < 0);
});

test("the radio is tuned beside the channel, and to what it takes", () => {
  const rate = 2_048_000;
  const wide = [{ low_hz: 24_000_000, high_hz: 1_766_000_000 }];
  const channel = { hz: 145_500_000, width: 12_500 };
  const centre = scale.centreFor(channel, rate, wide, 1);
  assert.equal(centre, 144_988_000);
  assert.ok(scale.heard(channel, { centre, rate }));
  // Too wide to lie beside the middle.
  assert.equal(scale.centreFor({ hz: 100_000_000, width: 1_500_000 }, rate, wide, 1), 100_000_000);
  // At the lower end there is no room below, and at the very end only just enough.
  assert.equal(scale.centreFor({ hz: 24_100_000, width: 12_500 }, rate, wide, 1), 24_612_000);
  assert.equal(scale.centreFor({ hz: 23_500_000, width: 12_500 }, rate, wide, 1), 24_012_000);
  assert.equal(scale.centreFor({ hz: 23_100_000, width: 12_500 }, rate, wide, 1), 24_000_000);
  assert.equal(scale.centreFor({ hz: 20_000_000, width: 12_500 }, rate, wide, 1), null);
  // A channel that is wider than the band: the radio goes to its middle, and stays there.
  const broad = { hz: 200_000_000, width: 8_000_000 };
  assert.equal(scale.centreFor(broad, rate, wide, 1), 200_000_000);
  assert.ok(scale.heard(broad, { centre: 200_000_000, rate }));
  assert.ok(scale.heard(broad, { centre: 200_100_000, rate }));
  assert.ok(!scale.heard(broad, { centre: 200_110_000, rate }));
  // A radio that hears whole channels only.
  const steps = [{ low_hz: 2_412_000_000, high_hz: 2_472_000_000 }];
  assert.equal(scale.centreFor({ hz: 2_437_000_000, width: 1e6 }, 20e6, steps, 1_000_000), 2_432_000_000);
  for (let hz = 23e6; hz < 27e6; hz += 333_333) {
    const found = scale.centreFor({ hz, width: 25_000 }, rate, wide, 1000);
    if (found !== null) assert.ok(found % 1000 === 0 && found >= 24e6 && scale.heard({ hz, width: 25_000 }, { centre: found, rate }));
  }
});

test("there are as many points as columns, and not more than can be heard in time", () => {
  const rate = 2_048_000;
  assert.equal(scale.pointsFor(1600, { span: rate }, rate, 25), 2048);
  assert.equal(scale.pointsFor(1600, { span: rate / 16 }, rate, 25), 32768);
  assert.equal(scale.pointsFor(1600, { span: rate / 1000 }, rate, 25), 65536);
  assert.equal(scale.pointsFor(1600, { span: rate / 1000 }, 250_000, 25), 8192);
  assert.equal(scale.pointsFor(300, { span: rate }, rate, 25), 1024);
});
