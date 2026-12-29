// SDR console: what was recorded. To listen to it here, to fetch it, and to delete it.
//
// A recording is made where its radio is: on the console, or by a scan. This page only shows
// what there is, and how much room it takes.

"use strict";

import { button, confirmButton, field, formatBytes, h, once, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { keyIn, keyed, sheet, why, withKey } from "./controls.js";
import { readNotice } from "./legal.js";
import { place, toPage } from "./place.js";
import { hasFile, isGoing, isSound, lengthText, recordingReason, recordingState, whatIsIn } from "./recording.js";
import { formatMoment, readNumber } from "./scanning.js";

const NOTICE = "recording";
const AT_ONCE = 100;
const HEAD = ["Began", "What", "Radio", "Length", "Size", "State", "Made by", "Deleted on", ""];
/** What the platform takes (interface/accounts.py). */
const DAYS = [1, 365];
const MEGABYTES = [10, 10_000_000];

/** The page, for all recordings or for one. Gives a function that leaves it. */
export function recordings(root, app, id = "") {
  const page = new Recordings(root, app, id);
  return () => page.leave();
}

/** The address of the file. A browser asks for it by itself, and for parts of it. */
const fileOf = (id) => place.api + "/recordings/" + id + "/file";

class Recordings {
  constructor(root, app, only) {
    this.app = app;
    this.only = only;
    this.operator = app.me.role !== "viewer";
    this.administrator = app.me.role === "administrator";
    /** What is shown, by its id. The newest has the highest one. */
    this.all = new Map();
    /** Its line in the table, and what each cell of it was made of. */
    this.lines = new Map();
    this.next = null;
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.notice = h("div");
    this.room = h("p", { class: "muted" });
    this.limits = this.administrator ? button("Change the limits", () => once(this.limits, () => this.change()), "secondary") : null;
    this.radios = select([["", "Every radio"]], "");
    this.radios.addEventListener("change", () => this.read());
    this.empty = placeholder("Reading…");
    this.list = h("div", { attrs: { tabindex: "-1", role: "group", "aria-label": "Recordings" } });
    this.older = button("Show older ones", () => once(this.older, () => this.read(this.next)), "secondary");
    this.player = h("audio", { attrs: { controls: true, preload: "metadata" } });
    this.player.addEventListener("error", () => {
      if (this.player.hasAttribute("src")) setText(this.playing, "This cannot be played. It may be deleted by now.");
    });
    this.playing = h("h2", { class: "card-title" });
    this.stage = h("section", { class: "card", attrs: { hidden: true } }, [this.playing, this.player]);
    render(root, [
      ...viewHeader("Recordings", "Sound and samples that the platform has recorded. Each is deleted by itself after a while."),
      this.trouble,
      this.notice,
      this.stage,
      h("section", { class: "card" }, [
        h("div", { class: "row spread" }, [this.room, this.limits]),
        only ? h("p", {}, [h("a", { text: "Show all recordings", href: toPage("recordings") })]) : h("div", { class: "filters" }, [field("Radio", this.radios)]),
        this.empty,
        this.list,
        h("div", { class: "row" }, [this.older]),
      ]),
    ]);
    const { on } = app.stream;
    on.radios = () => this.follow();
    on.recordings = (one) => this.told(one);
    this.up = app.stream.up;
    this.follow();
    this.read();
    this.readNotice();
  }

  leave() {
    this.dialog?.close();
    this.player.pause();
    this.player.removeAttribute("src");
    delete this.app.stream.on.radios;
    delete this.app.stream.on.recordings;
    this.gone = true;
  }

  // --- the notice ---

  async readNotice() {
    let answer;
    try {
      answer = await this.app.ask("GET", "/notices");
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
      return;
    }
    if (this.gone) return;
    const accepted = Boolean(answer.notices.find(({ name }) => name === NOTICE)?.accepted);
    const pressed = this.notice.contains(document.activeElement);
    render(this.notice, accepted ? [] : [this.unaccepted()]);
    if (accepted && pressed) this.list.focus();
  }

  unaccepted() {
    const text = h("p", { text: "Nothing is recorded before an administrator has accepted the notice about it." });
    if (!this.administrator) return h("section", { class: "card" }, [text]);
    const read = button("Read and accept", () => once(read, async () => {
      setText(this.trouble, "");
      try {
        this.dialog = await readNotice(this.app, NOTICE, () => this.readNotice(), () => (read.isConnected ? read : this.list));
      } catch (refusal) {
        setText(this.trouble, why(refusal));
      }
    }));
    return h("section", { class: "card" }, [h("div", { class: "row spread" }, [text, read])]);
  }

  // --- what there is ---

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
      if (this.radios.value !== chosen) this.read();
      this.draw();
    }
    // What has ended while the line was lost has to be asked for.
    if (stream.up && !this.up) this.read();
    this.up = stream.up;
  }

  /** Everything anew, or what comes after `before`. */
  async read(before = null) {
    const turn = (this.turn = {});
    const query = { limit: AT_ONCE };
    if (this.only) query.recording_id = this.only;
    else if (this.radios.value) query.device_id = this.radios.value;
    if (before) query.before = before;
    let page;
    try {
      page = await this.app.ask("GET", "/recordings?" + new URLSearchParams(query));
    } catch (refusal) {
      if (!this.gone && this.turn === turn) setText(this.trouble, why(refusal));
      return;
    }
    if (this.gone || this.turn !== turn) return;
    if (!before) this.all.clear();
    for (const one of page.recordings) this.all.set(one.recording_id, one);
    this.next = page.next ?? null;
    this.answered = true;
    this.roomIs(page);
    this.draw();
  }

  roomIs({ used_bytes: used, limit_bytes: limit }) {
    setText(this.room, formatBytes(used) + " of " + formatBytes(limit) + " are used.");
  }

  /** One has begun, has grown, has ended or is deleted. */
  told(one) {
    if (!one || !this.answered) return;
    const { recording_id: id, device_id: radio, state } = one;
    if (this.only ? id !== this.only : this.radios.value && radio !== this.radios.value) return;
    const before = this.all.get(id);
    if (state === "deleted") this.all.delete(id);
    else this.all.set(id, one);
    if (before && state !== "deleted") this.keepingFocus(() => this.line(id));
    else this.draw();
    if (before?.state !== state) this.readRoom();
  }

  /** How much room is left the platform says with the list only. */
  async readRoom() {
    try {
      const page = await this.app.ask("GET", "/recordings?limit=1");
      if (!this.gone) this.roomIs(page);
    } catch {
      // The next one that begins or ends asks again.
    }
  }

  /** Whoever was at a button is there afterwards too, or at the list if it is gone. */
  keepingFocus(change) {
    const key = keyIn(this.list);
    change();
    if (key && !this.list.contains(document.activeElement)) withKey(this.list, key, this.list).focus();
  }

  /** The line of one as it is now. A cell in which nothing has changed stays, and with it a button that waits for a second press. */
  line(id) {
    const [fresh] = table(HEAD, [this.row(this.all.get(id))], "", { lead: 1 }).querySelector("tbody").children;
    const cells = [...fresh.children];
    const madeOf = cells.map((cell) => cell.outerHTML);
    const known = this.lines.get(id);
    if (known) cells.forEach((cell, at) => { if (madeOf[at] !== known.madeOf[at]) known.el.children[at].replaceWith(cell); });
    const line = { el: known?.el ?? fresh, madeOf };
    this.lines.set(id, line);
    return line.el;
  }

  draw() {
    const order = [...this.all.keys()].sort().reverse();
    this.keepingFocus(() => {
      for (const [id, { el }] of this.lines) {
        if (this.all.has(id)) continue;
        el.remove();
        this.lines.delete(id);
      }
      if (!order.length) render(this.list, []);
      else if (!this.list.firstChild) render(this.list, table(HEAD, [], "Recordings", { lead: 1 }));
      const rows = this.list.querySelector("tbody");
      order.forEach((id, at) => {
        const el = this.line(id);
        if (rows.children[at] !== el) rows.insertBefore(el, rows.children[at] ?? null);
      });
    });
    this.empty.hidden = order.length > 0;
    if (this.answered) setText(this.empty, this.only ? "This recording is deleted." : "There are no recordings." + (this.operator ? " Make one on the console of a radio, or let a scan record what it finds." : ""));
    this.older.hidden = this.next === null;
  }

  row(one) {
    const { recording_id: id } = one;
    const what = whatIsIn(one);
    const [word, look] = recordingState(one);
    const reason = recordingReason(one);
    const state = h("div", { class: "row" }, [h("span", { class: "pill " + look, text: word }), one.overload ? h("span", { class: "pill warn", text: "overloaded" }) : null, reason ? h("span", { class: "muted", text: reason }) : null]);
    const acts = [];
    if (this.operator && isGoing(one)) {
      const stop = button("Stop", () => once(stop, () => this.attempt("POST", "/recordings/" + id + "/stop")), "secondary");
      acts.push(stop);
    }
    if (this.operator && hasFile(one)) {
      if (isSound(one)) acts.push(button("Play", () => this.play(one), "secondary"));
      acts.push(h("a", { class: "btn secondary", text: "Download", attrs: { href: fileOf(id), download: true } }));
    }
    if (this.administrator || (this.operator && one.started_by === this.app.me.user.name)) {
      acts.push(confirmButton("Delete", "Delete it for good", () => this.attempt("DELETE", "/recordings/" + id), "danger"));
    }
    keyed(acts, id, what);
    const radio = this.app.stream.radios.get(one.device_id)?.device;
    return [
      formatMoment(one.started_at), what,
      (radio?.name ?? "A radio that is gone") + (one.simulated ? " (simulated)" : ""),
      lengthText(one), formatBytes(one.size_bytes), state, one.started_by,
      isGoing(one) ? "" : formatMoment(one.delete_after), acts.length ? h("div", { class: "row" }, acts) : "",
    ];
  }

  async attempt(method, path) {
    setText(this.trouble, "");
    try {
      await this.app.ask(method, path);
      if (this.app.stream.up) return; // every page is told what has become of it
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
    }
    if (!this.gone) await this.read();
  }

  play(one) {
    setText(this.playing, whatIsIn(one) + ", " + formatMoment(one.started_at));
    this.stage.hidden = false;
    this.player.src = fileOf(one.recording_id);
    // If the browser holds it back or cannot read it, its own buttons and the line above say so.
    this.player.play().catch(() => {});
    this.player.focus();
  }

  // --- the limits ---

  async change() {
    setText(this.trouble, "");
    let settings;
    try {
      settings = await this.app.ask("GET", "/settings");
    } catch (refusal) {
      return void setText(this.trouble, why(refusal));
    }
    if (this.gone) return;
    const typed = (value) => {
      const input = h("input", { attrs: { type: "text", inputmode: "numeric", autocomplete: "off" } });
      input.value = String(value);
      return input;
    };
    const [days, room] = [typed(settings.recording_days), typed(settings.recordings_mb)];
    this.dialog = sheet("Limits of recordings", [
      field("Keep them for (days)", days), field("Room for all of them (MB)", room),
      h("p", { class: "muted", text: "With fewer days, recordings that are older are deleted at once. Once the room is full nothing more is recorded; nothing is deleted for that." }),
    ], "Save", async () => {
      await this.app.ask("PATCH", "/settings", {
        recording_days: Math.round(readNumber(days.value, "The days", ...DAYS)),
        recordings_mb: Math.round(readNumber(room.value, "The room", ...MEGABYTES)),
      });
      await this.read();
    }, () => this.limits);
  }
}
