// SDR console: band plans. Everybody reads them. Administrators make their own and choose
// the one in use, because what may be listened to depends on it. So the notice about
// listening is here, too.

"use strict";

import { button, confirmButton, field, h, once, pager, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { MODES, RECEPTION, Unreadable, modeChoices, readBand, withBand } from "./catalogue.js";
import { keyIn, keyed, seenAs, sheet, why, withKey } from "./controls.js";
import { Notices } from "./legal.js";
import { formatFrequency, formatWidth, megahertz } from "./scale.js";

const ON_A_PAGE = 50;
const WORDS = [
  ["name", "Name", 80], ["region", "Where it holds", 80], ["source", "Where it comes from", 300], ["licence", "Terms for passing it on", 80],
];

function input(value, attrs = {}) {
  const el = h("input", { attrs: { type: "text", autocomplete: "off", ...attrs } });
  el.value = value;
  return el;
}

/** What a person has written of a plan, without what the platform keeps for itself. */
const written = ({ name, region, source, licence, entries }) => ({ name, region, source, licence, entries });
const rangeOf = (band) => formatFrequency(band.low_hz) + " to " + formatFrequency(band.high_hz);

/** The page. Gives a function that leaves it. */
export function bands(root, app) {
  const page = new Bands(root, app);
  return () => page.leave();
}

class Bands {
  constructor(root, app) {
    this.app = app;
    this.administrator = app.me.role === "administrator";
    this.plans = [];
    /** The plan whose bands are shown, whole. */
    this.plan = null;
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.list = h("div", { attrs: { tabindex: "-1", role: "group", "aria-label": "Band plans" } });
    this.used = select([]);
    this.used.addEventListener("change", () => this.attempt(() => app.prove(() => app.ask("PATCH", "/settings", { band_plan: this.used.value }))));
    this.title = h("h2", { class: "card-title", attrs: { tabindex: "-1" } });
    this.about = h("p", { class: "muted" });
    this.tools = h("div", { class: "row" });
    this.entries = h("div");
    this.card = h("section", { class: "card", attrs: { hidden: true } }, [this.title, this.about, this.tools, this.entries]);
    this.notices = this.administrator ? new Notices(app) : null;
    render(root, [
      ...viewHeader("Band plans", "Who uses which band. The plan in use is shown below the spectrum, and says what can be listened to."),
      this.trouble,
      h("section", { class: "card" }, [
        this.administrator && h("div", { class: "filters" }, [
          field("Plan in use", this.used),
          h("div", { class: "row" }, [button("New plan", () => this.words(null))]),
        ]),
        this.list,
      ].filter(Boolean)),
      this.card,
      this.notices?.card,
    ]);
    this.read();
  }

  leave() {
    this.dialog?.close();
    this.notices?.dialog?.close();
    this.gone = true;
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

  async read() {
    let found;
    try {
      found = await this.app.ask("GET", "/band-plans");
      const shown = found.plans.find((plan) => plan.plan_id === this.plan?.plan_id);
      if (this.plan && !shown) this.plan = null;
      else if (shown && shown.changed_at !== this.plan.changed_at) this.plan = await this.app.ask("GET", "/band-plans/" + shown.plan_id);
    } catch (refusal) {
      if (!this.gone) setText(this.trouble, why(refusal));
      return;
    }
    if (this.gone) return;
    this.plans = found.plans;
    this.inUse = found.in_use ?? "";
    this.used.replaceChildren(...[["", "None"], ...this.plans.map((plan) => [plan.plan_id, plan.name])].map(([id, name]) => h("option", { attrs: { value: id }, text: name })));
    this.used.value = this.inUse;
    this.show();
    this.open();
  }

  show() {
    const key = keyIn(this.list);
    render(this.list, table(["Name", "Where it holds", "Bands", "Source", "Terms", ""], this.plans.map((plan) => this.row(plan)), "Band plans"));
    if (key) withKey(this.list, key, this.list).focus();
  }

  row(plan) {
    const { plan_id: id, name, region, bands: count, source, licence, built_in } = plan;
    const look = button("Show its bands", () => once(look, () => this.choose(id)), "secondary");
    const acts = [look];
    if (this.administrator) {
      const copy = button("Copy", () => once(copy, () => this.attempt(async () => {
        const whole = await this.app.ask("GET", "/band-plans/" + id);
        this.plan = await this.app.ask("POST", "/band-plans", { ...written(whole), name: (name + ", copy").slice(-80) });
      })), "secondary");
      acts.push(copy);
      if (!built_in) acts.push(confirmButton("Remove", "Remove it", () => this.attempt(() => this.app.ask("DELETE", "/band-plans/" + id + seenAs(plan))), "danger"));
    }
    keyed(acts, id, name);
    const said = [name];
    if (id === this.inUse) said.push(" ", h("span", { class: "pill ok", text: "in use" }));
    return [h("span", {}, said), region, count.toLocaleString(), source, licence, h("div", { class: "row" }, acts)];
  }

  async choose(id) {
    setText(this.trouble, "");
    try {
      this.plan = await this.app.ask("GET", "/band-plans/" + id);
    } catch (refusal) {
      return void setText(this.trouble, why(refusal));
    }
    if (this.gone) return;
    this.page = 1;
    this.open();
    this.title.focus();
  }

  /** The bands of the plan that was chosen. */
  open() {
    const { plan } = this;
    this.card.hidden = !plan;
    if (!plan) return;
    const mine = this.administrator && !this.plans.find(({ plan_id: id }) => id === plan.plan_id)?.built_in;
    setText(this.title, plan.name);
    setText(this.about, [plan.region, plan.source, plan.licence].join(". ") + "." + (this.administrator && !mine ? " It comes with the platform. To change it, copy it." : ""));
    const key = keyIn(this.card);
    render(this.tools, mine ? keyed([
      button("Add a band", () => this.edit(null)),
      button("Name and source", () => this.words(plan), "secondary"),
    ], "", plan.name) : []);
    const pages = Math.max(1, Math.ceil(plan.entries.length / ON_A_PAGE));
    this.page = Math.min(this.page ?? 1, pages);
    const headings = ["Band", "Name", "Service", "Mode", "Meant", ...(mine ? [""] : [])];
    const rows = plan.entries.slice((this.page - 1) * ON_A_PAGE, this.page * ON_A_PAGE).map((band) => this.band(band, mine));
    const parts = [rows.length ? table(headings, rows, "Bands of " + plan.name) : placeholder("This plan has no bands yet.")];
    if (pages > 1) {
      const turn = pager({ page: this.page, pages, total: plan.entries.length }, (to) => {
        this.page = to;
        this.open();
      });
      keyed(turn.querySelectorAll("button"), "", "");
      parts.push(turn);
    }
    render(this.entries, parts);
    if (key) withKey(this.card, key, this.title).focus();
  }

  band(band, mine) {
    const mode = [band.mode && MODES[band.mode][0], band.bandwidth_hz && formatWidth(band.bandwidth_hz)].filter(Boolean).join(", ");
    const cells = [rangeOf(band), band.name, band.service, mode, RECEPTION[band.reception]];
    if (!mine) return cells;
    const acts = [
      button("Edit", () => this.edit(band), "secondary"),
      confirmButton("Remove", "Remove it", () => this.attempt(() => this.save({ entries: this.plan.entries.filter((one) => one !== band) })), "danger"),
    ];
    keyed(acts, band.low_hz, band.name + ", " + rangeOf(band));
    return [...cells, h("div", { class: "row" }, acts)];
  }

  /** Write the plan anew with this part changed, unless somebody else has changed it. */
  async save(part) {
    const { plan } = this;
    this.plan = await this.app.ask("PUT", "/band-plans/" + plan.plan_id + seenAs(plan), { ...written(plan), ...part });
  }

  /** The same from a dialog. What somebody else has changed is read first then, and saving again keeps both. */
  async saveFrom(part) {
    try {
      await this.save(part());
    } catch (refusal) {
      if (refusal.code !== "changed_meanwhile") throw refusal;
      await this.read();
      refusal.message += " The new state is behind this. Save again to put your change into it.";
      throw refusal;
    }
    await this.read();
  }

  /** Name, region, source and terms, of this plan or of a new one. */
  words(plan) {
    const inputs = WORDS.map(([key, label, length]) => [key, label, input(plan?.[key] ?? "", { maxlength: length })]);
    const read = () => {
      const empty = inputs.find(([, , el]) => !el.value.trim());
      if (empty) throw new Unreadable("“" + empty[1] + "” is missing.");
      return Object.fromEntries(inputs.map(([key, , el]) => [key, el.value.trim()]));
    };
    this.dialog = sheet(plan ? "Name and source" : "New band plan", inputs.map(([, label, el]) => field(label, el)), "Save", async () => {
      const wanted = read();
      if (plan) return this.saveFrom(() => wanted);
      this.plan = await this.app.ask("POST", "/band-plans", { ...wanted, entries: [] });
      await this.read();
    }, () => withKey(this.card, "Name and source", this.title));
  }

  edit(band) {
    const low = input(band ? megahertz(band.low_hz) : "", { inputmode: "decimal" });
    const high = input(band ? megahertz(band.high_hz) : "", { inputmode: "decimal" });
    const name = input(band?.name ?? "", { maxlength: 80 });
    const service = input(band?.service ?? "", { maxlength: 80 });
    const mode = select(modeChoices("Not said"), band?.mode ?? "");
    const width = input(band?.bandwidth_hz ? String(band.bandwidth_hz / 1000) : "", { inputmode: "decimal" });
    const reception = select(Object.entries(RECEPTION), band?.reception ?? "unsettled");
    mode.addEventListener("change", () => {
      width.value = mode.value ? String(MODES[mode.value][1] / 1000) : "";
    });
    const rows = [
      field("From (MHz)", low), field("Up to (MHz)", high), field("Name", name), field("Service", service), field("Mode", mode),
      field("Width (kHz), or nothing", width), field("Meant", reception),
    ];
    this.dialog = sheet(band ? "Edit the band" : "Add a band", rows, "Save", () => {
      const wanted = readBand({
        low: low.value, high: high.value, name: name.value, service: service.value, mode: mode.value, width: width.value, reception: reception.value,
      });
      return this.saveFrom(() => {
        // The plan can have been read again in the meantime, and then the band is another object.
        const before = band && this.plan.entries.find((one) => one.low_hz === band.low_hz);
        const { bands: entries, clash } = withBand(this.plan.entries, wanted, before);
        if (clash) throw new Unreadable("It overlaps with “" + clash.name + "”, " + rangeOf(clash) + ".");
        return { entries };
      });
    }, () => withKey(this.card, band ? band.low_hz + "Edit" : "Add a band", this.title));
  }
}
