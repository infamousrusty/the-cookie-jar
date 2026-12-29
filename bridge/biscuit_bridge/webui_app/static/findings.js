// What the receiver's detection modules found, and what people decide about it (ADR-0095).
//
// Severity, confidence, evidence, possible harm, how often and heard by how many are shown side
// by side and never added up to one figure. Names in the sentences come from other people's
// radios and are only ever set as text.

"use strict";

import { details, go, message, pick, pill, problemCard, route } from "./data.js";
import { api, button, collapsible, field, formatNumber, formatTime, h, label, once, pager, placeholder, render, select, stat, table, viewHeader } from "./ui.js";

const FILTERS = ["status", "module", "severity", "page"];

const STATUS = {
  new: ["New", "Nobody has looked at it."],
  acknowledged: ["Seen", "Somebody knows of it. It stays in the list."],
  escalated: ["Being worked on", "Its uploads are kept beyond their time, until the status is another one."],
  dismissed: ["Dismissed", "It leaves the list, and is new again if it goes on."],
  false_positive: ["False alarm", "The rule was wrong here. It stays out of the list if it goes on."],
  trusted: ["Trusted", "It is yours, or you know what it is. This finding stays out of the list. It trusts nothing else that the device does."],
};
const STATUS_FILTER = [["", "Open"], ["all", "All"], ...Object.entries(STATUS).map(([key, [name]]) => [key, name])];

const VERDICT = {
  normal: "Normal",
  unknown: "Unknown",
  informational: "For information",
  suspicious: "Suspicious",
  anomalous: "Unusual",
  potentially_malicious: "Possibly malicious",
  policy_violation: "Against a rule of yours",
};
const QUALITY = {
  report: "Another program's word",
  scan: "A list from a scan",
  frames: "Single frames",
};
const MODULES = { wifi: "Wi-Fi", bluetooth: "Bluetooth", reports: "What other programs say" };
const GRADE = { low: "Low", medium: "Medium", high: "High" };
const GRADE_PILL = { low: "", medium: "warn", high: "bad" };
const MODULE_PILL = { failing: "bad", working: "ok", waiting: "" };
const WAITING_REFRESH_MS = 3000;

const word = (words, key) => (Object.hasOwn(words, key) ? words[key] : label(key));
const statusText = (key) => (Object.hasOwn(STATUS, key) ? STATUS[key][0] : label(key));
const percent = (value) => (typeof value === "number" ? Math.round(value * 100) + "%" : "—");
const times = (count, one, many) => formatNumber(count) + " " + (count === 1 ? one : many);

function grade(value) {
  return pill(word(GRADE, value), GRADE_PILL[value] || "");
}

/** Two moments, or one where both are the same. */
function span(first, last) {
  return first === last ? formatTime(last) : formatTime(first) + " to " + formatTime(last);
}

// -- one finding -------------------------------------------------------------------------------

function list(title, items, lead) {
  if (!items.length) return null;
  return h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: title }),
    lead ? h("p", { class: "muted", text: lead }) : null,
    h("ul", {}, items.map((text) => h("li", { text }))),
  ]);
}

function effectText(effect) {
  return (effect < 0 ? "−" : "+") + Math.round(Math.abs(effect) * 100);
}

/** How an upload's confidence came about: where the rule begins, and what counts for and against it. */
function reasons(said) {
  return table(
    ["Why", "Points"],
    [
      ["Where this rule begins", String(Math.round(said.begins * 100))],
      ...said.reasons.map((one) => [one.text, effectText(one.effect)]),
      [h("strong", { text: "How sure" }), h("strong", { text: percent(said.confidence) })],
    ],
    "How the confidence came about",
  );
}

function evidence(said) {
  return [
    h("p", { text: said.said }),
    details([
      ["Heard by", said.source_name || "A file added here"],
      ["When", span(said.first_at, said.last_at)],
      ["Sightings", formatNumber(said.times)],
      ["Received", formatTime(said.received_at)],
      ...Object.entries(said.facts).map(([name, value]) => [label(name), value]),
      ["Upload", h("a", { class: "mono", href: route("data/uploads", new URLSearchParams({ query: said.upload_id })), text: said.upload_id })],
    ]),
    reasons(said),
    said.observations.length
      ? h("p", {}, [
          "Observations: ",
          ...said.observations.flatMap((id, n) => [
            n ? ", " : null,
            h("a", { href: route("data/observations", new URLSearchParams({ id: String(id) })), text: String(id) }),
          ]),
        ])
      : null,
  ];
}

function decisionCard(finding, reload) {
  const status = select(Object.entries(STATUS).map(([key, [name]]) => [key, name]), finding.status);
  const meaning = h("p", { class: "muted", attrs: { "aria-live": "polite" } });
  const note = h("textarea", { attrs: { rows: "3", maxlength: "2000" } });
  const state = message();
  const explain = () => (meaning.textContent = (STATUS[status.value] || ["", ""])[1]);
  status.addEventListener("change", explain);
  explain();
  const save = button("Save", () => once(save, async () => {
    const body = {};
    if (status.value !== finding.status) body.status = status.value;
    if (note.value.trim()) body.note = note.value;
    if (!Object.keys(body).length) {
      state.textContent = "Nothing has changed.";
      return;
    }
    const r = await api("PATCH", "api/data/findings/" + encodeURIComponent(finding.key), body);
    if (r.ok) await reload("Saved.");
    else state.textContent = r.error;
  }));
  const held = finding.status === "escalated" && finding.uploads_held
    ? h("p", { class: "muted", text: times(finding.uploads_held, "upload is", "uploads are") + " kept for it beyond the time that uploads are kept for." })
    : null;
  return {
    say: (text) => (state.textContent = text),
    card: h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "What you make of it" }),
      field("Status", status),
      meaning,
      held,
      field("Add a note", note),
      h("div", { class: "row" }, [save, state]),
      finding.notes.length
        ? table(
            ["Written", "By", "Note"],
            [...finding.notes].reverse().map((one) => [formatTime(one.at), h("span", { class: "mono small", text: one.actor || "—" }), h("span", { class: "note-text", text: one.text })]),
            "Notes",
            { lead: 2 },
          )
        : null,
    ]),
  };
}

async function findingView(main, key, news = "") {
  const back = h("a", { class: "text-link", href: route("data/findings"), text: "← All findings" });
  if (!news) render(main, [...viewHeader("Finding"), back, problemCard("Loading…")]);
  const r = await api("GET", "api/data/findings/" + encodeURIComponent(key));
  if (!main.isConnected) return;
  if (!r.ok) {
    render(main, [...viewHeader("Finding"), back, problemCard(r.error)]);
    return;
  }
  const f = r.data;
  const [latest, ...earlier] = f.said_by;
  const decision = decisionCard(f, (text) => findingView(main, key, text));
  render(main, [
    ...viewHeader(f.title, f.said),
    back,
    h("div", { class: "card" }, [
      h("div", { class: "stat-grid" }, [
        stat("Taken for", word(VERDICT, f.verdict)),
        stat("Severity", word(GRADE, f.severity), GRADE_PILL[f.severity] || "neutral"),
        stat("How sure", percent(f.confidence)),
        stat("Evidence", word(QUALITY, f.quality)),
        stat("Possible harm", word(GRADE, f.impact), GRADE_PILL[f.impact] || "neutral"),
        stat("How often", times(f.times, "sighting", "sightings") + " in " + times(f.uploads, "upload", "uploads")),
        stat("Heard by", times(f.senders, "sender", "senders")),
        stat("First and last", span(f.first_at, f.last_at)),
      ]),
      h("p", { class: "muted", text: "These say different things and are not added up. Severity is how much it matters if it is true; how sure is how likely that is from this evidence alone." }),
    ]),
    h("div", { class: "card-pair" }, [
      list("What else it could be", f.could_be),
      list("What this cannot tell", f.missing, "Knowing it would make the finding surer, or end it."),
    ]),
    latest
      ? h("div", { class: "card" }, [h("h2", { class: "card-title", text: earlier.length ? "What was seen last, and why it counts" : "What was seen, and why it counts" }), ...evidence(latest)])
      : null,
    ...earlier.slice(0, 20).map((said) => collapsible(
      formatTime(said.last_at) + " · " + (said.source_name || "A file added here") + " · " + percent(said.confidence),
      h("div", {}, evidence(said)),
      false,
    )),
    earlier.length > 20 ? h("p", { class: "muted", text: formatNumber(f.uploads - 21) + " earlier uploads say it too." }) : null,
    decision.card,
  ]);
  if (news) decision.say(news);
}

// -- all of them ---------------------------------------------------------------------------------

function filterForm(filters) {
  const status = select(STATUS_FILTER, filters.get("status") || "");
  const severity = select([["", "Any"], ["high", "High"], ["medium", "Medium"], ["low", "Low"]], filters.get("severity") || "");
  const module = select([["", "All"], ...Object.entries(MODULES)], filters.get("module") || "");
  const changed = () => {
    const next = new URLSearchParams();
    for (const [name, control] of [["status", status], ["severity", severity], ["module", module]]) {
      if (control.value) next.set(name, control.value);
    }
    go("data/findings", next);
  };
  for (const control of [status, severity, module]) control.addEventListener("change", changed);
  return h("div", { class: "card" }, [h("div", { class: "filters" }, [field("Status", status), field("Severity", severity), field("Found by", module)])]);
}

function moduleCard(about) {
  const rows = about.modules.map((one) => [
    one.title,
    pill(label(one.state), MODULE_PILL[one.state] || ""),
    formatNumber(one.uploads),
    formatNumber(one.found),
    one.failed ? formatNumber(one.failed) + (one.error ? " (" + one.error + ")" : "") : "0",
    one.needs,
  ]);
  const rules = about.modules.flatMap((one) => one.rules.map((rule) => [
    rule.title,
    one.title,
    word(VERDICT, rule.verdict),
    grade(rule.severity),
    percent(rule.sure),
    word(QUALITY, rule.quality),
  ]));
  return collapsible("What is looked for", h("div", {}, [
    h("p", { class: "muted", text: "Each upload is looked at after it is stored, and all of them again when an update brings other rules. Counts are since the receiver started." }),
    table(["Module", "State", "Uploads", "Found", "Failed", "Needs"], rows, "Detection modules"),
    table(["Rule", "Module", "Taken for", "Severity", "Begins at", "Evidence"], rules, "Rules"),
  ]), false);
}

function row(one) {
  return [
    h("a", { href: route("data/findings", new URLSearchParams({ key: one.key || "" })), text: one.title || "Finding" }),
    h("span", { class: "said", text: one.said }),
    grade(one.severity),
    percent(one.confidence),
    word(QUALITY, one.quality),
    times(one.senders, "sender", "senders"),
    formatNumber(one.times),
    formatTime(one.last_at),
    pill(statusText(one.status), one.status === "escalated" ? "warn" : ""),
  ];
}

export async function findingsView(main, params, visit) {
  const key = params.get("key");
  if (key) {
    await findingView(main, key);
    return;
  }
  const filters = pick(params, FILTERS);
  const results = h("div", { class: "card" }, [placeholder("Loading…")]);
  const waiting = h("p", { class: "notice", attrs: { role: "status", hidden: true } });
  const looks = h("div");
  render(main, [
    ...viewHeader("Findings", "What stands out in what your devices heard, with the reasons. A finding is a lead for you to judge, never proof."),
    filterForm(filters),
    waiting,
    results,
    looks,
  ]);
  let timer = null;
  visit.onLeave(() => clearTimeout(timer));

  async function load() {
    const query = new URLSearchParams(filters);
    query.set("page_size", "50");
    const r = await api("GET", "api/data/findings?" + query.toString());
    if (!main.isConnected) return;
    if (!r.ok) {
      render(results, placeholder(r.error));
      return;
    }
    const left = r.data.counts.waiting;
    waiting.hidden = !left;
    waiting.textContent = left ? times(left, "upload is", "uploads are") + " still to be looked at." : "";
    render(results, r.data.items.length
      ? [
          table(["What", "Seen", "Severity", "How sure", "Evidence", "Heard by", "Sightings", "Last", "Status"], r.data.items.map(row), "Findings"),
          pager(r.data, (next) => {
            filters.set("page", String(next));
            go("data/findings", filters);
          }),
        ]
      : placeholder(filters.toString() ? "No findings match these filters." : left ? "Nothing so far." : "Nothing stands out in what is stored. That says only that none of the rules below applies."));
    if (left) timer = setTimeout(load, WAITING_REFRESH_MS);
  }

  await load();
  const about = await api("GET", "api/data/detection");
  if (!main.isConnected || !about.ok) return;
  render(looks, [
    about.data.decisions_readable ? null : h("p", { class: "notice warn", text: "What was decided about findings could not be read, so every finding is shown as new and nothing can be decided. The app log names the file." }),
    moduleCard(about.data),
  ]);
}
