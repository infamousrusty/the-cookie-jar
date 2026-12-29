// SDR console: the live console. The spectrum and the waterfall of one radio, tuning, and
// its settings.
//
// Two things are tuned here. The radio hears a band round its middle. The channel is the
// part of it that matters now, and belongs to this page alone. Moving the channel within
// the band changes nothing at the radio, so everybody who looks can do it. The radio is
// moved only when the channel would leave the band, and only by whoever controls it.

"use strict";

import { button, confirmButton, field, h, once, render, select, setText, stat, table, viewHeader } from "./ui.js";
import { MODES, RECEPTION, WIDTHS, bandAt, channelText, found, modeChoices } from "./catalogue.js";
import { PERHAPS, choose, number, radioControls, replace, sheet, tick, toggle, unanswered, why } from "./controls.js";
import { between, oneOf, orNull, recall, remember } from "./notes.js";
import { toPage } from "./place.js";
import { homeOf, isInDoubt, nearestCentre } from "./radio.js";
import { LONGEST, lengthText, wish } from "./recording.js";
import { wantedOf } from "./sound.js";
import {
  FEWEST_POINTS, centreFor, channelPower, fittingRange, formatFrequency, formatLevel, formatWidth, heard, hzAt,
  megahertz, passband, pointsFor, readFrequency, rounded, widthTo, within, xOf, zoomed,
} from "./scale.js";
import { PeakHold, paintSpectrum } from "./spectrum.js";
import { missingBetween } from "./stream.js";
import { Surface } from "./surface.js";
import { Waterfall, formatAgo } from "./waterfall.js";
import { stateOf, holderOf } from "./receivers.js";
import { errorText } from "./errors.js";

const STRONGEST = 5;
/** Why this page does not tune the radio. */
const HOLDS = {
  elsewhere: "you control it elsewhere.",
  scan: "a scan uses it. With Start you have it at once, and the scan waits.",
  other: "somebody else controls it.",
};
const MOST_MARKERS = 20;
/** More bookmarks than this are not listed here. Whoever looks for one types a part of it. */
const LISTED = 50;
/** The one for the airband is a third of 25 kHz, and no whole number of hertz. */
const STEPS = [1, 10, 100, 500, 1_000, 2_500, 5_000, 6_250, 25_000 / 3, 9_000, 10_000, 12_500, 25_000, 50_000, 100_000, 1_000_000];
const HISTORIES = [30, 60, 120, 300, 600];
const SIZES = [1024, 2048, 4096, 8192, 16384, 32768, 65536];
const WINDOWS = [
  ["blackman_harris", "Blackman-Harris, to find signals"], ["flat_top", "Flat top, to read levels"],
  ["hann", "Hann"], ["hamming", "Hamming"], ["rectangular", "None"],
];
const AVERAGES = [[0, "Not"], [0.2, "0.2 s"], [0.5, "0.5 s"], [1, "1 s"], [3, "3 s"], [10, "10 s"]];
const RATES = [1, 2, 5, 10, 25, 50];
const NARROWEST = 50;
const WIDEST = 5_000_000;
/** The texts below the picture follow so often. Faster nobody can read them. */
const TEXT_MS = 400;
/** What a key has done is said when no other one has followed for so long. */
const PAUSE_MS = 600;
/** An overload comes and goes. Until it has been gone for so long, it is one. */
const CALM_MS = 5000;
/** A pointer that moves less than this has clicked. */
const SLOP = 5;
/** So near to its edge a passband can be taken hold of. */
const EDGE = 7;

const USUAL = {
  channel: { hz: 100_000_000, mode: "nfm", width: 12_500, step: 12_500, squelch: null },
  picture: { size: 0, window: "blackman_harris", averaging_s: 0, frames_per_s: 25, seconds: 60, hold: false },
  levels: { low: -110, high: -20, fits: true },
  settings: { sample_rate_sps: null, delivery: null, spectrum_size: null, gain: null, automatic_gain: null, correction_ppm: null },
  markers: { list: [] },
};
const flag = (value) => typeof value === "boolean";
const hertz = (value) => Number.isSafeInteger(value) && value >= 0;
/** What of a note is believed. What a radio takes is seen when it is started. */
const FITS = {
  channel: { hz: hertz, mode: oneOf(Object.keys(MODES)), width: between(NARROWEST, WIDEST), step: oneOf(STEPS), squelch: orNull(between(-200, 20)) },
  picture: {
    size: oneOf([0, ...SIZES]), window: oneOf(WINDOWS.map(([name]) => name)), averaging_s: oneOf(AVERAGES.map(([s]) => s)),
    frames_per_s: oneOf(RATES), seconds: oneOf(HISTORIES), hold: flag,
  },
  levels: { low: between(-200, 10), high: between(-190, 20), fits: flag },
  settings: {
    sample_rate_sps: orNull(hertz), delivery: orNull(oneOf(["stream", "burst", "spectrum"])), spectrum_size: orNull(hertz),
    gain: orNull(Number.isFinite), automatic_gain: orNull(flag), correction_ppm: orNull(between(-1000, 1000)),
  },
  markers: { list: Array.isArray },
};
const note = (name, deviceId = "") => recall((name + " " + deviceId).trim(), USUAL[name], FITS[name]);

/** Why a view was refused, in the words of this page. */
const TOO_MANY = {
  "points in a second": "Your pages ask for too much of this radio. Choose fewer points or fewer pictures a second.",
  "different views": "There are as many different pictures of this radio as there can be. Choose the points and the window of another page.",
};

/**
 * The page. `app` is {stream, me, control, ask}, and `wanted` the id of a bookmark to go
 * to, or a frequency in hertz. Gives a function that leaves it.
 */
export function live(root, app, deviceId, wanted = "") {
  const page = new Live(root, app, deviceId);
  page.readCatalogue(wanted);
  return () => page.leave();
}

class Live {
  constructor(root, app, deviceId) {
    this.app = app;
    this.id = deviceId;
    this.channel = note("channel", deviceId);
    this.settings = note("settings", deviceId);
    this.picture = note("picture");
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) this.picture.frames_per_s = Math.min(this.picture.frames_per_s, 5);
    this.levels = note("levels", deviceId);
    if (this.levels.high - this.levels.low < 10) this.levels = { ...USUAL.levels };
    this.markers = note("markers", deviceId).list.filter((one) => hertz(one?.hz) && typeof one.name === "string").slice(0, MOST_MARKERS);
    this.bookmarks = [];
    /** The bands of the plan in use, and where the names of the bookmarks were drawn. */
    this.bands = [];
    this.names = [];
    this.view = null;
    this.frame = null;
    this.hold = new PeakHold();
    this.water = new Waterfall();
    this.peaks = [];
    this.pointer = null;
    this.paused = false;
    this.missed = 0;
    this.sequence = null;
    this.request = 0;
    this.texts = 0;
    this.offered = null;
    /** The view that is asked for, and the number that its frames have. */
    this.watched = "";
    this.number = null;
    this.state = null;
    this.overloaded = -Infinity;
    this.starting = false;
    this.control = app.control(deviceId);
    this.control.trouble = (refusal) => this.fail(refusal);
    this.build(root);
    this.surfaces = [this.spectrum, this.waterfall].map((canvas) => new Surface(canvas, () => this.draw()));
    this.bind();
    app.stream.on.radios = () => this.follow();
    app.stream.on.frame = (frame) => this.take(frame);
    app.stream.on.peaks = (message) => this.strongest(message);
    app.stream.on.refused = (message) => this.refused(message);
    app.stream.on.strange = (code) => this.fail({ message: errorText(code) });
    // A page that nobody sees draws nothing, so no picture of that time is missing.
    this.turned = () => {
      this.sequence = null;
    };
    document.addEventListener("visibilitychange", this.turned);
    this.follow();
    this.showChannel();
    this.showMarkers();
    // If this radio is heard already, then what this page shows.
    app.sound.tune(deviceId, wantedOf(this.channel));
    app.sound.changed = () => this.listens?.setAttribute("aria-pressed", String(app.sound.plays(deviceId)));
    app.sound.changed();
    app.stream.on.recordings = () => this.showRecording();
    this.showRecording();
    if (this.control.missed) this.fail(this.control.missed);
    this.control.missed = null;
  }

  leave() {
    const { stream } = this.app;
    // The radio goes on, and so does the reservation: sdr.js holds on to it.
    this.control.trouble = null;
    clearTimeout(this.saying);
    cancelAnimationFrame(this.request);
    document.removeEventListener("visibilitychange", this.turned);
    for (const what of ["radios", "frame", "peaks", "refused", "strange", "recordings"]) delete stream.on[what];
    if (this.number !== null) stream.unwatch(this.number);
    for (const surface of this.surfaces) surface.destroy();
    this.app.sound.changed = () => {};
    this.dialog?.close();
    this.gone = true;
  }

  // --- the parts of the page ---

  build(root) {
    this.title = h("h1", { class: "view-title", attrs: { tabindex: "-1" } });
    this.simulated = h("span", { class: "pill warn", text: "simulated", attrs: { hidden: true } });
    this.pill = h("span", { class: "pill" });
    this.who = h("span", { class: "muted" });
    this.buttons = h("div", { class: "row live-buttons" });
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.news = h("p", { class: "sr-only", attrs: { role: "status" } });

    render(root, [
      h("div", { class: "row spread live-head" }, [this.title, h("div", { class: "row" }, [this.simulated, this.pill, this.who, this.buttons])]),
      this.trouble,
      this.news,
      h("div", { class: "live-layout" }, [
        h("div", { class: "live-main" }, [this.tuner(), this.figure(), this.readings()]),
        h("div", { class: "live-side" }, [this.radioCard(), this.squelchCard(), this.bookmarkCard(), this.pictureCard(), this.markerCard()]),
      ]),
    ]);
  }

  tuner() {
    this.frequency = h("input", {
      class: "frequency",
      attrs: { type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false", "aria-describedby": "frequency-help" },
    });
    this.frequency.addEventListener("keydown", (event) => {
      if (event.key === "Enter") this.typed();
      else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        this.typed();
        this.stepBy(event.key === "ArrowUp" ? 1 : -1);
      } else if (event.key === "Escape") this.showChannel(true);
    });
    this.frequency.addEventListener("change", () => this.typed());
    this.frequency.addEventListener("blur", () => this.showChannel(true));
    this.steps = select(STEPS.map((hz) => [hz, formatWidth(hz)]), this.channel.step);
    this.steps.addEventListener("change", () => this.keepChannel({ step: Number(this.steps.value) }));
    const step = (label, name, by) => {
      const el = h("button", { class: "btn secondary step", text: label, attrs: { type: "button", "aria-label": name } });
      el.addEventListener("click", () => this.stepBy(by));
      return el;
    };
    this.width = number("Width", {
      value: this.channel.width / 1000, min: NARROWEST / 1000, max: WIDEST / 1000, step: "any", unit: "kHz",
      onChange: (kilohertz) => this.setWidth(Math.round(kilohertz * 1000)),
    });
    const widths = h("datalist", { id: "usual-widths" }, WIDTHS.map(([hz, text]) => h("option", { attrs: { value: hz / 1000, label: text } })));
    this.width.input.setAttribute("list", widths.id);
    this.mode = select(modeChoices(), this.channel.mode);
    // Each mode has a width that fits it. Another one can be typed afterwards.
    this.mode.addEventListener("change", () => this.keepChannel({ mode: this.mode.value, width: MODES[this.mode.value][1] }));
    this.bandText = h("p", { class: "muted" });
    this.bandUse = button("Use its mode", () => {
      const { mode, bandwidth_hz: width } = bandAt(this.bands, this.channel.hz) ?? {};
      if (mode) this.keepChannel({ mode, width: width ?? MODES[mode][1] });
    }, "secondary");
    this.bandRow = h("div", { class: "row spread tuner-band", attrs: { hidden: true } }, [this.bandText, this.bandUse]);
    const mode = field("Mode", this.mode);
    mode.classList.add("mode");
    // Whoever may only look hears nothing.
    this.listens = this.app.me.role === "viewer" ? null : toggle("Listen", false, (on) => {
      if (on) this.app.sound.listen(this.id, wantedOf(this.channel));
      else this.app.sound.stop();
    });
    this.records = this.app.me.role === "viewer" ? null : button("Record", () => once(this.records, () => this.record()), "secondary chip");
    this.recordText = h("p", { class: "muted tuner-record", attrs: { hidden: true } });
    return h("div", { class: "card tuner" }, [
      h("div", { class: "tuner-frequency" }, [
        field("Frequency (MHz)", this.frequency),
        step("−", "One step down", -1),
        step("+", "One step up", 1),
      ]),
      field("Step", this.steps),
      mode,
      this.width.row,
      widths,
      this.listens,
      this.records,
      this.recordText,
      this.bandRow,
      h("p", { id: "frequency-help", class: "sr-only", text: "Megahertz, or with a unit, such as 7074 kHz. Up and down change it by one step." }),
    ]);
  }

  figure() {
    const canvas = (name, extra) => h("canvas", { class: "live-canvas " + name, attrs: extra });
    this.spectrum = canvas("live-spectrum", {
      tabindex: "0", role: "application", "aria-roledescription": "tuning scale",
      "aria-label": "Spectrum. Its readings are in the text below.", "aria-describedby": "live-help",
    });
    this.waterfall = canvas("live-waterfall", { "aria-hidden": "true" });
    this.overlay = h("p", { class: "live-overlay" });
    this.holds = toggle("Peak hold", this.picture.hold, (on) => {
      this.hold.reset();
      this.keyHold.hidden = !on;
      this.keepPicture({ hold: on });
    });
    const key = (kind, text) => h("span", { class: "live-key " + kind, text });
    this.keyHold = key("hold", "Highest since peak hold");
    this.keyHold.hidden = !this.picture.hold;
    this.pauses = toggle("Pause", false, (on) => this.pause(on));
    const press = (label, name, work) => {
      const el = button(label, work, "secondary");
      if (name) el.setAttribute("aria-label", name);
      return el;
    };
    this.middle = press("Radio to the middle", "", () => this.toMiddle());
    this.middle.title = "Tune the middle of what the radio hears to this frequency";
    return h("div", { class: "live-figure" }, [
      h("div", { class: "live-frame" }, [this.spectrum, this.waterfall, this.overlay]),
      h("div", { class: "row live-tools" }, [
        press("−", "Zoom out", () => this.zoom(1 / 2)),
        press("+", "Zoom in", () => this.zoom(2)),
        press("Whole band", "", () => this.wholeBand()),
        press("◀", "Move to lower frequencies", () => this.pan(-0.5)),
        press("▶", "Move to higher frequencies", () => this.pan(0.5)),
        this.holds,
        this.pauses,
        this.middle,
      ]),
      h("p", { class: "row live-keys muted" }, [
        key("now", "Now"), this.keyHold, key("noise", "Noise"), key("peak", "Strongest signals"), key("saved", "Bookmarks"),
      ]),
      h("details", { class: "live-help" }, [
        h("summary", { text: "Mouse, touch and keys" }),
        h("p", {
          id: "live-help",
          class: "muted",
          text:
            "Click to tune, and click the name of a bookmark to receive it as it was saved. Drag to move, and drag an edge of the channel to make it wider. Turn the wheel or pinch to zoom. " +
            "With the picture chosen: left and right tune by one step, with Shift by ten; + and − zoom; Page up and Page down move; " +
            "0 shows the whole band, C goes to the channel; [ and ] change its width; L listens, R records, P holds the peaks, M sets a marker, Space pauses.",
        }),
      ]),
    ]);
  }

  readings() {
    const reading = (label) => {
      const tile = stat(label, "—");
      return { tile, value: tile.lastChild };
    };
    this.level = reading("Level in the channel");
    this.above = reading("Above the noise");
    this.noise = reading("Noise in the channel");
    this.overload = reading("Overload");
    this.lost = reading("Lost");
    this.load = reading("Processor");
    this.rows = Array.from({ length: STRONGEST }, () => {
      const row = { hz: null, cells: ["", "", "", ""].map(() => h("span")) };
      row.tune = button("Tune", () => row.hz !== null && this.tune(row.hz), "secondary");
      return row;
    });
    this.signals = h("h2", { class: "card-title", text: "Strongest signals", attrs: { tabindex: "-1" } });
    const list = table(["Frequency", "Level", "Above the noise", "Width", ""], this.rows.map((row) => [...row.cells, row.tune]), "The strongest signals");
    this.rows.forEach((row) => {
      row.line = row.tune.parentNode.parentNode;
      row.line.hidden = true;
    });
    this.none = h("p", { class: "muted", text: "No signal stands out of the noise." });
    this.beyond = h("p", { class: "muted", attrs: { hidden: true }, text: "The channel reaches beyond what the radio hears, so its level is not known. Make it narrower, or bring the radio to the middle." });
    this.uncalibrated = h("p", { class: "muted", attrs: { hidden: true }, text: "Levels are not calibrated: 0 dBFS is the most that this radio can take in with its present gain, and says nothing about the aerial." });
    return h("div", {}, [
      h("div", { class: "stat-grid live-readings" }, [this.level, this.above, this.noise, this.overload, this.lost, this.load].map(({ tile }) => tile)),
      this.beyond,
      this.uncalibrated,
      h("section", { class: "card" }, [this.signals, this.none, list]),
    ]);
  }

  radioCard() {
    this.radioFields = h("fieldset", { class: "live-fields" });
    this.about = h("p", { class: "muted" });
    this.limits = h("ul", { class: "muted live-limits" });
    return h("section", { class: "card" }, [h("h2", { class: "card-title", text: "Radio" }), this.radioFields, this.about, this.limits]);
  }

  squelchCard() {
    this.squelch = number("Opens at", {
      value: this.channel.squelch ?? -60, min: -200, max: 20, step: 1, unit: "dBFS",
      onChange: (level) => this.keepChannel({ squelch: level }),
    });
    this.squelched = tick("Squelch", this.channel.squelch !== null, (yes) => {
      // A little above what is there now, if nothing was typed.
      const power = yes && this.power();
      this.keepChannel({ squelch: yes ? Math.round(power ? power.noise + 6 : -60) : null });
      if (yes) this.squelch.set(this.channel.squelch, true);
    });
    this.opens = h("p", { class: "muted" });
    return h("section", { class: "card" }, [
      h("h2", { class: "card-title", text: "Squelch" }),
      this.squelched.row,
      this.squelch.row,
      this.opens,
      h("p", { class: "muted", text: "While the channel is weaker than this, whoever listens hears nothing." }),
    ]);
  }

  pictureCard() {
    const { picture } = this;
    const list = (options, name, read = Number) => {
      const el = select(options, picture[name]);
      el.addEventListener("change", () => this.keepPicture({ [name]: read(el.value) }));
      return el;
    };
    const level = (label, name, low, high) =>
      number(label, {
        value: this.levels[name], min: low, max: high, step: 5, unit: "dBFS",
        onChange: (value) => {
          const levels = { ...this.levels, [name]: value, fits: false };
          // The scale has at least ten decibels.
          if (levels.high - levels.low < 10) levels[name === "low" ? "high" : "low"] = name === "low" ? value + 10 : value - 10;
          this.setLevels(levels);
        },
      });
    this.low = level("Lowest level", "low", -200, 10);
    this.high = level("Highest level", "high", -190, 20);
    this.fits = tick("Fit the levels to the signal", this.levels.fits, (fits) => this.setLevels({ ...this.levels, fits }));
    return h("section", { class: "card" }, [
      h("h2", { class: "card-title", text: "Picture" }),
      h("div", { class: "live-fields" }, [
        field("Waterfall shows", list(HISTORIES.map((s) => [s, formatAgo(s)]), "seconds")),
        field("Points", list([[0, "Automatic"], ...SIZES.map((n) => [n, n.toLocaleString()])], "size")),
        field("Window", list(WINDOWS, "window", String)),
        field("Averaged over", list(AVERAGES, "averaging_s")),
        field("Pictures a second", list(RATES.map((n) => [n, String(n)]), "frames_per_s")),
        this.fits.row,
        this.low.row,
        this.high.row,
      ]),
    ]);
  }

  markerCard() {
    this.markerList = h("ul", { class: "live-markers" });
    this.markerName = h("input", { attrs: { type: "text", maxlength: 40, autocomplete: "off" } });
    const add = () => {
      this.mark(this.markerName.value.trim());
      this.markerName.value = "";
    };
    this.markerName.addEventListener("keydown", (event) => event.key === "Enter" && add());
    return h("section", { class: "card" }, [
      h("h2", { class: "card-title", text: "Markers" }),
      this.markerList,
      h("div", { class: "row marker-new" }, [field("Name of the marker", this.markerName), button("Mark this frequency", add, "secondary")]),
      h("p", { class: "muted", text: "They stay in this browser." }),
    ]);
  }

  bookmarkCard() {
    this.find = h("input", { attrs: { type: "search", autocomplete: "off" } });
    this.find.addEventListener("input", () => this.showBookmarks());
    this.saved = h("ul", { class: "live-markers live-bookmarks" });
    this.savedNote = h("p", { class: "muted" });
    const name = h("input", { attrs: { type: "text", maxlength: 80, autocomplete: "off" } });
    const save = button("Save this channel", () => once(save, () => this.attempt(async () => {
      const { hz, mode, width, squelch } = this.channel;
      if (!name.value.trim()) {
        name.focus();
        throw new Error("A bookmark needs a name.");
      }
      try {
        await this.app.ask("POST", "/bookmarks", { name: name.value.trim(), frequency_hz: hz, mode, bandwidth_hz: width, squelch_dbfs: squelch });
      } catch (refusal) {
        if (unanswered(refusal)) refusal.message += PERHAPS;
        throw refusal;
      }
      name.value = "";
      setText(this.news, "Saved " + formatFrequency(hz));
      await this.readBookmarks();
    })), "secondary");
    name.addEventListener("keydown", (event) => event.key === "Enter" && save.click());
    return h("section", { class: "card" }, [
      h("h2", { class: "card-title", text: "Bookmarks" }),
      field("Find", this.find),
      this.saved,
      this.savedNote,
      this.app.me.role === "viewer" ? null : h("div", { class: "row marker-new" }, [field("Name of the bookmark", name), save]),
    ]);
  }

  // --- bookmarks and the band plan ---

  /** They are read when the page opens, and the bookmarks after each change that is made here. */
  async readCatalogue(wanted) {
    const none = (refusal) => this.fail(refusal);
    const plan = async () => {
      const { in_use: id } = await this.app.ask("GET", "/band-plans");
      if (id) this.bands = (await this.app.ask("GET", "/band-plans/" + id)).entries;
    };
    await Promise.all([this.readBookmarks().catch(none), plan().catch(none)]);
    if (this.gone) return;
    this.showBand();
    this.draw();
    if (!wanted) return;
    // What the radio hears now decides whether it has to be tuned.
    if (!this.app.stream.complete) await new Promise((known) => (this.known = known));
    if (this.gone) return;
    // Once is enough: whoever loads the page again wants to be where they were then.
    history.replaceState(null, "", toPage("console", this.id));
    const one = this.bookmarks.find(({ bookmark_id: id }) => id === wanted);
    if (/^\d+$/.test(wanted)) this.tune(Number(wanted));
    else if (one) this.use(one);
    else this.fail({ message: "This bookmark no longer exists." });
  }

  async readBookmarks() {
    const { bookmarks } = await this.app.ask("GET", "/bookmarks");
    if (this.gone) return;
    this.bookmarks = bookmarks;
    this.showBookmarks();
    this.draw();
  }

  showBookmarks() {
    const all = found(this.bookmarks, this.find.value);
    render(this.saved, all.slice(0, LISTED).map((one) => {
      const tune = button("Tune", () => this.use(one), "secondary");
      tune.title = one.name;
      const text = h("span", { text: one.name + ", " + formatFrequency(one.frequency_hz) });
      text.title = channelText(one);
      return h("li", { class: "row spread" }, [text, tune]);
    }));
    const more = all.length - LISTED;
    setText(this.savedNote, more > 0 ? more.toLocaleString() + " more. Type a part of the name, a tag or the frequency." : all.length ? "" : this.bookmarks.length ? "No bookmark has all of these words." : "There are no bookmarks yet.");
  }

  /** Receive a bookmark as it was saved. */
  use(one) {
    this.tune(one.frequency_hz, { mode: one.mode, width: one.bandwidth_hz, squelch: one.squelch_dbfs ?? null });
  }

  /** What the plan in use says about the frequency. */
  showBand() {
    const band = bandAt(this.bands, this.channel.hz);
    this.bandRow.hidden = !band;
    if (!band) return;
    setText(this.bandText, [band.name + ", " + formatFrequency(band.low_hz) + " to " + formatFrequency(band.high_hz), band.service, RECEPTION[band.reception]].filter(Boolean).join("; "));
    this.bandUse.hidden = !band.mode;
  }

  // --- what happens at the radio ---

  get radio() {
    return this.app.stream.radios.get(this.id);
  }

  get here() {
    return this.control.holder === "here";
  }

  /** The band that is heard: as in the newest frame, or as it is set. `null` without a radio at work. */
  get band() {
    const settings = this.control.settings;
    const { frame } = this;
    if (frame) return { centre: frame.centre, span: frame.span, low: frame.centre - frame.span / 2, high: frame.centre + frame.span / 2 };
    if (!settings) return null;
    const { centre_hz: centre, sample_rate_sps: span } = settings;
    return { centre, span, low: centre - span / 2, high: centre + span / 2 };
  }

  /** Something about the radio is new, or about the line to it. */
  follow() {
    const { radio } = this;
    const { up } = this.app.stream;
    if (this.app.stream.complete) this.known?.();
    if (!up || !radio) this.nothing();
    if (!radio) {
      setText(this.title, this.title.textContent || "Console");
      this.radioFields.disabled = this.middle.disabled = true;
      this.draw();
      return;
    }
    const { device, status, capabilities, lease } = radio;
    setText(this.title, device.name);
    this.simulated.hidden = !device.simulated;
    if (up) {
      const [word, look] = stateOf(radio);
      setText(this.pill, word);
      this.pill.className = "pill " + look;
      setText(this.who, holderOf(lease, this.app.me, this.here));
    }

    let blank = false;
    if (capabilities && JSON.stringify(capabilities) !== this.offered) {
      blank = true;
      this.offered = JSON.stringify(capabilities);
      this.fields = radioControls(capabilities, (part) => this.set(part));
      render(this.radioFields, [h("legend", { class: "sr-only", text: "Settings of the radio" }), ...this.fields.rows]);
      render(this.limits, capabilities.limitations.map((text) => h("li", { text })));
    }
    const { settings } = this.control;
    // What somebody has just chosen stays as it is until the platform has answered to all of it.
    if (this.fields && settings && (blank || !this.control.busy)) this.fields.show(settings);
    this.radioFields.disabled = this.middle.disabled = !up || !this.here || !settings;
    const facts = [device.model, device.chip, settings && "tuned to " + formatFrequency(settings.centre_hz)];
    if (settings && capabilities && isInDoubt(capabilities, settings.centre_hz)) facts.push("nobody has shown that such a radio receives there");
    if (status.locked === false) facts.push("the tuner does not hold its frequency");
    setText(this.about, facts.filter(Boolean).join(", "));
    if (up) {
      this.showButtons(radio, settings);
      this.announce(radio);
      if (!status.session_id) this.clearNow();
    }
    this.look();
    this.draw();
  }

  /** Nothing is known of the present: the line is lost, or there is no such radio. */
  nothing() {
    const { stream } = this.app;
    const gone = stream.up && stream.complete;
    setText(this.pill, gone ? "no longer there" : stream.complete ? "no news" : "connecting");
    this.pill.className = "pill" + (stream.complete ? " warn" : "");
    setText(this.who, "");
    replace(this.buttons, [], this.title);
    this.shownButtons = "";
    this.clearNow();
    if (gone) this.say("This radio no longer exists.", true);
    else if (stream.complete) this.say("There is no connection to the platform. What is seen here is old.", true);
  }

  /** What was heard last is not what is heard now. The waterfall has its times, and stays. */
  clearNow() {
    this.sequence = null;
    this.frame = null;
    this.strongest({ subscription: this.number, found: { peaks: [] } });
    this.none.hidden = true;
    this.showReadings();
  }

  showButtons({ device, status }, settings) {
    const operator = this.app.me.role !== "viewer";
    const administrator = this.app.me.role === "administrator";
    const { holder } = this.control;
    const usable = ["ready", "in_use", "failed"].includes(device.state) || status.session_id;
    const { starting } = this;
    const key = [operator, administrator, holder, usable, Boolean(settings), starting].join();
    if (key === this.shownButtons) return;
    this.shownButtons = key;
    const act = (label, work, cls = "") => {
      const el = button(label, () => once(el, () => this.attempt(work)), cls);
      return el;
    };
    const found = [];
    if (operator && usable) {
      if (starting && holder !== "here") {
        const el = button("Starting…", () => {});
        el.setAttribute("aria-disabled", "true");
        found.push(el);
      } else if ((holder === "scan" || ((holder === null || holder === "here") && !settings)) && !starting) found.push(act("Start", () => this.start()));
      if (holder === "here") found.push(act("Stop", () => this.control.stop(), "secondary"));
      if (holder === "elsewhere" && !starting) found.push(act("Control it here", () => this.control.take({ over: true })));
      if (holder === "other" && administrator) {
        found.push(confirmButton("Take over", "Take it from them", () => this.attempt(() => this.control.take({ over: true })), "danger"));
      }
    }
    replace(this.buttons, found, this.title);
  }

  /** Say what somebody who does not see the picture would miss. */
  announce({ status }) {
    const now = performance.now();
    if (status.overload) this.overloaded = now;
    const overload = status.session_id && now - this.overloaded < CALM_MS;
    const trouble = overload ? "The radio is overloaded. Lower the gain." : status.error ? errorText(status.error) : "";
    this.say(trouble || (status.session_id ? "" : "The radio is not at work."), Boolean(trouble));
  }

  /** How the radio is, over the picture and for a screen reader. */
  say(state, trouble) {
    if (state === this.state) return;
    this.state = state;
    setText(this.news, state || "The radio works.");
    setText(this.overlay, state);
    this.overlay.classList.toggle("quiet", !trouble);
  }

  /** Say what a key on the picture has done. Whoever holds it down hears the end of it. */
  tellSoon(text) {
    clearTimeout(this.saying);
    this.saying = setTimeout(() => setText(this.news, text()), PAUSE_MS);
  }

  async attempt(work) {
    setText(this.trouble, "");
    try {
      await work();
    } catch (refusal) {
      this.fail(refusal);
    }
    if (!this.gone) this.follow();
  }

  fail(refusal) {
    if (this.gone) return;
    setText(this.trouble, why(refusal));
    const { settings } = this.control;
    if (this.fields && settings) this.fields.show(settings, true);
  }

  /** This picture cannot be had, or not any more. */
  refused({ subscription, code, detail }) {
    if (subscription !== this.number) return;
    this.number = null;
    this.clearNow();
    this.fail({ message: (code === "too_many" && TOO_MANY[detail]) || errorText(code) });
  }

  async start() {
    this.starting = true;
    this.follow();
    try {
      await this.open();
    } finally {
      this.starting = false;
    }
  }

  async open() {
    const wished = Object.fromEntries(Object.entries(this.settings).filter(([, value]) => value !== null));
    const { capabilities } = this.radio;
    if (capabilities) this.goHome(capabilities);
    const rate = wished.sample_rate_sps ?? 2_048_000;
    const centre = capabilities && centreFor(passband(this.channel), rate, capabilities.frequency, capabilities.tuning_step_hz);
    this.view = null;
    await this.control.start({ ...wished, centre_hz: centre ?? this.channel.hz });
    // Only now it is known where a radio hears something that was never open before.
    if (!capabilities && this.radio.capabilities && this.goHome(this.radio.capabilities)) {
      await this.moveRadio(this.channel.hz);
    }
    // From the answer: the stream can still say that the radio is closed.
    const { known: settings } = this.control;
    if (settings && !heard(passband(this.channel), { centre: settings.centre_hz, rate: settings.sample_rate_sps })) {
      this.fail({ message: "This radio does not receive " + formatFrequency(this.channel.hz) + "." });
    }
  }

  /** Nobody has chosen a frequency yet, and the radio hears nothing at the usual one. */
  goHome(capabilities) {
    const home = homeOf(capabilities);
    if (this.channel.hz !== USUAL.channel.hz || home === USUAL.channel.hz) return false;
    this.keepChannel({ hz: home });
    return true;
  }

  /** Change settings of the radio, and remember them for the next time. */
  set(part) {
    const { centre_hz: _, ...rest } = part;
    if ("gain" in rest) rest.automatic_gain = false;
    this.settings = { ...this.settings, ...rest };
    remember("settings " + this.id, this.settings);
    return this.attempt(() => this.control.change(part));
  }

  // --- tuning ---

  keepChannel(part) {
    this.channel = { ...this.channel, ...part };
    // A bookmark or a band can have been made elsewhere, with any width.
    this.channel.width = Math.max(NARROWEST, Math.min(WIDEST, this.channel.width));
    remember("channel " + this.id, this.channel);
    this.app.sound.tune(this.id, wantedOf(this.channel));
    this.showRecording();
    this.showChannel();
    this.draw();
  }

  // --- recording ---

  /** The one that is made of this channel, by whoever it is. */
  recording() {
    const { hz, mode } = this.channel;
    return [...this.app.stream.recordings.values()].find((one) =>
      one.device_id === this.id && one.frequency_hz === hz && (one.kind === "iq" || one.mode === mode));
  }

  showRecording() {
    if (!this.records) return;
    const present = this.recording();
    const others = [...this.app.stream.recordings.values()].filter((one) => one.device_id === this.id && one !== present);
    setText(this.records, present ? "Stop recording" : "Record");
    this.records.setAttribute("aria-pressed", String(Boolean(present)));
    const told = [
      present ? "Records this channel: " + lengthText(present) + "." : "",
      others.length ? "This radio is recorded elsewhere in its band, too: " + others.map((one) => formatFrequency(one.job_id ? rounded(one.frequency_hz, 100) : one.frequency_hz)).join(", ") + "." : "",
    ].filter(Boolean).join(" ");
    setText(this.recordText, told);
    this.recordText.hidden = !told;
  }

  /** Begin a recording of this channel, or end the one that there is. */
  async record() {
    const present = this.recording();
    setText(this.trouble, "");
    if (present) {
      try {
        await this.app.ask("POST", "/recordings/" + present.recording_id + "/stop");
      } catch (refusal) {
        // It has ended by itself just now.
        if (refusal.code !== "not_running") this.fail(refusal);
      }
      return;
    }
    const { channel } = this;
    const kept = recall("record", { kind: "audio", longest: LONGEST[1][0] }, { kind: oneOf(["audio", "iq"]), longest: oneOf(LONGEST.map(([seconds]) => seconds)) });
    const kinds = select([["audio", "Sound, as it is heard (WAV)"], ["iq", "Samples of the channel (SigMF)"]], kept.kind);
    const longest = select(LONGEST, kept.longest);
    this.dialog = sheet("Record " + formatFrequency(channel.hz), [
      field("What", kinds), field("For at most", longest),
      h("p", { class: "muted", text: "It ends by itself after that time, and when the radio is closed or tuned away. It goes on when this page is closed. What was recorded is under Recordings." }),
    ], "Start", async () => {
      const [kind, seconds] = [kinds.value, Number(longest.value)];
      const one = await this.app.ask("POST", "/recordings", wish(this.id, channel, seconds, kind));
      remember("record", { kind, longest: seconds });
      if (this.gone) return;
      // The stream says it a moment later.
      if (!this.app.stream.recordings.has(one.recording_id)) this.app.stream.recordings.set(one.recording_id, one);
      this.showRecording();
    }, () => this.records);
  }

  typed() {
    if (this.frequency.value === megahertz(this.channel.hz)) return;
    const hz = readFrequency(this.frequency.value);
    this.frequency.setAttribute("aria-invalid", String(hz === null));
    if (hz === null) setText(this.trouble, "That is no frequency. Write 100.1, or 7074 kHz.");
    else this.tune(hz);
  }

  stepBy(count) {
    const { hz, step } = this.channel;
    // From between two steps to the next one, so that channels are hit. A step can be no
    // whole number of hertz, and then the frequency is up to half of one beside it.
    const at = count > 0 ? Math.floor((hz + 0.5) / step) : Math.ceil((hz - 0.5) / step);
    this.tune((at + count) * step);
  }

  /** Go to a frequency, with the radio only if it does not hear it now. `others` are the rest of the channel. */
  tune(wanted, others = {}) {
    setText(this.trouble, "");
    const { capabilities } = this.radio || {};
    const hz = Math.max(0, Math.round(wanted));
    const channel = passband({ ...this.channel, ...others, hz });
    const settings = this.control.settings;
    if (settings && !heard(channel, { centre: this.goal ?? settings.centre_hz, rate: settings.sample_rate_sps })) {
      if (!this.here) {
        const { band } = this;
        if (Math.abs(hz - band.centre) > band.span / 2) {
          // The channel goes there all the same, and Start or a takeover brings the radio.
          const { holder } = this.control;
          this.fail({ message: "The radio does not hear that now, and " + (HOLDS[holder] ?? HOLDS.other) });
        }
      } else if (!capabilities) {
        // Just after its first start. The platform knows what the radio takes, and says no if it must.
        this.moveRadio(hz);
      } else if (capabilities.operations.includes("set_frequency")) {
        const centre = centreFor(channel, settings.sample_rate_sps, capabilities.frequency, capabilities.tuning_step_hz);
        if (centre === null) {
          this.fail({ message: "This radio does not receive " + formatFrequency(hz) + "." });
          return;
        }
        this.moveRadio(centre);
      }
    }
    this.keepChannel({ ...others, hz });
    this.bringIntoView();
  }

  async moveRadio(centre) {
    this.goal = centre;
    await this.set({ centre_hz: centre });
    if (this.goal === centre) this.goal = undefined;
  }

  toMiddle() {
    const { capabilities } = this.radio;
    this.moveRadio(capabilities ? nearestCentre(capabilities, this.channel.hz) : this.channel.hz);
  }

  setWidth(width) {
    this.keepChannel({ width });
  }

  showChannel(force = false) {
    const text = megahertz(this.channel.hz);
    if (force || document.activeElement !== this.frequency || this.shown !== text) {
      this.frequency.value = text;
      this.frequency.removeAttribute("aria-invalid");
    }
    this.shown = text;
    this.width.set(this.channel.width / 1000);
    choose(this.mode, this.channel.mode);
    this.squelched.box.checked = this.channel.squelch !== null;
    this.squelch.input.disabled = this.channel.squelch === null;
    // What was typed stays there for the next time that it is switched on.
    if (this.channel.squelch !== null) this.squelch.set(this.channel.squelch);
    this.showBand();
    this.showReadings();
  }

  // --- the picture ---

  keepPicture(part) {
    this.picture = { ...this.picture, ...part };
    remember("picture", this.picture);
    if (!part.seconds) this.hold.reset();
    this.look();
    this.draw();
  }

  setLevels(levels) {
    this.levels = levels;
    remember("levels " + this.id, levels);
    this.low.set(levels.low);
    this.high.set(levels.high);
    this.fits.box.checked = levels.fits;
    this.draw();
  }

  /** Ask for the spectrum as it is to be seen, if that is not what comes already. */
  look() {
    const { band, picture, paused } = this;
    const settings = this.control.settings;
    const { window: weights, averaging_s, frames_per_s } = picture;
    let { size } = picture;
    if (!size) {
      const across = this.surfaces?.[0].canvas.width || 1024;
      const rate = settings?.sample_rate_sps ?? 2_048_000;
      size = pointsFor(across, this.view && band ? this.view : { span: rate }, rate, frames_per_s);
    }
    const view = { size, window: weights, averaging_s, frames_per_s, peaks: STRONGEST };
    const key = paused || !this.radio ? "" : JSON.stringify(view);
    if (key === this.watched) return;
    this.watched = key;
    this.sequence = null;
    if (this.number !== null) this.app.stream.unwatch(this.number);
    this.number = key ? this.app.stream.watch(this.id, view) : null;
  }

  pause(on) {
    this.paused = on;
    this.pauses.setAttribute("aria-pressed", String(on));
    this.look();
  }

  take(frame) {
    if (frame.subscription !== this.number) return;
    this.missed += missingBetween(this.sequence, frame.sequence);
    this.sequence = frame.sequence;
    const before = this.frame;
    this.frame = frame;
    if (!before || before.centre !== frame.centre || before.span !== frame.span) this.bandChanged(before);
    this.water.add(frame);
    if (this.picture.hold) this.hold.add(frame);
    if (this.levels.fits) this.fit(frame);
    this.draw();
  }

  /** Follow the signal with the scale, but not with every breath of it. */
  fit(frame) {
    const wanted = fittingRange(frame);
    const { low, high } = this.levels;
    if (Math.abs(wanted.low - low) < 10 && wanted.high <= high + 3 && wanted.high > high - 20) return;
    this.setLevels({ ...wanted, fits: true });
  }

  bandChanged(before) {
    const { band } = this;
    this.view = this.view && before ? within(this.view, band, this.closest) : { centre: band.centre, span: band.span };
    this.bringIntoView();
  }

  get closest() {
    return (this.band.span / 65536) * FEWEST_POINTS;
  }

  setView(view) {
    if (!this.band) return;
    this.view = within(view, this.band, this.closest);
    this.look();
    this.draw();
  }

  /** The channel is in the picture, and it moves only if it was not. */
  bringIntoView() {
    const { view, channel, band } = this;
    if (!view || !band) return;
    const inBand = Math.abs(channel.hz - band.centre) <= band.span / 2;
    if (inBand && Math.abs(channel.hz - view.centre) > view.span * 0.48) this.setView({ ...view, centre: channel.hz });
  }

  zoom(factor, at = this.channel.hz) {
    const { view } = this;
    if (!view) return;
    const inside = Math.abs(at - view.centre) <= view.span / 2;
    this.setView(zoomed(view, factor, inside ? at : view.centre));
  }

  pan(share) {
    if (this.view) this.setView({ ...this.view, centre: this.view.centre + share * this.view.span });
  }

  wholeBand() {
    const { band } = this;
    if (band) this.setView({ centre: band.centre, span: band.span });
  }

  /** Draw with the next picture of the screen. */
  draw() {
    if (!this.request && !this.gone) this.request = requestAnimationFrame(() => this.paint());
  }

  paint() {
    this.request = 0;
    if (this.gone || !this.surfaces) return;
    const { band, channel, levels, frame } = this;
    const view = this.view ?? (band ? { centre: band.centre, span: band.span } : { centre: channel.hz, span: 2_048_000 });
    const what = {
      view,
      range: levels,
      frame,
      channel,
      squelch: channel.squelch,
      hold: this.picture.hold ? this.hold.line : null,
      peaks: this.peaks,
      markers: this.markers,
      bookmarks: this.bookmarks,
      bands: this.bands,
      pointer: this.pointer,
    };
    this.names = paintSpectrum(this.surfaces[0].begin(), what);
    const more = this.water.paint(this.surfaces[1].begin(), { view, range: levels, seconds: this.picture.seconds, channel });
    if (frame && frame !== this.confirmed) {
      this.confirmed = frame;
      this.app.stream.drawn(frame);
    }
    const now = performance.now();
    if (now - this.texts > TEXT_MS) {
      this.texts = now;
      this.showReadings();
    }
    if (more) this.draw();
  }

  // --- what is read ---

  power() {
    const { hz, width } = passband(this.channel);
    return this.frame ? channelPower(this.frame, hz, width) : null;
  }

  showReadings() {
    if (!this.level) return;
    const power = this.power();
    const status = this.app.stream.up ? this.radio?.status : null;
    const open = Boolean(status?.session_id);
    this.beyond.hidden = !this.frame || Boolean(power);
    this.uncalibrated.hidden = !this.frame?.uncalibrated;
    setText(this.level.value, power ? formatLevel(power.level) : "—");
    setText(this.above.value, power ? formatLevel(Math.max(0, power.level - power.noise), "dB") : "—");
    setText(this.noise.value, power ? formatLevel(power.noise) : "—");
    setText(this.overload.value, open ? (status.overload || this.frame?.overload ? "Yes, lower the gain" : "No") : "—");
    const lost = open ? status.dropped_samples + status.missing_samples : 0;
    // Those that were left out on the way to the platform are missing from the numbers here, too.
    const pictures = this.missed ? ", " + this.missed.toLocaleString() + " pictures" : "";
    setText(this.lost.value, open ? (lost ? lost.toLocaleString() + " samples" : "No samples") + pictures : "—");
    setText(this.load.value, open && status.load !== null && status.load !== undefined ? Math.round(status.load * 100) + " % of a core" : "—");
    const { squelch } = this.channel;
    setText(this.opens, squelch === null || !power ? "" : power.level >= squelch ? "Open: the channel is above it." : "Closed: the channel is below it.");
  }

  strongest({ subscription, found }) {
    if (subscription !== this.number) return;
    // The place of a signal is known to about a tenth of a point.
    const point = this.frame ? this.frame.span / this.frame.levels.length : 1;
    const place = (peak) => rounded(peak.frequency_hz, point / 10);
    this.peaks = found.peaks.map((peak) => ({ hz: place(peak), level: peak.level_dbfs }));
    this.none.hidden = found.peaks.length > 0;
    // A row that goes takes the focus along. The next key goes on from the last one that stays.
    const focused = this.rows.findIndex((row) => row.tune === document.activeElement);
    if (focused >= found.peaks.length) (found.peaks.length ? this.rows[found.peaks.length - 1].tune : this.signals).focus();
    this.rows.forEach((row, index) => {
      const peak = found.peaks[index];
      row.line.hidden = !peak;
      row.hz = peak ? place(peak) : null;
      if (!peak) return;
      const texts = [
        formatFrequency(row.hz) + (peak.at_centre ? ", perhaps the radio itself" : ""),
        formatLevel(peak.level_dbfs),
        formatLevel(peak.above_noise_db, "dB"),
        formatWidth(peak.width_hz),
      ];
      row.cells.forEach((cell, at) => setText(cell, texts[at]));
      row.tune.setAttribute("aria-label", "Tune to " + formatFrequency(row.hz));
    });
  }

  // --- markers ---

  mark(name) {
    const { hz } = this.channel;
    if (this.markers.length >= MOST_MARKERS) return this.fail({ message: "There is room for " + MOST_MARKERS + " markers." });
    const others = this.markers.filter((marker) => marker.hz !== hz);
    this.setMarkers([...others, { hz, name: name || String(this.markers.length + 1) }]);
    setText(this.news, "Marked " + formatFrequency(hz));
  }

  setMarkers(list) {
    this.markers = list.sort((a, b) => a.hz - b.hz);
    remember("markers " + this.id, { list: this.markers });
    this.showMarkers();
    this.draw();
  }

  showMarkers() {
    render(this.markerList, this.markers.map((marker, index) => {
      const remove = button("Remove", () => {
        this.setMarkers(this.markers.filter((one) => one !== marker));
        const left = this.markerList.children;
        // To the one that has its place now, so that several can go one after the other.
        (left.length ? left[Math.min(index, left.length - 1)].querySelector("button:last-child") : this.markerName).focus();
      }, "secondary");
      remove.setAttribute("aria-label", "Remove the marker " + marker.name);
      return h("li", { class: "row spread" }, [
        h("span", { text: marker.name + ", " + formatFrequency(marker.hz) }),
        h("span", { class: "row" }, [button("Tune", () => this.tune(marker.hz), "secondary"), remove]),
      ]);
    }));
  }

  // --- mouse, touch and keys ---

  bind() {
    for (const canvas of [this.spectrum, this.waterfall]) {
      new Gestures(canvas, this);
    }
    this.spectrum.addEventListener("keydown", (event) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      const { width } = this.channel;
      const many = event.shiftKey ? 10 : 1;
      const tuned = () => {
        const power = this.power();
        return formatFrequency(this.channel.hz) + (power ? ", " + formatLevel(power.level) : "");
      };
      const shown = () => {
        const { view } = this;
        return view ? "Shown is " + formatFrequency(view.centre - view.span / 2) + " to " + formatFrequency(view.centre + view.span / 2) : "";
      };
      const wide = () => "Channel " + formatWidth(this.channel.width) + " wide";
      const keys = {
        ArrowLeft: [() => this.stepBy(-many), tuned],
        ArrowRight: [() => this.stepBy(many), tuned],
        "+": [() => this.zoom(2), shown],
        "=": [() => this.zoom(2), shown],
        "-": [() => this.zoom(1 / 2), shown],
        PageUp: [() => this.pan(0.5), shown],
        PageDown: [() => this.pan(-0.5), shown],
        0: [() => this.wholeBand(), shown],
        c: [() => this.view && this.setView({ ...this.view, centre: this.channel.hz }), shown],
        "[": [() => this.setWidth(Math.round(width / 1.25)), wide],
        "]": [() => this.setWidth(Math.round(width * 1.25)), wide],
        l: [() => this.listens?.click(), null],
        r: [() => this.records?.click(), null],
        p: [() => this.holds.click(), () => (this.picture.hold ? "Peak hold is on" : "Peak hold is off")],
        m: [() => this.mark(""), null],
        " ": [() => this.pauses.click(), () => (this.paused ? "Paused" : "Goes on")],
      };
      const [work, said] = keys[event.key.length === 1 ? event.key.toLowerCase() : event.key] ?? [];
      if (!work) return;
      event.preventDefault();
      work();
      if (said) this.tellSoon(said);
    });
  }
}

/** A pointer on the picture: click, drag, pinch and wheel. */
class Gestures {
  constructor(canvas, page) {
    this.canvas = canvas;
    this.page = page;
    this.pointers = new Map();
    this.drag = null;
    this.pinch = null;
    canvas.addEventListener("pointerdown", (event) => this.down(event));
    canvas.addEventListener("pointermove", (event) => this.move(event));
    canvas.addEventListener("pointerup", (event) => this.up(event, true));
    canvas.addEventListener("pointercancel", (event) => this.up(event, false));
    canvas.addEventListener("pointerleave", () => this.point(null));
    canvas.addEventListener("wheel", (event) => this.wheel(event), { passive: false });
  }

  get width() {
    return this.canvas.clientWidth || 1;
  }

  xOf(event) {
    return event.clientX - this.canvas.getBoundingClientRect().left;
  }

  hz(x) {
    return hzAt(x, this.page.view, this.width);
  }

  point(hz) {
    this.page.pointer = hz;
    this.page.draw();
  }

  /** Whether an edge of the channel is here, and which: -1, 1 or 0. */
  edge(x) {
    const { channel, view } = this.page;
    const { hz, width } = passband(channel);
    const at = (side) => xOf(hz + (side * width) / 2, view, this.width);
    // Too narrow to have two edges: then it is a place to click.
    if (at(1) - at(-1) < 3 * EDGE) return 0;
    // One edge of a sideband is the frequency itself.
    const sides = { usb: [1], lsb: [-1] }[channel.mode] ?? [-1, 1];
    return sides.find((side) => Math.abs(x - at(side)) <= EDGE) ?? 0;
  }

  /** The bookmark whose name is here. */
  named(event) {
    if (this.canvas !== this.page.spectrum) return null;
    const box = this.canvas.getBoundingClientRect();
    const [x, y] = [event.clientX - box.left, event.clientY - box.top];
    return this.page.names.find((one) => one.left <= x && x <= one.right && one.top <= y && y <= one.bottom)?.bookmark ?? null;
  }

  down(event) {
    if (!this.page.view || (event.pointerType === "mouse" && event.button !== 0)) return;
    this.canvas.setPointerCapture(event.pointerId);
    const x = this.xOf(event);
    this.pointers.set(event.pointerId, x);
    if (this.pointers.size === 1) this.drag = { from: x, view: this.page.view, edge: this.edge(x), moved: false };
    else if (this.pointers.size === 2) this.beginPinch();
  }

  beginPinch() {
    const [a, b] = this.pointers.values();
    this.drag = null;
    this.pinch = { apart: Math.max(10, Math.abs(a - b)), at: this.hz((a + b) / 2), view: this.page.view };
  }

  move(event) {
    const { page } = this;
    if (!page.view) return;
    const x = this.xOf(event);
    if (!this.pointers.has(event.pointerId)) {
      const named = this.named(event);
      this.canvas.classList.toggle("at-edge", !named && this.edge(x) !== 0);
      this.canvas.classList.toggle("at-name", Boolean(named));
      this.point(this.hz(x));
      return;
    }
    this.pointers.set(event.pointerId, x);
    if (this.pinch) {
      const [a, b] = this.pointers.values();
      const factor = Math.max(10, Math.abs(a - b)) / this.pinch.apart;
      const span = this.pinch.view.span / factor;
      // What was between the fingers stays between them.
      page.setView({ span, centre: this.pinch.at - ((a + b) / 2 / this.width - 0.5) * span });
      return;
    }
    const { drag } = this;
    if (!drag || (!drag.moved && Math.abs(x - drag.from) < SLOP)) return;
    drag.moved = true;
    if (drag.edge) page.setWidth(widthTo(this.hz(x), page.channel));
    else page.setView({ ...drag.view, centre: drag.view.centre - ((x - drag.from) / this.width) * drag.view.span });
  }

  up(event, whole) {
    if (!this.pointers.delete(event.pointerId)) return;
    if (this.pinch) {
      if (this.pointers.size < 2) this.pinch = null;
      return;
    }
    const { drag } = this;
    this.drag = null;
    if (!whole || !drag || drag.moved) return;
    const named = this.named(event);
    if (named) this.page.use(named);
    else this.tuneTo(this.hz(this.xOf(event)));
  }

  /** To the nearest step, or to a signal close by. */
  tuneTo(hz) {
    const { page } = this;
    const near = (page.view.span / this.width) * 10;
    const signal = page.peaks.find((peak) => Math.abs(peak.hz - hz) <= near);
    const { step, width } = page.channel;
    const wanted = signal ? signal.hz : hz;
    const rounded = Math.round(wanted / step) * step;
    // A station lies on a step, and is measured a little beside it. A signal that is far
    // from every step, for the width of this channel, is hit where it is.
    page.tune(signal && Math.abs(rounded - wanted) > width / 4 ? wanted : rounded);
  }

  wheel(event) {
    if (!this.page.view) return;
    event.preventDefault();
    const pixels = event.deltaY * (event.deltaMode === 1 ? 33 : event.deltaMode === 2 ? 400 : 1);
    const sideways = Math.abs(event.deltaX) > Math.abs(event.deltaY);
    if (sideways) this.page.pan(event.deltaX / this.width);
    else this.page.zoom(2 ** (-pixels / (event.ctrlKey ? 60 : 240)), this.hz(this.xOf(event)));
  }
}
