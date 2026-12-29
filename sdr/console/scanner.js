// SDR console: the scans at work, and the profiles that say what to scan.
//
// A scan does not need this page. It goes on when the page is closed, and so does the
// radio that it uses.

"use strict";

import { button, confirmButton, field, formatNumber, h, once, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { number, keyIn, keyed, radioControls, rewriting, seenAs, sheet, tick, toggle, why, withKey } from "./controls.js";
import { oneOf, recall, remember } from "./notes.js";
import { toPage } from "./place.js";
import { profileFields } from "./profile.js";
import { ratesOf, settingsFor } from "./radio.js";
import { READY } from "./ready.js";
import { OLD, facts } from "./receivers.js";
import { formatWidth } from "./scale.js";
import {
  FRESH, formatDuration, formatMoment, heardText, isOver, isPaused, lockoutOf, roundText, scanReason, scanState,
  placeText, spanText, stayText, stays, whatText,
} from "./scanning.js";

const EARLIER = 20;
/** For a radio that has never been open: nobody knows yet what it takes. */
const USUAL_RATE = 2_400_000;
const FACTS = ["Radio", "Now at", "Hears at once", "Has heard", "One round", "Rounds", "Signals", "Since"];

/** The page. Gives a function that leaves it. */
export function scanner(root, app) {
  const page = new Scanner(root, app);
  return () => page.leave();
}

/** What is said where the platform says something about a radio, and this is about a scan. */
function aboutScan(refusal) {
  if (refusal.code === "not_running") refusal.message = "This scan is over.";
  return refusal;
}

class Scanner {
  constructor(root, app) {
    this.app = app;
    this.operator = app.me.role !== "viewer";
    this.cards = new Map();
    this.profiles = null;
    this.asked = {};
    this.answered = {};
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.none = placeholder("");
    this.live = h("div", { class: "receivers" });
    this.list = h("div", { attrs: { tabindex: "-1", role: "group", "aria-label": "Scan profiles" } });
    this.fresh = this.operator ? button("New profile", () => this.edit(null)) : null;
    this.earlier = h("div");
    render(root, [
      ...viewHeader("Scanner", "Goes through frequencies by itself, and notes what it hears."),
      this.trouble,
      this.none,
      this.live,
      h("section", { class: "card" }, [
        h("div", { class: "row spread" }, [h("h2", { class: "card-title", text: "Scan profiles" }), this.fresh]),
        this.list,
      ]),
      h("section", { class: "card" }, [
        h("h2", { class: "card-title", text: "Ready-made" }),
        h("p", { class: "muted", text: "For the United Kingdom. A radio does one of them at a time, or several decoders whose frequencies are close together." }),
        this.ready(),
      ]),
      h("section", { class: "card" }, [h("h2", { class: "card-title", text: "Earlier scans" }), this.earlier]),
    ]);
    app.stream.on.scans = (ended) => {
      this.follow();
      if (ended) this.readEarlier();
    };
    app.stream.on.radios = () => this.follow();
    app.sound.changed = () => {
      for (const card of this.cards.values()) card.listens();
    };
    this.follow();
    this.read();
    this.readEarlier();
  }

  leave() {
    this.dialog?.close();
    delete this.app.stream.on.scans;
    delete this.app.stream.on.radios;
    this.app.sound.changed = () => {};
    this.gone = true;
  }

  /** The name of a radio. */
  radio(id) {
    return this.app.stream.radios.get(id)?.device.name ?? "a radio that is gone";
  }

  async attempt(work) {
    setText(this.trouble, "");
    try {
      await work();
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
    }
  }

  // --- scans ---

  follow() {
    const { stream } = this.app;
    const jobs = [...stream.scans.values()].sort((a, b) => (a.job_id < b.job_id ? -1 : 1));
    this.none.hidden = jobs.length > 0;
    setText(this.none, stream.complete ? "Nothing is scanned at the moment." : "Connecting to the platform.");
    for (const job of jobs) {
      if (!this.cards.has(job.job_id)) this.cards.set(job.job_id, this.card(job.job_id));
      this.cards.get(job.job_id).show(job);
    }
    for (const id of this.cards.keys()) if (!stream.scans.has(id)) this.cards.delete(id);
    const order = jobs.map((job) => this.cards.get(job.job_id).el);
    // Moving a card would take the focus out of it.
    if (order.length === this.live.children.length && order.every((el, at) => el === this.live.children[at])) return;
    const inside = this.live.contains(document.activeElement);
    render(this.live, order);
    if (inside && document.activeElement === document.body) this.list.focus();
  }

  card(id) {
    const title = h("h2", { class: "card-title" });
    const pill = h("span", { class: "pill" });
    const reason = h("p", { class: "muted" });
    const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    const about = facts(FACTS);
    const news = h("div", { class: "row", attrs: { role: "status" } });
    let present = null;
    const ask = (body) => this.app.ask("POST", "/scan-jobs/" + id + "/action", body);
    const act = (label, work, cls = "secondary") => {
      const el = button(label, () => once(el, async () => {
        setText(trouble, "");
        try {
          await work();
        } catch (refusal) {
          setText(trouble, why(aboutScan(refusal)));
        }
      }), cls);
      return el;
    };
    const pause = act("Pause", () => ask({ action: isPaused(present) ? "resume" : "pause" }));
    const on = act("Go on", () => ask({ action: "skip" }));
    const out = act("Lock it out", async () => {
      const job = present;
      const { events } = await this.app.ask("GET", "/events?limit=100&job_id=" + id);
      const lockout = lockoutOf(events.find((event) => event.event_id === job.event_id) ?? { frequency_hz: job.position_hz });
      await ask({ action: "lock_out", lockout });
      const keep = act("Put it into the profile too", async () => {
        await this.keepOut(job.profile_id, lockout);
        render(news, h("p", { text: "It is in the profile now." }));
        pause.focus();
      });
      render(news, [h("p", { text: "Not looked at any more in this scan: " + spanText(lockout) + "." }), keep]);
    });
    const stop = act("Stop", () => ask({ action: "stop" }));
    const { sound } = this.app;
    const listen = toggle("Listen", false, (wanted) => (wanted ? sound.along(present) : sound.stop()));
    const listens = () => listen.setAttribute("aria-pressed", String(sound.plays(present.device_id, id)));
    const heard = h("a", { class: "btn secondary", text: "Its signals", href: toPage("activity", id) });
    const buttons = this.operator ? [listen, pause, on, out, stop, heard] : [heard];
    const el = h("section", { class: "card receiver" }, [
      h("div", { class: "row spread" }, [title, pill]), trouble, reason, about.list, h("div", { class: "row" }, buttons), news,
    ]);
    return {
      el,
      listens,
      show: (job) => {
        present = job;
        listens();
        setText(title, job.name);
        const [word, look] = this.app.stream.up ? scanState(job) : OLD;
        setText(pill, word);
        pill.className = "pill " + look;
        setText(reason, scanReason(job));
        setText(pause, isPaused(job) ? "Resume" : "Pause");
        const usable = this.app.stream.up && stays(job);
        const pressed = document.activeElement === on || document.activeElement === out;
        on.hidden = out.hidden = !usable;
        if (pressed && !usable) pause.focus();
        for (const one of buttons) one.title = job.name; // said after the name of the button
        about.set("Radio", this.radio(job.device_id));
        about.set("Now at", placeText(job));
        const { session_id: open, configuration } = this.app.stream.radios.get(job.device_id)?.status ?? {};
        about.set("Hears at once", open && configuration && !isPaused(job) ? formatWidth(configuration.sample_rate_sps) : "");
        about.set("Has heard", heardText(job));
        about.set("One round", roundText(job));
        about.set("Rounds", formatNumber(job.rounds));
        about.set("Signals", formatNumber(job.signals) + (job.records ? ", recorded where the band is for everyone" : ""));
        about.set("Since", formatMoment(job.started_at));
      },
    };
  }

  /** Lock something out in the profile, for every scan that begins from now on. */
  async keepOut(profileId, lockout) {
    await this.read();
    const profile = this.profiles?.find(({ profile_id: id }) => id === profileId);
    if (!profile) throw new Error("The profile no longer exists.");
    const { profile_id: _, created_at: __, changed_at: ___, v: ____, ...rest } = profile;
    await this.app.ask("PUT", "/scan-profiles/" + profileId + seenAs(profile), { ...rest, lockouts: [...rest.lockouts, lockout] });
    await this.read();
  }

  async readEarlier() {
    const isLate = this.inTurn("earlier");
    let jobs;
    try {
      ({ jobs } = await this.app.ask("GET", "/scan-jobs?limit=" + EARLIER));
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
      return;
    }
    if (this.gone || isLate()) return;
    const over = jobs.filter(isOver);
    const row = (job) => [
      job.name, this.radio(job.device_id), formatMoment(job.started_at),
      formatDuration((Date.parse(job.ended_at) - Date.parse(job.started_at)) / 1000),
      formatNumber(job.rounds), formatNumber(job.signals), scanReason(job) || "Went through once.",
      keyed([h("a", { class: "btn secondary", text: "Its signals", href: toPage("activity", job.job_id) })], job.job_id, job.name)[0],
    ];
    const key = keyIn(this.earlier);
    render(this.earlier, over.length ? table(["Scan", "Radio", "Began", "Lasted", "Rounds", "Signals", "End", ""], over.map(row), "Earlier scans") : placeholder("None yet."));
    if (key) withKey(this.earlier, key, this.list).focus();
  }

  // --- profiles ---

  /** For a question of this kind: a function that says whether a later one has been answered
   * already. */
  inTurn(kind) {
    const turn = (this.asked[kind] = (this.asked[kind] ?? 0) + 1);
    return () => {
      if (turn < (this.answered[kind] ?? 0)) return true;
      this.answered[kind] = turn;
      return false;
    };
  }

  async read() {
    const isLate = this.inTurn("profiles");
    try {
      const [{ scan_profiles: profiles }, { bookmarks }] = await Promise.all([this.app.ask("GET", "/scan-profiles"), this.app.ask("GET", "/bookmarks")]);
      if (isLate()) return;
      this.profiles = profiles;
      this.bookmarks = bookmarks;
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
      return;
    }
    if (!this.gone) this.show();
  }

  show() {
    const key = keyIn(this.list);
    const rows = this.profiles.map((one) => {
      const id = one.profile_id;
      const acts = this.operator ? [
        button("Start", () => this.begin(one)),
        button("Edit", () => this.edit(one), "secondary"),
        button("Copy", () => this.edit({ ...one, profile_id: null, name: (one.name + " (copy)").slice(0, 80) }), "secondary"),
        confirmButton("Remove", "Remove it", () => this.attempt(async () => {
          try {
            await this.app.ask("DELETE", "/scan-profiles/" + id + seenAs(one));
          } finally {
            await this.read();
          }
        }), "danger"),
      ] : [];
      keyed(acts, id, one.name);
      return [one.name, whatText(one), stayText(one.timing), acts.length ? h("div", { class: "row" }, acts) : ""];
    });
    render(this.list, rows.length
      ? table(["Name", "Goes through", "With a signal", ""], rows, "Scan profiles")
      : placeholder("There are no scan profiles yet." + (this.operator ? " Make one: it says what to scan and how." : "")));
    if (key) withKey(this.list, key, this.list).focus();
  }

  /** What a radio is mostly wanted for. */
  ready() {
    const rows = READY.map(({ name, how, profile, kind }) => {
      const act = !this.operator ? "" : kind
        ? h("a", { class: "btn secondary", text: "To the decoders", href: toPage("decoders"), attrs: { title: name } })
        : button("Use", () => this.edit(profile, act), "secondary");
      if (profile && act) act.title = name; // said after the name of the button
      return [name, profile ? whatText(profile) : "Decoder", how, act];
    });
    return table(["For", "Goes through", "What it does", ""], rows, "Ready-made");
  }

  /** Change a profile, or make one out of what is given. `from` is where the focus goes back to. */
  edit(one, from = this.fresh) {
    if (!this.profiles) return;
    const old = one?.profile_id ? one : null;
    const { rows, read } = profileFields(one ?? FRESH, this.bookmarks);
    const rewrite = old && rewriting(this.app, "/scan-profiles/" + old.profile_id, old, async () => {
      await this.read();
      return this.profiles.find(({ profile_id: id }) => id === old.profile_id);
    });
    this.dialog = sheet(old ? "Edit the scan profile" : "New scan profile", rows, "Save", async () => {
      const wanted = read();
      if (old) await rewrite(wanted);
      else await this.app.ask("POST", "/scan-profiles", wanted);
      await this.read();
    }, () => (old ? withKey(this.list, old.profile_id + "Edit", this.list) : from));
    this.dialog.classList.add("wide");
  }

  /** Choose a radio and its settings, and start. */
  begin(profile) {
    const scanned = new Set([...this.app.stream.scans.values()].map((job) => job.device_id));
    const radios = [...this.app.stream.radios.values()]
      .filter(({ device }) => !["found", "disabled"].includes(device.state) && !scanned.has(device.device_id))
      .sort((a, b) => a.device.name.localeCompare(b.device.name));
    if (!radios.length) {
      setText(this.trouble, scanned.size ? "Every radio in service scans already. Stop one of the scans first." : "No radio is in service. An administrator can change that under Hardware.");
      return;
    }
    const kept = recall("scan", { radio: "" }, { radio: (id) => typeof id === "string" }).radio;
    const which = select(radios.map(({ device }) => [device.device_id, device.name]), kept);
    if (!which.value) which.value = radios[0].device.device_id;
    const place = h("fieldset", { class: "live-fields" });
    let settings;
    const offer = () => {
      const { capabilities } = this.app.stream.radios.get(which.value) ?? {};
      settings = wished(which.value, capabilities);
      render(place, [h("legend", { class: "sr-only", text: "Settings of the radio" }), ...settingRows(capabilities, settings)]);
    };
    which.addEventListener("change", offer);
    offer();
    let records = false;
    this.dialog = sheet("Scan: " + profile.name, [
      field("With this radio", which),
      place,
      tick("Record the sound of the signals that it stays with", records, (on) => (records = on)).row,
      h("p", { class: "muted", text: "The higher the sample rate, the more the radio hears at once. The scan goes on when this page is closed, and gives way to everybody who wants the radio." }),
    ], "Start", async () => {
      const device_id = which.value;
      const { sample_rate_sps, delivery, spectrum_size, gain, automatic_gain, correction_ppm } = settings;
      const radio = { delivery, spectrum_size, ...(automatic_gain ? { automatic_gain } : { gain }) };
      try {
        await this.app.ask("POST", "/scan-jobs", { profile_id: profile.profile_id, device_id, sample_rate_sps, correction_ppm, ...radio, ...(records ? { record: true } : {}) });
      } catch (refusal) {
        if (refusal.code === "in_use") refusal.message = "This radio scans already.";
        throw refusal;
      }
      remember("scan", { radio: device_id });
      remember("scan settings " + device_id, settings);
    }, () => withKey(this.list, profile.profile_id + "Start", this.list));
  }
}

/** The settings for a scan: as the last time with this radio, or with the highest rate that it takes for sure. */
function wished(deviceId, capabilities) {
  const figure = (value) => typeof value === "number" && Number.isFinite(value);
  const kept = recall("scan settings " + deviceId, {}, {
    sample_rate_sps: figure, gain: figure, automatic_gain: (value) => value === true, correction_ppm: figure,
    delivery: oneOf(["stream", "burst", "spectrum"]), spectrum_size: figure,
  });
  if (!capabilities) return { sample_rate_sps: USUAL_RATE, correction_ppm: 0, ...kept };
  const { delivery, spectrum_size: size } = settingsFor(capabilities, kept);
  const highest = ratesOf(capabilities, delivery, size ?? null).filter(({ reliable }) => reliable).at(-1)?.sps;
  return settingsFor(capabilities, { sample_rate_sps: highest, ...kept, delivery, spectrum_size: size });
}

function settingRows(capabilities, settings) {
  if (!capabilities) {
    const rate = number("Sample rate", {
      value: settings.sample_rate_sps / 1e6, min: 0.001, max: 100, step: "any", unit: "MS/s",
      onChange: (value) => (settings.sample_rate_sps = Math.round(value * 1e6)),
    });
    return [rate.row, h("p", { class: "muted", text: "This radio was never open, so nobody knows yet what it takes." })];
  }
  const fields = radioControls(capabilities, (part) => {
    if ("gain" in part) delete settings.automatic_gain;
    if ("delivery" in part) delete settings.spectrum_size;
    Object.assign(settings, part);
    fields.show(settings);
  });
  fields.show(settings);
  return fields.rows;
}
