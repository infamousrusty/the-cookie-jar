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
// Overview, management of the receiver's upload nodes, and the Devices view:
// the Biscuits this app's Bluetooth reaches and those Home Assistant reaches
// through its proxies, with the passive scans only (ADR-0016). Other
// control/* and data/* views arrive in later stages.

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
      { id: "control/devices", label: "Devices", view: devicesView },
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
  // Devices view (api/control/devices)
  bad_request: "That command is not offered here.",
  unknown_device: "That Biscuit is no longer in range.",
  ha_not_enabled: "This app is not running under Home Assistant.",
  device_not_found: "Home Assistant no longer has that Biscuit.",
  biscuit_unreachable: "Home Assistant could not reach that Biscuit. Check that a proxy with active connections can hear it.",
  command_refused: "The Biscuit Recon integration refused that command.",
  integration_missing: "The Biscuit Recon integration is not installed or not loaded in Home Assistant, or is older than this app.",
  ha_unauthorized: "Home Assistant refused this app's access.",
  ha_unavailable: "Home Assistant is not answering.",
  ha_bad_response: "Home Assistant gave an answer this page does not understand.",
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
  const reason = typeof data.reason === "string" ? data.reason : "";
  return {
    ok: false,
    code,
    reason,
    error: NODE_ERRORS[code] || "The request was refused (" + resp.status + ").",
  };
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

// ---------------------------------------------------------------------------
// Devices (control/devices): this app's Bluetooth and Home Assistant's proxies
// ---------------------------------------------------------------------------
// Full control of every Biscuit, the same it has through the integration
// (ADR-0016). Benign commands run at once; an attack is offered only when the
// Biscuit's master switch is on, is confirmed in two steps, and is gated again
// (terms + switch + confirm) by the integration or the runner. This view is a
// second admin surface, not a weaker path.

const PATH_LABELS = { proxy: "through a proxy", local: "Home Assistant's own adapter", unknown: "path not known yet" };
const DEVICES_REFRESH_MS = 5000;
// A few everyday scans offered as one-tap buttons; the full set is in the picker.
const QUICK_SCANS = [
  ["sniffbt_all", "BT scan"],
  ["scan_ap", "Wi-Fi APs"],
  ["scan_all", "Wi-Fi all"],
  ["wardrive", "Wardrive"],
];
// Friendly text for the shared core's refusal tokens (api() passes `reason`).
const REFUSALS = {
  terms_not_accepted: "The usage terms have not been accepted for this Biscuit.",
  attacks_disabled: "Attacks are switched off for this Biscuit. Turn the master switch on first.",
  attack_requires_confirm: "Confirm the attack to run it.",
  unknown_key: "That command is not in the catalogue.",
  args_required: "That command needs arguments.",
  bad_value: "One of the arguments is not valid.",
  value_too_long: "An argument is too long.",
  empty_value: "An argument is empty.",
  duplicate_param: "An argument is given twice.",
  unknown_param: "That command does not take one of those arguments.",
  malformed_args: "The arguments are malformed.",
  not_connected: "Connect to the Biscuit first.",
  refused: "The command was refused.",
};

function scanLabel(state) {
  return state && state !== "idle" ? "running " + state : "idle";
}

function countsText(counts) {
  const c = counts || {};
  return (c.bt || 0) + " Bluetooth · " + (c.ap || 0) + " access points · " + (c.sta || 0) + " stations";
}

/** The message a refused run shows: the specific interlock when we have it. */
function refusalText(r) {
  if (r.code === "command_refused" && r.reason) return REFUSALS[r.reason] || r.error;
  return r.error;
}

function byCategory(catalogue, attack) {
  const groups = {};
  for (const c of catalogue) {
    if (!!c.attack !== attack) continue;
    (groups[c.category] = groups[c.category] || []).push(c);
  }
  return groups;
}

/** A one-line hint of a command's operator-settable params, or "" if none. */
function paramHint(params) {
  if (!params || !params.length) return "";
  return params
    .map((p) => {
      const value = p.allowed && p.allowed.length ? p.allowed.join("|") : "<" + p.kind + ">";
      return p.name + "=" + value + (p.required ? "" : "?");
    })
    .join(", ");
}

/** A command picker grouped by category, with per-key arg metadata. */
function commandPicker(catalogue, attack) {
  const groups = byCategory(catalogue, attack);
  const needsArgs = {};
  const paramsByKey = {};
  const optgroups = Object.keys(groups).sort().map((cat) =>
    h("optgroup", { attrs: { label: cat } }, groups[cat].map((c) => {
      needsArgs[c.key] = !!c.requires_args;
      paramsByKey[c.key] = c.params || [];
      return h("option", {
        text: c.key + (c.requires_args ? " — needs args" : paramsByKey[c.key].length ? " — takes args" : ""),
        attrs: { value: c.key },
      });
    })));
  const select = h("select", { attrs: { "aria-label": attack ? "Attack command" : "Command" } }, optgroups);
  return { select, needsArgs, paramsByKey };
}

/** Controls for one Biscuit. `run(key, args, confirm)` returns the api() result. */
function deviceControls(dev, catalogue, run, say) {
  const children = [];
  const offered = new Set(catalogue.map((c) => c.key));

  // One-tap everyday scans and a stop.
  const act = (key) => async (event) => {
    const el = event.currentTarget;
    el.disabled = true;
    say("");
    const r = await run(key, "", "");
    el.disabled = false;
    if (!r.ok) say(refusalText(r));
  };
  const quickRow = QUICK_SCANS.filter(([key]) => offered.has(key)).map(([key, label]) =>
    button(label, act(key), "secondary"));
  if (offered.has("stopscan")) quickRow.push(button("Stop", act("stopscan"), "secondary"));
  if (quickRow.length) children.push(h("div", { class: "actions" }, quickRow));

  // The full catalogue of benign commands: pick, give arguments if needed, run.
  const picker = commandPicker(catalogue, false);
  const args = h("input", {
    class: "text-input",
    attrs: { type: "text", "aria-label": "Command arguments" },
  });
  const syncArgs = () => {
    const key = picker.select.value;
    const params = picker.paramsByKey[key] || [];
    args.disabled = params.length === 0;
    args.placeholder = params.length ? paramHint(params) : "no arguments";
  };
  picker.select.addEventListener("change", syncArgs);
  syncArgs();
  const runBenign = button("Run", async (event) => {
    const el = event.currentTarget;
    el.disabled = true;
    say("");
    const r = await run(picker.select.value, args.value.trim(), "");
    el.disabled = false;
    if (!r.ok) say(refusalText(r)); else args.value = "";
  }, "secondary");
  children.push(h("div", { class: "actions" }, [picker.select, args, runBenign]));

  // Attacks: only when this Biscuit's master switch is on. Two-step confirm,
  // and the confirm echoes the key, which is what the gated path requires.
  if (dev.attacks_enabled) {
    const atk = commandPicker(catalogue, true);
    const atkArgs = h("input", {
      class: "text-input",
      attrs: { type: "text", "aria-label": "Attack arguments" },
    });
    const syncAtk = () => {
      const params = atk.paramsByKey[atk.select.value] || [];
      atkArgs.disabled = params.length === 0;
      atkArgs.placeholder = params.length ? paramHint(params) : "no arguments";
    };
    atk.select.addEventListener("change", syncAtk);
    syncAtk();
    const fire = confirmButton("Run attack", "Confirm attack", async () => {
      const key = atk.select.value;
      say("");
      const r = await run(key, atkArgs.value.trim(), key);
      fire.disabled = false;
      fire.textContent = "Run attack";
      fire.classList.remove("armed");
      if (!r.ok) say(refusalText(r)); else atkArgs.value = "";
    }, "danger");
    children.push(h("div", { class: "attack-controls" }, [
      h("p", { class: "muted", text: "Offensive. Needs the master switch on, accepted terms, and a confirmation each time; Home Assistant or the bridge checks all three again." }),
      h("div", { class: "actions" }, [atk.select, atkArgs, fire]),
    ]));
  }
  return children;
}

function remoteCard(remote, catalogue, refresh) {
  const title = h("h2", { class: "card-title", text: "Through Home Assistant" });
  const lead = h("p", { class: "muted", text: "Biscuits that Home Assistant reaches through its Bluetooth proxies (the Biscuit Recon integration). Full control, the same the integration gives; an attack still passes the integration's own safeguards." });
  if (!remote.enabled) {
    return h("div", { class: "card" }, [title, h("p", { class: "placeholder", text: NODE_ERRORS.ha_not_enabled })]);
  }
  if (!remote.reachable) {
    return h("div", { class: "card" }, [title, lead,
      h("p", { class: "notice", text: NODE_ERRORS[remote.error] || NODE_ERRORS.ha_unavailable })]);
  }
  if (!remote.devices.length) {
    return h("div", { class: "card" }, [title, lead,
      h("p", { class: "placeholder", text: "Home Assistant has no Biscuit set up. Add one in Settings, Devices and services, Biscuit Recon." })]);
  }
  const cards = remote.devices.map((d) => {
    const message = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
    const say = (text) => { message.textContent = text || ""; };
    const run = async (key, args, confirm) => {
      const r = await api("POST", "api/control/devices/ha/" + encodeURIComponent(d.device_id) + "/command", { key, args, confirm });
      refresh();
      return r;
    };
    const link = d.available ? ["online", "ok"] : d.connected ? ["connected, quiet", "warn"] : ["not connected", "warn"];
    return h("div", { class: "subcard" }, [
      h("div", { class: "stat-grid" }, [
        stat("Biscuit", d.name),
        stat("Link", link[0], link[1]),
        stat("Scan", scanLabel(d.scan_state), d.scan_state !== "idle" ? "ok" : ""),
        stat("Seen", countsText(d.counts)),
      ]),
      h("div", { class: "muted mono", text: d.address + (d.firmware ? " · firmware " + d.firmware : "") }),
      h("div", { class: "muted", text: (PATH_LABELS[d.connection_path] || PATH_LABELS.unknown) + (d.proxy ? " (" + d.proxy + ")" : "") }),
      message,
      ...deviceControls(d, catalogue, run, say),
    ]);
  });
  return h("div", { class: "card" }, [title, lead, ...cards]);
}

function localCard(local, catalogue, refresh) {
  const message = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const say = (text) => { message.textContent = text || ""; };
  const post = async (body) => {
    const r = await api("POST", "api/control/devices/local/command", body);
    setTimeout(refresh, 800);
    return r;
  };
  const run = (key, args, confirm) => post({ command: "run", key, args, confirm });
  const children = [
    h("h2", { class: "card-title", text: "This app's Bluetooth" }),
    h("p", { class: "muted", text: "Biscuits in range of the Bluetooth adapter of the machine this app runs on." }),
    message,
  ];
  if (local.transport !== "ble") {
    children.push(h("p", { class: "placeholder", text: "This app reads a Biscuit over a serial cable, not Bluetooth." }));
    return h("div", { class: "card" }, children);
  }
  if (local.connected) {
    children.push(h("div", { class: "stat-grid" }, [
      stat("Connected to", local.connected, "ok"),
      stat("Scan", scanLabel(local.scan_state), local.scan_state !== "idle" ? "ok" : ""),
      stat("Seen", countsText(local.counts)),
    ]));
    children.push(h("div", { class: "row" }, [
      button("Disconnect", async () => {
        const r = await post({ command: "disconnect" });
        if (!r.ok) say(refusalText(r));
      }, "secondary"),
    ]));
    children.push(...deviceControls(local, catalogue, run, say));
  }
  if (local.devices.length) {
    children.push(h("table", { class: "table" }, [
      h("thead", {}, [h("tr", {}, ["Biscuit", "Signal", ""].map((t) => h("th", { text: t, attrs: { scope: "col" } })))]),
      h("tbody", {}, local.devices.map((d) => h("tr", {}, [
        h("td", {}, [h("div", { text: d.name || "Biscuit" }), h("div", { class: "muted mono", text: d.address })]),
        h("td", { text: d.rssi === null ? "—" : d.rssi + " dBm" }),
        h("td", {}, [d.address === local.connected ? h("span", { class: "pill ok", text: "connected" })
          : button("Connect", async () => {
            const r = await post({ command: "connect", address: d.address });
            if (!r.ok) say(refusalText(r));
          }, "secondary")]),
      ]))),
    ]));
  } else if (!local.connected) {
    children.push(h("p", { class: "placeholder", text: local.problem
      ? "None found. The last search reported: " + local.problem
      : "None found yet. The app searches every few seconds." }));
  }
  return h("div", { class: "card" }, children);
}

async function devicesView(main) {
  const remoteSlot = h("div");
  const localSlot = h("div", {}, [h("div", { class: "card" }, [h("p", { class: "placeholder", text: "Loading…" })])]);
  render(main, [
    ...viewHeader("Devices", "Every Biscuit this app can drive: in range of its own Bluetooth, or connected to Home Assistant through a proxy."),
    remoteSlot,
    localSlot,
  ]);
  let timer = null;
  async function load() {
    clearTimeout(timer);
    // Stop refreshing once the operator has moved to another view.
    if (!main.contains(remoteSlot)) return;
    const r = await api("GET", "api/control/devices");
    if (!main.contains(remoteSlot)) return;
    if (!r.ok) {
      render(localSlot, h("div", { class: "card" }, [h("p", { class: "placeholder", text: r.error })]));
    } else {
      const catalogue = r.data.catalogue || [];
      // Keep a control the operator is using: only redraw when nothing has focus inside.
      if (!remoteSlot.contains(document.activeElement)) render(remoteSlot, remoteCard(r.data.homeassistant, catalogue, load));
      if (!localSlot.contains(document.activeElement)) render(localSlot, localCard(r.data.local, catalogue, load));
    }
    timer = setTimeout(load, DEVICES_REFRESH_MS);
  }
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
