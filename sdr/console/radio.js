// SDR console: what this page does with one radio. It reserves it, holds on to it, opens it
// and changes its settings.

"use strict";

import { allHeld, held, hold, letGo } from "./notes.js";
import { Refused } from "./server.js";

/** A reservation ends after 30 seconds. */
const RENEW_MS = 10_000;
/** If that did not work, or the platform says that somebody else has the radio by now. */
const AGAIN_MS = 2_000;
/** Opening a radio can take this long, because it may have to be reset first. */
const OPENING_MS = 30_000;
/** What means that the radio is no longer ours. With anything else it still can be. */
const LOST = new Set(["no_lease", "in_use", "not_allowed", "not_enabled", "not_found"]);
/** The least time between two changes, so that a slider does not use up the requests of an address. */
const PAUSE_MS = 60;

/** Rates that make sense within a range that a radio takes. */
const COMMON_RATES = [
  250_000, 500_000, 1_000_000, 1_024_000, 1_200_000, 1_440_000, 1_600_000, 1_800_000, 1_920_000, 2_048_000,
  2_400_000, 2_560_000, 2_880_000, 3_200_000, 4_000_000, 5_000_000, 8_000_000, 10_000_000,
];
const USUAL_RATE = 2_048_000;
/** A stream with fewer samples a second shows too little to begin with. */
const WIDE_ENOUGH = 1_000_000;
/** For a radio that has never been open: nobody knows yet what it takes. Its refusal tells. */
const FIRST_TRY = { centre_hz: 100_000_000, sample_rate_sps: USUAL_RATE };

/** The ways in which a radio can deliver, each once: [delivery, size of its own spectra or null]. */
export function waysOf(capabilities) {
  const found = new Map();
  for (const { delivery, spectrum_sizes: sizes, experimental } of capabilities.modes) {
    for (const size of sizes.length ? sizes : [null]) {
      const key = delivery + size;
      if (!found.has(key)) found.set(key, { delivery, size, experimental });
    }
  }
  return [...found.values()];
}

/**
 * The way that shows most, for whoever has not chosen one: every sample, unless that is only
 * a narrow piece of what the radio can hear, or else the finest spectrum without a break.
 */
export function usualWay(capabilities) {
  const ways = waysOf(capabilities);
  const highest = (mode) => Math.max(...mode.sample_rate.map((rate) => rate.high_sps));
  const isNarrow = capabilities.modes.every((mode) => mode.delivery !== "stream" || highest(mode) < WIDE_ENOUGH);
  const whole = capabilities.modes.find((mode) => mode.delivery === "spectrum" && mode.continuous_capture);
  const stream = ways.find((way) => way.delivery === "stream");
  if (stream && !isNarrow) return stream;
  if (whole) return ways.find((way) => way.delivery === "spectrum" && way.size === whole.spectrum_sizes.at(-1));
  return ways[0];
}

/** The rates of one way: [{sps, reliable}], rising. */
export function ratesOf(capabilities, delivery, size) {
  const found = new Map();
  for (const mode of capabilities.modes) {
    if (mode.delivery !== delivery) continue;
    if (size !== null && !mode.spectrum_sizes.includes(size)) continue;
    for (const { low_sps: low, high_sps: high, reliable } of mode.sample_rate) {
      const common = COMMON_RATES.filter((rate) => low <= rate && rate <= high);
      for (const rate of common.length ? common : [low, high]) found.set(rate, reliable || found.get(rate) || false);
    }
  }
  return [...found].map(([sps, reliable]) => ({ sps, reliable })).sort((a, b) => a.sps - b.sps);
}

/** Whether a rate that is no common one can be set all the same. */
function takesRate(capabilities, delivery, size, sps) {
  return capabilities.modes.some(
    (mode) =>
      mode.delivery === delivery &&
      (size === null || mode.spectrum_sizes.includes(size)) &&
      mode.sample_rate.some((rate) => rate.low_sps <= sps && sps <= rate.high_sps),
  );
}

/** The nearest frequency that the radio takes. */
export function nearestCentre(capabilities, hz) {
  const step = capabilities.tuning_step_hz;
  return capabilities.frequency
    .map(({ low_hz: low, high_hz: high }) => {
      const at = Math.round(Math.min(high, Math.max(low, hz)) / step) * step;
      return at < low ? at + step : at > high ? at - step : at;
    })
    .sort((a, b) => Math.abs(a - hz) - Math.abs(b - hz))[0];
}

/** Where to begin: at the usual place, or else in the middle of where the radio surely hears something. */
export function homeOf(capabilities) {
  const usual = FIRST_TRY.centre_hz;
  const sure = capabilities.frequency.filter(({ verified }) => verified);
  if (!sure.length || sure.some(({ low_hz: low, high_hz: high }) => low <= usual && usual <= high)) return usual;
  return nearestCentre(capabilities, (sure[0].low_hz + sure[0].high_hz) / 2);
}

/** Whether the radio takes this frequency although nobody has shown that it hears something there. */
export function isInDoubt({ frequency }, hz) {
  const there = frequency.filter(({ low_hz: low, high_hz: high }) => low <= hz && hz <= high);
  return there.length > 0 && !there.some(({ verified }) => verified);
}

/** Settings that the radio takes, as near as it can to those that are wished for. */
export function settingsFor(capabilities, wished = {}) {
  if (!capabilities) return { ...FIRST_TRY, ...wished };
  const ways = waysOf(capabilities);
  const way =
    ways.find((one) => one.delivery === wished.delivery && one.size === (wished.spectrum_size ?? null)) ||
    usualWay(capabilities);
  const rates = ratesOf(capabilities, way.delivery, way.size);
  const distance = (rate) => Math.abs(rate.sps - USUAL_RATE) + (rate.reliable ? 0 : 1e12);
  const usual = rates.toSorted((a, b) => distance(a) - distance(b))[0].sps;
  const { gain } = capabilities;
  const settings = {
    centre_hz: nearestCentre(capabilities, wished.centre_hz ?? homeOf(capabilities)),
    sample_rate_sps: takesRate(capabilities, way.delivery, way.size, wished.sample_rate_sps) ? wished.sample_rate_sps : usual,
    delivery: way.delivery,
    correction_ppm: wished.correction_ppm ?? 0,
  };
  if (way.size !== null) settings.spectrum_size = way.size;
  if (gain) {
    if (!wished.automatic_gain && gain.values.includes(wished.gain)) settings.gain = wished.gain;
    else if (gain.automatic) settings.automatic_gain = true;
    else settings.gain = gain.values[Math.floor(gain.values.length / 2)];
  }
  return settings;
}

/** Whether the radio sets its gain itself. It also does if it can and nobody has said anything. */
export function decidesGain(capabilities, { automatic_gain: automatic, gain }) {
  return Boolean(automatic || (capabilities.gain?.automatic && (gain === null || gain === undefined)));
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** What this tab does with one radio. */
export class Control {
  /**
   * `read` gives the record of the radio as it is now, `me` who is signed in, and `ask`
   * sends a request.
   */
  constructor(deviceId, { read, me, ask }) {
    this.id = deviceId;
    this.read = () => read(deviceId);
    this.me = me;
    this.ask = ask;
    /** Hears of what went wrong without anybody waiting for it. The page of the radio sets it. */
    this.trouble = null;
    /** The same, while that page is not open. */
    this.missed = null;
    this.renewing = false;
    this.stopping = false;
    /** When to renew the reservation, and before when not to ask at all. */
    this.due = 0;
    this.notBefore = 0;
    this.opening = false;
    this.wanted = null;
    this.changing = null;
    this.busy = false;
    /** The settings of the newest answer, which can be ahead of the stream. */
    this.known = null;
  }

  get path() {
    return "/devices/" + this.id;
  }

  /**
   * Who has the radio: "here" (this tab), "elsewhere" (the same person), "other", "scan", or
   * `null`. A scan gives way to everybody who reserves the radio.
   */
  get holder() {
    const lease = this.read()?.lease;
    if (!lease) return null;
    if (lease.purpose === "scan") return "scan";
    if (lease.holder_id !== this.me().user.user_id) return "other";
    return held(this.id) === lease.lease_id ? "here" : "elsewhere";
  }

  /** The settings in force, or `null` if the radio is not open. */
  get settings() {
    const { status } = this.read() || {};
    if (!status || !status.session_id) return null;
    const { configuration } = status;
    const { known } = this;
    if (known && configuration && known.run === configuration.run && known.revision > configuration.revision) return known;
    return configuration || known;
  }

  /**
   * Hold on to the radio. Call it often: it knows when it is time. Only the reservation of
   * this tab is renewed, so a tab that has slept does not make a new one.
   */
  async keep(now = performance.now()) {
    const lease = held(this.id);
    if (!lease || this.renewing || this.stopping || now < this.notBefore) return;
    if (this.holder === "here" && now < this.due) return;
    this.renewing = true;
    this.notBefore = now + AGAIN_MS;
    try {
      await this.ask("POST", this.path + "/lease", { renew: lease });
      this.due = now + RENEW_MS;
    } catch (refusal) {
      // It is tried again for as long as the reservation can hold.
      if (LOST.has(refusal.code) && !this.stopping && held(this.id) === lease) this.lose(refusal);
    } finally {
      this.renewing = false;
    }
  }

  lose(refusal) {
    letGo(this.id);
    if (this.trouble) this.trouble(refusal);
    else this.missed = refusal;
  }

  /** Reserve the radio for this tab. `over` takes it from another person, or another tab. */
  async take({ over = false } = {}) {
    const { lease_id: lease } = await this.ask("POST", this.path + "/lease", { take_over: over });
    hold(this.id, lease);
    const now = performance.now();
    this.due = now + RENEW_MS;
    // The stream says it a moment later.
    this.notBefore = now + AGAIN_MS;
  }

  /** Whether it is reserved for nothing: it is not open, and nobody looks at it here. */
  get idle() {
    return !this.trouble && !this.opening && !this.stopping && this.holder === "here" && !this.settings;
  }

  /** Reserve and open it. */
  async start(wished) {
    this.opening = true;
    try {
      await this.open(wished);
    } finally {
      this.opening = false;
    }
  }

  async open(wished) {
    await this.take();
    const ask = (capabilities) => this.ask("POST", this.path + "/session", settingsFor(capabilities, wished), OPENING_MS);
    const offer = this.read()?.capabilities;
    let session;
    try {
      session = await ask(offer);
    } catch (refusal) {
      if (offer || !["out_of_range", "not_offered"].includes(refusal.code)) throw refusal;
      // This was the first time, and only now the radio has said what it takes.
      const { capabilities } = await this.ask("GET", this.path);
      if (!capabilities) throw refusal;
      session = await ask(capabilities);
    }
    this.known = session.configuration;
  }

  /** Close it, and let others have it. */
  async stop() {
    this.stopping = true;
    try {
      await this.ask("DELETE", this.path + "/lease");
    } catch (refusal) {
      // If it is not ours any more there is nothing to give back.
      if (!LOST.has(refusal.code)) throw refusal;
    } finally {
      this.stopping = false;
    }
    letGo(this.id);
    this.known = null;
  }

  /**
   * Change some settings. While a change is on its way the next ones are collected, and go
   * as one: whoever drags a slider wants the last place and not every one on the way.
   */
  change(part) {
    this.wanted = { ...this.wanted, ...part };
    if (!this.busy) {
      this.busy = true;
      this.changing = this.send();
    }
    return this.changing;
  }

  async send() {
    try {
      await this.sendAll();
    } finally {
      this.busy = false;
    }
  }

  async sendAll() {
    /** What the platform has said after a refusal. The stream can be behind that. */
    let present = null;
    while (this.wanted) {
      const part = this.wanted;
      this.wanted = null;
      const again = present !== null;
      // Just after it was opened, the stream can still say that it is closed.
      present ??= this.settings ?? this.known;
      if (!present) throw new Refused("not_running");
      try {
        const { run, revision } = present;
        this.known = await this.ask("PATCH", this.path + "/configuration", { run, revision, ...part });
        present = null;
      } catch (refusal) {
        if (refusal.code !== "changed_meanwhile" || again) {
          this.wanted = null;
          throw refusal;
        }
        // The radio was opened again, or another page of the same person was quicker.
        this.known = present = (await this.ask("GET", this.path)).status.configuration ?? null;
        if (!present) {
          this.wanted = null;
          throw new Refused("not_running");
        }
        this.wanted = { ...part, ...this.wanted };
      }
      await wait(PAUSE_MS);
    }
  }
}

/**
 * All radios that this tab controls, whatever page is open. A radio goes on when somebody
 * looks at another page, and ends with Stop, with signing out, and with the tab.
 */
export class Controls {
  /**
   * `line` reaches the other tabs of this browser: something like a BroadcastChannel. The
   * number is another one in each of them.
   */
  constructor(options, line = new BroadcastChannel("sdr.console.1"), number = Math.random()) {
    this.options = options;
    this.all = new Map();
    // A tab that was duplicated has the notes of the first one. That one answers. If a
    // browser opens both again at once, both ask, and the lower number has it.
    this.line = line;
    this.number = number;
    this.asked = new Set(allHeld().map(([, lease]) => lease));
    this.line.onmessage = ({ data }) => this.hear(data);
    for (const lease of this.asked) this.line.postMessage({ who: lease, by: number });
    setTimeout(() => this.asked.clear(), 1000);
    for (const [id] of allHeld()) this.of(id);
  }

  hear({ who, by, mine }) {
    for (const [id, lease] of allHeld()) {
      const asking = this.asked.has(lease);
      if (lease === who && (!asking || this.number < by)) this.line.postMessage({ mine: lease });
      else if (asking && (lease === who || lease === mine)) letGo(id);
    }
  }

  of(deviceId) {
    if (!this.all.has(deviceId)) this.all.set(deviceId, new Control(deviceId, this.options));
    return this.all.get(deviceId);
  }

  /** Hold on to all of them, and give back what is reserved for nothing. */
  keep() {
    for (const control of this.all.values()) {
      if (control.idle) control.stop().catch(() => {});
      else control.keep();
    }
  }

  /** Give everything back, as far as that is possible. */
  async stopAll() {
    await Promise.allSettled(allHeld().map(([id]) => this.of(id).stop()));
  }

  /** Forget everything: somebody else may sit here now. */
  end() {
    this.line.close();
    for (const [id] of allHeld()) letGo(id);
    this.all.clear();
  }
}
