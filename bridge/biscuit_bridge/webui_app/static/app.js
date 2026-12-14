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
// Stage 1 scope: the shell (nav, router, settings skeleton) and a live,
// read-only Overview. Control/* and data/* views arrive in later stages.

"use strict";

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
      { id: "data/map", label: "Map", view: stageView("Data · Map", "data/map") },
      { id: "data/export", label: "Export", view: stageView("Data · Export", "data/export") },
    ],
  },
  {
    label: "System",
    items: [{ id: "settings", label: "Settings", view: settingsView }],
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

async function overviewView(main) {
  render(main, [
    ...viewHeader("Overview", "Live status of this node."),
    h("div", { class: "card", id: "overview-card" }, [
      h("p", { class: "placeholder", text: "Loading…" }),
    ]),
  ]);
  const card = main.querySelector("#overview-card");
  try {
    const resp = await fetch("api/overview", { headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error("status " + resp.status);
    const s = await resp.json();
    const connected = Boolean(s.connected);
    render(card, [
      h("div", { class: "stat-grid" }, [
        stat("Node", s.name || "—"),
        stat("Transport", s.transport || "—"),
        stat("Connection", connected ? "connected" : "not connected", connected ? "ok" : ""),
        stat("Broker", s.mqtt_connected ? "connected" : "not connected", s.mqtt_connected ? "ok" : "warn"),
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
