// Unified admin UI — shell.
//
// Security posture (enforced by the sub-app CSP; see server.py):
//   * No innerHTML / insertAdjacentHTML / document.write anywhere. All DOM is
//     built with createElement + textContent + setAttribute via the `h` helper,
//     so `require-trusted-types-for 'script'` never trips.
//   * No eval / new Function / inline handlers. This file is the only script,
//     served same-origin.
//   * External navigation is scheme-checked before any href is set.
//
//   * Every write carries a custom header (see `api`), which the server
//     requires: a cross-site page cannot send it.
//
// Scope so far: the shell (nav, router, settings skeleton), a live read-only
// Overview, management of the receiver's upload nodes, and the release notes
// (changes.js). Other control/* and data/* views arrive in later stages.

"use strict";

import { changesView } from "./changes.js";

// ---------------------------------------------------------------------------
// Safe DOM
// ---------------------------------------------------------------------------

const SAFE_URL = /^(https?:|mailto:)/i;

/** Build an element. props: {text, class, attrs:{}, href}. Never uses HTML-string sinks. */
function h(tag, props = {}, children = []) {
  const el = document.createElement(tag);
  if (props.class) el.className = props.class;
  if (props.id) el.id = props.id;
  if (typeof props.text === "string") el.textContent = props.text;
  if (props.attrs) {
    for (const [k, v] of Object.entries(props.attrs)) {
      if (v !== null && v !== undefined) el.setAttribute(k, String(v));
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
    if (kid === null || kid === undefined) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

/** Replace all children of `parent` with `nodes` (no HTML-string clearing). */
function render(parent, nodes) {
  parent.replaceChildren(...(Array.isArray(nodes) ? nodes : [nodes]));
}

// ---------------------------------------------------------------------------
// Information architecture (one nav; control/* + data/* + system)
// ---------------------------------------------------------------------------

const NAV = [
  {
    label: null,
    items: [{ id: "overview", label: "Overview", view: overviewView }],
  },
  {
    label: "Control",
    items: [
      { id: "control/devices", label: "Devices", view: stageView("Control · Devices", "control/devices") },
      { id: "control/scan", label: "Scan", view: stageView("Control · Scan", "control/scan") },
      { id: "control/catalogue", label: "Catalogue", view: stageView("Control · Catalogue", "control/catalogue") },
      { id: "control/attacks", label: "Attacks", view: stageView("Control · Attacks", "control/attacks") },
    ],
  },
  {
    label: "Data",
    items: [
      { id: "data/dashboard", label: "Dashboard", view: stageView("Data · Dashboard", "data/dashboard") },
      { id: "data/observations", label: "Observations", view: stageView("Data · Observations", "data/observations") },
      { id: "data/uploads", label: "Uploads", view: stageView("Data · Uploads", "data/uploads") },
      { id: "data/nodes", label: "Upload nodes", view: nodesView },
      { id: "data/map", label: "Map", view: stageView("Data · Map", "data/map") },
      { id: "data/export", label: "Export", view: stageView("Data · Export", "data/export") },
    ],
  },
  {
    label: "System",
    items: [
      { id: "settings", label: "Settings", view: settingsView },
      { id: "system/changes", label: "What's new", view: changesView({ h, render, viewHeader }) },
    ],
  },
];

const ROUTES = new Map();
for (const group of NAV) {
  for (const item of group.items) ROUTES.set(item.id, item);
}
const DEFAULT_ROUTE = "overview";

// ---------------------------------------------------------------------------
// Views
// ---------------------------------------------------------------------------

function viewHeader(title, lead) {
  return [
    h("h1", { class: "view-title", text: title }),
    lead ? h("p", { class: "view-lead", text: lead }) : null,
  ];
}

/** A clearly-labelled placeholder for a view that lands in a later stage. */
function stageView(title, ns) {
  return function () {
    return [
      ...viewHeader(title),
      h("div", { class: "card" }, [
        h("p", { class: "placeholder" }, [
          "This view arrives in a later implementation stage, behind ",
          h("code", { text: ns }),
          ". The shell, navigation and security baseline are in place now.",
        ]),
      ]),
    ];
  };
}

function stat(label, value, pillClass) {
  return h("div", { class: "stat" }, [
    h("div", { class: "stat-label", text: label }),
    pillClass
      ? h("div", { class: "stat-value" }, [h("span", { class: "pill " + pillClass, text: value })])
      : h("div", { class: "stat-value", text: value }),
  ]);
}

// What stops the broker connection (MQTT-*) or the Bluetooth transport
// (BLE-*), each with the one action that resolves it. The text comes from the
// bridge and is set as text, never as markup. Nothing is shown when there is
// nothing to do.
function setupCard(findings) {
  if (!Array.isArray(findings) || findings.length === 0) return [];
  return [
    h("div", { class: "card setup-card", attrs: { role: "alert" } }, [
      h("h2", { class: "setup-title", text: "Set-up needed" }),
      h("p", {
        class: "setup-lead",
        text: "The app is running, but what is listed here stops part of it until it is resolved.",
      }),
      h(
        "ul",
        { class: "setup-list" },
        findings.map((f) =>
          h("li", {}, [
            h("span", { class: "pill warn", text: f.code }),
            h("p", { class: "setup-problem", text: f.problem + "." }),
            h("p", {
              class: "setup-fix",
              text: f.fix + (f.rechecked ? "." : ", then restart the app."),
            }),
          ]),
        ),
      ),
    ]),
  ];
}

// Whether a set-up finding stops the broker connection (rather than, say,
// the Bluetooth transport).
function brokerBlocked(findings) {
  return Array.isArray(findings) && findings.some((f) => String(f.code).startsWith("MQTT-"));
}

// How the broker connection is protected, in the operator's words. "local"
// is plain MQTT that stays inside the host, "plain" plain MQTT across the
// local network: neither is encrypted, and that is said wherever the
// connection is shown.
function linkLabel(connection) {
  const tier = connection ? connection.tier : "";
  if (tier === "tls-mutual") return "TLS, client certificate";
  if (tier === "tls") return "TLS, verified";
  if (tier === "local") {
    return connection.shared_account
      ? "inside this host, not encrypted, shared account"
      : "inside this host, not encrypted";
  }
  if (tier === "plain") return "across the local network, NOT encrypted";
  return "—";
}

async function overviewView(main) {
  render(main, [
    ...viewHeader("Overview", "Live status of this node."),
    h("div", { id: "overview-setup" }),
    h("div", { class: "card", id: "overview-card" }, [
      h("p", { class: "placeholder", text: "Loading…" }),
    ]),
  ]);
  const card = main.querySelector("#overview-card");
  const setup = main.querySelector("#overview-setup");
  try {
    const resp = await fetch("api/overview", { headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error("status " + resp.status);
    const s = await resp.json();
    const connected = Boolean(s.connected);
    const blocked = brokerBlocked(s.setup);
    render(setup, setupCard(s.setup));
    render(card, [
      h("div", { class: "stat-grid" }, [
        stat("Node", s.name || "—"),
        stat("Transport", s.transport || "—"),
        stat("Connection", connected ? "connected" : "not connected", connected ? "ok" : ""),
        stat(
          "Broker",
          s.mqtt_connected ? "connected" : blocked ? "set-up needed" : "not connected",
          s.mqtt_connected ? "ok" : "warn",
        ),
        stat("Broker link", linkLabel(s.connection), s.connection && ["local", "plain"].includes(s.connection.tier) ? "warn" : ""),
        stat("Scan", s.scan_state || "idle", s.scan_state && s.scan_state !== "idle" ? "ok" : ""),
        stat("Bluetooth", String(s.counts ? s.counts.bt : 0)),
        stat("Access points", String(s.counts ? s.counts.ap : 0)),
        stat("Stations", String(s.counts ? s.counts.sta : 0)),
        stat("Attacks", s.attacks_enabled ? "armed" : "disabled", s.attacks_enabled ? "warn" : ""),
      ]),
    ]);
  } catch (err) {
    render(card, [
      h("p", { class: "placeholder", text: "Could not load node status (" + err.message + ")." }),
    ]);
  }
}

// ---------------------------------------------------------------------------
// Upload nodes (wardrive receiver credentials)
// ---------------------------------------------------------------------------

// What the receiver's ingest listener serves; shown so an operator can
// configure a node without reading the documentation.
const INGEST_PATH = "/api/biscuit_wardrive/v1/ingest";

const NODE_ERRORS = {
  invalid_name: "Give the node a name of 1 to 64 printable characters.",
  invalid_quota: "The quota must be a whole number from 1 to 10000 uploads per hour.",
  invalid_enabled: "That change was not understood.",
  no_changes: "Nothing to change.",
  source_not_found: "That node no longer exists.",
  maximum_sources: "The receiver already has its maximum number of nodes.",
  state_not_written: "The receiver could not save the change. Nothing was changed.",
  receiver_not_enabled: "The receiver is not enabled in this app's configuration.",
  receiver_unavailable: "The receiver is not answering. Check the app log.",
  receiver_bad_response: "The receiver gave an answer this page does not understand.",
  receiver_error: "The receiver reported an error. Check the app log.",
};

/** Call the admin API. Writes carry the header the server requires of them. */
async function api(method, path, body) {
  const headers = { Accept: "application/json" };
  const init = { method, headers, cache: "no-store" };
  if (method !== "GET") headers["X-Cookie-Jar-Request"] = "1";
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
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
    /* an empty or non-JSON answer is reported by status below */
  }
  if (resp.ok) return { ok: true, data };
  const code = typeof data.error === "string" ? data.error : "";
  return { ok: false, error: NODE_ERRORS[code] || "The request was refused (" + resp.status + ")." };
}

function button(label, onClick, cls) {
  const el = h("button", { class: "btn" + (cls ? " " + cls : ""), text: label, attrs: { type: "button" } });
  el.addEventListener("click", onClick);
  return el;
}

/** A button that asks once more before it acts: first click arms, second runs. */
function confirmButton(label, confirmLabel, onConfirm, cls) {
  let armed = false;
  let timer = null;
  const el = button(label, () => {
    if (!armed) {
      armed = true;
      el.textContent = confirmLabel;
      el.classList.add("armed");
      timer = setTimeout(() => {
        armed = false;
        el.textContent = label;
        el.classList.remove("armed");
      }, 5000);
      return;
    }
    clearTimeout(timer);
    el.disabled = true;
    onConfirm();
  }, cls);
  return el;
}

function formatBytes(n) {
  if (typeof n !== "number") return "—";
  if (n < 1024 * 1024) return Math.round(n / 1024) + " KiB";
  return (n / (1024 * 1024)).toFixed(1) + " MiB";
}

/** Hand `text` to the browser as a file to save. Nothing is rendered from it. */
function saveAsFile(filename, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "application/json" }));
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

/** Support diagnostics for the receiver: a file safe to attach to a bug report. */
function diagnosticsCard() {
  const note = h("span", { class: "muted", attrs: { role: "status", "aria-live": "polite" } });
  const download = button("Download support diagnostics", async () => {
    download.disabled = true;
    note.textContent = "";
    const r = await api("POST", "api/receiver/diagnostics");
    download.disabled = false;
    if (!r.ok) {
      note.textContent = r.error;
      return;
    }
    saveAsFile("cookie-jar-receiver-diagnostics.json", JSON.stringify(r.data, null, 2) + "\n");
    note.textContent = r.data.receiver && r.data.receiver.audited
      ? "Saved. The receiver recorded this in its audit trail."
      : "Saved. The receiver could not record this in its audit trail: check the app log.";
  }, "secondary");
  return h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "Support diagnostics" }),
    h("p", { class: "muted", text: "Settings, versions, counts and sizes, for a bug report. It holds nothing from an upload (no device address, network name or position), no node name or token, and no path or address of this machine. It is made when you ask and is not kept by the app." }),
    h("div", { class: "row" }, [download, note]),
  ]);
}

/** The one-time token panel. The token is held in the DOM only, until dismissed. */
function tokenPanel(issued, nodeName, onDismiss) {
  const field = h("input", {
    class: "token-field",
    attrs: { type: "text", readonly: "", "aria-label": "Node token", spellcheck: "false", autocomplete: "off" },
  });
  field.value = issued.token;
  const copied = h("span", { class: "muted", attrs: { role: "status" } });
  const copy = button("Copy", async () => {
    field.select();
    try {
      await navigator.clipboard.writeText(field.value);
      copied.textContent = "Copied.";
    } catch {
      copied.textContent = "Select the token and copy it by hand.";
    }
  });
  const done = button("I have stored it", () => {
    field.value = "";
    onDismiss();
  }, "secondary");
  return h("div", { class: "card token-card", attrs: { role: "alert" } }, [
    h("h2", { class: "card-title", text: "Token for " + nodeName }),
    h("p", { class: "notice", text: "This token is shown once and cannot be shown again. Store it on the node now. If it is lost, rotate the node's token." }),
    h("div", { class: "row" }, [field, copy, copied]),
    h("p", { class: "muted" }, [
      "The node uploads with the header ",
      h("code", { text: "Authorization: Bearer <token>" }),
      " to ",
      h("code", { text: INGEST_PATH }),
      " on this app's upload port, over HTTPS.",
    ]),
    h("div", { class: "row" }, [done]),
  ]);
}

async function nodesView(main) {
  const statusCard = h("div", { class: "card" }, [h("p", { class: "placeholder", text: "Loading…" })]);
  const tokenSlot = h("div");
  const message = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const listCard = h("div", { class: "card" });
  const formCard = h("div", { class: "card" });
  const supportCard = diagnosticsCard();
  supportCard.hidden = true;
  render(main, [
    ...viewHeader("Upload nodes", "Devices and scripts allowed to upload captures to the receiver."),
    statusCard,
    tokenSlot,
    formCard,
    listCard,
    supportCard,
  ]);

  const say = (text) => {
    message.textContent = text || "";
  };
  const showToken = (issued, name) => {
    render(tokenSlot, tokenPanel(issued, name, () => render(tokenSlot, [])));
    tokenSlot.scrollIntoView({ block: "nearest" });
  };

  async function act(result, onOk) {
    const r = await result;
    if (!r.ok) {
      say(r.error);
    } else {
      say("");
      if (onOk) onOk(r.data);
    }
    await load();
  }

  function nodeRow(node) {
    const base = "api/receiver/nodes/" + encodeURIComponent(node.source_id);
    return h("tr", {}, [
      h("td", {}, [h("div", { text: node.name }), h("div", { class: "muted mono", text: node.source_id })]),
      h("td", {}, [h("span", { class: "pill " + (node.enabled ? "ok" : "warn"), text: node.enabled ? "enabled" : "disabled" })]),
      h("td", { text: node.quota_per_hour + " / hour" }),
      h("td", { class: "actions" }, [
        confirmButton("Rotate token", "Confirm: old token stops working", () =>
          act(api("POST", base + "/rotate"), (issued) => showToken(issued, node.name)), "secondary"),
        button(node.enabled ? "Disable" : "Enable", () =>
          act(api("PATCH", base, { enabled: !node.enabled })), "secondary"),
        confirmButton("Revoke", "Confirm revoke", () => act(api("DELETE", base)), "danger"),
      ]),
    ]);
  }

  function renderForm() {
    const name = h("input", { id: "node-name", attrs: { type: "text", maxlength: "64", required: "", autocomplete: "off" } });
    const quota = h("input", { id: "node-quota", attrs: { type: "number", min: "1", max: "10000", step: "1", placeholder: "60" } });
    const form = h("form", { class: "node-form" }, [
      h("h2", { class: "card-title", text: "Register a node" }),
      h("div", { class: "row" }, [
        h("label", { attrs: { for: "node-name" }, text: "Name" }),
        name,
        h("label", { attrs: { for: "node-quota" }, text: "Uploads per hour" }),
        quota,
        h("button", { class: "btn", text: "Register", attrs: { type: "submit" } }),
      ]),
      message,
    ]);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const body = { name: name.value };
      if (quota.value !== "") body.quota_per_hour = Number(quota.value);
      act(api("POST", "api/receiver/nodes", body), (issued) => {
        showToken(issued, body.name.trim());
        name.value = "";
        quota.value = "";
      });
    });
    render(formCard, form);
  }

  async function load() {
    const r = await api("GET", "api/receiver");
    if (!r.ok) {
      render(statusCard, h("p", { class: "placeholder", text: r.error }));
      render(listCard, []);
      return;
    }
    const s = r.data;
    if (!s.enabled) {
      render(statusCard, h("p", { class: "placeholder", text: "The receiver is not enabled. Turn it on in this app's configuration to accept uploads from nodes." }));
      formCard.hidden = true;
      listCard.hidden = true;
      supportCard.hidden = true;
      return;
    }
    if (!s.reachable) {
      render(statusCard, [
        h("div", { class: "stat-grid" }, [stat("Receiver", "not answering", "warn")]),
        h("p", { class: "placeholder", text: "The receiver is enabled but not answering. It may still be starting, or it refused its configuration: check the app log." }),
      ]);
      formCard.hidden = true;
      listCard.hidden = true;
      supportCard.hidden = true;
      return;
    }
    formCard.hidden = false;
    listCard.hidden = false;
    supportCard.hidden = false;
    const st = s.status || {};
    render(statusCard, h("div", { class: "stat-grid" }, [
      stat("Receiver", "running", "ok"),
      stat("Nodes", String(s.sources.length)),
      stat("Uploads held", String(st.uploads ?? "—")),
      stat("Observations", String(st.observations ?? "—")),
      stat("Archive", formatBytes(st.archive_bytes) + " of " + formatBytes(st.max_archive_bytes)),
      stat("Kept for", (st.retention_days ?? "—") + " days"),
      stat("Quarantined", String(st.quarantined ?? 0), st.quarantined ? "warn" : ""),
    ]));
    if (!s.sources.length) {
      render(listCard, h("p", { class: "placeholder", text: "No nodes yet. Until one is registered, every upload is refused." }));
      return;
    }
    render(listCard, h("table", { class: "table" }, [
      h("thead", {}, [h("tr", {}, [
        h("th", { text: "Node", attrs: { scope: "col" } }),
        h("th", { text: "State", attrs: { scope: "col" } }),
        h("th", { text: "Quota", attrs: { scope: "col" } }),
        h("th", { text: "Actions", attrs: { scope: "col" } }),
      ])]),
      h("tbody", {}, s.sources.map(nodeRow)),
    ]));
  }

  renderForm();
  await load();
}

function settingsView() {
  return [
    ...viewHeader("Settings", "One place for both halves of the platform."),
    h("div", { class: "card" }, [
      h("p", { class: "placeholder" }, [
        "Settings groups (node, privacy, map tiles, attack authorisation, data ",
        "retention) are wired up as each domain lands. Add-on options remain the ",
        "source of truth; this surface reflects and, where safe, edits them.",
      ]),
    ]),
  ];
}

// ---------------------------------------------------------------------------
// Navigation + router
// ---------------------------------------------------------------------------

function buildNav(navEl, activeId) {
  const groups = NAV.map((group) => {
    const children = [];
    if (group.label) children.push(h("div", { class: "nav-group-label", text: group.label }));
    for (const item of group.items) {
      const link = h("a", {
        class: "nav-link",
        href: "#/" + item.id,
        text: item.label,
      });
      if (item.id === activeId) link.setAttribute("aria-current", "page");
      children.push(link);
    }
    return h("div", { class: "nav-group" }, children);
  });
  render(navEl, groups);
}

function currentRouteId() {
  const raw = (location.hash || "").replace(/^#\/?/, "");
  return ROUTES.has(raw) ? raw : DEFAULT_ROUTE;
}

async function routeTo(main, navEl) {
  const id = currentRouteId();
  const route = ROUTES.get(id);
  buildNav(navEl, id);
  const result = route.view(main);
  // A view either renders into `main` itself (async, live) or returns nodes.
  if (result && result.then) {
    await result;
  } else if (result) {
    render(main, result);
  }
  main.focus({ preventScroll: false });
  document.title = "The Cookie Jar — " + route.label;
}

async function loadNodeName(statusEl) {
  try {
    const resp = await fetch("api/overview", { headers: { Accept: "application/json" } });
    if (!resp.ok) return;
    const s = await resp.json();
    statusEl.textContent = (s.name || "node") + " · " + (s.transport || "");
  } catch {
    /* non-fatal; header label is cosmetic */
  }
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

function main() {
  const view = document.getElementById("view");
  const nav = document.getElementById("nav");
  const status = document.getElementById("node-status");
  loadNodeName(status);
  const go = () => routeTo(view, nav);
  window.addEventListener("hashchange", go);
  if (!location.hash) location.replace("#/" + DEFAULT_ROUTE);
  go();
}

main();
