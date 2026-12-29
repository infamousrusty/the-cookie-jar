// SDR console: what this page lets somebody hear. It goes on when they look at another page,
// and there is one bar for it, below all of them.
//
// One tab plays one channel: that of the console of a radio, or whatever a scan stays with.

"use strict";

import { button, field, h, once, render, setText } from "./ui.js";
import { Player } from "./audio.js";
import { MODES } from "./catalogue.js";
import { why } from "./controls.js";
import { errorText } from "./errors.js";
import { readNotice } from "./legal.js";
import { between, recall, remember } from "./notes.js";
import { toPage } from "./place.js";
import { formatFrequency, formatLevel, rounded } from "./scale.js";
import { missingBetween } from "./stream.js";

/** Whoever drags the edge of a channel does not want every width on the way. */
const PAUSE_MS = 100;
/** The level moves all the time. It is written so often. */
const LEVEL_MS = 250;
/** Pieces of sound come many times a second. After this long without one nothing is heard. */
const LATE_MS = 1500;
/** What was refused is asked for again so often: a notice, a plan or a place can be there now. */
const AGAIN_MS = 3000;
/** What does not last for so long is not said to those who only hear this page. */
const LASTS_MS = 1000;

/** Why there is no sound of a radio that is open, by what does not fit. */
const SILENT = {
  frequency_hz: "The radio is tuned to another place.",
  bandwidth_hz: "The channel is too wide or too narrow for this mode.",
  sample_rate_sps: "The radio is too slow for so wide a channel.",
  delivery: "The radio hears only single moments now, or gives finished spectra. Those have no sound.",
};

/** The channel as the platform wants it, from one of the console. */
export const wantedOf = ({ hz, mode, width, squelch }) => ({ frequency_hz: hz, mode, bandwidth_hz: width, squelch_dbfs: squelch });

/** What a slider at this place means. To an ear half as loud is about a tenth of the power. */
const loudness = (percent) => (percent / 100) ** 2;

export class Sound {
  /** `place` is where the bar goes. */
  constructor(app, place, player = new Player()) {
    this.app = app;
    this.player = player;
    /** What somebody wants to hear: {deviceId, jobId}. The second is that of a scan. */
    this.wish = null;
    this.channel = null;
    /** What was asked for last, and the number that its sound has. */
    this.asked = "";
    this.number = null;
    /** How many channels were asked for under that number. */
    this.times = 0;
    this.timer = 0;
    /** How often the sound was interrupted. */
    this.breaks = 0;
    /** The page that shows whether something is heard. */
    this.changed = () => {};
    this.forget();
    this.build(place);
    player.changed = () => {
      // The platform sends nothing more until it hears that the last piece was taken.
      if (player.runs && this.last) {
        this.at = performance.now();
        app.stream.drawn(this.last);
      }
      this.show();
    };
  }

  /** What was said about the sound before is about something else. */
  forget() {
    /** Why there is none, if the platform has said so. */
    this.silent = null;
    /** The last piece, and when it came. */
    this.last = null;
    this.at = 0;
    /** Nobody has lost what is missing before the next one: it was not wanted, or not taken. */
    this.excused = true;
  }

  // --- what somebody wants ---

  /** Let this channel be heard. Only while somebody presses something, or browsers forbid it. */
  listen(deviceId, channel) {
    this.begin({ deviceId, jobId: "" });
    this.channel = channel;
    this.ask();
  }

  /** Let that be heard what a scan stays with. */
  along({ job_id: jobId, device_id: deviceId }) {
    this.begin({ deviceId, jobId });
    this.follow();
  }

  begin(wish) {
    this.unwatch();
    this.wish = wish;
    this.channel = null;
    this.refusal = null;
    this.breaks = 0;
    this.quiet();
    this.player.start();
    this.player.setVolume(this.muted ? 0 : loudness(this.percent));
  }

  /** Whether it is this that is heard: the console of a radio, or a scan. */
  plays(deviceId, jobId = "") {
    return this.wish !== null && (jobId ? this.wish.jobId === jobId : this.wish.deviceId === deviceId && !this.wish.jobId);
  }

  /** The channel of this console is another one now. */
  tune(deviceId, channel) {
    if (!this.plays(deviceId)) return;
    this.channel = channel;
    this.ask();
  }

  stop() {
    if (!this.wish) return;
    this.unwatch();
    this.wish = this.channel = null;
    this.quiet();
    this.player.stop();
    this.show();
  }

  // --- what the platform is asked for ---

  /** Ask for the channel as it is now, at once or after a moment. */
  ask() {
    if (this.timer) return;
    this.send();
    this.timer = setTimeout(() => {
      this.timer = 0;
      if (this.wish) this.send();
    }, PAUSE_MS);
  }

  send() {
    const { channel, wish, app } = this;
    const asked = channel ? JSON.stringify(channel) : "";
    if (asked === this.asked) return;
    if (this.refusal?.asked !== asked) this.refusal = null;
    if (!channel) this.unwatch();
    else if (this.number === null) {
      this.forget();
      this.number = app.stream.listen(wish.deviceId, channel);
      this.times = 1;
    } else {
      app.stream.retune(this.number, wish.deviceId, channel);
      this.times += 1;
    }
    this.asked = asked;
    this.show();
  }

  /** The same once more, and with a new number. */
  askAnew() {
    this.asked = "";
    this.ask();
  }

  unwatch() {
    if (this.number !== null) this.app.stream.unwatch(this.number);
    this.number = null;
    this.asked = "";
    this.player.anew();
    this.forget();
  }

  // --- what the platform says ---

  /** Something has come from the platform. A scan can stay with something else now. */
  follow() {
    if (!this.wish) return;
    if (!this.app.stream.up) {
      // Afterwards the last channel is asked for again, and what comes begins anew.
      this.last = this.silent = null;
      this.times = Math.min(this.times, 1);
    }
    if (this.wish.jobId) {
      const { stream } = this.app;
      const job = stream.scans.get(this.wish.jobId);
      // During a break nobody knows. Afterwards every scan is told of again.
      if (!job && stream.up && !stream.told) return this.stop();
      this.channel = job?.channel ?? null;
      this.ask();
    }
    if (this.refusal && this.channel) {
      const past = performance.now() - this.refusal.at;
      if (this.number === null && past > AGAIN_MS) this.askAnew();
      // It was asked for again, and is not refused any more.
      else if (this.number !== null && past > AGAIN_MS + LATE_MS) this.refusal = null;
    }
    this.show();
  }

  heard(frame) {
    if (frame.subscription !== this.number) return;
    const missing = missingBetween(this.last?.sequence ?? null, frame.sequence) > 0 || frame.gap;
    this.last = frame;
    this.at = performance.now();
    this.refusal = null;
    if (!this.player.runs) {
      this.excused = true;
      return;
    }
    // What is missing also comes late. That is one interruption, however long it was.
    const broken = this.player.play(frame.samples, frame.rate);
    if (!this.excused && (missing || broken)) this.breaks += 1;
    this.excused = false;
    this.app.stream.drawn(frame);
  }

  told({ subscription, code, detail }) {
    if (subscription !== this.number) return;
    this.silent = code ? { code, detail } : null;
    this.refusal = null;
  }

  refused({ subscription, code, detail }) {
    if (subscription !== this.number) return;
    const { asked } = this;
    this.number = null;
    this.player.anew();
    this.forget();
    // With more than one channel under this number it can be about any of them.
    if (this.times > 1) return this.askAnew();
    this.refusal = { code, detail, asked, at: performance.now() };
    this.show();
  }

  // --- the bar ---

  build(place) {
    this.percent = recall("volume", { percent: 60 }, { percent: between(0, 100) }).percent;
    this.muted = false;
    this.what = h("a", { class: "sound-what" });
    this.state = h("span", { class: "sound-state" });
    this.level = h("span", { class: "sound-level muted" });
    this.news = h("p", { class: "sr-only", attrs: { role: "status" } });
    this.quiet();
    this.help = button("", () => once(this.help, () => this.helping()), "secondary");
    this.mute = button("Mute", () => {
      this.muted = !this.muted;
      this.mute.setAttribute("aria-pressed", String(this.muted));
      this.player.setVolume(this.muted ? 0 : loudness(this.percent));
      this.show();
    }, "secondary chip");
    this.mute.setAttribute("aria-pressed", "false");
    const slider = h("input", { attrs: { type: "range", min: 0, max: 100, step: 1, value: this.percent } });
    slider.addEventListener("input", () => {
      this.percent = Number(slider.value);
      remember("volume", { percent: this.percent });
      if (!this.muted) this.player.setVolume(loudness(this.percent));
    });
    const volume = field("Volume", slider);
    volume.classList.add("sound-volume");
    this.bar = h("section", { class: "sound-bar", attrs: { "aria-label": "Sound", hidden: true } }, [
      h("div", { class: "sound-text" }, [this.what, this.state, this.level]),
      this.help, this.mute, volume,
      button("Stop listening", () => this.stop(), "secondary"),
      this.news,
    ]);
    render(place, this.bar);
    // On a narrow window it has several lines, and nothing that has the focus is to be below it.
    this.size = new ResizeObserver(() => {
      document.documentElement.style.setProperty("--sound-height", this.bar.offsetHeight + "px");
    });
    this.size.observe(this.bar);
  }

  show() {
    this.changed();
    // It also goes away by itself, when a scan ends.
    if (!this.wish && this.bar.contains(document.activeElement)) document.getElementById("view").focus();
    this.bar.hidden = !this.wish;
    if (!this.wish) return;
    const { deviceId, jobId } = this.wish;
    const { stream } = this.app;
    const name = stream.radios.get(deviceId)?.device.name ?? "a radio that is gone";
    // What a scan has found is not known to the last hertz.
    const hz = this.channel && (jobId ? rounded(this.channel.frequency_hz, 100) : this.channel.frequency_hz);
    const what = this.channel ? formatFrequency(hz) + ", " + MODES[this.channel.mode][0] : "";
    setText(this.what, [jobId && "Scan", what, name].filter(Boolean).join(", "));
    this.what.setAttribute("href", jobId ? toPage("scanner") : toPage("console", deviceId));
    const { text, help = "", trouble = false, heard = false, begins = false } = this.how();
    setText(this.state, text);
    this.say(begins ? "" : text, trouble);
    if (!help && document.activeElement === this.help) this.mute.focus();
    this.help.hidden = !help;
    setText(this.help, help);
    const now = performance.now();
    if (heard && now - (this.written ?? -Infinity) < LEVEL_MS) return;
    this.written = heard ? now : -Infinity;
    const { breaks } = this;
    const times = breaks ? breaks.toLocaleString() + (breaks === 1 ? " interruption" : " interruptions") : "";
    setText(this.level, heard ? [formatLevel(this.last.level), times].filter(Boolean).join(", ") : "");
  }

  /**
   * How it is in words. `help` is the name of a button that does something about it,
   * `trouble` says that something is wrong, `heard` that sound arrives, and `begins` that
   * this is not known yet.
   */
  how() {
    const { stream, me } = this.app;
    const trouble = true;
    if (!stream.up) return { text: "There is no connection to the platform.", trouble };
    if (this.player.held) return { text: "This browser holds the sound back.", help: "Let it sound", trouble };
    if (this.refusal) {
      const { code, detail } = this.refusal;
      const help = code === "notice_needed" && me.role === "administrator" ? "Read the notice" : "";
      return { text: errorText(code, detail), help, trouble };
    }
    if (!this.channel) return { text: "Waits for a signal." };
    const { session_id: session, state, error } = stream.radios.get(this.wish.deviceId)?.status ?? {};
    if (!session) return { text: "The radio is not at work.", trouble };
    if (state === "lost") return { text: errorText(error ?? "radio_lost"), trouble };
    if (this.silent) return { text: SILENT[this.silent.detail] ?? errorText(this.silent.code), trouble };
    if (!this.last) return { text: "Begins.", begins: true };
    if (performance.now() - this.at > LATE_MS) return { text: error ? errorText(error) : "No sound arrives.", trouble };
    if (this.muted) return { text: "Muted.", heard: true };
    return { text: this.last.squelched ? "Silent: the channel is below its squelch." : "You hear it.", heard: true };
  }

  /**
   * Say it to whoever cannot see it. That is how it begins, every trouble, and when that is
   * over. What comes and goes with each signal is not said: it would talk over the sound.
   */
  say(text, trouble) {
    const wanted = trouble || this.troubled ? text : "";
    if (wanted === this.saying) return;
    clearTimeout(this.sayer);
    this.saying = wanted;
    if (!wanted || wanted === this.news.textContent) return;
    this.sayer = setTimeout(() => {
      setText(this.news, wanted);
      this.troubled = trouble;
      this.saying = "";
    }, LASTS_MS);
  }

  /** Nothing was said yet about what is heard now. */
  quiet() {
    clearTimeout(this.sayer);
    this.saying = "";
    this.troubled = true;
    setText(this.news, "");
  }

  async helping() {
    if (this.player.held) return void this.player.start();
    try {
      this.dialog = await readNotice(this.app, "listening", () => {
        // The scan that somebody listened to can have ended in the meantime.
        if (this.wish) this.askAnew();
      }, () => (this.help.hidden ? this.mute : this.help));
    } catch (refusal) {
      setText(this.state, why(refusal));
    }
  }

  /** Nobody is signed in any more. */
  end() {
    this.dialog?.close();
    this.stop();
    clearTimeout(this.timer);
    this.size.disconnect();
    this.bar.remove();
    this.player.close();
  }
}
