// Unified admin UI — Settings (system/settings).
//
// What can be changed while the app runs lives here: the receiver's lookup
// lists. Everything else is shown as it is, with the app option that sets it,
// because the app's Configuration tab stays the one source of truth for
// options (a change there restarts the app; a change here could not survive
// one). Detection signatures and the record of lookup data are read-only.
// The security rules are those of ui.js: text only, nothing parsed as HTML.

"use strict";

import {
  api,
  button,
  confirmButton,
  downloadFile,
  field,
  formatNumber,
  formatTime,
  h,
  label,
  once,
  placeholder,
  render,
  select,
  table,
  viewHeader,
} from "./ui.js";
import { tileNotice } from "./mapview.js";

const KINDS = [
  ["ieee_oui", "Vendor prefixes (IEEE OUI)"],
  ["bluetooth_company_ids", "Bluetooth company identifiers"],
  ["bluetooth_service_uuids", "Bluetooth service UUIDs"],
  ["classification_rules", "Detection rules (signatures)"],
];
const KIND_NAMES = Object.fromEntries(KINDS);
const OPERATORS = { equals: "is", contains: "contains", prefix: "starts with", present: "is present" };

function message() {
  return h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
}

function pill(value, cls) {
  return h("span", { class: "pill" + (cls ? " " + cls : ""), text: value });
}

function shortHash(value) {
  return typeof value === "string" && value.length > 16 ? value.slice(0, 16) + "…" : value || "—";
}

function hashCell(value) {
  return h("span", { class: "mono", text: shortHash(value), attrs: { title: value || "" } });
}

function counts(entries) {
  if (!entries) return "—";
  return [
    formatNumber(entries.oui) + " vendor prefixes",
    formatNumber(entries.company_ids) + " company ids",
    formatNumber(entries.service_uuids) + " service UUIDs",
    formatNumber(entries.rules) + " rules",
  ].join(" · ");
}

function section(id, title, lead, body) {
  return h("section", { class: "card", attrs: { "aria-labelledby": id } }, [
    h("h2", { id, class: "card-title", text: title }),
    lead ? h("p", { class: "muted", text: lead }) : null,
    ...body,
  ]);
}

// ---------------------------------------------------------------------------
// Lookup lists
// ---------------------------------------------------------------------------

function pinInput() {
  return h("input", {
    class: "mono",
    attrs: { type: "text", maxlength: "64", autocomplete: "off", spellcheck: "false", pattern: "[0-9A-Fa-f]{64}", required: true },
  });
}

/** One remote list's actions: move to a new pinned version, or remove. */
function listActions(item, redraw) {
  const pin = pinInput();
  pin.setAttribute("aria-label", "SHA-256 of the new version of " + item.name);
  const update = h("form", { class: "row" }, [pin, h("button", { class: "btn secondary", text: "Update", attrs: { type: "submit" } })]);
  // A refusal is shown here and keeps what was typed; a change redraws the table.
  const said = message();
  update.addEventListener("submit", async (event) => {
    event.preventDefault();
    const r = await api("PUT", "api/data/lookups/" + item.id, { expected_sha256: pin.value.trim() });
    if (r.ok) await redraw("“" + item.name + "” now uses the version with that SHA-256, for uploads from now on.");
    else said.textContent = r.error;
  });
  const remove = confirmButton("Remove", "Confirm remove", async () => {
    const r = await api("DELETE", "api/data/lookups/" + item.id, { confirm: item.id });
    if (r.ok) await redraw("Removed “" + item.name + "”. Uploads from now on are labelled without it.");
    else said.textContent = r.error;
  });
  return h("details", { class: "list-actions" }, [h("summary", { text: "Update or remove" }), update, h("div", { class: "row" }, [remove]), said]);
}

async function lookupSection() {
  const card = section("lookups-h", "Lookup lists", "", []);

  async function draw(note) {
    const r = await api("GET", "api/data/lookups");
    const heading = h("h2", { id: "lookups-h", class: "card-title", text: "Lookup lists" });
    if (!r.ok) {
      render(card, [heading, placeholder(r.error)]);
      return;
    }
    const msg = message();
    msg.id = "lookups-msg";
    if (note) msg.textContent = note;
    const items = r.data.items;
    const remote = items.filter((item) => item.origin === "remote");
    const rows = items.map((item) => [
      item.name,
      KIND_NAMES[item.kind] || label(item.kind),
      item.origin === "remote" ? pill("Added") : pill("Built in", "ok"),
      item.origin === "remote" ? formatNumber(item.entry_count) : "—",
      item.origin === "remote" ? hashCell(item.sha256) : "—",
      item.origin === "remote" ? formatTime(item.refreshed_at) : "—",
      item.origin === "remote" ? listActions(item, draw) : null,
    ]);

    const name = h("input", { attrs: { type: "text", maxlength: "64", autocomplete: "off", required: true } });
    const kind = select(KINDS, "ieee_oui");
    const url = h("input", {
      attrs: { type: "url", maxlength: "2048", autocomplete: "off", spellcheck: "false", required: true, placeholder: "https://raw.githubusercontent.com/…/list.json" },
    });
    const pin = pinInput();
    const add = h("button", { class: "btn", text: "Fetch, check and add", attrs: { type: "submit" } });
    const form = h("form", { class: "filters" }, [
      field("Name", name),
      field("Kind", kind),
      field("Address", url),
      field("SHA-256 of the file", pin),
      h("div", { class: "row" }, [add]),
    ]);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      add.disabled = true;
      msg.textContent = "Fetching and checking…";
      const c = await api("POST", "api/data/lookups", {
        name: name.value,
        kind: kind.value,
        url: url.value.trim(),
        expected_sha256: pin.value.trim(),
      });
      add.disabled = false;
      // A refusal keeps the form as typed, so it can be corrected.
      if (c.ok) await draw("Added “" + c.data.name + "” with " + formatNumber(c.data.entry_count) + (c.data.entry_count === 1 ? " entry" : " entries") + ". Uploads from now on are labelled with it.");
      else msg.textContent = c.error;
    });

    render(card, [
      heading,
      h("p", { class: "muted" }, [
        "Lists label each observation with a vendor, a Bluetooth company or service, and a detection category. ",
        "An added list is fetched once, from raw.githubusercontent.com or github.com only, and used only if the file's SHA-256 is exactly the one you give ",
        "(for a file you have, ",
        h("span", { class: "mono", text: "sha256sum list.json" }),
        "). It is never refreshed by itself: to move to a newer version, give that version's SHA-256. ",
        "A change labels uploads from then on; observations already indexed keep their labels, and the history below shows which lookup data labelled them.",
      ]),
      table(["Name", "Kind", "Origin", "Entries", "SHA-256", "Fetched", ""], rows, "Lookup lists"),
      remote.length < r.data.limit ? form : h("p", { class: "muted", text: "The limit of " + r.data.limit + " added lists is reached." }),
      msg,
    ]);
  }

  await draw();
  return card;
}

// ---------------------------------------------------------------------------
// Detection signatures
// ---------------------------------------------------------------------------

function ruleText(rule) {
  return rule.match
    .map((m) => m.field + " " + (OPERATORS[m.operator] || m.operator) + (m.operator === "present" ? "" : " “" + (m.value || "") + "”"))
    .join(" and ");
}

async function signatureSections() {
  const r = await api("GET", "api/data/signatures");
  if (!r.ok) return [section("sig-h", "Detection signatures", "", [placeholder(r.error)])];
  const d = r.data;
  const rules = d.rules.map((rule) => [
    h("span", { class: "mono long", text: rule.id || "—" }),
    label(rule.technology),
    label(rule.category),
    typeof rule.confidence === "number" ? Math.round(rule.confidence * 100) + "%" : "—",
    ruleText(rule),
    rule.origin === "built_in" ? pill("Built in", "ok") : rule.origin,
  ]);
  const sets = d.lookup_sets
    .slice()
    .reverse()
    .map((set) => [formatTime(set.first_used_at), hashCell(set.sha256), counts(set.entries), set.current ? pill("In use", "ok") : ""]);
  return [
    section(
      "sig-h",
      "Detection signatures",
      "The rules that give each observation its detection category, in the order they are tried; the first that matches wins. Rules from added lists come before the built-in ones.",
      [
        h("p", {}, ["Lookup data in use: ", hashCell(d.lookup_sha256), " — " + counts(d.entries) + "."]),
        rules.length
          ? table(["Rule", "Technology", "Category", "Confidence", "Matches when", "From"], rules, "Detection rules")
          : placeholder("No detection rules are loaded."),
        d.rules_total > d.rules.length
          ? h("p", { class: "muted", text: "Showing the first " + formatNumber(d.rules.length) + " of " + formatNumber(d.rules_total) + " rules." })
          : null,
      ],
    ),
    section(
      "sets-h",
      "Lookup data history",
      "Each set of lookup data that has labelled at least one observation, newest first. Every observation records which set labelled it.",
      [sets.length ? table(["First used", "SHA-256", "Entries", ""], sets, "Lookup data history") : placeholder("Nothing has been labelled yet.")],
    ),
  ];
}

// ---------------------------------------------------------------------------
// Debug log (api/debug-log, ADR-0084)
// ---------------------------------------------------------------------------

const DEBUG_MINUTES = [["15", "15 minutes"], ["30", "30 minutes"], ["60", "1 hour"]];
const DEBUG_REFRESH_MS = 5000;

function debugState(now) {
  const has = formatNumber(now.lines) + (now.lines === 1 ? " line" : " lines")
    + (now.left_out ? ", " + formatNumber(now.left_out) + " older ones made room" : "");
  if (now.on) return "On for " + Math.max(1, Math.round(now.seconds_left / 60)) + " more min. " + has + ".";
  return now.lines ? "Off. " + has + " can still be saved, for an hour after the end or until the app restarts." : "Off.";
}

async function debugSection() {
  const said = message();
  const state = h("p", { attrs: { role: "status" } });
  const keys = h("div", { class: "row" });
  const minutes = select(DEBUG_MINUTES, "30");
  const card = section("debug-h", "Debug log",
    "For when a board or a gateway does not do what it should. It holds what goes to and fro in detail, in memory only, and ends by itself. "
    + "Names, addresses and other text from outside are replaced before it is written. Whoever switches it on or saves it is in the audit log.",
    [state, field("For how long", minutes), keys, said]);

  function show(now) {
    state.textContent = debugState(now);
    minutes.disabled = now.on;
    const save = button("Save as a file", () => once(save, async () => {
      const r = await downloadFile("api/debug-log/download", "cookie-jar-debug.txt");
      said.textContent = r.ok ? "Saved." : r.error;
    }), "secondary");
    save.disabled = !now.lines;
    const flip = now.on
      ? button("Switch off", () => once(flip, () => change("off")))
      : button("Switch on", () => once(flip, () => change("on", { minutes: Number(minutes.value) })));
    render(keys, [flip, save]);
  }
  async function change(to, body) {
    const r = await api("POST", "api/debug-log/" + to, body || {});
    said.textContent = r.ok ? "" : r.error;
    if (r.ok) show(r.data);
  }
  async function load() {
    const r = await api("GET", "api/debug-log");
    if (r.ok) show(r.data);
    else state.textContent = r.error;
    return r.ok && r.data.on;
  }
  async function later() {
    if (!card.isConnected) return;
    // The buttons stay as they are while nothing but the numbers changes.
    const r = await api("GET", "api/debug-log");
    if (r.ok && r.data.on === minutes.disabled) state.textContent = debugState(r.data);
    else if (r.ok) show(r.data);
    setTimeout(later, DEBUG_REFRESH_MS);
  }
  await load();
  setTimeout(later, DEBUG_REFRESH_MS);
  return card;
}

// ---------------------------------------------------------------------------
// The view
// ---------------------------------------------------------------------------

function optionRow(name, value, where) {
  return [h("span", { class: "mono", text: name }), value, where];
}

export async function settingsView(main) {
  render(main, [...viewHeader("Settings", "What the app is set to, and the lookup data that labels captured observations."), placeholder("Loading…")]);
  const [config, stats] = await Promise.all([api("GET", "api/data/map/config"), api("GET", "api/data/stats")]);
  if (!stats.ok && stats.code === "receiver_not_enabled") {
    render(main, [
      ...viewHeader("Settings", "What the app is set to."),
      section("rx-h", "Upload receiver", "", [placeholder(stats.error + " Lookup lists, signatures and export belong to the receiver.")]),
      await debugSection(),
    ]);
    return;
  }
  const options = section(
    "opts-h",
    "App options",
    "Set in the app's Configuration tab in Home Assistant; a change there restarts the app.",
    [
      table(
        ["Option", "Now", "What it does"],
        [
          optionRow(
            "map_tile_url",
            config.ok ? (config.data.tiles ? config.data.tiles.origin : config.data.refused ? "refused" : "not set") : "—",
            "The tile server behind the map. Not set: no tiles, nothing fetched from outside.",
          ),
          optionRow(
            "receiver_retention_days",
            stats.ok ? formatNumber(stats.data.retention_days) + " days" : "—",
            "How long captured uploads and their observations are kept before they are deleted.",
          ),
          optionRow(
            "receiver_remember_devices_days",
            stats.ok ? (stats.data.remember_devices_days ? formatNumber(stats.data.remember_devices_days) + " days" : "not longer") : "—",
            "How long a device is remembered after it was last heard, without where, also when its uploads are deleted.",
          ),
        ],
        "App options",
      ),
      config.ok ? tileNotice(config.data) : placeholder(config.error),
    ],
  );
  const privacy = section("priv-h", "Export privacy", "", [
    h("p", {}, [
      "Exports are share-safe unless an administrator asks for evidence: addresses, names, mobile cell identities and what devices say of themselves replaced, notes and altitude removed, positions kept to at most two decimal places and times to the hour. ",
      "An evidence export carries the data as captured and is recorded as one in the audit log. Every export records the file's SHA-256, the filters and who made it. A text that was searched for is recorded only as a keyed digest.",
    ]),
  ]);
  render(main, [
    ...viewHeader("Settings", "What the app is set to, and the lookup data that labels captured observations."),
    options,
    await debugSection(),
    privacy,
    await lookupSection(),
    ...(await signatureSections()),
  ]);
}
