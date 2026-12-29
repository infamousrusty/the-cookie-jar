// SDR console: the decoders, and what they understand.
//
// A decoder does not need this page. It works for as long as it is switched on, and gives its
// radio to everybody who wants it. The page draws what the platform says about each kind, and
// knows none of them (decoding.js).

"use strict";

import { button, collapsible, confirmButton, field, formatNumber, h, once, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { number, radioControls, sheet, why, withKey } from "./controls.js";
import { Things, areaText, decoderReason, decoderState, fieldName, fieldTexts, nameOf, placeName, readArea, receptionText, strengthText, tellsPlaces, wordsOf } from "./decoding.js";
import { readNotice } from "./legal.js";
import { recall, remember } from "./notes.js";
import { waysOf } from "./radio.js";
import { OLD, facts } from "./receivers.js";
import { formatFrequency } from "./scale.js";
import { formatMoment } from "./scanning.js";

const NOTICE = "decoding";
/** So much of what is stored is read, to know what was there a moment ago. */
const EARLIER = 500;
/** So often the times are written anew. After midnight they need a date. */
const MINUTE_MS = 60_000;
const FACTS = ["Decodes", "Radio", "Place", "Area", "Has understood", "Last heard", "Reception", "Left out", "Outside the area", "Lost samples", "Restarts", "Program"];
const HEAD = ["What", "Sort", "Says", "Level", "Heard", "By"];

/** The page. Gives a function that leaves it. */
export function decoders(root, app) {
  const page = new Decoders(root, app);
  return () => page.leave();
}

class Decoders {
  constructor(root, app) {
    this.app = app;
    this.administrator = app.me.role === "administrator";
    this.kinds = new Map();
    this.cards = new Map();
    this.rows = new Map();
    this.things = new Things();
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.notice = h("div");
    this.none = placeholder("");
    this.live = h("div", { class: "receivers", attrs: { tabindex: "-1", role: "group", "aria-label": "Decoders" } });
    this.fresh = this.administrator ? button("New decoder", () => this.edit(null)) : null;
    this.sorts = select([["", "Everything"]], "");
    this.sorts.addEventListener("change", () => this.draw());
    this.empty = placeholder("");
    this.whole = table(HEAD, [], "What the decoders have understood");
    this.body = this.whole.querySelector("tbody");
    this.about = h("div");
    render(root, [
      ...viewHeader("Decoders", "Programs that understand what sensors, aircraft, ships and radio amateurs send to everyone."),
      this.trouble,
      this.notice,
      h("div", { class: "row spread" }, [h("h2", { class: "card-title", text: "At work" }), this.fresh]),
      this.none,
      this.live,
      h("section", { class: "card" }, [
        h("h2", { class: "card-title", text: "Heard" }),
        h("div", { class: "filters" }, [field("Show", this.sorts)]),
        this.empty,
        this.whole,
      ]),
      h("section", { class: "card" }, [h("h2", { class: "card-title", text: "What can be decoded" }), this.about]),
    ]);
    const { on } = app.stream;
    on.decoders = () => this.follow();
    on.radios = () => this.follow();
    on.results = (message) => this.heard(message);
    this.up = app.stream.up;
    this.clock = setInterval(() => this.drawAll(), MINUTE_MS);
    this.follow();
    this.readKinds();
    this.readEarlier();
    this.readNotice();
  }

  leave() {
    this.dialog?.close();
    clearInterval(this.clock);
    const { on } = this.app.stream;
    delete on.decoders;
    delete on.radios;
    delete on.results;
    this.gone = true;
  }

  /** The answer, or nothing if it was refused or nobody is here any more. */
  async read(path) {
    try {
      const answer = await this.app.ask("GET", path);
      return this.gone ? null : answer;
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
      return null;
    }
  }

  radio(id) {
    return this.app.stream.radios.get(id)?.device.name ?? "a radio that is gone";
  }

  // --- the notice ---

  async readNotice() {
    const answer = await this.read("/notices");
    if (!answer) return;
    this.accepted = Boolean(answer.notices.find(({ name }) => name === NOTICE)?.accepted);
    if (this.fresh) this.fresh.hidden = !this.accepted;
    const pressed = this.notice.contains(document.activeElement);
    render(this.notice, this.accepted ? [] : [this.unaccepted()]);
    if (this.accepted && pressed) this.fresh?.focus();
    this.follow();
  }

  unaccepted() {
    const text = h("p", { text: "Nothing is decoded before an administrator has accepted the notice about it." });
    if (!this.administrator) return h("section", { class: "card" }, [text]);
    const read = button("Read and accept", () => once(read, async () => {
      setText(this.trouble, "");
      try {
        this.dialog = await readNotice(this.app, NOTICE, () => this.readNotice(), () => (this.accepted ? this.fresh : read));
      } catch (refusal) {
        setText(this.trouble, why(refusal));
      }
    }));
    return h("section", { class: "card" }, [h("div", { class: "row spread" }, [text, read])]);
  }

  // --- the decoders ---

  async readKinds() {
    const answer = await this.read("/decoder-kinds");
    if (!answer) return;
    for (const kind of answer.kinds) this.kinds.set(kind.kind, kind);
    render(this.about, answer.kinds.map(aboutKind));
    this.follow();
    this.draw();
  }

  follow() {
    const { stream } = this.app;
    // What was heard while the line was lost has to be asked for.
    if (stream.up && !this.up) {
      this.readEarlier();
      this.readNotice();
    }
    this.up = stream.up;
    // The oldest first: an id begins with the time.
    const all = [...stream.decoders.values()].sort((a, b) => (a.decoder_id < b.decoder_id ? -1 : 1));
    this.none.hidden = all.length > 0;
    setText(this.none, !stream.complete ? "Connecting to the platform." : "There are no decoders yet." + (this.administrator && this.accepted ? " Make one: it says what to decode, and with which radio." : ""));
    for (const one of all) {
      if (!this.cards.has(one.decoder_id)) this.cards.set(one.decoder_id, this.card(one.decoder_id));
      this.cards.get(one.decoder_id).show(one);
    }
    for (const id of this.cards.keys()) if (!stream.decoders.has(id)) this.cards.delete(id);
    const order = all.map((one) => this.cards.get(one.decoder_id).el);
    // Moving a card would take the focus out of it.
    if (order.length !== this.live.children.length || order.some((el, at) => el !== this.live.children[at])) {
      const inside = this.live.contains(document.activeElement);
      render(this.live, order);
      if (inside && document.activeElement === document.body) this.live.focus();
      this.drawAll();
    }
  }

  card(id) {
    const title = h("h3", { class: "card-title" });
    const pill = h("span", { class: "pill" });
    const simulated = h("span", { class: "pill warn", text: "simulated" });
    const reason = h("p", { class: "muted" });
    const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    const about = facts(FACTS);
    let present = null;
    const attempt = async (work) => {
      setText(trouble, "");
      try {
        await work();
      } catch (refusal) {
        setText(trouble, why(refusal));
      }
    };
    const power = button("Switch off", () => once(power, () => attempt(async () => {
      // One that has failed is switched on, and starts again with this.
      const enabled = !present.enabled || (present.state === "failed" && this.accepted !== false);
      await this.app.ask("PATCH", "/decoders/" + id, { enabled });
    })), "secondary");
    const change = button("Edit", () => this.edit(present), "secondary");
    change.setAttribute("data-key", id);
    const remove = confirmButton("Remove", "Remove it", () => attempt(() => this.app.ask("DELETE", "/decoders/" + id)), "danger");
    const buttons = this.administrator ? [power, change, remove] : [];
    const el = h("section", { class: "card receiver" }, [
      h("div", { class: "row spread" }, [title, h("span", { class: "row" }, [simulated, pill])]), trouble, reason, about.list, h("div", { class: "row" }, buttons),
    ]);
    return {
      el,
      show: (one) => {
        present = one;
        const kind = this.kinds.get(one.kind);
        const [word, look] = this.app.stream.up ? decoderState(one) : OLD;
        setText(title, one.name);
        setText(pill, word);
        pill.className = "pill " + look;
        simulated.hidden = !this.app.stream.radios.get(one.device_id)?.device.simulated;
        setText(reason, this.accepted === false ? decoderReason({ enabled: true, reason: "notice_needed" }) : decoderReason(one));
        setText(power, !one.enabled ? "Switch on" : one.state === "failed" && this.accepted !== false ? "Start again" : "Switch off");
        // Without the notice the platform only takes away: it switches off, and removes.
        change.hidden = this.accepted === false;
        power.hidden = change.hidden && !one.enabled;
        for (const each of buttons) each.title = one.name; // said after the name of the button
        about.set("Decodes", kind?.title ?? one.kind);
        about.set("Radio", this.radio(one.device_id));
        about.set("Place", placeName(kind, one.frequency_hz));
        about.set("Has understood", formatNumber(one.results));
        about.set("Last heard", one.last_result_at ? formatMoment(one.last_result_at) : "nothing yet");
        about.set("Left out", one.refused ? formatNumber(one.refused) + ", damaged or too many at once" : "");
        about.set("Area", areaText(one.area));
        about.set("Reception", receptionText(one.reception));
        about.set("Outside the area", one.area ? formatNumber(one.outside) : "");
        about.set("Lost samples", formatNumber(one.lost_samples));
        about.set("Restarts", formatNumber(one.restarts));
        about.set("Program", kind ? (kind.program + " " + (one.program_version ?? "")).trim() : "");
      },
    };
  }

  // --- making and changing one ---

  edit(one) {
    const radios = [...this.app.stream.radios.values()]
      .filter(({ device }) => !["found", "disabled"].includes(device.state))
      .sort((a, b) => a.device.name.localeCompare(b.device.name));
    const usable = [...this.kinds.values()].filter((kind) => !kind.locked);
    if (!one && !radios.length) {
      setText(this.trouble, "No radio is in service. That can be changed under Hardware.");
      return;
    }
    setText(this.trouble, "");
    const kinds = select(usable.map(({ kind, title }) => [kind, title]), one?.kind ?? usable[0]?.kind);
    const name = h("input", { attrs: { type: "text", maxlength: 80, autocomplete: "off", required: true } });
    name.value = one?.name ?? "";
    const places = select([]);
    const which = select(radios.map(({ device }) => [device.device_id, device.name]), recall("decoder", { radio: "" }, { radio: (id) => typeof id === "string" }).radio);
    if (!one && !which.value) which.value = radios[0].device.device_id;
    const said = h("p", { class: "muted" });
    const typed = (value) => {
      const el = h("input", { attrs: { type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false" } });
      el.value = value ?? "";
      return el;
    };
    const area = { latitude: typed(one?.area?.latitude), longitude: typed(one?.area?.longitude), radius: typed(one?.area?.radius_km) };
    const near = h("fieldset", { class: "live-fields" }, [
      h("legend", { text: "Only what is near a place" }),
      field("Latitude (°)", area.latitude), field("Longitude (°)", area.longitude), field("Distance (km)", area.radius),
      h("p", { class: "muted", text: "Empty means everything. What is further away, or does not say where it is, is not shown and not kept." }),
    ]);
    const settings = h("fieldset", { class: "live-fields" });
    let wanted;
    let named = Boolean(one);
    name.addEventListener("input", () => (named = name.value.trim() !== ""));
    const offerPlaces = () => {
      const kind = this.kinds.get(one?.kind ?? kinds.value);
      if (!kind) return;
      places.replaceChildren(...kind.places.map((place) => h("option", { attrs: { value: place.frequency_hz }, text: place.name })));
      if (one) places.value = String(one.frequency_hz);
      setText(said, kind.about);
      near.hidden = !tellsPlaces(kind);
      if (!named) name.value = kind.title;
    };
    const offerSettings = () => {
      const { capabilities } = this.app.stream.radios.get(one?.device_id ?? which.value) ?? {};
      const { automatic_gain = false, gain = null, correction_ppm = 0 } = one ?? {};
      wanted = { automatic_gain, gain, correction_ppm };
      render(settings, [h("legend", { class: "sr-only", text: "Settings of the radio" }), ...settingRows(capabilities, wanted)]);
    };
    kinds.addEventListener("change", offerPlaces);
    which.addEventListener("change", offerSettings);
    offerPlaces();
    offerSettings();
    const rows = [
      ...(one ? [] : [field("Decode", kinds)]), said, field("Place", places), ...(one ? [] : [field("With this radio", which)]),
      field("Name", name), near, settings,
      h("p", { class: "muted", text: "The settings of the radio count while nobody else has it. A person always goes first; a decoder goes before a scan." }),
    ];
    this.dialog = sheet(one ? "Edit the decoder" : "New decoder", rows, "Save", async () => {
      if (!name.value.trim()) throw new Error("Give it a name.");
      const body = { name: name.value.trim(), frequency_hz: Number(places.value), correction_ppm: wanted.correction_ppm };
      const wantedArea = near.hidden ? null : readArea({ latitude: area.latitude.value, longitude: area.longitude.value, radius: area.radius.value });
      if (wantedArea) body.area = wantedArea;
      else if (one?.area) body.anywhere = true;
      // Without either the radio stays as it begins.
      if (wanted.automatic_gain) body.automatic_gain = true;
      else if (wanted.gain !== null && wanted.gain !== undefined) body.gain = wanted.gain;
      try {
        if (one) await this.app.ask("PATCH", "/decoders/" + one.decoder_id, body);
        else await this.app.ask("POST", "/decoders", { ...body, kind: kinds.value, device_id: which.value });
      } catch (refusal) {
        if (refusal.code === "name_taken") refusal.message = "Another decoder does this with this radio already.";
        throw refusal;
      }
      if (!one) remember("decoder", { radio: which.value });
    }, () => (one ? withKey(this.live, one.decoder_id, this.live) : this.fresh));
  }

  // --- what was understood ---

  async readEarlier() {
    const answer = await this.read("/decoder-results?limit=" + EARLIER);
    this.answered = true;
    if (answer) this.things.add(answer.results);
    if (!this.gone) this.draw();
  }

  /** What was left out of a message is told of again soon: a decoder repeats itself. */
  heard({ results }) {
    this.things.add(results);
    this.draw();
  }

  drawAll() {
    this.rows.clear();
    this.draw();
  }

  draw() {
    const { stream } = this.app;
    // Before every decoder was told of, nobody knows which one is gone.
    if (stream.complete) this.things.without((id) => stream.decoders.has(id));
    const all = this.things.list();
    this.offerSorts([...new Set(all.map(({ last }) => last.subject_kind))]);
    const shown = all.filter(({ last }) => !this.sorts.value || last.subject_kind === this.sorts.value);
    const lines = shown.map((thing) => {
      const known = this.rows.get(thing.key);
      if (known?.thing === thing) return known.el;
      const el = this.row(thing);
      this.rows.set(thing.key, { thing, el });
      return el;
    });
    const keys = new Set(all.map(({ key }) => key));
    for (const key of this.rows.keys()) if (!keys.has(key)) this.rows.delete(key);
    if (lines.length !== this.body.children.length || lines.some((el, at) => el !== this.body.children[at])) render(this.body, lines);
    this.whole.hidden = !lines.length;
    this.empty.hidden = lines.length > 0;
    setText(this.empty, this.answered ? "Nothing was understood yet." : "Reading…");
  }

  offerSorts(sorts) {
    const key = JSON.stringify(sorts);
    if (key === this.known || document.activeElement === this.sorts) return;
    this.known = key;
    const chosen = this.sorts.value;
    // The one that was chosen stays a choice, although it may have nothing at the moment.
    const offered = chosen && !sorts.includes(chosen) ? [...sorts, chosen] : sorts;
    this.sorts.replaceChildren(...[["", "Everything"], ...offered.map((sort) => [sort, wordsOf(sort)])].map(([value, text]) => h("option", { attrs: { value }, text })));
    this.sorts.value = chosen;
  }

  row({ last, fields }) {
    const { stream } = this.app;
    const name = nameOf({ ...last, fields });
    // What it is called stands beside it already.
    const pairs = fieldTexts(fields).filter(([, value]) => value !== name && !name.startsWith(value + " · "));
    const one = stream.decoders.get(last.decoder_id);
    const says = pairs.length
      ? h("dl", { class: "said" }, pairs.map(([label, value]) => h("div", {}, [h("dt", { text: label }), h("dd", { text: value })])))
      : "";
    const cells = [
      name, wordsOf(last.subject_kind), says,
      strengthText(last),
      formatMoment(last.heard_at),
      (one?.name ?? "") + (last.simulated ? " (simulated)" : ""),
    ];
    return table(HEAD, [cells], "").querySelector("tbody tr");
  }
}

/** Gain and correction. The rate and the frequency are for the platform to choose. */
function settingRows(capabilities, wanted) {
  if (!capabilities) {
    const ppm = number("Correction", { value: wanted.correction_ppm, min: -1000, max: 1000, step: 0.1, unit: "ppm", onChange: (value) => (wanted.correction_ppm = value) });
    return [ppm.row, h("p", { class: "muted", text: "This radio was never open, so nobody knows yet which gain it takes." })];
  }
  const few = { ...capabilities, operations: capabilities.operations.filter((one) => one !== "set_sample_rate"), modes: capabilities.modes.slice(0, 1) };
  if (waysOf(few).length > 1) few.modes = [{ ...few.modes[0], spectrum_sizes: [] }];
  const fields = radioControls(few, (part) => {
    if ("gain" in part) wanted.automatic_gain = false;
    if (part.automatic_gain) wanted.gain = null;
    Object.assign(wanted, part);
    fields.show(wanted);
  });
  fields.show(wanted);
  return fields.rows;
}

/** What a decoder does, and what is kept of what it hears. */
function aboutKind(kind) {
  const kept = kind.subjects.map(({ kind: sort, id_mode: mode, fields }) => {
    const names = fields.filter((name) => name !== "longitude").map((name) => (name === "latitude" ? "Position" : fieldName(name)[0]));
    const who = { plain: "as it names itself", hashed: "under a code that means nothing elsewhere", none: "without saying which one" }[mode];
    return h("li", { text: wordsOf(sort) + ", " + who + ": " + [...new Set(names)].join(", ") });
  });
  return collapsible(kind.title + (kind.locked ? " (locked)" : ""), h("div", {}, [
    h("p", { text: kind.about }),
    kind.locked ? h("p", { class: "muted", text: kind.locked }) : null,
    h("p", { text: "Where: " + kind.places.map(({ name, frequency_hz: hz }) => (name.startsWith(String(hz / 1e6)) ? name : name + " (" + formatFrequency(hz) + ")")).join("; ") }),
    h("p", { text: kind.locked ? "It could tell:" : "What is kept:" }),
    h("ul", {}, kept),
    h("p", { class: "muted", text: "Program: " + kind.program + ", " + kind.licence }),
  ]));
}
