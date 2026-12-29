// SDR console: from the pieces of sound that arrive to the loudspeaker.
//
// The pieces come unevenly, and the clock of the radio is never quite that of the sound
// card. So a little is kept ahead, and played a trace faster or slower to keep it so.
// Everything runs in the page itself: an AudioWorklet exists only on pages with a secure
// connection, and this one may have none.

"use strict";

/** So much sound is kept ahead, in seconds. It is also how late it is heard. */
const AHEAD_S = 0.2;
/** With more than this the page has slept, and what it missed is not made up for. */
const MOST_S = 0.6;
/** A piece that would have to begin sooner comes too late. Until then the end of the one
 * before it is not settled. */
const LEAST_S = 0.03;
/** The most by which it is played faster or slower. Nobody hears that. */
const PULL = 0.005;
/** About so many pieces make the mean of what is ahead. */
const STEADY = 20;
/** Sound that begins or ends in the middle of a wave would do so with a crack. */
const FADE_S = 0.01;
/** The thread of the sound card is ahead of what a page takes for now by less than this. */
const SOON_S = 0.02;
/** After so long everything has faded away. */
const SILENT_MS = 80;
/** So long a loudspeaker may take to begin. */
const BEGINS_MS = 500;

/** Values that go into one that comes out, and places between two of them that are known. */
const TAPS = 64;
const PHASES = 128;
/** The share of the band that passes. The rest is where the filter falls off. */
const PASSES = 0.92;

/** The modified Bessel function of the first kind, for the window of Kaiser. */
function bessel(x) {
  let sum = 1;
  let term = 1;
  for (let n = 1; term > sum * 1e-12; n += 1) {
    term *= (x / (2 * n)) ** 2;
    sum += term;
  }
  return sum;
}

/** The filter for each place between two values, one row after the other. */
function filters(cut) {
  const table = new Float32Array((PHASES + 1) * TAPS);
  const beta = 8;
  for (let phase = 0; phase <= PHASES; phase += 1) {
    const row = table.subarray(phase * TAPS, (phase + 1) * TAPS);
    for (let tap = 0; tap < TAPS; tap += 1) {
      const at = tap - TAPS / 2 + 1 - phase / PHASES;
      const wave = at === 0 ? 1 : Math.sin(Math.PI * cut * at) / (Math.PI * cut * at);
      row[tap] = wave * bessel(beta * Math.sqrt(Math.max(0, 1 - (at / (TAPS / 2)) ** 2)));
    }
    const sum = row.reduce((a, b) => a + b, 0);
    row.forEach((value, tap) => (row[tap] = value / sum));
  }
  return table;
}

/** Sound of one sample rate at another one. It remembers the end of each piece, so that the
 * next one goes on from there without a break. */
export class Resampler {
  constructor(from, to) {
    this.from = from;
    this.step = from / to;
    this.table = filters(PASSES * Math.min(1, to / from));
    this.reset();
  }

  /** Nothing was before what comes next. */
  reset() {
    this.rest = new Float32Array(TAPS - 1);
    this.place = 0;
  }

  /** The next piece. With a `pull` of 0.001 it becomes a thousandth shorter. */
  feed(samples, pull = 0) {
    const { rest, table } = this;
    const step = this.step * (1 + pull);
    const all = new Float32Array(rest.length + samples.length);
    all.set(rest);
    all.set(samples, rest.length);
    const count = Math.max(0, Math.ceil((all.length - TAPS + 1 - this.place) / step));
    const made = new Float32Array(count);
    let { place } = this;
    for (let n = 0; n < count; n += 1, place += step) {
      const first = Math.floor(place);
      const phase = (place - first) * PHASES;
      const row = Math.floor(phase);
      const share = phase - row;
      const [near, far] = [row * TAPS, (row + 1) * TAPS];
      let sum = 0;
      for (let tap = 0; tap < TAPS; tap += 1) {
        sum += all[first + tap] * (table[near + tap] + share * (table[far + tap] - table[near + tap]));
      }
      made[n] = sum;
    }
    const done = all.length - TAPS + 1;
    this.rest = all.slice(done);
    this.place = place - done;
    return made;
  }
}

/** When each piece begins. All times are samples of the sound card. */
export class Timeline {
  constructor(rate) {
    this.rate = rate;
    /** How often the sound was interrupted since it began. */
    this.breaks = 0;
    this.reset();
  }

  /** The next piece is a first one. */
  reset() {
    this.end = null;
    this.mean = AHEAD_S * this.rate;
  }

  /**
   * How a piece that has just come is played: {start, pull, fresh}. `fresh` says that it
   * does not go on from the one before, and that nothing of what waits is to be heard.
   */
  next(now) {
    const { rate } = this;
    const ahead = this.end === null ? 0 : this.end - now;
    const fresh = ahead < LEAST_S * rate || ahead > MOST_S * rate;
    if (fresh) {
      if (this.end !== null) this.breaks += 1;
      this.reset();
      this.end = Math.ceil(now + AHEAD_S * rate);
    } else {
      this.mean += (ahead - this.mean) / STEADY;
    }
    const wanted = AHEAD_S * rate;
    const pull = Math.max(-1, Math.min(1, (this.mean - wanted) / wanted)) * PULL;
    return { start: this.end, pull, fresh };
  }

  /** So long is the piece that begins there. */
  add(length) {
    this.end += length;
  }
}

/** Pieces that go on from each other. However they end, they fade away. */
class Run {
  constructor(context, to) {
    this.context = context;
    this.waiting = new Set();
    /** When the last piece begins to fade away. */
    this.fades = 0;
    // Two of them, because one can be at work when the other one is needed.
    [this.end, this.cut] = [context.createGain(), context.createGain()];
    this.end.connect(this.cut);
    this.cut.connect(to);
  }

  /** The next piece begins at this moment. Nobody knows yet whether one comes after it. */
  add(buffer, start) {
    const { context, end: { gain } } = this;
    const piece = context.createBufferSource();
    piece.buffer = buffer;
    piece.connect(this.end);
    piece.onended = () => this.waiting.delete(piece);
    piece.start(start);
    this.waiting.add(piece);
    const end = start + buffer.length / buffer.sampleRate;
    // The piece before does not fade away. If the sound card was faster than this page and it
    // has, then this one is heard nevertheless, and so nothing planned before that is undone.
    gain.cancelScheduledValues(this.fades);
    gain.setValueAtTime(1, start);
    this.fades = Math.max(start, end - FADE_S);
    gain.setValueAtTime(1, this.fades);
    gain.linearRampToValueAtTime(0, end);
  }

  /** Nothing of what waits is heard any more. */
  stop() {
    const from = this.context.currentTime + SOON_S;
    this.cut.gain.setValueAtTime(1, from);
    this.cut.gain.linearRampToValueAtTime(0, from + FADE_S);
    for (const piece of this.waiting) piece.stop(from + FADE_S);
    this.waiting.clear();
  }
}

/** The loudspeaker of this page. */
export class Player {
  constructor(make = () => new AudioContext({ latencyHint: "balanced" })) {
    this.make = make;
    this.context = null;
    /** What is said when the browser holds the sound back, or lets it go again. */
    this.changed = () => {};
    this.level = 1;
    this.run = null;
    this.timer = 0;
  }

  /** Whether anything can be heard now. */
  get runs() {
    return this.context?.state === "running";
  }

  /** Whether the browser holds the sound back: it was asked for, and has not begun. */
  get held() {
    return !this.runs && performance.now() - this.since > BEGINS_MS;
  }

  /** Get ready. Browsers allow that only while somebody presses something. */
  start() {
    clearTimeout(this.timer);
    this.clear();
    if (!this.context) {
      this.context = this.make();
      this.volume = this.context.createGain();
      this.volume.gain.value = this.level;
      this.volume.connect(this.context.destination);
      this.context.onstatechange = () => this.changed();
    }
    this.timeline = new Timeline(this.context.sampleRate);
    this.resampler = null;
    this.since = performance.now();
    // It says so by itself if it may not, and stays as it was.
    this.context.resume().catch(() => {});
  }

  /** How loud, from 0 to 1. */
  setVolume(level) {
    this.level = level;
    this.volume?.gain.setTargetAtTime(level, this.context.currentTime, FADE_S);
  }

  /** Play this after what has come before: numbers from -1 to 1 at this rate. Says whether
   * the sound was interrupted before it. */
  play(samples, rate) {
    if (!this.runs) return false;
    const { context, timeline } = this;
    const { breaks } = timeline;
    const { start, pull, fresh } = timeline.next(context.currentTime * context.sampleRate);
    const other = this.resampler?.from !== rate;
    if (other) this.resampler = new Resampler(rate, context.sampleRate);
    if (fresh) {
      this.clear();
      this.resampler.reset();
    }
    const broken = timeline.breaks > breaks;
    const made = this.resampler.feed(samples, pull);
    if (!made.length) return broken;
    if (fresh || other) {
      this.run = new Run(context, this.volume);
      const fade = Math.min(made.length, Math.round(FADE_S * context.sampleRate));
      for (let n = 0; n < fade; n += 1) made[n] *= n / fade;
    }
    const buffer = context.createBuffer(1, made.length, context.sampleRate);
    buffer.copyToChannel(made, 0);
    this.run.add(buffer, start / context.sampleRate);
    timeline.add(made.length);
    return broken;
  }

  /** Nothing of what waits is heard any more. */
  clear() {
    this.run?.stop();
    this.run = null;
  }

  /** What comes next has nothing to do with what came before. */
  anew() {
    this.clear();
    this.timeline?.reset();
  }

  /** Be silent, and give the loudspeaker back. */
  stop() {
    this.clear();
    this.timer = setTimeout(() => this.context?.suspend().catch(() => {}), SILENT_MS);
  }

  /** For good. */
  close() {
    const { context } = this;
    clearTimeout(this.timer);
    this.clear();
    this.context = null;
    if (!context) return;
    context.onstatechange = null;
    setTimeout(() => context.close().catch(() => {}), SILENT_MS);
  }
}
