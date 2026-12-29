// Unified admin UI — shared building blocks.
//
// Every view module imports its DOM, request and formatting helpers from here,
// so the security rules hold in one place:
//   * DOM is built with createElement + textContent + setAttribute only (`h`).
//     No HTML-string sinks, so `require-trusted-types-for 'script'` never trips.
//   * Links are same-origin hash routes or scheme-checked external URLs.
//   * Every write carries the header the server requires of it (`api`), which a
//     page on another site cannot send.
//   * Error codes from the server are looked up in a fixed table; a code that is
//     not in it is never shown as text.

"use strict";

const SAFE_URL = /^(https?:|mailto:)/i;

/** Build an element. props: {text, class, id, attrs:{}, href}. Never uses HTML-string sinks. */
export function h(tag, props = {}, children = []) {
  const el = document.createElement(tag);
  if (props.class) el.className = props.class;
  if (props.id) el.id = props.id;
  if (typeof props.text === "string") el.textContent = props.text;
  if (props.attrs) {
    for (const [k, v] of Object.entries(props.attrs)) {
      if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v === true ? "" : String(v));
    }
  }
  if (props.href !== undefined) {
    // Only ever same-origin hash routes or scheme-checked external links.
    if (props.href.startsWith("#") || SAFE_URL.test(props.href)) {
      el.setAttribute("href", props.href);
    }
  }
  const kids = Array.isArray(children) ? children : [children];
  for (const kid of kids) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

/** Replace all children of `parent` with `nodes` (no HTML-string clearing). */
export function render(parent, nodes) {
  parent.replaceChildren(...(Array.isArray(nodes) ? nodes : [nodes]).filter((n) => n !== null && n !== undefined));
}

export function viewHeader(title, lead) {
  return [
    h("h1", { class: "view-title", text: title }),
    lead ? h("p", { class: "view-lead", text: lead }) : null,
  ];
}

/** Change a text only when it differs: a screen reader announces every change of a live region. */
export function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

export function stat(label, value, pillClass) {
  return h("div", { class: "stat" }, [
    h("div", { class: "stat-label", text: label }),
    pillClass
      ? h("div", { class: "stat-value" }, [h("span", { class: "pill " + pillClass, text: value })])
      // Words and dates are longer than a figure, and are to stay whole.
      : h("div", { class: "stat-value" + (String(value).length > 8 ? " long" : ""), text: value }),
  ]);
}

export function placeholder(text) {
  return h("p", { class: "placeholder", text });
}

/** Where to look when Home Assistant's side and this app do not go together. The Devices view says it in its own words. */
export const SEE_DEVICES = " Devices says what to do.";

// What each server error code means to an operator. Codes not listed here are
// reported by HTTP status only.
export const ERRORS = {
  // Upload nodes.
  invalid_name: "Give it a name of 1 to 64 printable characters.",
  origin_not_found: "This device is not there any more.",
  keeping_not_saved: "The choice could not be saved. The disk may be full.",
  invalid_batch: "The receiver did not understand what the app handed it. Please report this.",
  invalid_quota: "The quota must be a whole number from 1 to 10000 uploads per hour.",
  invalid_enabled: "That change was not understood.",
  no_changes: "Nothing to change.",
  source_not_found: "That node no longer exists.",
  maximum_sources: "The receiver already has its maximum number of nodes.",
  state_not_written: "The receiver could not save the change. Nothing was changed.",
  no_supervisor: "Home Assistant's Supervisor is not there, so this app cannot change its own settings. Change receiver_enabled where you set this app up.",
  supervisor_unavailable: "Home Assistant's Supervisor did not take the change. Try again, or switch receiver_enabled in this app's Configuration tab.",
  port_taken: "Something else on this machine already listens on that port. Choose another one.",
  invalid_port: "A port is a number from 1024 to 65535.",
  file_required: "Choose a file.",
  file_refused: "This file could not be read as a drive.",
  payload_too_large: "The file is too large. The receiver takes 10 MiB at a time unless set otherwise: split it, for example by the day.",
  empty_payload: "The file is empty.",
  storage_error: "The file could not be written, and nothing of it is kept. Check the app log.",
  // The receiver as a whole.
  receiver_not_enabled: "The receiver is not enabled in this app's configuration.",
  receiver_unavailable: "The receiver is not answering. Check the app log.",
  receiver_bad_response: "The receiver gave an answer this page does not understand.",
  data_from_newer_release: "A newer release of this app wrote this data, so this release leaves it as it is. The Overview page says what to do.",
  index_damaged: "The index of the uploads is damaged, so every upload is refused and none can be looked at. It can be made anew on the Dashboard page.",
  index_being_rebuilt: "The index is being made anew from the archive. Uploads are refused until that is done. The Dashboard page says how far it is.",
  not_enough_disk_space: "There is too little room on the disk. Delete old backups, for example, and try again.",
  archive_quota_exceeded: "The uploads and their index take all the room that they may. Delete uploads that you no longer need, or keep them for fewer days.",
  backup_running: "A backup of this app is being made, so nothing is changed or accepted now. Try again when it is done.",
  rebuild_failed: "The index could not be made anew. Nothing was changed; check the app log.",
  receiver_error: "The receiver reported an error. Check the app log.",
  admin_required: "Only Home Assistant administrators can use this.",
  role_unknown: "This is for administrators, and Home Assistant's Supervisor does not say whether you are one. Update it to version 2026.10.4 or later, then load this page again.",
  missing_request_header: "The request was refused by the app's cross-site guard.",
  cross_site_request: "The request was refused by the app's cross-site guard.",
  // Devices (control/devices): this app's Bluetooth and Home Assistant's proxies.
  bad_request: "That command is not offered here.",
  confirmation_required: "That command changes the Biscuit for good, and has to be confirmed first. Load this page again if it did not ask.",
  other_biscuit: "Nothing was sent: this app's Bluetooth is connected to another Biscuit now.",
  args_too_long: "The arguments are too long for one Bluetooth command (480 characters at most). Name fewer targets at a time.",
  internal_error: "The app hit an error. The app log has the details.",
  unknown_device: "That Biscuit is no longer in range.",
  ha_not_enabled: "This app has no connection to Home Assistant. If it runs there, its Overview says why.",
  ha_device_not_found: "Home Assistant no longer has that Biscuit.",
  biscuit_unreachable:
    "Home Assistant could not reach that Biscuit. Check that a proxy with active connections can hear it.",
  command_refused: "The Cookie Jar's integration in Home Assistant refused that command.",
  integration_missing:
    "Home Assistant has not loaded The Cookie Jar's integration, or an older one than this app needs." + SEE_DEVICES,
  app_outdated:
    "This app is too old for The Cookie Jar's integration in Home Assistant." + SEE_DEVICES,
  integration_outdated:
    "Home Assistant's side is older than this app and cannot do this." + SEE_DEVICES,
  ha_unauthorized: "Home Assistant refused this app's access.",
  ha_unavailable: "Home Assistant is not answering.",
  outcome_unknown:
    "Home Assistant did not say in time what became of that command. The Biscuit may still carry it out, so look at what it does before you send it again.",
  stopped_meanwhile: "That was called off: the Biscuit was stopped or released after it.",
  ha_restarting: "Home Assistant is restarting. This page carries on by itself when it is back.",
  restart_refused:
    "Home Assistant refused to restart. It does so while its configuration has an error, or while it is updating its database. Its log, and a notification there, say which.",
  ha_bad_response: "Home Assistant gave an answer this page does not understand.",
  // Other boards.
  boards_not_enabled: "This app has no place to keep a list of boards.",
  boards_read_only: "The list of boards is from a newer version of this app. It is used as it is and cannot be changed here.",
  boards_not_saved: "The list of boards could not be saved. Nothing was changed. The disk may be full.",
  bad_board_name: "Give it a name of 1 to 64 printable characters.",
  board_not_found: "That board was removed.",
  board_added_already: "A board is added on that place already.",
  board_off: "That board is switched off. Switch it on under Devices.",
  board_link_lost: "The board could not be reached. It may be unplugged or out of range.",
  too_many_boards: "The app already has its maximum number of boards.",
  place_not_found: "That list is old. Look for boards again.",
  place_not_usable: "The app cannot use that place.",
  not_identified: "Ask who it is first.",
  device_not_ready: "The board is not ready. It may be unplugged, out of range or still starting.",
  not_offered: "The board's firmware cannot do that.",
  rate_limited: "It was given a lot to do in a short time, so this has to wait a moment.",
  in_flight: "It is still busy with the last thing it was asked.",
  // Capture: a short recording of a Biscuit's lines.
  capture_disabled: "Capturing is turned off in this app's configuration.",
  capture_busy: "Home Assistant is already capturing from that Biscuit. That window closes by itself within five minutes.",
  already_running: "A capture is already running.",
  debug_log_empty: "The debug log is empty. It may have expired, or the app has restarted.",
  not_ready: "There is no finished capture. It may have been discarded or have expired.",
  nothing_selected: "Choose at least one line.",
  bad_selection: "That choice of lines was not understood.",
  // Captured data.
  invalid_filter: "A filter was given twice.",
  unknown_filter: "A filter was not understood.",
  invalid_page: "That page does not exist.",
  invalid_page_size: "That page size is not allowed.",
  invalid_query: "Search text must be at most 100 printable characters.",
  invalid_radio_type: "That technology is not a valid filter.",
  invalid_group: "That kind is not a valid filter.",
  invalid_maker: "That maker is not a valid filter.",
  invalid_order: "That order is not known.",
  invalid_technology: "That technology is not a valid filter.",
  invalid_detection_category: "That detection category is not a valid filter.",
  invalid_upload_id: "That upload id is not valid.",
  invalid_rssi: "Signal strength must be a number of dBm between -200 and 50, minimum no higher than maximum.",
  invalid_has_gps: "The position filter was not understood.",
  invalid_review_status: "That review state is not valid.",
  invalid_since: "The start date is not a valid date.",
  invalid_until: "The end date is not a valid date.",
  invalid_limit: "That limit is not allowed.",
  invalid_address: "That device address is not valid.",
  invalid_note: "A note can hold at most 2,000 characters of text.",
  invalid_map_excluded: "The map setting was not understood.",
  invalid_area: "That part of the map was not understood.",
  invalid_zoom: "That zoom level is not allowed.",
  invalid_source_row: "Part of the change was not understood.",
  missing_field: "Part of the change was missing.",
  unknown_field: "Part of the change was not understood.",
  invalid_json: "The request was not understood.",
  json_required: "The request was not understood.",
  body_too_large: "The change is too large.",
  confirmation_required: "Confirm the action to go ahead.",
  upload_not_found: "That upload no longer exists.",
  observation_not_found: "That observation no longer exists.",
  observation_changed: "Nothing was saved: the index has been made anew since this page was opened, and this number is another observation now. Copy your note, reload the page and look for the observation again.",
  device_not_found: "No observations of that device are held.",
  archive_missing: "The original file of this upload is missing from the archive. Re-index to check the archive.",
  archive_not_removed: "The upload's original file could not be deleted. Nothing was removed; check the app log.",
  index_not_updated: "The original file was deleted but the index could not be updated. Delete again to finish.",
  audit_not_written: "Refused because it could not be recorded in the audit trail. Nothing left the receiver; check the app log.",
  index_error: "The receiver could not read its index. Check the app log.",
  // Saved searches.
  invalid_filters: "Those filters cannot be saved.",
  search_not_found: "That saved search no longer exists.",
  search_name_taken: "A saved search already has that name.",
  invalid_status: "A finding cannot have that status.",
  invalid_module: "There is no detection module of that name.",
  invalid_severity: "A severity is low, medium or high.",
  finding_not_found: "That finding no longer exists. It goes when the uploads it rests on are deleted.",
  too_many_decisions: "The receiver holds as many decisions as it can. Set some that are false alarms or trusted back to new.",
  too_many_notes: "This finding has as many notes as one can hold.",
  decisions_unreadable: "The receiver could not read what was decided about findings, so nothing was changed. The app log names the file.",
  search_limit: "The limit of 50 saved searches is reached. Delete one to save another.",
  searches_unreadable: "The receiver could not read its saved searches. Nothing was changed; check the app log.",
  searches_not_saved: "The receiver could not save the change. Nothing was changed.",
  // Export.
  invalid_format: "Choose one of the formats in the list.",
  invalid_profile: "Choose share-safe or evidence.",
  evidence_only: "This format has no share-safe form. Choose evidence, or another format.",
  invalid_coordinate_decimals: "A share-safe export keeps 0, 1 or 2 decimal places of position.",
  // Lookup lists.
  lookup_not_found: "That lookup list no longer exists.",
  invalid_lookup_kind: "Choose what kind of list it is.",
  invalid_lookup_url: "The address must be an HTTPS address of a file on raw.githubusercontent.com or github.com (…/raw/…).",
  invalid_lookup_sha256: "The SHA-256 must be 64 hexadecimal characters.",
  lookup_pin_required: "Give the SHA-256 of the file: a list is only used if its content is pinned.",
  lookup_pin_mismatch: "The file at that address is not the one with this SHA-256. Nothing was changed.",
  invalid_lookup_payload: "The file is not a lookup list of that kind, or holds no valid entry. Nothing was changed.",
  lookup_limit: "The limit of 16 lookup lists is reached. Remove one to add another.",
  lookup_name_taken: "A lookup list already has that name.",
  lookup_already_added: "That file is already added as a list of this kind.",
  lookup_fetch_failed: "The file could not be fetched (no answer, not found, a redirect, or a certificate problem). Nothing was changed.",
  lookup_too_large: "The file is larger than 4 MiB. Nothing was changed.",
  lookups_unreadable: "The receiver could not read its lookup lists and is labelling with the built-in ones only. Check the app log.",
  lookups_not_saved: "The receiver could not save the change. Nothing was changed.",
};

function errorText(code, status) {
  return ERRORS[code] || "The request was refused (" + status + ").";
}

function headersFor(method, body) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-Cookie-Jar-Request"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  return headers;
}

/** Call the admin API. Writes carry the header the server requires of them. */
export async function api(method, path, body) {
  const init = { method, headers: headersFor(method, body), cache: "no-store" };
  if (body !== undefined) init.body = JSON.stringify(body);
  let resp;
  try {
    resp = await fetch(path, init);
  } catch {
    return { ok: false, error: "The request did not reach the app." };
  }
  let data = {};
  try {
    data = await resp.json();
  } catch {
    // Every answer is JSON, so this one was cut off, or is not from the app.
    // An error is reported by its status below.
    if (resp.ok) return { ok: false, error: "The app's answer could not be read." };
  }
  if (resp.ok) return { ok: true, data };
  const code = typeof data.error === "string" ? data.error : "";
  // A refusal may name a specific reason token (e.g. the interlock that
  // stopped an attack); the Devices view words it from that.
  const reason = typeof data.reason === "string" ? data.reason : "";
  return { ok: false, code, reason, error: errorText(code, resp.status), data };
}

/** Send one file as it is. What it is, the receiver finds out. */
export async function sendFile(path, file) {
  let resp;
  try {
    resp = await fetch(path, {
      method: "POST",
      headers: { ...headersFor("POST"), "Content-Type": "application/octet-stream" },
      cache: "no-store",
      body: file,
    });
  } catch {
    return { ok: false, error: "The file did not reach the app." };
  }
  let data = {};
  try {
    data = await resp.json();
  } catch {
    if (resp.ok) return { ok: false, error: "The app's answer could not be read." };
  }
  if (resp.ok) return { ok: true, data };
  const code = typeof data.error === "string" ? data.error : "";
  const reason = typeof data.reason === "string" ? " (" + data.reason.replaceAll("_", " ") + ")" : "";
  // Home Assistant itself refuses a body that is too large for it, with a page of its own.
  return { ok: false, error: errorText(code || (resp.status === 413 ? "payload_too_large" : ""), resp.status) + reason };
}

// A file name the server offered: plain characters only, or none at all.
const SAFE_FILENAME = /^[A-Za-z0-9._-]{1,128}$/;

/**
 * POST for a file and hand it to the browser to save. Nothing is rendered from it.
 * `body`, when given, is sent as JSON (an export's format, profile and filters).
 */
export async function downloadFile(path, fallbackName, body) {
  const init = { method: "POST", headers: headersFor("POST", body), cache: "no-store" };
  if (body !== undefined) init.body = JSON.stringify(body);
  let resp;
  try {
    resp = await fetch(path, init);
  } catch {
    return { ok: false, error: "The request did not reach the app." };
  }
  if (!resp.ok) {
    let code = "";
    try {
      const data = await resp.json();
      code = typeof data.error === "string" ? data.error : "";
    } catch {
      /* reported by status */
    }
    return { ok: false, error: errorText(code, resp.status) };
  }
  let blob;
  try {
    blob = await resp.blob();
  } catch {
    return { ok: false, error: "The download was interrupted." };
  }
  const match = /filename="([^"]+)"/.exec(resp.headers.get("Content-Disposition") || "");
  const name = match && SAFE_FILENAME.test(match[1]) ? match[1] : fallbackName;
  saveBlob(name, new Blob([blob], { type: "application/octet-stream" }));
  const count = (header) => {
    const value = resp.headers.get(header);
    return value !== null && /^\d{1,12}$/.test(value) ? Number(value) : null;
  };
  return {
    ok: true,
    name,
    sha256: resp.headers.get("X-Upload-Sha256") || resp.headers.get("X-Export-Sha256") || "",
    rows: count("X-Export-Rows"),
    matched: count("X-Export-Matched"),
  };
}

export function button(label, onClick, cls) {
  const el = h("button", { class: "btn" + (cls ? " " + cls : ""), text: label, attrs: { type: "button" } });
  el.addEventListener("click", onClick);
  // One press, one action: a browser clicks again and again while Enter is
  // held, which would repeat a command, and arm and confirm in one gesture.
  el.addEventListener("keydown", (event) => {
    if (event.repeat && event.key === "Enter") event.preventDefault();
  });
  return el;
}

/**
 * Run `work` for a button, one run at a time. The button is marked busy, not
 * disabled: a disabled button gives up keyboard focus, and the operator would
 * have to find their place again after every command.
 */
export async function once(el, work) {
  if (busy.has(el)) return;
  const run = {};
  busy.set(el, run);
  el.setAttribute("aria-disabled", "true");
  try {
    await work();
  } finally {
    if (busy.get(el) === run) release(el);
  }
}
const busy = new WeakMap();

/** The button is about something else from now on, and does not wait for what it started. */
export function release(el) {
  busy.delete(el);
  el.removeAttribute("aria-disabled");
}

/** Say a question to whoever does not see the button change. "" takes it back. */
function askAloud(text) {
  const el = document.getElementById("question");
  if (el) el.textContent = text;
}

/**
 * Keep the size of an element until the key or the mouse button that is down now
 * is up again. A press that takes a question back must still meet what it was
 * aimed at: if the words became shorter at once, everything beside them would
 * move away from under the pointer, and there would be no click.
 */
function holdStill(el) {
  const { width, height } = el.getBoundingClientRect();
  el.style.minWidth = width + "px";
  el.style.minHeight = height + "px";
  const ends = ["pointerup", "pointercancel", "keyup"];
  const release = () => {
    for (const end of ends) document.removeEventListener(end, release, true);
    // The click comes right after the end of the press.
    setTimeout(() => {
      el.style.minWidth = "";
      el.style.minHeight = "";
    }, 0);
  };
  for (const end of ends) document.addEventListener(end, release, true);
}

/**
 * A button that asks once more before it acts: the first click arms it, the
 * second runs `onConfirm`. Every run takes its own two clicks: the button is
 * back to its first state before `onConfirm` starts, whatever comes of it.
 *
 * The question has no time limit, because reading it takes some people longer
 * than others. It is taken back by Escape, and when the button loses keyboard
 * focus: by a press elsewhere, or by leaving the page or its tab.
 *
 * `confirmLabel` is the text while armed, or a function that gives it at the
 * moment of arming, for a button whose action depends on a choice. Where it
 * gives "", that choice needs no question and one click acts. Whoever
 * owns that choice calls `el.disarm()` when it changes, so that a
 * confirmation is never spent on something else than it was given for.
 */
export function confirmButton(label, confirmLabel, onConfirm, cls) {
  let armed = false;
  const el = button(label, (event) => {
    if (el.getAttribute("aria-disabled") === "true") return;
    // The second half of a double click is not an answer to the question.
    if (armed && event.detail > 1) return;
    const question = armed ? "" : typeof confirmLabel === "function" ? confirmLabel() : confirmLabel;
    if (question) {
      armed = true;
      el.textContent = question;
      el.classList.add("armed");
      // Safari gives a button no focus when it is clicked, and the loss of it ends the question.
      el.focus({ preventScroll: true });
      askAloud(question + ". Press again to confirm, or Escape to cancel.");
      return;
    }
    el.disarm();
    once(el, onConfirm);
  }, cls);
  el.disarm = () => {
    if (!armed) return;
    armed = false;
    el.textContent = label;
    el.classList.remove("armed");
    askAloud("");
  };
  el.addEventListener("blur", () => {
    if (armed) holdStill(el);
    el.disarm();
  });
  // Safari takes the focus from a button that is pressed, and gives it to what
  // is around it. That is no leaving: it would end the question that is being
  // answered, before the click arrives.
  el.addEventListener("mousedown", (event) => {
    if (armed) event.preventDefault();
  });
  el.addEventListener("keydown", (event) => {
    if (event.key === "Escape") el.disarm();
  });
  return el;
}

export function formatBytes(n) {
  if (typeof n !== "number") return "—";
  if (n < 1024 * 1024) return Math.round(n / 1024) + " KiB";
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MiB";
  return (n / (1024 * 1024 * 1024)).toFixed(2) + " GiB";
}

/** What the uploads and their index take together, of what they may. */
export function storage(counts) {
  return formatBytes(counts.archive_bytes + (counts.index_bytes || 0)) + " of " + formatBytes(counts.max_archive_bytes);
}

/** Format an ISO time for display in the browser's locale; "—" if absent or unreadable. */
export function formatTime(value) {
  if (typeof value !== "string" || value === "") return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function formatNumber(value) {
  return typeof value === "number" ? value.toLocaleString() : "—";
}

/** Hand a blob to the browser as a file to save. */
export function saveBlob(filename, blob) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.setAttribute("href", url);
  link.setAttribute("download", filename);
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
  // The download has its own reference by now; do not keep the document alive.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Hand `text` to the browser as a JSON file to save. */
export function saveAsFile(filename, text) {
  saveBlob(filename, new Blob([text], { type: "application/json" }));
}

const EMPTY = "—";

/** Whether a cell has nothing to say. A meter or a field has no text either, and does. */
function isNothing(content) {
  if (!(content instanceof Node)) return ["", EMPTY].includes(String(content ?? ""));
  if (content.textContent === "") return content.tagName === "SPAN" && !content.children.length;
  return content.textContent === EMPTY;
}

/**
 * A table from column headings and rows of cells (nodes or text).
 *
 * Where its columns do not fit, the stylesheet draws each row as a block of
 * named values: `lead` is the column that says what the row is about, and
 * heads that block. A value that is not there (none, or "—") is left out of it.
 *
 * The roles are given because a browser takes a table's meaning from its
 * layout, which the stylesheet changes.
 */
export function table(headings, rows, caption, { lead = 0 } = {}) {
  // How much room the columns need, by their number (see .table-wrap).
  const room = headings.length > 6 ? " wide" : headings.length < 4 ? " slim" : "";
  const row = (cells) => h("tr", { attrs: { role: "row" } }, cells);
  const cell = (content, column) => {
    // One button or link goes beside the name; more of them get a line of their own.
    const actions = () => (content instanceof Node && content.tagName === "DIV" ? "whole" : "act");
    return h("td", {
      class: column === lead ? "lead" : isNothing(content) ? "none" : headings[column] ? "" : actions(),
      attrs: { role: "cell", "data-label": headings[column] || null },
    }, [content]);
  };
  return h("div", { class: "table-wrap" + room }, [
    h("table", { class: "table records", attrs: { role: "table" } }, [
      caption ? h("caption", { class: "sr-only", text: caption }) : null,
      h("thead", { attrs: { role: "rowgroup" } }, [
        row(headings.map((title) => h("th", { text: title, attrs: { scope: "col", role: "columnheader" } }))),
      ]),
      h("tbody", { attrs: { role: "rowgroup" } }, rows.map((cells) => row(cells.map(cell)))),
    ]),
  ]);
}

/** A card that folds away under a one-line summary. */
export function collapsible(summary, content, open, onToggle) {
  const card = h("details", { class: "card collapsible", attrs: { open: open || null } }, [h("summary", { text: summary }), content]);
  if (onToggle) card.addEventListener("toggle", () => onToggle(card.open));
  return card;
}

/** Bring what has just opened into view: all of it, or its beginning where there is no room for that. */
export function reveal(el) {
  // A header that stays at the top takes its part of the window.
  const taken = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0;
  el.scrollIntoView({ block: el.offsetHeight > window.innerHeight - taken ? "start" : "nearest" });
}

/**
 * Whether the folded navigation is open. Whoever opened it is about to go on:
 * a page that finishes loading behind it must not take the focus, which would
 * close it under their finger.
 */
export function menuOpen() {
  return document.getElementById("nav").classList.contains("open");
}

/** Whether there is room for more than what the page is about: not on a phone, upright or on its side. */
export function roomy() {
  return window.matchMedia("(min-width: 48rem) and (min-height: 32rem)").matches;
}

/** Previous / next paging for a server page {page, pages, total}. */
export function pager(result, onPage) {
  const page = result.page || 1;
  const pages = Math.max(result.pages || 1, 1);
  const prev = button("Previous", () => onPage(page - 1), "secondary");
  const next = button("Next", () => onPage(page + 1), "secondary");
  prev.disabled = page <= 1;
  next.disabled = page >= pages;
  return h("div", { class: "row pager" }, [
    prev,
    h("span", { class: "muted", text: "Page " + page + " of " + pages + " · " + formatNumber(result.total) + " in all" }),
    next,
  ]);
}

/** A labelled form field. */
export function field(label, control) {
  if (!control.id) control.id = "f-" + Math.random().toString(36).slice(2, 10);
  return h("div", { class: "field" }, [h("label", { attrs: { for: control.id }, text: label }), control]);
}

/** A <select> from [value, label] pairs. */
export function select(options, value) {
  const el = h("select", {}, options.map(([v, label]) => h("option", { attrs: { value: v }, text: label })));
  el.value = value === undefined || value === null ? "" : String(value);
  return el;
}

/** What everything heard is sorted into (the receiver's categories.py), what matters first. */
export const GROUPS = {
  trackers: "Trackers",
  cameras: "Cameras and surveillance",
  tools: "Security tools",
  trouble: "Radio trouble",
  air_and_sea: "Aircraft, drones and ships",
  mesh: "Mesh and amateur radio",
  home: "Smart home and sensors",
  personal: "Bluetooth devices",
  networks: "Networks",
  unknown: "Unknown",
};

/** A label for an index value such as BLE or FLOCK_SIGNATURE. */
export function label(value) {
  if (typeof value !== "string" || value === "") return "—";
  return value
    .toLowerCase()
    .split("_")
    .map((word) => (word.length <= 3 ? word.toUpperCase() : word.charAt(0).toUpperCase() + word.slice(1)))
    .join(" ");
}
