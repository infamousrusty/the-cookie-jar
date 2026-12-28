// SDR console: which signals were heard, when and where.

"use strict";

import { button, field, h, once, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { newBookmark } from "./bookmarks.js";
import { keyIn, keyed, why, withKey } from "./controls.js";
import { toPage } from "./place.js";
import { megahertz, readFrequency } from "./scale.js";
import { formatMoment, isWanted, signalText } from "./scanning.js";

const AT_ONCE = 100;
/** More than this nobody reads, and a browser becomes slow. */
const MOST = 1000;
const SCANS = 100;
const HOUR = 3_600_000;
/** What was missed is not asked for more often. */
const PAUSE_MS = 1000;
/** So often the times are written anew. After midnight they need a date. */
const MINUTE_MS = 60_000;
const PERIODS = [["", "Everything"], [HOUR, "The last hour"], [24 * HOUR, "The last day"], [7 * 24 * HOUR, "The last week"]];
const HEAD = ["Began", "Frequency", "Lasted", "Level", "Above the noise", "Width", "Heard by", ""];

/** The page, for all scans or for one. Gives a function that leaves it. */
export function activity(root, app, jobId = "") {
  const page = new Activity(root, app, jobId);
  return () => page.leave();
}

class Activity {
  constructor(root, app, jobId) {
    this.app = app;
    this.operator = app.me.role !== "viewer";
    /** The signals that are shown, by their id. The newest has the highest one. */
    this.events = new Map();
    this.rows = new Map();
    this.jobs = new Map();
    /** The last one that the server gave, if it has more. */
    this.next = null;
    /** For every answer that is waited for: what has come in the meantime. */
    this.meanwhile = new Set();
    this.jobId = jobId;
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.radios = select([]);
    this.scans = select([]);
    this.period = select(PERIODS, "");
    const frequency = () => h("input", { attrs: { type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false" } });
    [this.low, this.high] = [frequency(), frequency()];
    for (const one of [this.radios, this.scans, this.period, this.low, this.high]) one.addEventListener("change", () => this.read());
    this.empty = placeholder("");
    this.whole = table(HEAD, [], "Signals", { lead: 1 });
    this.body = this.whole.querySelector("tbody");
    this.older = button("Show older ones", () => once(this.older, () => this.readOlder()), "secondary");
    this.end = h("p", { class: "muted", attrs: { tabindex: "-1" } });
    render(root, [
      ...viewHeader("Activity", "Signals that the scanner has heard: when, where and how strong, and nothing of what was in them."),
      this.trouble,
      h("section", { class: "card" }, [
        h("div", { class: "filters" }, [
          field("Radio", this.radios), field("Scan", this.scans), field("From (MHz)", this.low), field("To (MHz)", this.high), field("Heard in", this.period),
        ]),
        this.empty,
        this.whole,
        h("div", { class: "row" }, [this.older, this.end]),
      ]),
    ]);
    app.stream.on.radios = () => this.follow();
    app.stream.on.signals = (message) => this.heard(message);
    this.up = app.stream.up;
    this.clock = setInterval(() => this.draw(), MINUTE_MS);
    this.follow();
    this.readScans();
    this.read();
  }

  leave() {
    this.dialog?.close();
    clearInterval(this.clock);
    delete this.app.stream.on.radios;
    delete this.app.stream.on.signals;
    this.gone = true;
  }

  // --- what is asked for ---

  /** The names of the radios can change, and so can the line. */
  follow() {
    const { stream } = this.app;
    const known = [...stream.radios.values()].map(({ device }) => [device.device_id, device.name]).sort((a, b) => a[1].localeCompare(b[1]));
    const key = JSON.stringify(known);
    if (key !== this.known) {
      this.known = key;
      const chosen = this.radios.value;
      this.radios.replaceChildren(...[["", "Every radio"], ...known].map(([value, text]) => h("option", { attrs: { value }, text })));
      this.radios.value = known.some(([id]) => id === chosen) ? chosen : "";
      this.drawAll();
      if (this.radios.value !== chosen) this.read();
    }
    // What came while the line was lost has to be asked for.
    if (stream.up && !this.up) this.read();
    this.up = stream.up;
  }

  async readScans() {
    try {
      const { jobs } = await this.app.ask("GET", "/scan-jobs?limit=" + SCANS);
      for (const job of jobs) this.jobs.set(job.job_id, job);
      if (this.jobId && !this.jobs.has(this.jobId)) this.jobs.set(this.jobId, await this.app.ask("GET", "/scan-jobs/" + this.jobId));
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
    }
    if (this.gone) return;
    // Until now the address of the page has said which one is meant.
    const chosen = this.scans.options.length ? this.scans.value : this.jobId;
    const names = [...this.jobs.values()].map((job) => [job.job_id, job.name + ", " + formatMoment(job.started_at)]);
    this.scans.replaceChildren(...[["", "Every scan"], ...names].map(([value, text]) => h("option", { attrs: { value }, text })));
    this.scans.value = chosen;
    this.drawAll();
  }

  /** The question, or `null` if a frequency cannot be read. */
  query() {
    const query = {};
    for (const [key, input] of [["low_hz", this.low], ["high_hz", this.high]]) {
      const typed = input.value.trim();
      const hz = readFrequency(typed);
      input.setAttribute("aria-invalid", String(typed !== "" && hz === null));
      if (typed === "") continue;
      if (hz === null) {
        setText(this.trouble, "That is no frequency. Write 100.1, or 7074 kHz.");
        return null;
      }
      query[key] = hz;
    }
    // Until the list of scans is there, the address of the page says which one is meant.
    const job = this.scans.options.length ? this.scans.value : this.jobId;
    if (this.radios.value) query.device_id = this.radios.value;
    if (job) query.job_id = job;
    if (this.period.value) query.since = new Date(Date.now() - Number(this.period.value)).toISOString();
    return query;
  }

  /** Ask for signals, and put them into `events` once they are here. Gives whether they are. */
  async ask(query, events) {
    setText(this.trouble, "");
    const { turn } = this;
    const meanwhile = new Map();
    this.meanwhile.add(meanwhile);
    let there = false;
    try {
      const asked = new URLSearchParams({ ...query, limit: AT_ONCE });
      const page = await this.app.ask("GET", "/events?" + asked);
      if (this.gone || this.turn !== turn) return false;
      this.events = events;
      this.next = page.next ?? null;
      for (const event of page.events) if (!events.has(event.event_id)) events.set(event.event_id, event);
      // What has come since is newer than the answer.
      for (const event of meanwhile.values()) this.put(event);
      this.answered = turn;
      there = true;
    } catch (refusal) {
      if (!this.gone && this.turn === turn) setText(this.trouble, why(refusal));
    } finally {
      this.meanwhile.delete(meanwhile);
      // Also after an answer that nobody waits for any more: the page says that it reads
      // for as long as anything is on its way.
      if (!this.gone) this.draw();
    }
    return there;
  }

  /** Everything anew. */
  async read() {
    const query = this.query();
    if (!query) return;
    this.turn = {};
    this.present = query;
    await this.ask(query, new Map());
  }

  /** The same after something was missed, once and not each time. */
  async catchUp() {
    this.behind = true;
    if (this.catching) return;
    this.catching = true;
    while (this.behind && !this.gone) {
      this.behind = false;
      await this.read();
      await new Promise((done) => setTimeout(done, PAUSE_MS));
    }
    this.catching = false;
  }

  async readOlder() {
    if (this.next === null) return;
    const there = await this.ask({ ...this.present, before: this.next }, this.events);
    if (there && this.older.hidden) this.end.focus();
  }

  /** Show a signal that has just been told of, if it is one for this page. */
  put(event) {
    const id = event.event_id;
    if (!isWanted(event, this.present ?? {})) this.events.delete(id);
    // One from before what is shown here comes with "Show older ones".
    else if (this.next === null || id >= this.next) this.events.set(id, event);
  }

  heard({ events, missed }) {
    if (missed) return void this.catchUp();
    for (const event of events) {
      for (const one of this.meanwhile) one.set(event.event_id, event);
      this.put(event);
      // A scan that has begun since is a new choice.
      if (event.job_id && !this.jobs.has(event.job_id)) {
        this.jobs.set(event.job_id, this.app.stream.scans.get(event.job_id) ?? { job_id: event.job_id, name: "", started_at: event.started_at });
        this.readScans();
      }
    }
    this.draw();
  }

  // --- the table ---

  /** The ids from the newest signal to the oldest. */
  order() {
    return [...this.events.keys()].sort().reverse();
  }

  drawAll() {
    this.rows.clear();
    this.draw();
  }

  draw() {
    const today = new Date().toDateString();
    if (today !== this.today) this.rows.clear();
    this.today = today;
    const order = this.order();
    if (order.length > MOST) {
      for (const id of order.splice(MOST)) this.events.delete(id);
      this.next = order[MOST - 1];
    }
    for (const id of this.rows.keys()) if (!this.events.has(id)) this.rows.delete(id);
    const key = keyIn(this.body);
    const lines = order.map((id) => {
      const event = this.events.get(id);
      const known = this.rows.get(id);
      if (known?.event === event) return known.el;
      const el = this.row(event);
      this.rows.set(id, { event, el });
      return el;
    });
    if (lines.length !== this.body.children.length || lines.some((el, at) => el !== this.body.children[at])) {
      render(this.body, lines);
      if (key) withKey(this.body, key, this.end).focus();
    }
    this.whole.hidden = !lines.length;
    this.empty.hidden = lines.length > 0;
    const nothing = "Nothing was heard." + (Object.keys(this.present ?? {}).length ? " Ask for more above." : " A scan notes what it hears: start one under Scanner.");
    setText(this.empty, this.meanwhile.size ? "Reading…" : this.answered === this.turn ? nothing : "");
    this.older.hidden = this.next === null || order.length >= MOST;
    setText(this.end, order.length >= MOST ? "There are more. Ask for less above to see older ones." : "");
  }

  row(event) {
    const text = signalText(event);
    const radio = this.app.stream.radios.get(event.device_id)?.device;
    const scan = this.jobs.get(event.job_id)?.name;
    const acts = [];
    if (radio && !["found", "disabled"].includes(radio.state)) {
      acts.push(h("a", { class: "btn secondary", text: "Tune", href: toPage("console", event.device_id, event.frequency_hz) }));
    }
    if (event.recording_id) acts.push(h("a", { class: "btn secondary", text: "Recording", href: toPage("recordings", event.recording_id) }));
    if (this.operator) acts.push(button("Bookmark", () => this.mark(event), "secondary"));
    keyed(acts, event.event_id, text.frequency);
    const cells = [
      text.began, text.frequency, text.lasted, text.level, text.above, text.width,
      (radio?.name ?? "A radio that is gone") + (event.simulated ? " (simulated)" : "") + (scan ? ", " + scan : ""),
      acts.length ? h("div", { class: "row" }, acts) : "",
    ];
    // The table of ui.js knows how a row is made.
    return table(HEAD, [cells], "", { lead: 1 }).querySelector("tbody tr");
  }

  mark(event) {
    const { frequency_hz, bandwidth_hz } = event;
    const one = { name: megahertz(frequency_hz), frequency_hz, bandwidth_hz, note: "Heard on " + formatMoment(event.started_at, new Date(0)) };
    this.dialog = newBookmark(this.app, one, null, () => withKey(this.body, event.event_id + "Bookmark", this.end));
  }
}
