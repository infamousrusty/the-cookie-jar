// Unified admin UI — wardrive data views (data/*).
//
// Dashboard, observations (with inspection and analyst annotation), saved
// searches, export, device profiles, uploads (with the original file
// and deletion) and the audit log.
// Everything comes from the receiver's index through api/data/*; the server
// checks every filter and projects every answer, and this module only ever
// sets what it receives as text. The security rules are those of ui.js.

"use strict";

import {
  api,
  button,
  collapsible,
  confirmButton,
  downloadFile,
  ERRORS,
  field,
  formatBytes,
  formatNumber,
  formatTime,
  GROUPS,
  h,
  label,
  menuOpen,
  pager,
  placeholder,
  render,
  reveal,
  roomy,
  select,
  sendFile,
  stat,
  storage,
  table,
  viewHeader,
} from "./ui.js";

const REVIEW_STATES = [
  ["new", "New"],
  ["reviewed", "Reviewed"],
  ["interesting", "Interesting"],
  ["ignored", "Ignored"],
];

// The filters each list view understands, as the server names them.
const OBSERVATION_FILTERS = [
  "query",
  "radio_type",
  "detection_category",
  "group",
  "upload_id",
  "min_rssi",
  "max_rssi",
  "has_gps",
  "review_status",
  "since",
  "until",
  "page",
];
const DEVICE_FILTERS = ["query", "technology", "group", "maker", "detection_category", "since", "until", "order", "page"];
// What a saved search keeps: the observation filters, less paging.
const SAVED_FILTERS = OBSERVATION_FILTERS.filter((name) => name !== "page");
// The map shows positioned observations only (mapview.js).
export const MAP_FILTERS = SAVED_FILTERS.filter((name) => name !== "has_gps");

/** Keep only the named, non-empty parameters. */
const PLAIN_DATE = /^\d{4}-\d\d-\d\d$/;

export function pick(params, names) {
  const out = new URLSearchParams();
  for (const name of names) {
    let value = params.get(name);
    if (value === null || value === "") continue;
    // A plain date, from an older saved search or typed into the address, is
    // the same day as one chosen in the form. One that no calendar has is left
    // for the receiver to refuse.
    if ((name === "since" || name === "until") && PLAIN_DATE.test(value)) {
      const edge = dayEdge(value, name === "until");
      if (dayOf(edge) === value) value = edge;
    }
    out.set(name, value);
  }
  return out;
}

export function route(id, params) {
  const query = params && params.toString();
  return "#/" + id + (query ? "?" + query : "");
}

export function go(id, params) {
  location.hash = route(id, params);
}

// A day in the filters is a day where the operator is, from midnight to
// midnight. The index keeps UTC, so a day is sent as the first and the last
// moment of it there.

function localDay(date) {
  const pad = (number, digits) => String(number).padStart(digits, "0");
  return pad(date.getFullYear(), 4) + "-" + pad(date.getMonth() + 1, 2) + "-" + pad(date.getDate(), 2);
}

/** The moment at which a day begins here, or its `last` one, in UTC. */
export function dayEdge(day, last = false) {
  if (!day) return "";
  const [year, month, date] = day.split("-").map(Number);
  // Not in the constructor, which takes the years before 100 for the 1900s.
  const moment = new Date(2000, 0, 1);
  moment.setFullYear(year, month - 1, last ? date + 1 : date);
  if (last) moment.setTime(moment.getTime() - 1);
  // The receiver's calendar ends with the year 9999, here and in UTC.
  if (moment.getUTCFullYear() > 9999) return "9999-12-31T23:59:59" + (last ? ".999999" : "");
  if (moment.getUTCFullYear() < 1) return "0001-01-01T00:00:00";
  return moment.toISOString().slice(0, 19) + (last ? ".999999" : "");
}

/** The day here on which a filter's moment falls. A plain date, as an address may have, is itself. */
export function dayOf(value) {
  if (!value || value.length === 10) return value || "";
  const zoned = /(z|[+-]\d\d:?\d\d)$/i.test(value.slice(10));
  const date = new Date(zoned ? value : value + "Z");
  return Number.isNaN(date.getTime()) ? "" : localDay(date);
}

/** Today and the `days` before it begin on this day. */
export function daysAgo(days, now = new Date()) {
  return localDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() - days));
}

function dayInput(value) {
  const input = h("input", { attrs: { type: "date", max: "9999-12-31" } });
  input.value = dayOf(value);
  return input;
}

export function message() {
  return h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
}

export function pill(value, cls) {
  return h("span", { class: "pill" + (cls ? " " + cls : ""), text: value });
}

function reviewPill(state) {
  const cls = state === "interesting" ? "warn" : state === "reviewed" ? "ok" : "";
  return pill(label(state), cls);
}

export function rssiText(value) {
  return typeof value === "number" ? Math.round(value) + " dBm" : "—";
}

function position(lat, lon) {
  return typeof lat === "number" && typeof lon === "number" ? lat.toFixed(5) + ", " + lon.toFixed(5) : "—";
}

function shortHash(value) {
  return typeof value === "string" && value.length > 16 ? value.slice(0, 16) + "…" : value || "—";
}

/** Options for a technology / category filter, from the dashboard counts. */
function labelOptions(counts, anyLabel, extra) {
  const options = [["", anyLabel], ...(extra || [])];
  for (const key of Object.keys(counts || {}).sort()) options.push([key, label(key)]);
  return options;
}

/** The filter for what something is taken for. */
function kindSelect(params) {
  return select([["", "Any kind"], ...Object.entries(GROUPS)], params.get("group") || "");
}

/** The counts used to fill filter lists. A failure leaves the lists short, not broken. */
export async function loadFacets() {
  const r = await api("GET", "api/data/stats");
  return r.ok ? r.data : { radio_types: {}, detection_categories: {}, groups: {} };
}

/** A card that explains why there is nothing to show. */
export function problemCard(error) {
  return h("div", { class: "card" }, [placeholder(error)]);
}

/** A definition list of the fields that have a value. */
export function details(rows) {
  const items = [];
  for (const [name, value] of rows) {
    // Empty values, and the empty lists some sources write as text, say nothing.
    if (value === null || value === undefined || value === "" || value === "[]" || value === "{}") continue;
    items.push(h("dt", { text: name }), h("dd", {}, [value instanceof Node ? value : String(value)]));
  }
  return h("dl", { class: "details" }, items);
}

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------

function countTable(title, counts, filterName, total, { name = label, unit = "Observations", to = "data/observations" } = {}) {
  const entries = Object.entries(counts || {}).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return h("div", { class: "card" }, [h("h2", { class: "card-title", text: title }), placeholder("Nothing indexed yet.")]);
  const rows = entries.map(([key, count]) => [
    h("a", { href: route(to, new URLSearchParams({ [filterName]: key })), text: name(key) }),
    formatNumber(count),
    h("meter", { attrs: { min: "0", max: String(Math.max(total, 1)), value: String(count), "aria-label": name(key) } }),
  ]);
  return h("div", { class: "card" }, [h("h2", { class: "card-title", text: title }), table(["", unit, "Share"], rows, title)]);
}

const REBUILD_REFRESH_MS = 2000;
// When the rebuild finished whose result somebody has hidden on this page.
let hiddenRebuild = "";

/** What came of an index that was made anew, in words. */
function rebuildResult(r) {
  if (r.state === "failed") return "The index could not be made anew on " + formatTime(r.finished_at) + ". " + ERRORS[r.error];
  const lost = [];
  if (r.failed) lost.push(formatNumber(r.failed) + " files could not be indexed and are in the quarantine.");
  if (r.unreadable) lost.push(formatNumber(r.unreadable) + " files could not be read. They stay in the archive, and each start of the app tries them again.");
  if (r.uploads_lost) lost.push(formatNumber(r.uploads_lost) + " uploads of the old index are not in the new one, because of their file: it is missing, or one of those above.");
  if (r.not_taken_over) lost.push(formatNumber(r.not_taken_over) + " notes or lines of the audit log could not be taken over.");
  if (r.observations_unread) lost.push(formatNumber(r.observations_unread) + " observations of the old index could not be read, so nobody can say whether they had a review state or a note.");
  if (r.parts_unread) lost.push("Parts of the old index could not be read at all, so nobody can say what else was in them.");
  return "The index was made anew on " + formatTime(r.finished_at) + ": " + formatNumber(r.uploads) + " uploads, with what was written on " + formatNumber(r.annotations)
    + " of their observations (review states, notes and map settings), and " + formatNumber(r.audit_rows) + " lines of the audit log. "
    + (lost.length ? lost.join(" ") : "Nothing was lost.");
}

/** What came of the last rebuild, for whoever was elsewhere when it finished, until it is hidden. */
function rebuildNews(rebuild) {
  if (!rebuild || !["done", "failed"].includes(rebuild.state) || rebuild.finished_at === hiddenRebuild) return null;
  const news = h("div", { class: "notice", attrs: { role: "status" } }, [
    h("p", { text: rebuildResult(rebuild) }),
    button("Hide", () => {
      hiddenRebuild = rebuild.finished_at;
      news.remove();
    }, "secondary"),
  ]);
  return news;
}

/**
 * Make the index anew from the archive, and say how far that is. `rebuild`: what the
 * receiver says of it now. `again` shows the whole page anew when it is over.
 */
function rebuildCard(again, rebuild) {
  const body = h("div", {}, []);
  const card = h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "Make the index anew" }),
    h("p", { class: "muted", text: "Reads every upload in the archive again, which can take many minutes. Uploads are refused meanwhile, and nothing can be looked at. Review states, notes and map settings are in the archive as well, and come back with their uploads. If the index was damaged before this version of the app first ran, they are taken from it as far as they can be read. The audit log is only in the old index: what cannot be read of it is lost, and so are uploads whose file is missing. The old index is kept in the quarantine for as long as other files there, with what it says of uploads that are deleted in that time." }),
    rebuild && rebuild.needed_bytes !== undefined
      ? h("p", { class: "muted", text: "Needs " + formatBytes(rebuild.needed_bytes) + " free on the disk, the reserve for Home Assistant included. " + formatBytes(rebuild.free_bytes) + " are free." })
      : null,
    body,
  ]);
  const start = confirmButton("Make the index anew", "Confirm: make it anew", async () => {
    const r = await api("POST", "api/data/rebuild", { confirm: "rebuild" });
    // Without an answer nobody knows whether it has begun.
    if (r.ok || !r.code || r.code === "index_being_rebuilt" || r.code === "receiver_unavailable") await look();
    else render(body, [placeholder(r.error), h("div", { class: "row" }, [start])]);
  });
  function show(state) {
    render(body, [
      placeholder("Making the index anew: " + formatNumber(state.done) + " of " + formatNumber(state.uploads) + " uploads."),
      h("progress", { attrs: { max: String(Math.max(state.uploads, 1)), value: String(state.done), "aria-label": "Uploads indexed" } }),
    ]);
  }
  /** Ask until it is over. One answer that does not come, as on a phone that sleeps, ends nothing. */
  async function look() {
    const r = await api("GET", "api/data/rebuild");
    if (!card.isConnected) return; // Left for another page.
    if (r.ok && r.data.state !== "running") {
      await again();
      return;
    }
    if (r.ok) show(r.data);
    else render(body, placeholder("Nobody can say now how far it is. " + r.error + " This is tried again."));
    later();
  }
  function later() {
    setTimeout(() => card.isConnected && look(), REBUILD_REFRESH_MS);
  }
  if (rebuild && rebuild.state === "running") {
    show(rebuild);
    later();
  } else render(body, h("div", { class: "row" }, [start]));
  return card;
}

function healthCard(again) {
  const body = h("div", {}, [placeholder("Checks the index without changing it.")]);
  const note = message();
  const check = button("Check index health", async () => {
    check.disabled = true;
    render(body, placeholder("Checking…"));
    const r = await api("GET", "api/data/health");
    check.disabled = false;
    if (!r.ok) {
      render(body, placeholder(r.error));
      return;
    }
    const integrity = r.data.integrity;
    render(body, [
      h("div", { class: "stat-grid" }, [
        stat("Integrity", integrity.ok ? "ok" : "problems found", integrity.ok ? "ok" : "warn"),
        stat("Schema", String(integrity.schema_version ?? "—")),
        stat("Foreign-key problems", String(integrity.foreign_key_violations ?? 0), integrity.foreign_key_violations ? "warn" : ""),
      ]),
      integrity.ok ? null : h("ul", { class: "mono" }, integrity.results.map((line) => h("li", { text: line }))),
      integrity.ok ? null : rebuildCard(again, (await api("GET", "api/data/rebuild")).data),
    ]);
  }, "secondary");
  const reindex = confirmButton("Re-index archive", "Confirm: re-read the archive", async () => {
    const r = await api("POST", "api/data/reindex");
    note.textContent = r.ok
      ? "Re-index finished: " + r.data.indexed + " indexed, " + r.data.quarantined + " set aside, " + r.data.deferred + " left for retry, " + r.data.missing + " missing."
      : r.error;
  }, "secondary");
  return h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "Index health" }),
    h("p", { class: "muted", text: "Re-indexing reads the upload archive and adds anything the index is missing. Uploads that cannot be read are set aside in quarantine, not deleted. After that, every file is compared with the digest that it arrived with, which can take minutes. Both are recorded in the audit log, with what they found." }),
    h("div", { class: "row" }, [check, reindex]),
    note,
    body,
  ]);
}

/** How many findings wait for somebody, and where they are. */
function openFindings(counts = {}) {
  const many = Object.values(counts).reduce((sum, count) => sum + count, 0);
  const cell = stat("Open findings", formatNumber(many), counts.high ? "warn" : "");
  if (many) cell.append(h("a", { class: "small", href: route("data/findings"), text: "Look at them" }));
  return cell;
}

async function dashboardView(main, params) {
  render(main, [...viewHeader("Dashboard", "What the receiver holds."), problemCard("Loading…")]);
  const [r, asked] = await Promise.all([api("GET", "api/data/stats"), api("GET", "api/data/rebuild")]);
  if (!main.isConnected) return;
  const again = () => dashboardView(main, params);
  const rebuild = asked.ok ? asked.data : null;
  if (!r.ok) {
    let card = null;
    if (r.code === "index_damaged") card = rebuildCard(again, rebuild);
    // The two answers are not of the same moment.
    if (r.code === "index_being_rebuilt") card = rebuildCard(again, { uploads: 0, done: 0, ...rebuild, state: "running" });
    render(main, [
      ...viewHeader("Dashboard", "What the receiver holds."),
      rebuildNews(rebuild),
      problemCard(r.error),
      card,
    ]);
    return;
  }
  const s = r.data;
  const latest = s.latest_upload;
  render(main, [
    ...viewHeader("Dashboard", "What the receiver holds."),
    rebuildNews(rebuild),
    h("div", { class: "card" }, [
      h("div", { class: "stat-grid" }, [
        openFindings(s.open_findings),
        stat("Uploads", formatNumber(s.uploads)),
        stat("Observations", formatNumber(s.observations)),
        stat("Devices", formatNumber(s.devices)),
        stat("On the map", formatNumber(s.mapped_observations)),
        stat("Storage used", storage(s)),
        stat("Integrity warnings", formatNumber(s.integrity_warnings), s.integrity_warnings ? "warn" : "ok"),
        stat("Kept for", s.retention_days + " days"),
        stat("Latest upload", latest ? formatTime(latest.received_at) : "none yet"),
      ]),
    ]),
    h("div", { class: "card-pair" }, [
      countTable("By kind", s.groups, "group", s.observations, { name: (group) => GROUPS[group] || label(group) }),
      countTable("By technology", s.radio_types, "radio_type", s.observations),
    ]),
    h("div", { class: "card-pair" }, [
      countTable("By detection", s.detection_categories, "detection_category", s.observations),
      countTable("Makers with most devices", s.makers, "maker", s.devices, { name: String, unit: "Devices", to: "data/devices" }),
    ]),
    h("p", { class: "notice", text: "Kinds and detections are search labels from the upload and the receiver's rules, not proof of what a device is. Inspect an observation's evidence and original fields before drawing a conclusion." }),
    healthCard(again),
  ]);
}

// ---------------------------------------------------------------------------
// Observations
// ---------------------------------------------------------------------------

export function observationForm(params, facets, routeId = "data/observations", withGps = true) {
  const query = h("input", { attrs: { type: "search", maxlength: "100", autocomplete: "off" } });
  query.value = params.get("query") || "";
  const tech = select(labelOptions(facets.radio_types, "Any technology"), params.get("radio_type") || "");
  const category = select(labelOptions(facets.detection_categories, "Any detection"), params.get("detection_category") || "");
  const kind = kindSelect(params);
  const review = select([["", "Any review state"], ...REVIEW_STATES], params.get("review_status") || "");
  const gps = h("input", { attrs: { type: "checkbox" } });
  gps.checked = params.get("has_gps") === "1";
  const minRssi = h("input", { attrs: { type: "number", min: "-200", max: "50", step: "1", inputmode: "numeric" } });
  minRssi.value = params.get("min_rssi") || "";
  const maxRssi = h("input", { attrs: { type: "number", min: "-200", max: "50", step: "1", inputmode: "numeric" } });
  maxRssi.value = params.get("max_rssi") || "";
  const since = dayInput(params.get("since"));
  const until = dayInput(params.get("until"));
  const upload = params.get("upload_id") || "";
  const ranges = [["Today", daysAgo(0)], ["Last 7 days", daysAgo(6)], ["Last 30 days", daysAgo(29)], ["Any time", ""]].map(([text, start]) => {
    const chip = button(text, () => {
      since.value = start;
      until.value = "";
      form.requestSubmit();
    }, "secondary chip");
    chip.setAttribute("aria-pressed", String(since.value === start && until.value === ""));
    return chip;
  });

  const form = h("form", { class: "filters" }, [
    field("Search", query),
    field("Technology", tech),
    field("Kind", kind),
    field("Detection", category),
    field("Review", review),
    field("Min RSSI (dBm)", minRssi),
    field("Max RSSI (dBm)", maxRssi),
    field("From", since),
    field("To", until),
    h("div", { class: "row chips", attrs: { role: "group", "aria-label": "Dates" } }, ranges),
    withGps
      ? h("div", { class: "field checkbox" }, [gps, h("label", { attrs: { for: (gps.id = "f-gps") }, text: "With a position only" })])
      : null,
    h("div", { class: "row" }, [
      h("button", { class: "btn", text: "Apply", attrs: { type: "submit" } }),
      button("Clear", () => go(routeId), "secondary"),
    ]),
    upload ? h("p", { class: "muted" }, ["Showing one upload: ", h("span", { class: "mono", text: upload })]) : null,
  ]);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const next = new URLSearchParams();
    const set = (name, value) => value !== "" && next.set(name, value);
    set("query", query.value.trim());
    set("radio_type", tech.value);
    set("group", kind.value);
    set("detection_category", category.value);
    set("review_status", review.value);
    set("min_rssi", minRssi.value);
    set("max_rssi", maxRssi.value);
    set("since", dayEdge(since.value));
    set("until", dayEdge(until.value, true));
    set("upload_id", upload);
    if (withGps && gps.checked) next.set("has_gps", "1");
    go(routeId, next);
  });
  return h("div", { class: "card" }, [form]);
}

function annotationForm(observation, onSaved) {
  const review = select(REVIEW_STATES, observation.review_status || "new");
  const note = h("textarea", { attrs: { rows: "3", maxlength: "2000" } });
  note.value = observation.note || "";
  const exclude = h("input", { attrs: { type: "checkbox", id: "f-exclude" } });
  exclude.checked = Boolean(observation.map_excluded);
  const status = message();
  const form = h("form", { class: "annotation" }, [
    h("h3", { class: "card-subtitle", text: "Review" }),
    field("Review state", review),
    field("Note", note),
    h("div", { class: "field checkbox" }, [exclude, h("label", { attrs: { for: "f-exclude" }, text: "Leave off the map" })]),
    h("div", { class: "row" }, [h("button", { class: "btn", text: "Save review", attrs: { type: "submit" } })]),
    status,
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const r = await api("PATCH", "api/data/observations/" + encodeURIComponent(observation.id), {
      note: note.value,
      review_status: review.value,
      map_excluded: exclude.checked,
      // Which one is meant: its number is another one in an index that was made anew.
      upload_id: observation.upload_id,
      source_row: observation.source_row,
    });
    status.textContent = r.ok ? "Saved. The change is in the audit log; the original upload is untouched." : r.error;
    if (r.ok) onSaved({ id: observation.id, leftOff: exclude.checked });
  });
  return form;
}

/**
 * One observation in full, with its review form. `onSaved` and `onClose` tell
 * the page around it. The panel takes the focus and gives it back when closed.
 */
export async function observationPanel(slot, id, onSaved, onClose = () => {}) {
  const opener = document.activeElement;
  const close = button("Close", () => {
    render(slot, []);
    onClose();
    if (opener && opener.isConnected) opener.focus();
    // The list it was opened from has been drawn again since: stay on the page.
    else if (document.activeElement === document.body) document.getElementById("view").focus({ preventScroll: true });
  }, "secondary");
  function show(title, content) {
    const panel = h("div", { class: "card inspect", attrs: { role: "region", "aria-label": title, tabindex: "-1" } }, [
      h("div", { class: "row spread" }, [h("h2", { class: "card-title", text: title }), close]),
      ...content,
    ]);
    render(slot, panel);
    // Unless the operator went on to something else meanwhile.
    const waiting = document.activeElement === opener || document.activeElement === document.body;
    if (waiting && !menuOpen()) panel.focus({ preventScroll: true });
    reveal(slot);
  }
  render(slot, h("div", { class: "card" }, [placeholder("Loading…")]));
  const r = await api("GET", "api/data/observations/" + encodeURIComponent(id));
  if (!r.ok) {
    show("Observation " + id, [placeholder(r.error)]);
    return;
  }
  const o = r.data;
  const raw = Object.entries(o.raw || {});
  show("Observation " + o.id, [
    details([
      ["Observed", formatTime(o.timestamp)],
      ["Technology", label(o.technology || o.radio_type)],
      ["Radio type", label(o.radio_type)],
      ["Detection", label(o.detection_category)],
      ["Name / SSID", o.ssid],
      ["Address", o.mac ? h("span", { class: "mono", text: o.mac }) : null],
      ["Address type", o.address_type],
      ["Vendor", o.vendor_name],
      ["Bluetooth company", o.bluetooth_company_name],
      ["Service UUIDs", o.service_uuid_names || o.service_uuids],
      ["Signal", rssiText(o.rssi)],
      ["Channel", o.channel],
      ["Frequency", o.frequency],
      ["Security", o.auth_mode],
      ["Position", position(o.latitude, o.longitude)],
      ["Accuracy (m)", o.accuracy],
      ["Altitude (m)", o.altitude],
      ["Signature code", o.signature_code],
      ["Signature profile", o.signature_profile],
      ["Flock serial", o.serial],
      ["Detection method", o.method],
      ["Capturing node", o.node_mac ? h("span", { class: "mono", text: o.node_mac }) : null],
      ["Cell", [o.network_generation, o.mcc && "MCC " + o.mcc, o.mnc && "MNC " + o.mnc, o.cell_id && "cell " + o.cell_id, o.pci && "PCI " + o.pci].filter(Boolean).join(" · ")],
      ["Classified by", o.classification_rule_id],
      ["Confidence", typeof o.classification_confidence === "number" ? Math.round(o.classification_confidence * 100) + "%" : null],
      ["Evidence", o.classification_evidence],
      ["Upload", h("a", { href: route("data/uploads", new URLSearchParams({ query: o.upload_id || "" })), class: "mono", text: o.upload_id || "—" })],
      ["Row in upload", o.source_row],
    ]),
    raw.length
      ? h("details", {}, [
          h("summary", { text: "Original row fields (" + raw.length + ")" }),
          details(raw.map(([k, v]) => [k, v === null ? "null" : String(v)])),
        ])
      : null,
    annotationForm(o, onSaved),
  ]);
}

async function observationsView(main, params) {
  const filters = pick(params, OBSERVATION_FILTERS);
  const page = Number(filters.get("page") || "1");
  const inspect = h("div");
  const results = h("div", { class: "card" }, [placeholder("Loading…")]);
  const facets = await loadFacets();
  render(main, [
    ...viewHeader("Observations", "Every indexed sighting, with its evidence and your review."),
    filterCard(savedFilters(filters), observationForm(filters, facets)),
    h("div", { class: "row" }, [mapLink(filters), exportLink(filters)]),
    foldable("saved", "Saved searches", await savedSearches("data/observations", filters)),
    inspect,
    results,
  ]);

  async function load() {
    const query = new URLSearchParams(filters);
    query.set("page", String(page));
    query.set("page_size", "50");
    const r = await api("GET", "api/data/observations?" + query.toString());
    if (!r.ok) {
      render(results, placeholder(r.error));
      return;
    }
    if (!r.data.items.length) {
      render(results, placeholder("No observations match these filters."));
      return;
    }
    const rows = r.data.items.map((o) => [
      formatTime(o.timestamp),
      pill(label(o.technology || o.radio_type)),
      pill(label(o.detection_category)),
      o.ssid || "(unnamed)",
      h("span", { class: "mono", text: o.mac || "—" }),
      rssiText(o.rssi),
      position(o.latitude, o.longitude),
      reviewPill(o.review_status),
      button("Inspect", () => observationPanel(inspect, o.id, load), "secondary"),
    ]);
    render(results, [
      table(["Observed", "Technology", "Detection", "Name / SSID", "Address", "Signal", "Position", "Review", ""], rows, "Observations", { lead: 3 }),
      pager(r.data, (next) => {
        filters.set("page", String(next));
        go("data/observations", filters);
      }),
    ]);
  }

  await load();
  const direct = params.get("id");
  if (direct && /^[1-9]\d{0,18}$/.test(direct)) await observationPanel(inspect, direct, load);
}

// ---------------------------------------------------------------------------
// Saved searches
// ---------------------------------------------------------------------------

const FILTER_NAMES = {
  query: "search",
  radio_type: "technology",
  // The same thing, as the device profiles call it.
  technology: "technology",
  group: "kind",
  maker: "maker",
  detection_category: "detection",
  upload_id: "upload",
  min_rssi: "min dBm",
  max_rssi: "max dBm",
  has_gps: "with a position",
  review_status: "review",
  since: "from",
  until: "to",
  order: "in order of",
};

// What the reader has folded away. It stays so while they turn the pages of a
// list, each of which is drawn anew.
const folded = new Set();

/** What stands before a list: open where there is room for both, and until the reader folds it away. */
function foldable(name, summary, content) {
  return collapsible(summary, content, roomy() && !folded.has(name), (open) => (open ? folded.delete(name) : folded.add(name)));
}

/** The filters of a list; the summary says which apply. */
function filterCard(filters, form) {
  return foldable("filters", "Filters: " + filterSummary(filters), form);
}

/** The applied filters a saved search keeps, as a plain object. */
function savedFilters(params) {
  return Object.fromEntries(pick(params, SAVED_FILTERS));
}

function sameFilters(a, b) {
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  for (const key of keys) if ((a[key] || "") !== (b[key] || "")) return false;
  return true;
}

export function filterSummary(filters) {
  const parts = [];
  for (const name of Object.keys(FILTER_NAMES)) {
    const value = filters[name];
    if (value === undefined || value === "") continue;
    if (name === "has_gps") parts.push(FILTER_NAMES[name]);
    else if (["radio_type", "technology", "detection_category", "review_status"].includes(name))
      parts.push(FILTER_NAMES[name] + ": " + label(value));
    else if (name === "group") parts.push(FILTER_NAMES[name] + ": " + (GROUPS[value] || value));
    else if (name === "upload_id") parts.push(FILTER_NAMES[name] + ": " + shortHash(value));
    else if (name === "since" || name === "until") parts.push(FILTER_NAMES[name] + ": " + (dayOf(value) || value));
    else if (name === "order") parts.push(FILTER_NAMES[name] + " " + (DEVICE_ORDERS[value] || value).toLowerCase());
    else parts.push(FILTER_NAMES[name] + ": " + value);
  }
  return parts.length ? parts.join(" · ") : "everything";
}

/**
 * Named filter sets kept by the receiver (at most 50), for the observations
 * view and the map. A saved search keeps filters, never results.
 */
export async function savedSearches(routeId, params) {
  const card = h("section", { class: "card", attrs: { "aria-labelledby": "saved-h" } });
  const current = savedFilters(params);

  async function draw(note) {
    const r = await api("GET", "api/data/searches");
    const heading = h("h2", { id: "saved-h", class: "card-title", text: "Saved searches" });
    if (!r.ok) {
      render(card, [heading, placeholder(r.error)]);
      return;
    }
    const msg = message();
    if (note) msg.textContent = note;
    const items = r.data.items.map((item) => ({ ...item, filters: savedFilters(new URLSearchParams(item.filters)) }));
    const rows = items.map((item) => {
      const active = sameFilters(item.filters, current);
      return [
        h("span", {}, [item.name, active ? " " : null, active ? pill("Shown", "ok") : null]),
        filterSummary(item.filters),
        h("div", { class: "row" }, [
          button("Apply", () => go(routeId, new URLSearchParams(item.filters)), "secondary"),
          active
            ? null
            : confirmButton("Replace with current filters", "Confirm replace", async () => {
                const u = await api("PUT", "api/data/searches/" + item.id, { name: item.name, filters: current });
                await draw(u.ok ? "Saved “" + item.name + "” with the filters shown now." : u.error);
              }),
          confirmButton("Delete", "Confirm delete", async () => {
            const d = await api("DELETE", "api/data/searches/" + item.id);
            await draw(d.ok ? "Deleted “" + item.name + "”." : d.error);
          }),
        ]),
      ];
    });
    const name = h("input", { attrs: { type: "text", maxlength: "64", autocomplete: "off", required: true } });
    const form = h("form", { class: "row" }, [
      field("Save the filters shown now as", name),
      h("button", { class: "btn", text: "Save", attrs: { type: "submit" } }),
    ]);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const c = await api("POST", "api/data/searches", { name: name.value, filters: current });
      await draw(c.ok ? "Saved “" + c.data.name + "”." : c.error);
    });
    render(card, [
      heading,
      items.length
        ? table(["Name", "Filters", ""], rows, "Saved searches")
        : placeholder("None yet. Apply some filters, then save them here under a name."),
      items.length < r.data.limit ? form : h("p", { class: "muted", text: "The limit of " + r.data.limit + " is reached. Delete one to save another." }),
      msg,
    ]);
  }

  await draw();
  return card;
}

// ---------------------------------------------------------------------------
// Device profiles
// ---------------------------------------------------------------------------

const DEVICE_ORDERS = {
  last: "Last seen",
  first: "First seen, newest first",
  name: "Name",
  address: "Address and prefix",
  maker: "Maker",
  product: "Brand and model",
  kind: "Detection",
  technology: "Technology",
  often: "Seen most often",
  signal: "Strongest signal",
};

/** Whose device it is. A maker leads to all of its devices. */
function makerCell(name) {
  return name ? h("a", { href: route("data/devices", new URLSearchParams({ maker: name })), text: name }) : "Unknown";
}

function productText(d) {
  return [d.brand, d.model].filter(Boolean).join(" ");
}

function deviceForm(params, facets) {
  const query = h("input", { attrs: { type: "search", maxlength: "100", autocomplete: "off" } });
  query.value = params.get("query") || "";
  const tech = select(labelOptions(facets.radio_types, "Any technology"), params.get("technology") || "");
  const category = select(
    labelOptions(facets.detection_categories, "Any detection", [["FLOCK_FAMILY", "Flock (with signatures)"]]),
    params.get("detection_category") || "",
  );
  const kind = kindSelect(params);
  const since = dayInput(params.get("since"));
  const until = dayInput(params.get("until"));
  const makers = Object.entries(facets.makers || {}).map(([name, count]) => [name, name + " (" + formatNumber(count) + ")"]);
  const chosen = params.get("maker") || "";
  if (chosen && !makers.some(([name]) => name === chosen)) makers.unshift([chosen, chosen]);
  const maker = select([["", "Any maker"], ...makers], chosen);
  const order = select(Object.entries(DEVICE_ORDERS), params.get("order") || "last");
  const form = h("form", { class: "filters" }, [
    field("Address, maker, name or model", query),
    field("Technology", tech),
    field("Kind", kind),
    field("Maker", maker),
    field("Detection", category),
    field("From", since),
    field("To", until),
    field("In order of", order),
    h("div", { class: "row" }, [
      h("button", { class: "btn", text: "Apply", attrs: { type: "submit" } }),
      button("Clear", () => go("data/devices"), "secondary"),
    ]),
  ]);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const next = new URLSearchParams();
    const set = (name, value) => value !== "" && next.set(name, value);
    set("query", query.value.trim());
    set("technology", tech.value);
    set("group", kind.value);
    set("maker", maker.value);
    set("detection_category", category.value);
    set("since", dayEdge(since.value));
    set("until", dayEdge(until.value, true));
    if (order.value !== "last") set("order", order.value);
    go("data/devices", next);
  });
  return h("div", { class: "card" }, [form]);
}

const LEVELS = {
  weak: "A guess",
  moderate: "Likely",
  strong: "Says so itself, or a known signature",
  confirmed: "Confirmed",
};

/** What a device is taken for, by the best reason there is. */
function kindOf(d) {
  return (GROUPS[d.group] || "Unknown") + ": " + label(d.detection_category || "UNCLASSIFIED");
}

/** How long devices are known, for the head of the list. */
function knownFor(s) {
  if (!s.retention_days) return "";
  if (!s.remember_devices_days)
    return " A device is forgotten with the last upload that heard it (after " + formatNumber(s.retention_days) + " days). To have them remembered for longer, set receiver_remember_devices_days on the app's Configuration tab.";
  return " A device is remembered for " + formatNumber(s.remember_devices_days) + " days after it was last heard, without where. Addresses that a device makes up anew all the time go with their uploads.";
}

function trendText(value) {
  if (typeof value !== "number") return "—";
  return (value > 0 ? "+" : "") + value.toFixed(1) + " dB";
}

async function deviceProfile(main, technology, address) {
  const back = h("a", { class: "text-link", href: route("data/devices"), text: "← All device profiles" });
  render(main, [...viewHeader("Device profile", technology + " · " + address), back, problemCard("Loading…")]);
  const r = await api("GET", "api/data/devices/profile?" + new URLSearchParams({ technology, address }).toString());
  if (!r.ok) {
    render(main, [...viewHeader("Device profile", technology + " · " + address), back, problemCard(r.error)]);
    return;
  }
  const s = r.data.summary;
  render(main, [
    ...viewHeader("Device profile", label(s.technology) + " · " + (s.mac || address)),
    back,
    h("div", { class: "card" }, [
      h("div", { class: "stat-grid" }, [
        stat("Taken for", kindOf(s)),
        stat("How sure", LEVELS[s.level] || "—"),
        stat("Name", s.name || "—"),
        stat("Maker", s.vendor_name || "Unknown"),
        productText(s) ? stat("Brand and model", productText(s)) : null,
        stat("Observations", formatNumber(s.observations)),
        stat("Uploads", formatNumber(s.sessions)),
        stat("First seen", formatTime(s.first_seen)),
        stat("Last seen", formatTime(s.last_seen)),
        stat("Average signal", typeof s.average_rssi === "number" ? s.average_rssi.toFixed(1) + " dBm" : "—"),
        stat("Signal range", rssiText(s.min_rssi) + " to " + rssiText(s.max_rssi)),
        stat("First to last", trendText(s.rssi_trend)),
      ]),
    ]),
    h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "Heard by" }),
      table(
        ["Source", "Observations", "First seen", "Last seen"],
        r.data.sources.map((one) => [
          one.name || "Uploads that are deleted, or without a name",
          formatNumber(one.observations),
          formatTime(one.first_seen),
          formatTime(one.last_seen),
        ]),
        "Heard by",
      ),
    ]),
    h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "Sightings (latest 250)" }),
      table(
        ["Observed", "Detection", "Name / SSID", "Signal", "Position", "Review", ""],
        r.data.history.map((o) => [
          formatTime(o.timestamp),
          pill(label(o.detection_category)),
          o.ssid || "—",
          rssiText(o.rssi),
          position(o.latitude, o.longitude),
          reviewPill(o.review_status),
          h("a", { href: route("data/observations", new URLSearchParams({ id: String(o.id) })), text: "Inspect" }),
        ]),
        "Sightings",
      ),
    ]),
  ]);
}

async function devicesView(main, params) {
  const technology = params.get("profile_technology");
  const address = params.get("profile_address");
  if (technology && address) {
    await deviceProfile(main, technology, address);
    return;
  }
  const filters = pick(params, DEVICE_FILTERS);
  const page = Number(filters.get("page") || "1");
  const results = h("div", { class: "card" }, [placeholder("Loading…")]);
  const facets = await loadFacets();
  render(main, [
    ...viewHeader("Device profiles", "Each address seen, with when, how often and how strongly. Records without an address are not grouped here." + knownFor(facets)),
    filterCard(Object.fromEntries(filters), deviceForm(filters, facets)),
    results,
  ]);
  const query = new URLSearchParams(filters);
  query.set("page", String(page));
  query.set("page_size", "50");
  const r = await api("GET", "api/data/devices?" + query.toString());
  if (!r.ok) {
    render(results, placeholder(r.error));
    return;
  }
  if (!r.data.items.length) {
    render(results, placeholder("No device profiles match these filters."));
    return;
  }
  render(results, [
    table(
      ["Technology", "Taken for", "Address", "Name", "Maker", "Brand and model", "Observations", "First seen", "Last seen", "Average signal", "Uploads", ""],
      r.data.items.map((d) => [
        pill(label(d.technology)),
        kindOf(d),
        h("span", { class: "mono", text: d.mac || "—" }),
        d.name || "—",
        makerCell(d.vendor_name),
        productText(d) || "—",
        formatNumber(d.observations),
        formatTime(d.first_seen),
        formatTime(d.last_seen),
        typeof d.average_rssi === "number" ? d.average_rssi.toFixed(1) + " dBm" : "—",
        formatNumber(d.sessions),
        h("a", {
          href: route("data/devices", new URLSearchParams({ profile_technology: d.technology || "", profile_address: d.mac || "" })),
          text: "Open profile",
        }),
      ]),
      "Device profiles",
      { lead: 2 },
    ),
    pager(r.data, (next) => {
      filters.set("page", String(next));
      go("data/devices", filters);
    }),
  ]);
}

// ---------------------------------------------------------------------------
// Uploads
// ---------------------------------------------------------------------------

async function uploadPanel(slot, upload, reload) {
  render(slot, h("div", { class: "card" }, [placeholder("Loading…")]));
  const r = await api("GET", "api/data/uploads/" + encodeURIComponent(upload.upload_id));
  if (!r.ok) {
    render(slot, problemCard(r.error));
    return;
  }
  const u = r.data;
  const status = message();
  const metadata = Object.entries(u.source_metadata || {});
  const download = button("Download original", async () => {
    download.disabled = true;
    status.textContent = "Downloading…";
    const d = await downloadFile("api/data/uploads/" + encodeURIComponent(u.upload_id) + "/original", "wardrive-upload-" + u.upload_id);
    download.disabled = false;
    status.textContent = d.ok
      ? "Saved as " + d.name + ". The download is recorded in the audit log. SHA-256 " + d.sha256 + "."
      : d.error;
  }, "secondary");
  const remove = confirmButton("Delete upload", "Confirm: delete for good", async () => {
    const d = await api("DELETE", "api/data/uploads/" + encodeURIComponent(u.upload_id), { confirm: u.upload_id });
    if (!d.ok) {
      status.textContent = d.error;
      return;
    }
    render(slot, h("div", { class: "card" }, [placeholder("Upload " + u.upload_id + " and its observations were deleted. The deletion is in the audit log.")]));
    reload();
  }, "danger");
  render(slot, h("div", { class: "card inspect", attrs: { role: "region", "aria-label": "Upload " + u.upload_id } }, [
    h("div", { class: "row spread" }, [
      h("h2", { class: "card-title", text: "Upload" }),
      button("Close", () => render(slot, []), "secondary"),
    ]),
    details([
      ["Upload id", h("span", { class: "mono", text: u.upload_id })],
      ["Received", formatTime(u.received_at)],
      ["Node", u.source_name],
      ["Node id", u.source_id ? h("span", { class: "mono", text: u.source_id }) : null],
      ["Format", u.format],
      ["Content type", u.content_type],
      ["Records", formatNumber(u.record_count)],
      ["Size", formatBytes(u.payload_bytes)],
      ["SHA-256", h("span", { class: "mono", text: u.sha256 || "—" })],
      ["Integrity", u.integrity_status],
      ["Indexed", formatTime(u.indexed_at)],
    ]),
    metadata.length
      ? h("details", {}, [
          h("summary", { text: "What the node said about this upload (" + metadata.length + ")" }),
          details(metadata.map(([k, v]) => [k, v === null ? "null" : String(v)])),
        ])
      : null,
    h("p", { class: "muted", text: "The original file is the exact bytes the node sent. It holds device addresses, network names and positions: handle it as personal data. Deleting removes the original and every observation from it, and cannot be undone." }),
    h("div", { class: "row" }, [
      h("a", { class: "btn secondary", href: route("data/observations", new URLSearchParams({ upload_id: u.upload_id })), text: "Its observations" }),
      mapLink(new URLSearchParams({ upload_id: u.upload_id })),
      download,
      remove,
    ]),
    status,
  ]));
  reveal(slot);
}

/** For whatever only writes a file, or cannot be told to trust the receiver's certificate. */
function addFileCard(added) {
  const file = h("input", { id: "add-file", attrs: { type: "file", accept: ".csv,.txt,.log,.json,.jsonl,.geojson,text/plain,text/csv,application/json" } });
  const said = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const send = h("button", { class: "btn", text: "Add", attrs: { type: "submit" } });
  const form = h("form", { class: "filters" }, [field("File from this device", file), h("div", { class: "row" }, [send])]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!file.files.length) {
      said.textContent = "Choose a file.";
      return;
    }
    send.disabled = true;
    said.textContent = "Reading it…";
    const r = await sendFile("api/data/uploads", file.files[0]);
    send.disabled = false;
    if (!r.ok) {
      said.textContent = r.error;
      return;
    }
    said.textContent = r.data.status === "duplicate"
      ? "This file is here already. Nothing was added."
      : "Added, with " + formatNumber(r.data.records) + (r.data.records === 1 ? " observation." : " observations.");
    form.reset();
    added();
  });
  return h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "Add a file" }),
    h("p", { class: "muted", text: "A drive that something else has saved: WiGLE's CSV, a recording of a Biscuit, or JSON. This way needs no port, no token and no certificate." }),
    form,
    said,
  ]);
}

async function uploadsView(main, params) {
  const filters = pick(params, ["query", "page"]);
  const page = Number(filters.get("page") || "1");
  const search = h("input", { attrs: { type: "search", maxlength: "100", autocomplete: "off" } });
  search.value = filters.get("query") || "";
  const form = h("form", { class: "filters" }, [
    field("Node, format, id or hash", search),
    h("div", { class: "row" }, [h("button", { class: "btn", text: "Search", attrs: { type: "submit" } })]),
  ]);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const next = new URLSearchParams();
    if (search.value.trim()) next.set("query", search.value.trim());
    go("data/uploads", next);
  });
  const inspect = h("div");
  const results = h("div", { class: "card" }, [placeholder("Loading…")]);
  render(main, [
    ...viewHeader("Uploads", "Every capture a node has sent or you have added, kept exactly as it arrived."),
    addFileCard(() => load()),
    h("div", { class: "card" }, [form]),
    inspect,
    results,
  ]);

  async function load() {
    const query = new URLSearchParams(filters);
    query.set("page", String(page));
    query.set("page_size", "25");
    const r = await api("GET", "api/data/uploads?" + query.toString());
    if (!r.ok) {
      render(results, placeholder(r.error));
      return;
    }
    if (!r.data.items.length) {
      render(results, placeholder(filters.get("query") ? "No uploads match this search." : "No uploads yet."));
      return;
    }
    render(results, [
      table(
        ["Received", "Node", "Format", "Records", "Size", "SHA-256", "Integrity", ""],
        r.data.items.map((u) => [
          formatTime(u.received_at),
          u.source_name || "—",
          pill(u.format || "—"),
          formatNumber(u.record_count),
          formatBytes(u.payload_bytes),
          h("span", { class: "mono", attrs: { title: u.sha256 || "" }, text: shortHash(u.sha256) }),
          pill(u.integrity_status || "unknown", u.integrity_status === "verified" ? "ok" : "warn"),
          button("Details", () => uploadPanel(inspect, u, load), "secondary"),
        ]),
        "Uploads",
      ),
      pager(r.data, (next) => {
        filters.set("page", String(next));
        go("data/uploads", filters);
      }),
    ]);
    if (r.data.items.length === 1 && filters.get("query") === r.data.items[0].upload_id) {
      await uploadPanel(inspect, r.data.items[0], load);
    }
  }

  await load();
}

// ---------------------------------------------------------------------------
// Audit log
// ---------------------------------------------------------------------------

function detailText(detailsObject) {
  return Object.entries(detailsObject || {})
    .map(([k, v]) => k + "=" + (v === null ? "null" : String(v)))
    .join(" · ");
}

async function auditView(main, params) {
  const page = Number(params.get("page") || "1");
  const results = h("div", { class: "card" }, [placeholder("Loading…")]);
  render(main, [
    ...viewHeader("Audit log", "Every change to nodes, reviews and uploads, every download and every re-index, newest first. Actor ids are Home Assistant user ids."),
    results,
  ]);
  const r = await api("GET", "api/data/audit?" + new URLSearchParams({ page: String(page), page_size: "50" }).toString());
  if (!r.ok) {
    render(results, placeholder(r.error));
    return;
  }
  if (!r.data.items.length) {
    render(results, placeholder("Nothing has been recorded yet."));
    return;
  }
  render(results, [
    table(
      ["Time", "Action", "Target", "Details"],
      r.data.items.map((a) => [
        formatTime(a.created_at),
        label(a.action),
        [a.target_type, a.target_id].some(Boolean)
          ? h("span", {}, [(a.target_type || "") + " ", h("span", { class: "mono long", text: a.target_id || "" })])
          : "—",
        h("span", { class: "mono long small", text: detailText(a.details) }),
      ]),
      "Audit log",
    ),
    pager(r.data, (next) => go("data/audit", new URLSearchParams({ page: String(next) }))),
  ]);
}

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

// What a share-safe export may keep of a position, as the operator reads it.
const DECIMALS = [
  ["2", "2 decimal places (about 1 km)"],
  ["1", "1 decimal place (about 11 km)"],
  ["0", "Whole degrees (about 110 km)"],
];
const MAX_EXPORT_ROWS = 10000;
// The formats, and what each of them holds.
const FORMATS = [
  ["csv", "CSV (spreadsheets)", "Every column. An apostrophe stands before whatever a spreadsheet would run as a formula."],
  ["json", "JSON", "Every field that has something in it, one observation on each line."],
  ["geojson", "GeoJSON (map programs)", "Every field. Only observations with a position."],
  ["kml", "KML (Google Earth)", "The name, the time, the kind, the maker and the signal. Only observations with a position."],
  [
    "wigle",
    "WiGLE CSV 1.6",
    "For programs that read WiGLE's format. Only networks, Bluetooth devices and mobile cells with an address, a time and a position. " +
      "Left out is what the map here leaves out (a name that asks not to be mapped, and what is marked \"Leave off the map\"), " +
      "and any name that a spreadsheet would run as a formula. It has no share-safe form. " +
      "The Cookie Jar sends nothing to WiGLE: whoever uploads the file there publishes where other people's devices are.",
  ],
];
const EVIDENCE_ONLY = "wigle";
const LEFT_OUT = "The others are left out by this format or profile, or are older than what one file holds. ";

export function withPosition(filters) {
  const next = new URLSearchParams(filters);
  next.set("has_gps", "1");
  return next;
}

/** A link from a list or the map to the export of what it shows. */
export function exportLink(filters) {
  return h("a", { class: "btn secondary", text: "Export these…", href: route("data/export", pick(filters, SAVED_FILTERS)) });
}

/** A link from a list to the map of the same observations. */
function mapLink(filters) {
  return h("a", { class: "btn secondary", text: "Show on the map", href: route("data/map", pick(filters, MAP_FILTERS)) });
}

function radio(name, value, text, hint, checked) {
  const input = h("input", { attrs: { type: "radio", name, value } });
  input.checked = Boolean(checked);
  input.id = "f-" + name + "-" + value;
  const row = h("div", { class: "field checkbox" }, [
    input,
    h("label", { attrs: { for: input.id } }, [h("strong", { text }), h("span", { class: "muted block", text: hint })]),
  ]);
  return [row, input];
}

async function exportView(main, params) {
  const filters = pick(params, SAVED_FILTERS);
  const facets = await loadFacets();
  const count = new URLSearchParams(filters);
  count.set("page_size", "1");
  const matched = await api("GET", "api/data/observations?" + count.toString());
  const total = matched.ok ? matched.data.total : null;

  const format = select(FORMATS.map(([value, label]) => [value, label]), "csv");
  const about = h("p", { class: "muted" });
  const decimals = select(DECIMALS, "2");
  const [shareSafeRow, shareSafe] = radio(
    "profile",
    "share_safe",
    "Share-safe",
    "Device addresses, names, mobile cell identities, what devices say of themselves and what your own classification rules say replaced with REDACTED, altitude and what people wrote or set removed, " +
      "positions rounded, times rounded to the hour, and networks whose name asks not to be mapped (_nomap, _optout) left out. " +
      "This reduces but does not remove the risk of identifying someone: a track of rounded positions can still point to a home. Treat the file as personal data.",
    true,
  );
  const [evidenceRow, evidence] = radio(
    "profile",
    "evidence",
    "Evidence",
    "The data as captured: full addresses, network names, notes and exact positions. For an investigation or a lawful request only. " +
      "Recorded in the audit log as an evidence export, with your account and the file's SHA-256.",
    false,
  );
  const ack = h("input", { attrs: { type: "checkbox" } });
  ack.id = "f-evidence-ack";
  const ackField = h("div", { class: "field checkbox" }, [
    ack,
    h("label", { attrs: { for: ack.id }, text: "I need the data as captured and will keep the file as securely as the receiver does." }),
  ]);
  const decimalsField = field("Positions keep", decimals);
  const msg = message();
  const go_ = h("button", { class: "btn", text: "Export", attrs: { type: "submit" } });
  const form = h("form", { class: "stack" }, [
    field("Format", format),
    about,
    h("fieldset", { class: "choices" }, [h("legend", { text: "Privacy" }), shareSafeRow, evidenceRow]),
    decimalsField,
    ackField,
    h("div", { class: "row" }, [go_]),
    msg,
  ]);

  function sync() {
    about.textContent = FORMATS.find(([value]) => value === format.value)[2];
    const needsEvidence = format.value === EVIDENCE_ONLY;
    if (needsEvidence !== shareSafe.disabled) {
      // Back to the safe one as soon as there is a choice again.
      shareSafe.disabled = needsEvidence;
      (needsEvidence ? evidence : shareSafe).checked = true;
      ack.checked = false;
    }
    decimalsField.hidden = evidence.checked;
    ackField.hidden = !evidence.checked;
    go_.textContent = evidence.checked ? "Export evidence" : "Export";
    go_.disabled = evidence.checked && !ack.checked;
  }
  form.addEventListener("change", sync);
  sync();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const profile = evidence.checked ? "evidence" : "share_safe";
    const body = { format: format.value, profile, filters: Object.fromEntries(filters) };
    if (profile === "evidence") {
      if (!ack.checked) return;
      body.confirm = "evidence";
    } else {
      body.coordinate_decimals = Number(decimals.value);
    }
    go_.disabled = true;
    msg.textContent = "Exporting…";
    const r = await downloadFile("api/data/export", "cookie-jar-export", body);
    sync();
    if (!r.ok) {
      msg.textContent = r.error;
      return;
    }
    // Of all that match, and not only of those that this format and profile are for.
    const all = total === null ? r.matched : total;
    const of = r.rows !== null && all > r.rows ? " of the " + formatNumber(all) + " that match. " + LEFT_OUT : ". ";
    msg.textContent = "Saved " + r.name + ": " + formatNumber(r.rows) + " rows" + of + "SHA-256 " + r.sha256 + ", recorded in the audit log.";
  });

  render(main, [
    ...viewHeader("Export", "The observations that match these filters, as a file, under a privacy profile."),
    observationForm(filters, facets, "data/export", true),
    h("section", { class: "card" }, [
      h("h2", { class: "card-title", text: "What will be exported" }),
      h("p", {}, [
        "Filters: " + filterSummary(Object.fromEntries(filters)) + ". ",
        total === null
          ? matched.error
          : formatNumber(total) + " observations match" + (total > MAX_EXPORT_ROWS ? "; one export holds the newest " + formatNumber(MAX_EXPORT_ROWS) + ", so narrow the filters for the rest." : "."),
      ]),
      form,
    ]),
  ]);
}

export const DATA_VIEWS = {
  dashboard: dashboardView,
  observations: observationsView,
  export: exportView,
  devices: devicesView,
  uploads: uploadsView,
  audit: auditView,
};
