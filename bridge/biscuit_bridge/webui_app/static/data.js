// Unified admin UI — wardrive data views (data/*).
//
// Dashboard, observations (with inspection and analyst annotation), the map,
// saved searches, export, device profiles, uploads (with the original file
// and deletion) and the audit log.
// Everything comes from the receiver's index through api/data/*; the server
// checks every filter and projects every answer, and this module only ever
// sets what it receives as text. The security rules are those of ui.js.

"use strict";

import {
  api,
  button,
  confirmButton,
  downloadFile,
  field,
  formatBytes,
  formatNumber,
  formatTime,
  h,
  label,
  pager,
  placeholder,
  render,
  select,
  stat,
  table,
  viewHeader,
} from "./ui.js";
import { PointMap, RADIO_COLOURS, colourFor } from "./map.js";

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
  "upload_id",
  "min_rssi",
  "max_rssi",
  "has_gps",
  "review_status",
  "since",
  "until",
  "page",
];
const DEVICE_FILTERS = ["query", "technology", "detection_category", "since", "until", "page"];
// What a saved search keeps: the observation filters, less paging.
const SAVED_FILTERS = OBSERVATION_FILTERS.filter((name) => name !== "page");
// The map shows positioned observations only, all on one canvas.
const MAP_FILTERS = SAVED_FILTERS.filter((name) => name !== "has_gps");

/** Keep only the named, non-empty parameters. */
function pick(params, names) {
  const out = new URLSearchParams();
  for (const name of names) {
    const value = params.get(name);
    if (value !== null && value !== "") out.set(name, value);
  }
  return out;
}

function route(id, params) {
  const query = params && params.toString();
  return "#/" + id + (query ? "?" + query : "");
}

function go(id, params) {
  location.hash = route(id, params);
}

function message() {
  return h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
}

function pill(value, cls) {
  return h("span", { class: "pill" + (cls ? " " + cls : ""), text: value });
}

function reviewPill(state) {
  const cls = state === "interesting" ? "warn" : state === "reviewed" ? "ok" : "";
  return pill(label(state), cls);
}

function rssiText(value) {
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

/** The counts used to fill filter lists. A failure leaves the lists short, not broken. */
async function loadFacets() {
  const r = await api("GET", "api/data/stats");
  return r.ok ? r.data : { radio_types: {}, detection_categories: {} };
}

/** A card that explains why there is nothing to show. */
function problemCard(error) {
  return h("div", { class: "card" }, [placeholder(error)]);
}

/** A definition list of the fields that have a value. */
function details(rows) {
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

function countTable(title, counts, filterName, total) {
  const entries = Object.entries(counts || {}).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return h("div", { class: "card" }, [h("h2", { class: "card-title", text: title }), placeholder("Nothing indexed yet.")]);
  const rows = entries.map(([key, count]) => [
    h("a", { href: route("data/observations", new URLSearchParams({ [filterName]: key })), text: label(key) }),
    formatNumber(count),
    h("meter", { attrs: { min: "0", max: String(Math.max(total, 1)), value: String(count), "aria-label": label(key) } }),
  ]);
  return h("div", { class: "card" }, [h("h2", { class: "card-title", text: title }), table(["", "Observations", "Share"], rows, title)]);
}

function healthCard() {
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
    const migrations = r.data.migrations || [];
    render(body, [
      h("div", { class: "stat-grid" }, [
        stat("Integrity", integrity.ok ? "ok" : "problems found", integrity.ok ? "ok" : "warn"),
        stat("Schema", String(integrity.schema_version ?? "—")),
        stat("Foreign-key problems", String(integrity.foreign_key_violations ?? 0), integrity.foreign_key_violations ? "warn" : ""),
      ]),
      integrity.ok ? null : h("ul", { class: "mono" }, integrity.results.map((line) => h("li", { text: line }))),
      migrations.length
        ? table(
            ["Migration", "State", "Rows", "Updated"],
            migrations.map((m) => [h("span", { class: "mono", text: m.migration_key || "—" }), m.state || "—", formatNumber(m.rows_processed), formatTime(m.updated_at)]),
            "Migrations",
          )
        : placeholder("No migrations are recorded."),
    ]);
  }, "secondary");
  const reindex = confirmButton("Re-index archive", "Confirm: re-read the archive", async () => {
    const r = await api("POST", "api/data/reindex");
    reindex.disabled = false;
    note.textContent = r.ok
      ? "Re-index finished: " + r.data.indexed + " indexed, " + r.data.quarantined + " set aside, " + r.data.deferred + " left for retry, " + r.data.missing + " missing."
      : r.error;
  }, "secondary");
  return h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "Index health" }),
    h("p", { class: "muted", text: "Re-indexing reads the upload archive and adds anything the index is missing. Uploads that cannot be read are set aside in quarantine, not deleted. It is recorded in the audit log." }),
    h("div", { class: "row" }, [check, reindex]),
    note,
    body,
  ]);
}

async function dashboardView(main) {
  render(main, [...viewHeader("Dashboard", "What the receiver holds."), problemCard("Loading…")]);
  const r = await api("GET", "api/data/stats");
  if (!r.ok) {
    render(main, [...viewHeader("Dashboard", "What the receiver holds."), problemCard(r.error)]);
    return;
  }
  const s = r.data;
  const latest = s.latest_upload;
  render(main, [
    ...viewHeader("Dashboard", "What the receiver holds."),
    h("div", { class: "card" }, [
      h("div", { class: "stat-grid" }, [
        stat("Uploads", formatNumber(s.uploads)),
        stat("Observations", formatNumber(s.observations)),
        stat("With a position", formatNumber(s.mapped_observations)),
        stat("Archive", formatBytes(s.archive_bytes) + " of " + formatBytes(s.max_archive_bytes)),
        stat("Integrity warnings", formatNumber(s.integrity_warnings), s.integrity_warnings ? "warn" : "ok"),
        stat("Kept for", s.retention_days + " days"),
        stat("Latest upload", latest ? formatTime(latest.received_at) : "none yet"),
      ]),
    ]),
    h("div", { class: "card-pair" }, [
      countTable("By technology", s.radio_types, "radio_type", s.observations),
      countTable("By detection", s.detection_categories, "detection_category", s.observations),
    ]),
    h("p", { class: "notice", text: "Detection categories are search labels from the upload and the receiver's rules, not proof of what a device is. Inspect an observation's evidence and original fields before drawing a conclusion." }),
    healthCard(),
  ]);
}

// ---------------------------------------------------------------------------
// Observations
// ---------------------------------------------------------------------------

function observationForm(params, facets, routeId = "data/observations", withGps = true) {
  const query = h("input", { attrs: { type: "search", maxlength: "100", autocomplete: "off" } });
  query.value = params.get("query") || "";
  const tech = select(labelOptions(facets.radio_types, "Any technology"), params.get("radio_type") || "");
  const category = select(labelOptions(facets.detection_categories, "Any detection"), params.get("detection_category") || "");
  const review = select([["", "Any review state"], ...REVIEW_STATES], params.get("review_status") || "");
  const gps = h("input", { attrs: { type: "checkbox" } });
  gps.checked = params.get("has_gps") === "1";
  const minRssi = h("input", { attrs: { type: "number", min: "-200", max: "50", step: "1", inputmode: "numeric" } });
  minRssi.value = params.get("min_rssi") || "";
  const maxRssi = h("input", { attrs: { type: "number", min: "-200", max: "50", step: "1", inputmode: "numeric" } });
  maxRssi.value = params.get("max_rssi") || "";
  const since = h("input", { attrs: { type: "date" } });
  since.value = params.get("since") || "";
  const until = h("input", { attrs: { type: "date" } });
  until.value = params.get("until") || "";
  const upload = params.get("upload_id") || "";

  const form = h("form", { class: "filters" }, [
    field("Search", query),
    field("Technology", tech),
    field("Detection", category),
    field("Review", review),
    field("Min RSSI (dBm)", minRssi),
    field("Max RSSI (dBm)", maxRssi),
    field("From", since),
    field("To", until),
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
    set("detection_category", category.value);
    set("review_status", review.value);
    set("min_rssi", minRssi.value);
    set("max_rssi", maxRssi.value);
    set("since", since.value);
    set("until", until.value);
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
    });
    status.textContent = r.ok ? "Saved. The change is in the audit log; the original upload is untouched." : r.error;
    if (r.ok) onSaved();
  });
  return form;
}

async function observationPanel(slot, id, onSaved) {
  render(slot, h("div", { class: "card" }, [placeholder("Loading…")]));
  const r = await api("GET", "api/data/observations/" + encodeURIComponent(id));
  if (!r.ok) {
    render(slot, problemCard(r.error));
    return;
  }
  const o = r.data;
  const raw = Object.entries(o.raw || {});
  const close = button("Close", () => render(slot, []), "secondary");
  render(slot, h("div", { class: "card inspect", attrs: { role: "region", "aria-label": "Observation " + o.id } }, [
    h("div", { class: "row spread" }, [h("h2", { class: "card-title", text: "Observation " + o.id }), close]),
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
  ]));
  slot.scrollIntoView({ block: "nearest" });
}

async function observationsView(main, params) {
  const filters = pick(params, OBSERVATION_FILTERS);
  const page = Number(filters.get("page") || "1");
  const inspect = h("div");
  const results = h("div", { class: "card" }, [placeholder("Loading…")]);
  const facets = await loadFacets();
  render(main, [
    ...viewHeader("Observations", "Every indexed sighting, with its evidence and your review."),
    observationForm(filters, facets),
    exportLink(filters),
    await savedSearches("data/observations", filters),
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
      table(["Observed", "Technology", "Detection", "Name / SSID", "Address", "Signal", "Position", "Review", ""], rows, "Observations"),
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
  detection_category: "detection",
  upload_id: "upload",
  min_rssi: "min dBm",
  max_rssi: "max dBm",
  has_gps: "with a position",
  review_status: "review",
  since: "from",
  until: "to",
};

/** The applied filters a saved search keeps, as a plain object. */
function savedFilters(params) {
  return Object.fromEntries(pick(params, SAVED_FILTERS));
}

function sameFilters(a, b) {
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  for (const key of keys) if ((a[key] || "") !== (b[key] || "")) return false;
  return true;
}

function filterSummary(filters) {
  const parts = [];
  for (const name of SAVED_FILTERS) {
    const value = filters[name];
    if (value === undefined || value === "") continue;
    if (name === "has_gps") parts.push(FILTER_NAMES[name]);
    else if (name === "radio_type" || name === "detection_category" || name === "review_status")
      parts.push(FILTER_NAMES[name] + ": " + label(value));
    else if (name === "upload_id") parts.push(FILTER_NAMES[name] + ": " + shortHash(value));
    else parts.push(FILTER_NAMES[name] + ": " + value);
  }
  return parts.length ? parts.join(" · ") : "everything";
}

/**
 * Named filter sets kept by the receiver (at most 50), for the observations
 * view and the map. A saved search keeps filters, never results.
 */
async function savedSearches(routeId, params) {
  const card = h("section", { class: "card", attrs: { "aria-labelledby": "saved-h" } });
  const current = savedFilters(params);

  async function draw(note) {
    const r = await api("GET", "api/data/searches");
    const heading = h("h2", { id: "saved-h", text: "Saved searches" });
    if (!r.ok) {
      render(card, [heading, placeholder(r.error)]);
      return;
    }
    const msg = message();
    if (note) msg.textContent = note;
    const items = r.data.items;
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
// Map
// ---------------------------------------------------------------------------

// Why a configured tile server is not used, in the operator's terms.
const TILE_REFUSALS = {
  tile_url_length: "the address is empty or longer than 512 characters",
  tile_url_characters: "the address has spaces, control or non-ASCII characters",
  tile_url_placeholders: "it needs {z}, {x} and {y} once each, in the path or query, and no other braces",
  tile_url_invalid: "the address could not be read",
  tile_url_credentials: "it contains a user name or password",
  tile_url_fragment: "it contains a # fragment",
  tile_url_host: "the host name is not valid",
  tile_url_plain_http: "plain http is accepted only to a private or loopback IP address; use https",
  tile_url_scheme: "it must start with https:// (or http:// to a private address)",
  tile_attribution: "the attribution must be printable text of at most 200 characters",
};

const TECH_NAMES = { WIFI: "Wi-Fi", BLE: "Bluetooth LE", BLUETOOTH: "Bluetooth", CELLULAR: "Cellular" };

export function tileNotice(config) {
  if (config.tiles) {
    return h("p", { class: "muted map-note" }, [
      "Map tiles come from ",
      h("span", { class: "mono", text: config.tiles.origin }),
      ", which learns which area you look at. ",
      config.tiles.attribution ? "Tiles: " + config.tiles.attribution : null,
    ]);
  }
  const reason = config.refused ? TILE_REFUSALS[config.refused] : null;
  return h("div", { class: "notice" }, [
    config.refused
      ? h("strong", { text: "The configured tile server is not used: " + (reason || "it was not accepted") + ". " })
      : h("strong", { text: "Map tiles are off. " }),
    "Points are drawn on a latitude and longitude grid, and nothing is fetched from outside Home Assistant. " +
      "To show streets, set the app option map_tile_url to a tile server you run or trust.",
  ]);
}

function legend() {
  const items = Object.entries(RADIO_COLOURS).map(([key, colour]) =>
    h("li", {}, [h("span", { class: "swatch", attrs: { "data-colour": colour } }), TECH_NAMES[key] || label(key)]),
  );
  items.push(h("li", {}, [h("span", { class: "swatch", attrs: { "data-colour": colourFor("") } }), "Other"]));
  items.push(h("li", {}, [h("span", { class: "swatch cluster" }), "Group (number of points)"]));
  const list = h("ul", { class: "legend", attrs: { "aria-label": "Legend" } }, items);
  // Swatch colours are set through the CSSOM, never a style attribute.
  for (const swatch of list.querySelectorAll(".swatch[data-colour]")) swatch.style.backgroundColor = swatch.dataset.colour;
  return list;
}

function groupRows(group) {
  return group.slice(0, 100).map((p) => [
    formatTime(p.timestamp),
    pill(TECH_NAMES[p.radio_type] || label(p.radio_type)),
    pill(label(p.detection_category)),
    p.ssid || "(unnamed)",
    h("span", { class: "mono", text: p.mac || "—" }),
    rssiText(p.rssi),
    h("a", { href: route("data/observations", new URLSearchParams({ id: String(p.id) })), text: "Inspect" }),
  ]);
}

function selectionCard(slot, group) {
  const more = group.length > 100 ? group.length - 100 : 0;
  render(slot, [
    h("section", { class: "card", attrs: { "aria-live": "polite" } }, [
      h("h2", { text: group.length === 1 ? "One observation here" : group.length + " observations here" }),
      table(["Observed", "Technology", "Detection", "Name / SSID", "Address", "Signal", ""], groupRows(group), "Observations at the selected point"),
      more ? h("p", { class: "muted", text: "And " + more + " more. Zoom in to separate them." }) : null,
    ]),
  ]);
}

/** A card that folds away under a one-line summary. */
function collapsible(summary, content, open) {
  return h("details", { class: "card collapsible", attrs: { open: open || null } }, [h("summary", { text: summary }), content]);
}

async function mapView(main, params) {
  const filters = pick(params, MAP_FILTERS);
  const upload = filters.get("upload_id") || "";
  const facets = await loadFacets();
  const [config, sessions] = await Promise.all([
    api("GET", "api/data/map/config"),
    api("GET", "api/data/sessions?limit=200"),
  ]);
  if (!config.ok) {
    render(main, [...viewHeader("Map", "Where each observation was made."), problemCard(config.error)]);
    return;
  }

  const sessionChoice = select(
    [
      ["", "All sessions"],
      ...(sessions.ok ? sessions.data.items : [])
        .filter((s) => (s.mapped_observations || 0) > 0)
        .map((s) => [s.upload_id, formatTime(s.received_at) + " · " + label(s.format) + " · " + formatNumber(s.mapped_observations) + " positioned"]),
    ],
    upload,
  );
  sessionChoice.addEventListener("change", () => {
    const next = new URLSearchParams(filters);
    if (sessionChoice.value) next.set("upload_id", sessionChoice.value);
    else next.delete("upload_id");
    go("data/map", next);
  });
  const modeChoice = select([["markers", "Markers and groups"], ["heatmap", "Heatmap"]], "markers");
  const track = h("input", { attrs: { type: "checkbox" } });
  track.checked = Boolean(upload);
  track.disabled = !upload;

  const canvas = h("canvas", {
    class: "map-canvas",
    attrs: {
      tabindex: "0",
      role: "application",
      "aria-roledescription": "map",
      "aria-label": "Map of observations",
      "aria-describedby": "map-help",
    },
  });
  const status = h("p", { id: "map-status", class: "muted", attrs: { role: "status", "aria-live": "polite" } });
  const selection = h("div");
  const inView = h("div");
  const notices = h("div");
  let map = null;

  const zoomIn = button("+", () => map && map.zoomBy(1), "secondary map-zoom");
  zoomIn.setAttribute("aria-label", "Zoom in");
  const zoomOut = button("−", () => map && map.zoomBy(-1), "secondary map-zoom");
  zoomOut.setAttribute("aria-label", "Zoom out");
  const fit = button("Fit", () => map && map.fit(), "secondary");

  const active = filterSummary(Object.fromEntries(filters));
  const saved = await savedSearches("data/map", filters);
  render(main, [
    ...viewHeader("Map", "Where each observation was made. Observations marked “exclude from map” are left out."),
    // Folded away so the map comes first on a small screen; open when filters apply.
    collapsible("Filters: " + active, observationForm(filters, facets, "data/map", false), filters.toString() !== ""),
    collapsible("Saved searches", saved, false),
    exportLink(withPosition(filters)),
    h("section", { class: "card" }, [
      h("div", { class: "filters" }, [
        field("Session", sessionChoice),
        field("Show as", modeChoice),
        h("div", { class: "field checkbox" }, [track, h("label", { attrs: { for: (track.id = "f-track") }, text: "Draw the session as a track" })]),
      ]),
      notices,
      h("div", { class: "map-frame" }, [canvas, h("div", { class: "map-controls" }, [zoomIn, zoomOut, fit])]),
      h("p", {
        id: "map-help",
        class: "muted",
        text: "Drag or use the arrow keys to move; the wheel, double-click or + and − to zoom; 0 to fit. Select a marker to list what was seen there. The groups in view are listed below the map too.",
      }),
      legend(),
      tileNotice(config.data),
      status,
    ]),
    selection,
    inView,
  ]);

  const query = new URLSearchParams(filters);
  const r = await api("GET", "api/data/map/points?" + query.toString());
  if (!r.ok) {
    render(notices, placeholder(r.error));
    return;
  }
  const points = r.data.items;
  if (r.data.truncated) {
    render(notices, h("div", { class: "notice", text: "Showing the newest " + formatNumber(points.length) + " of " + formatNumber(r.data.total) + " positioned observations. Narrow the filters or choose a session to see the rest." }));
  } else if (!points.length) {
    render(notices, placeholder("No positioned observations match these filters."));
  }

  let listTimer = 0;
  map = new PointMap(canvas, {
    tiles: config.data.tiles,
    onSelect: (group) => selectionCard(selection, group),
    onView: (view) => {
      status.textContent = formatNumber(view.visible) + " of " + formatNumber(points.length) + " points in view, zoom " + view.zoom + ".";
      canvas.setAttribute("aria-label", "Map of observations: " + view.visible + " points in view in " + view.groups.length + " groups, zoom " + view.zoom);
      clearTimeout(listTimer);
      listTimer = setTimeout(() => {
        const groups = [...view.groups].sort((a, b) => b.length - a.length).slice(0, 20);
        if (!groups.length) {
          render(inView, null);
          return;
        }
        render(inView, h("section", { class: "card" }, [
          h("h2", { text: "Largest groups in view" }),
          table(
            ["Points", "First seen here", "Example", ""],
            groups.map((group) => [
              formatNumber(group.length),
              formatTime(group.map((p) => p.timestamp).filter(Boolean).sort()[0]),
              group[0].ssid || group[0].mac || "(unnamed)",
              button("List", () => selectionCard(selection, group), "secondary"),
            ]),
            "Groups of points in view",
          ),
        ]));
      }, 250);
    },
  });
  map.setPoints(points, { track: track.checked });
  modeChoice.addEventListener("change", () => map.setMode(modeChoice.value));
  track.addEventListener("change", () => map.setTrack(track.checked));
}

// ---------------------------------------------------------------------------
// Device profiles
// ---------------------------------------------------------------------------

function deviceForm(params, facets) {
  const query = h("input", { attrs: { type: "search", maxlength: "100", autocomplete: "off" } });
  query.value = params.get("query") || "";
  const tech = select(labelOptions(facets.radio_types, "Any technology"), params.get("technology") || "");
  const category = select(
    labelOptions(facets.detection_categories, "Any detection", [["FLOCK_FAMILY", "Flock (with signatures)"]]),
    params.get("detection_category") || "",
  );
  const since = h("input", { attrs: { type: "date" } });
  since.value = params.get("since") || "";
  const until = h("input", { attrs: { type: "date" } });
  until.value = params.get("until") || "";
  const form = h("form", { class: "filters" }, [
    field("Address, vendor or name", query),
    field("Technology", tech),
    field("Detection", category),
    field("From", since),
    field("To", until),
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
    set("detection_category", category.value);
    set("since", since.value);
    set("until", until.value);
    go("data/devices", next);
  });
  return h("div", { class: "card" }, [form]);
}

function trendText(value) {
  if (typeof value !== "number") return "—";
  return (value > 0 ? "+" : "") + value.toFixed(1) + " dB";
}

async function deviceProfile(main, technology, address) {
  const back = h("a", { href: route("data/devices"), text: "← All device profiles" });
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
        stat("Vendor", s.vendor_name || "Unknown"),
        stat("Observations", formatNumber(s.observations)),
        stat("Survey sessions", formatNumber(s.sessions)),
        stat("First seen", formatTime(s.first_seen)),
        stat("Last seen", formatTime(s.last_seen)),
        stat("Average signal", typeof s.average_rssi === "number" ? s.average_rssi.toFixed(1) + " dBm" : "—"),
        stat("Signal range", rssiText(s.min_rssi) + " to " + rssiText(s.max_rssi)),
        stat("First to last", trendText(s.rssi_trend)),
      ]),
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
    ...viewHeader("Device profiles", "Each address seen, with when, how often and how strongly. Records without an address are not grouped here."),
    deviceForm(filters, facets),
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
      ["Technology", "Detection", "Address", "Vendor", "Observations", "First seen", "Last seen", "Average signal", "Sessions", ""],
      r.data.items.map((d) => [
        pill(label(d.technology)),
        (d.detection_categories || "").split(",").filter(Boolean).map(label).join(", ") || "Unclassified",
        h("span", { class: "mono", text: d.mac || "—" }),
        d.vendor_name || "Unknown",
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
      remove.disabled = false;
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
      download,
      remove,
    ]),
    status,
  ]));
  slot.scrollIntoView({ block: "nearest" });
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
    ...viewHeader("Uploads", "Every capture a node has sent, kept exactly as it arrived."),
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
        h("span", {}, [(a.target_type || "") + " ", h("span", { class: "mono", text: a.target_id || "" })]),
        h("span", { class: "mono small", text: detailText(a.details) }),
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

function withPosition(filters) {
  const next = new URLSearchParams(filters);
  next.set("has_gps", "1");
  return next;
}

/** A link from a list or the map to the export of what it shows. */
function exportLink(filters) {
  const link = h("a", { class: "btn secondary", text: "Export these…", attrs: { href: route("data/export", pick(filters, SAVED_FILTERS)) } });
  return h("div", { class: "row" }, [link]);
}

function radio(name, value, text, hint, checked) {
  const input = h("input", { attrs: { type: "radio", name, value } });
  input.checked = Boolean(checked);
  input.id = "f-" + name + "-" + value;
  return h("div", { class: "field checkbox" }, [
    input,
    h("label", { attrs: { for: input.id } }, [h("strong", { text }), h("span", { class: "muted block", text: hint })]),
  ]);
}

async function exportView(main, params) {
  const filters = pick(params, SAVED_FILTERS);
  const facets = await loadFacets();
  const count = new URLSearchParams(filters);
  count.set("page_size", "1");
  const matched = await api("GET", "api/data/observations?" + count.toString());

  const format = select([["csv", "CSV (spreadsheets)"], ["json", "JSON"], ["kml", "KML (map apps; positioned observations only)"]], "csv");
  const decimals = select(DECIMALS, "2");
  const shareSafe = radio(
    "profile",
    "share_safe",
    "Share-safe",
    "Device addresses and network names replaced with REDACTED, notes removed, positions rounded. " +
      "This reduces but does not remove the risk of identifying someone: a track of rounded positions can still point to a home. Treat the file as personal data.",
    true,
  );
  const evidence = radio(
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
    h("fieldset", { class: "choices" }, [h("legend", { text: "Privacy" }), shareSafe, evidence]),
    decimalsField,
    ackField,
    h("div", { class: "row" }, [go_]),
    msg,
  ]);

  function chosen() {
    const picked = form.querySelector('input[name="profile"]:checked');
    return picked ? picked.value : "share_safe";
  }
  function sync() {
    const isEvidence = chosen() === "evidence";
    decimalsField.hidden = isEvidence;
    ackField.hidden = !isEvidence;
    go_.textContent = isEvidence ? "Export evidence" : "Export";
    go_.disabled = isEvidence && !ack.checked;
  }
  form.addEventListener("change", sync);
  sync();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const profile = chosen();
    const body = { format: format.value, profile, filters: Object.fromEntries(filters) };
    if (profile === "evidence") {
      if (!ack.checked) return;
      body.confirm = "evidence";
    } else {
      body.coordinate_decimals = Number(decimals.value);
    }
    go_.disabled = true;
    msg.textContent = "Exporting…";
    const r = await downloadFile("api/data/export", "cookie-jar-export." + format.value, body);
    sync();
    if (!r.ok) {
      msg.textContent = r.error;
      return;
    }
    const of = r.matched !== null && r.rows !== null && r.matched > r.rows ? " of " + formatNumber(r.matched) + " that matched (newest first)" : "";
    msg.textContent =
      "Saved " + r.name + ": " + formatNumber(r.rows) + " rows" + of + ". SHA-256 " + r.sha256 + ", recorded in the audit log.";
  });

  const total = matched.ok ? matched.data.total : null;
  render(main, [
    ...viewHeader("Export", "The observations that match these filters, as a file, under a privacy profile."),
    observationForm(filters, facets, "data/export", true),
    h("section", { class: "card" }, [
      h("h2", { text: "What will be exported" }),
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
  map: mapView,
  export: exportView,
  devices: devicesView,
  uploads: uploadsView,
  audit: auditView,
};
