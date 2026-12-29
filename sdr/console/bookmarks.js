// SDR console: all bookmarks. Everybody reads them, and operators change them.

"use strict";

import { button, confirmButton, field, h, once, pager, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { Unreadable, channelText, found, modeChoices, MODES, readTags, wrongTag } from "./catalogue.js";
import { keyIn, keyed, rewriting, seenAs, sheet, why, withKey } from "./controls.js";
import { filesCard } from "./files.js";
import { recall, remember } from "./notes.js";
import { toPage } from "./place.js";
import { formatFrequency, megahertz, readFrequency } from "./scale.js";

const ON_A_PAGE = 50;

/** Fields for a new bookmark with these values. `saved` runs when it is there. */
export function newBookmark(app, one, saved, back) {
  const { rows, read } = fields(one);
  return sheet("New bookmark", rows, "Save", async () => {
    await app.ask("POST", "/bookmarks", read());
    await saved?.();
  }, back);
}

/** The fields of a bookmark, and `read`, which gives what is in them or throws. */
function fields(one) {
  const text = (value, attrs) => {
    const el = h("input", { attrs: { type: "text", autocomplete: "off", ...attrs } });
    el.value = value;
    return el;
  };
  const name = text(one.name ?? "", { maxlength: 80 });
  const frequency = text(one.frequency_hz === undefined ? "" : megahertz(one.frequency_hz), { inputmode: "decimal", spellcheck: "false" });
  const mode = select(modeChoices(), one.mode ?? "nfm");
  const width = text(String((one.bandwidth_hz ?? MODES.nfm[1]) / 1000), { inputmode: "decimal" });
  const squelch = text(String(one.squelch_dbfs ?? ""), { inputmode: "text" });
  const tags = text((one.tags ?? []).join(", "), {});
  const note = h("textarea", { attrs: { rows: 3, maxlength: 500 } });
  note.value = one.note ?? "";
  mode.addEventListener("change", () => {
    width.value = String(MODES[mode.value][1] / 1000);
  });
  return {
    rows: [
      field("Name", name),
      field("Frequency (MHz)", frequency),
      field("Mode", mode),
      field("Width (kHz)", width),
      field("Squelch (dBFS), or nothing", squelch),
      field("Tags, with commas between them", tags),
      field("Note", note),
    ],
    read() {
      const frequency_hz = readFrequency(frequency.value);
      const bandwidth_hz = Math.round(Number(width.value || NaN) * 1000);
      const level = squelch.value.trim().replace("−", "-");
      const all = readTags(tags.value);
      if (!name.value.trim()) throw new Unreadable("It needs a name.");
      if (frequency_hz === null) throw new Unreadable("That is no frequency. Write 100.1, or 7074 kHz.");
      if (!(bandwidth_hz >= 1)) throw new Unreadable("The width is no number of kilohertz.");
      if (level && !(Number(level) >= -200 && Number(level) <= 20)) throw new Unreadable("The squelch is a level from −200 to 20 dBFS, or nothing.");
      if (wrongTag(all) !== null) throw new Unreadable("“" + wrongTag(all) + "” cannot be a tag: up to 16 of them, with letters from a to z, digits, spaces, _ and -.");
      return {
        name: name.value.trim(), frequency_hz, mode: mode.value, bandwidth_hz,
        squelch_dbfs: level ? Number(level) : null, tags: all, note: note.value.trim().replace(/\s+/g, " "),
      };
    },
  };
}

/** The page. Gives a function that leaves it. */
export function bookmarks(root, app) {
  const page = new Bookmarks(root, app);
  return () => page.leave();
}

class Bookmarks {
  constructor(root, app) {
    this.app = app;
    this.operator = app.me.role !== "viewer";
    this.all = null;
    this.page = 1;
    this.radio = recall("bookmarks", { radio: "" }, { radio: (id) => typeof id === "string" }).radio;
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.find = h("input", { attrs: { type: "search", autocomplete: "off" } });
    this.find.addEventListener("input", () => this.show(1));
    this.radios = select([]);
    this.radios.addEventListener("change", () => {
      this.radio = this.radios.value;
      remember("bookmarks", { radio: this.radio });
      this.show();
    });
    this.choice = field("Tune this radio", this.radios);
    this.list = h("div", { attrs: { tabindex: "-1", role: "group", "aria-label": "Bookmarks" } });
    this.fresh = this.operator ? button("New bookmark", () => this.edit(null)) : null;
    render(root, [
      ...viewHeader("Bookmarks", "Frequencies to come back to, with the settings to receive them."),
      this.trouble,
      h("section", { class: "card" }, [
        h("div", { class: "filters" }, [field("Find", this.find), this.choice, this.fresh && h("div", { class: "row" }, [this.fresh])]),
        this.list,
      ]),
      filesCard(app, () => this.read()),
    ]);
    app.stream.on.radios = () => this.follow();
    this.follow();
    this.read();
  }

  leave() {
    this.dialog?.close();
    delete this.app.stream.on.radios;
    this.gone = true;
  }

  async read() {
    try {
      const { bookmarks: all } = await this.app.ask("GET", "/bookmarks");
      this.all = all;
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
      return;
    }
    if (!this.gone) this.show();
  }

  /** The radios that a bookmark can be opened with. */
  follow() {
    const radios = [...this.app.stream.radios.values()].map(({ device }) => device).filter((device) => !["found", "disabled"].includes(device.state));
    radios.sort((a, b) => a.name.localeCompare(b.name));
    const key = JSON.stringify(radios.map((device) => [device.device_id, device.name]));
    if (key === this.known) return;
    this.known = key;
    this.radios.replaceChildren(...radios.map((device) => h("option", { attrs: { value: device.device_id }, text: device.name })));
    if (!radios.some((device) => device.device_id === this.radio)) this.radio = radios[0]?.device_id ?? "";
    this.radios.value = this.radio;
    this.choice.hidden = radios.length < 2;
    this.show();
  }

  show(page = this.page) {
    if (!this.all) return;
    const all = found(this.all, this.find.value);
    const pages = Math.max(1, Math.ceil(all.length / ON_A_PAGE));
    this.page = Math.min(page, pages);
    const rows = all.slice((this.page - 1) * ON_A_PAGE, this.page * ON_A_PAGE);
    // Whoever is at one of the buttons is at the same one afterwards.
    const key = keyIn(this.list);
    const parts = [];
    if (!this.all.length) parts.push(placeholder("There are no bookmarks yet." + (this.operator ? " Make one here, or from the console of a radio." : "")));
    else if (!all.length) parts.push(placeholder("No bookmark has all of these words."));
    else parts.push(table(["Name", "Frequency", "Channel", "Tags", "Note", ""], rows.map((one) => this.row(one)), "Bookmarks"));
    if (pages > 1) {
      const turn = pager({ page: this.page, pages, total: all.length }, (to) => this.show(to));
      keyed(turn.querySelectorAll("button"), "", "");
      parts.push(turn);
    }
    render(this.list, parts);
    if (key) withKey(this.list, key, this.list).focus();
  }

  row(one) {
    const id = one.bookmark_id;
    const acts = [];
    if (this.radio) acts.push(h("a", { class: "btn secondary", text: "Tune", href: toPage("console", this.radio, id) }));
    if (this.operator) {
      acts.push(button("Edit", () => this.edit(one), "secondary"));
      acts.push(confirmButton("Remove", "Remove it", () => this.attempt(() => this.app.ask("DELETE", "/bookmarks/" + id + seenAs(one))), "danger"));
    }
    keyed(acts, id, one.name);
    return [one.name, formatFrequency(one.frequency_hz), channelText(one), one.tags.join(", "), one.note, acts.length ? h("div", { class: "row" }, acts) : ""];
  }

  async attempt(work) {
    setText(this.trouble, "");
    try {
      await work();
    } catch (refusal) {
      setText(this.trouble, why(refusal));
    }
    await this.read();
  }

  edit(one) {
    const { rows, read } = fields(one ?? {});
    const rewrite = one && rewriting(this.app, "/bookmarks/" + one.bookmark_id, one, async () => {
      await this.read();
      return this.all.find(({ bookmark_id: id }) => id === one.bookmark_id);
    });
    this.dialog = sheet(one ? "Edit the bookmark" : "New bookmark", rows, "Save", async () => {
      const wanted = read();
      if (one) await rewrite(wanted);
      else await this.app.ask("POST", "/bookmarks", wanted);
      await this.read();
    }, () => (one ? withKey(this.list, one.bookmark_id + "Edit", this.list) : this.fresh));
  }
}
