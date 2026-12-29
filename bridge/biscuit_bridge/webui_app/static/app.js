// Unified admin UI — shell.
//
// Security posture (enforced by the sub-app CSP; see server.py):
//   * No innerHTML / insertAdjacentHTML / document.write anywhere. All DOM is
//     built with createElement + textContent + setAttribute via the `h` helper,
//     so `require-trusted-types-for 'script'` never trips.
//   * No eval / new Function / inline handlers. The only scripts are this
//     module and the modules it imports (ui.js, biscuits.js, live.js, data.js,
//     mapview.js, map.js, settings.js, setup.js, changes.js, capture.js, findings.js, radio.js),
//     served same-origin. The radio's own pages are modules too, fetched from this
//     app when one of them is opened (radio.js).
//   * External navigation is scheme-checked before any href is set.
//
//   * Every write carries a custom header (see `api`), which the server
//     requires: a cross-site page cannot send it.
//
// The shared helpers (safe DOM, requests, formatting) live in ui.js and the
// wardrive data views in data.js and mapview.js; this file is the shell: navigation, router,
// the live Overview (what opens first: the Biscuits this app can drive and the
// state of this node), upload nodes and the Devices view (control/devices):
// the Biscuits this app's Bluetooth reaches and those Home Assistant
// reaches through its proxies, driven across the full catalogue through
// the integration's gated path (ADR-0016). What they hear (control/live,
// ADR-0028) is in live.js, and what is left to set up in Home Assistant
// (ADR-0034) in setup.js. Settings are in settings.js, the release notes
// ("What's new", ADR-0017) in changes.js, and recording a Biscuit's lines for
// decoder development (ADR-0027) in capture.js. The software radio beside the
// bridge (ADR-0060) has a group of the menu to itself, in radio.js.

import {
  api,
  button,
  confirmButton,
  ERRORS,
  h,
  menuOpen,
  once,
  field,
  release,
  render,
  reveal,
  saveAsFile,
  SEE_DEVICES,
  stat,
  storage,
  table,
  viewHeader,
} from "./ui.js";
import {
  DEVICES_ROUTE,
  isScanning,
  linkState,
  liveRoute,
  localProblem,
  ownLink,
  refusalText,
  remoteProblem,
  scanLabel,
  signalText,
  whyRefused,
} from "./biscuits.js";
import { addBoard, boardsCard, boardsShape } from "./boards.js";
import { DATA_VIEWS } from "./data.js";
import { mapView } from "./mapview.js";
import { liveView } from "./live.js";
import { settingsView } from "./settings.js";
import { restarting, setupHint, setupStep } from "./setup.js";
import { changesView } from "./changes.js";
import { captureView } from "./capture.js";
import { arrivingView } from "./arriving.js";
import { findingsView } from "./findings.js";
import { ownDevicesCard } from "./keeping.js";
import { isRadio, radioIs, radioNav, radioRoute } from "./radio.js";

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
      // Only views that work are listed: a menu item never leads to a page
      // that says it is not built yet.
      { id: "control/devices", label: "Devices", view: devicesView },
      { id: "control/live", label: "Live results", view: liveView },
    ],
  },
  {
    // What wardrive nodes upload to the receiver; a live scan is under Control.
    label: "Wardrive data",
    items: [
      { id: "data/dashboard", label: "Dashboard", view: DATA_VIEWS.dashboard },
      { id: "data/live", label: "Arriving now", view: arrivingView },
      { id: "data/findings", label: "Findings", view: findingsView },
      { id: "data/observations", label: "Observations", view: DATA_VIEWS.observations },
      { id: "data/devices", label: "Device profiles", view: DATA_VIEWS.devices },
      { id: "data/uploads", label: "Uploads", view: DATA_VIEWS.uploads },
      { id: "data/nodes", label: "Upload nodes", view: nodesView },
      { id: "data/map", label: "Map", view: mapView },
      { id: "data/export", label: "Export", view: DATA_VIEWS.export },
      { id: "data/audit", label: "Audit log", view: DATA_VIEWS.audit },
    ],
  },
  {
    label: "System",
    items: [
      { id: "settings", label: "Settings", view: settingsView },
      { id: "system/capture", label: "Capture", view: captureView },
      { id: "system/changes", label: "What's new", view: changesView },
    ],
  },
];

const ROUTES = new Map();
for (const group of NAV) {
  for (const item of group.items) ROUTES.set(item.id, item);
}
const DEFAULT_ROUTE = "overview";
// The radio's group comes after Control, where there is a radio.
const groups = () => [...NAV.slice(0, 2), ...radioNav(), ...NAV.slice(2)];
const NO_BISCUIT = "Home Assistant has no Biscuit set up. Add one there under Settings, Devices and services, The Cookie Jar.";

// ---------------------------------------------------------------------------
// Views
// ---------------------------------------------------------------------------

// What a set-up finding means for the app, by the start of its code.
const FINDING_STOPS = [
  ["HOST-02", "Closes: every page that only administrators may use"],
  ["HOST-03", "Stops: Biscuits in Home Assistant. Closes: every page that only administrators may use"],
  ["HOST-", "Stops nothing, and leaves the app less protected"],
  ["MQTT-", "Stops: publishing to an MQTT broker"],
  ["BLE-", "Stops: this app's own Bluetooth"],
  ["APP-", "Affects: the part of the app named here"],
  ["STO-", "Affects: the upload receiver"],
];

/**
 * What stops the broker connection (MQTT-*) or the app's own Bluetooth
 * (BLE-*), what is wrong with the system itself (HOST-*), that a part of the
 * app had to be started again (APP-*), or that a newer release of the app wrote
 * the receiver's data (STO-*). Each comes with the one action that resolves it
 * and the part it affects, so that nobody configures a broker they do not need
 * to get a scan running.
 * The text comes from the bridge and is set as text, never as markup.
 *
 * `reassure(viaHomeAssistant)` says that a Biscuit Home Assistant reaches
 * needs none of it, unless the system itself is what is listed. That is known a
 * moment later than the findings, so it is kept out of the alert, which would
 * otherwise be announced twice.
 */
function setupCard(findings) {
  const note = h("p", { class: "setup-lead", attrs: { hidden: true }, text: "Your Biscuit works through Home Assistant without this." });
  const el = h("div", { class: "card setup-card" }, [
    h("h2", { class: "setup-title", id: "setup-title", text: "Set-up needed" }),
    note,
    h("div", { attrs: { role: "alert", "aria-labelledby": "setup-title" } }, [
      h("p", { class: "setup-lead", text: "The app is running. What is listed here affects only the part it names." }),
      h(
        "ul",
        { class: "setup-list" },
        findings.map((f) => {
          const stops = FINDING_STOPS.find(([prefix]) => String(f.code).startsWith(prefix));
          return h("li", {}, [
            h("span", { class: "pill warn", text: f.code }),
            stops ? h("span", { class: "muted", text: " " + stops[1] }) : null,
            h("p", { class: "setup-problem", text: f.problem + "." }),
            h("p", {
              class: "setup-fix",
              text: f.fix + (f.rechecked ? "." : ", then restart the app."),
            }),
          ]);
        }),
      ),
    ]),
  ]);
  const aboutHost = findings.some((f) => String(f.code).startsWith("HOST-"));
  return { el, reassure(viaHomeAssistant) { note.hidden = aboutHost || !viaHomeAssistant; } };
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

const OVERVIEW_REFRESH_MS = 5000;

/** One line for one Biscuit: its name, how it is reached and what it is doing (`link` and `scanState` are null when unknown). */
function biscuitRow(name, where, link, scanState, counts) {
  return h("li", { class: "biscuit-row" }, [
    h("div", { class: "biscuit-name" }, [
      h("strong", { text: name }),
      h("span", { class: "muted", text: " " + where }),
    ]),
    h("div", { class: "biscuit-state" }, [
      link ? h("span", { class: "pill " + link[1], text: link[0] }) : null,
      scanState === null ? null : h("span", { class: "pill " + (isScanning(scanState) ? "ok" : ""), text: scanState ? scanLabel(scanState) : "scan not known" }),
      h("span", { class: "muted", text: countsText(counts) }),
    ]),
  ]);
}

/**
 * The Biscuits this app can drive, and the way to the first scan. This is
 * what an operator sees first, so when there is none it says why and what to
 * do, for each of the two ways a Biscuit is reached.
 *
 * The links are built once, the lines above them are redrawn around them, and a
 * link that has been shown stays: a refresh never takes keyboard focus off one.
 */
function biscuitsCard() {
  const body = h("div", {}, [h("p", { class: "placeholder", text: "Loading…" })]);
  const open = h("a", { class: "btn", href: DEVICES_ROUTE, text: "Open Devices" });
  const live = h("a", { class: "btn secondary", href: "#/control/live", text: "Live results", attrs: { hidden: true } });
  const el = h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "Your Biscuits" }),
    body,
    h("div", { class: "row" }, [open, live]),
  ]);

  function update(control, version) {
    if (!control.ok) {
      render(body, h("p", { class: "placeholder", text: control.error }));
      open.textContent = "Open Devices";
      return;
    }
    const remote = control.data.homeassistant || {};
    const local = control.data.local || {};
    const hint = setupHint(remote.setup, version);
    const rows = [];
    const notes = [];

    if (remote.enabled && !remote.reachable) {
      notes.push(h("p", { class: "notice", text: hint || ERRORS[remote.error] || ERRORS.ha_unavailable }));
    } else if (remote.enabled) {
      for (const d of remote.devices || []) {
        rows.push(biscuitRow(d.name, "through Home Assistant", linkState(d), d.scan_state, d.counts));
      }
      if (hint) notes.push(h("p", { class: "notice", text: hint }));
      else if (!rows.length) notes.push(h("p", { class: "muted", text: NO_BISCUIT }));
    }

    if (local.transport === "ble") {
      if (local.connected) {
        rows.push(biscuitRow(local.connected, "on this app's own Bluetooth", ownLink("connected"), local.scan_state, local.counts));
      } else if (local.link.address) {
        rows.push(biscuitRow(local.link.address, "on this app's own Bluetooth", ownLink(local.link.state), null, local.counts));
      } else if ((local.devices || []).length) {
        notes.push(h("p", { class: "muted", text: local.devices.length + " in range of this app's own Bluetooth, not connected. Connect to one under Devices." }));
      } else if (!rows.length && local.problem) {
        notes.push(h("p", { class: "muted", text: "This app's own Bluetooth found none. " + localProblem(local.problem) }));
      }
    } else if (local.transport === "uart") {
      // The bridge only listens on a cable, so there is no link to report.
      rows.push(biscuitRow("Biscuit", "on a serial cable, listening only", null, null, local.counts));
    }
    if (!rows.length && !notes.length) {
      notes.push(h("p", { class: "muted", text: "No Biscuit found yet. The app keeps searching: switch the Biscuit on and bring it within range." }));
    }

    render(body, [rows.length ? h("ul", { class: "biscuit-list" }, rows) : null, ...notes]);
    open.textContent = rows.length ? "Scan and control" : "Open Devices";
    if (rows.length) live.hidden = false;
  }

  return { el, update };
}

function nodeCard(s) {
  const [link, linkClass] = ownLink(s.link);
  const blocked = brokerBlocked(s.setup);
  return [
    h("h2", { class: "card-title", text: "This node" }),
    h("p", { class: "muted", text: "The bridge inside this app: its own radio link and its MQTT broker. A Biscuit reached through Home Assistant is counted above, not here." }),
    h("div", { class: "stat-grid" }, [
      stat("Node", s.name || "—"),
      stat("Version", s.version || "—"),
      stat("Transport", s.transport || "—"),
      // No link is nothing to warn about: the Biscuits can be behind proxies.
      stat("Own link", link, s.link === "disconnected" ? "" : linkClass),
      stat(
        "Broker",
        s.mqtt_connected ? "connected" : blocked ? "set-up needed" : "not connected",
        s.mqtt_connected ? "ok" : "warn",
      ),
      stat("Broker link", linkLabel(s.connection), s.connection && ["local", "plain"].includes(s.connection.tier) ? "warn" : ""),
      stat("Scan", s.scan_state || "idle", s.scan_state && s.scan_state !== "idle" ? "ok" : ""),
      stat("Bluetooth", String(s.counts ? s.counts.bt : 0)),
      stat("Access points", String(s.counts ? s.counts.ap : 0)),
      stat("Wi-Fi clients", String(s.counts ? s.counts.sta : 0)),
      // Weaker sightings are dropped before they are counted.
      stat("Signal floor", signalText(typeof s.min_rssi === "number" ? s.min_rssi : null)),
      stat("Attacks", s.attacks_enabled ? "armed" : "disabled", s.attacks_enabled ? "warn" : ""),
    ]),
  ];
}

async function overviewView(main) {
  const setup = h("div");
  const biscuits = biscuitsCard();
  const node = h("div", { class: "card" }, [h("p", { class: "placeholder", text: "Loading…" })]);
  render(main, [
    ...viewHeader("Overview", "Your Biscuits and this node, kept up to date while this page is open."),
    biscuits.el,
    setup,
    node,
  ]);
  let timer = null;
  let setupShown = "[]";
  let setupNow = null;
  // The last answer of each kind. They arrive separately: this node's own
  // state is there at once, Home Assistant can take seconds.
  let status = null;
  let control = null;

  function draw() {
    // Stop once the operator has moved to another view.
    if (!node.isConnected) return;
    if (status && status.ok) {
      // The findings are an alert: redrawing them unchanged would announce
      // them again to a screen reader on every refresh.
      const findings = Array.isArray(status.data.setup) ? status.data.setup : [];
      const showing = JSON.stringify(findings);
      if (showing !== setupShown) {
        setupNow = findings.length ? setupCard(findings) : null;
        render(setup, setupNow ? setupNow.el : []);
        setupShown = showing;
      }
      render(node, nodeCard(status.data));
    } else if (status) {
      render(node, h("p", { class: "placeholder", text: "Could not load this node's status. " + status.error }));
    }
    if (control) {
      biscuits.update(control, status && status.ok ? status.data.version : "");
      if (setupNow) setupNow.reassure(control.ok && ((control.data.homeassistant || {}).devices || []).length > 0);
    }
  }

  async function load() {
    clearTimeout(timer);
    if (!node.isConnected) return;
    const own = api("GET", "api/overview").then((r) => { status = r; draw(); });
    const both = Promise.all([own, api("GET", "api/control/devices").then((r) => { control = r; draw(); })]);
    both.finally(() => { timer = setTimeout(load, OVERVIEW_REFRESH_MS); });
    // The view is there once this node's own state is.
    await own;
  }
  await load();
}

// ---------------------------------------------------------------------------
// Upload nodes (wardrive receiver credentials)
// ---------------------------------------------------------------------------

// What the receiver's ingest listener serves; shown so an operator can
// configure a node without reading the documentation.
const INGEST_PATH = "/api/biscuit_wardrive/v1/ingest";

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

/** Where a sender has to send to, as far as this page can know it. */
function ingestAddress(port) {
  // What the browser has in its address bar is this machine, unless Home Assistant is
  // reached from outside through somebody else's name.
  const relayed = location.hostname.endsWith(".ui.nabu.casa");
  const host = relayed ? "<address of your Home Assistant at home>" : location.hostname;
  return "https://" + (host.includes(":") && !host.startsWith("[") ? "[" + host + "]" : host) + ":" + port + INGEST_PATH;
}

/** A value to copy, and the button for it. */
function copyRow(name, value, secret) {
  const input = h("input", {
    class: "token-field",
    attrs: { type: "text", readonly: "", "aria-label": name, spellcheck: "false", autocomplete: "off" },
  });
  input.value = value;
  const copied = h("span", { class: "muted", attrs: { role: "status" } });
  const copy = button("Copy", async () => {
    input.select();
    try {
      await navigator.clipboard.writeText(input.value);
      copied.textContent = "Copied.";
    } catch {
      copied.textContent = "Select it and copy it by hand.";
    }
  }, secret ? "" : "secondary");
  return { input, row: h("div", {}, [h("p", { class: "muted", text: name }), h("div", { class: "row" }, [input, copy, copied])]) };
}

/** How a sender knows that it talks to this app and to nobody else. */
function certificateRows(certificate) {
  if (!certificate) return [];
  if (certificate.kind === "ssl") {
    return [h("p", { class: "muted", text: "The receiver uses your own certificate from /ssl. A sender checks it like a website's, so give it the name that is in the certificate, not a number." })];
  }
  return [
    h("p", { class: "muted", text: "The receiver has a certificate of its own, so you need none. It is on no list, so the sender has to be told which one it is: Cookie Jar Phone takes the certificate file, a script the fingerprint." }),
    h("div", { class: "row" }, [button("Save the certificate", () => saveAsFile("cookie-jar-receiver.pem", certificate.pem), "secondary")]),
    copyRow("Fingerprint of its key, for scripts (curl --insecure --pinnedpubkey)", "sha256//" + certificate.key_sha256).row,
    copyRow("SHA-256 of the certificate", certificate.sha256).row,
  ];
}

/** The one-time token panel. The token is held in the DOM only, until dismissed. */
function tokenPanel(issued, nodeName, where, onDismiss) {
  const token = copyRow("Node token", issued.token, true);
  const done = button("I have stored it", () => {
    token.input.value = "";
    onDismiss();
  }, "secondary");
  return h("div", { class: "card token-card", attrs: { role: "alert" } }, [
    h("h2", { class: "card-title", text: "Token for " + nodeName }),
    h("p", { class: "notice", text: "This token is shown once and cannot be shown again. Store it on the node now. If it is lost, rotate the node's token." }),
    token.row,
    where.port
      ? copyRow("Address to send to", ingestAddress(where.port)).row
      : h("p", { class: "muted" }, ["The node sends to ", h("code", { text: INGEST_PATH }), " on this app's upload port, over HTTPS."]),
    h("p", { class: "muted" }, ["A script sends the token in the header ", h("code", { text: "Authorization: Bearer <token>" }), "."]),
    ...certificateRows(where.certificate),
    h("div", { class: "row" }, [done]),
  ]);
}

// Why there is no receiver, by the code that it left, and what to do.
const STOPPED = {
  options_unusable: "One of the receiver's settings cannot be used. Correct it in this app's Configuration tab and start the app again.",
  configuration_refused: "One of the receiver's settings cannot be used. Correct it in this app's Configuration tab and start the app again.",
  certificate_missing: "receiver_certificate is set to ssl, and one of the two files is not there. Set it to own in this app's Configuration tab: the app then makes a certificate, and you need none. Or put both files there.",
  certificate_unusable: "The certificate or its key cannot be used. Set receiver_certificate to own in this app's Configuration tab, or replace both files. Then start the app again.",
  certificate_not_made: "The app could not make its certificate. The disk may be full.",
  state_unusable: "The receiver cannot read its own files. Restore a backup of this app, or report this with the app log.",
  cannot_start: "The receiver could not open its port or its folder.",
  crashed: "The receiver ended by itself. It is started again, but not more than five times in a minute. If this stays, start the app again and report it with the app log.",
};

async function nodesView(main) {
  const statusCard = h("div", { class: "card" }, [h("p", { class: "placeholder", text: "Loading…" })]);
  const tokenSlot = h("div");
  const message = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const listCard = h("div", { class: "card" });
  const formCard = h("div", { class: "card" });
  const own = ownDevicesCard();
  const supportCard = diagnosticsCard();
  supportCard.hidden = true;
  render(main, [
    ...viewHeader("Upload nodes", "Devices and scripts allowed to upload captures to the receiver."),
    statusCard,
    tokenSlot,
    formCard,
    listCard,
    own.card,
    supportCard,
  ]);

  // Where to send to, and the certificate, for whoever gets a token on this page.
  let where = {};
  let controls = [];
  let wasLocked = false;

  const say = (text) => {
    message.textContent = text || "";
  };

  function lockForm(why) {
    for (const control of controls) control.disabled = Boolean(why);
    // What the last action came to stays, unless this is about the form as a whole.
    if (why || wasLocked) say(why);
    wasLocked = Boolean(why);
  }

  /** Look again soon, while this page is open. */
  function again(after = 3000) {
    setTimeout(() => {
      if (statusCard.isConnected) load();
    }, after);
  }

  /** The app starts again with other settings: until it is back nothing answers. */
  async function turn(body, slot) {
    const r = await api("POST", "api/receiver/switch", body);
    if (!r.ok) {
      slot.textContent = r.error;
      return;
    }
    render(statusCard, h("p", { class: "placeholder", text: "The app starts again. This page comes back by itself in about half a minute." }));
    again(15000);
  }

  function portInput(value) {
    const port = h("input", { attrs: { type: "number", min: "1024", max: "65535", step: "1" } });
    port.value = String(value);
    return port;
  }

  function switchOn(s) {
    const told = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
    const port = portInput(s.port || 8443);
    return [
      h("div", { class: "stat-grid" }, [stat("Receiver", "off")]),
      h("p", { text: "The receiver takes what phones, boards and scripts send, during a drive or after it. It needs no certificate and no HTTPS on your Home Assistant: it makes its own." }),
      s.can_switch
        ? h("div", { class: "filters" }, [
          s.port ? null : field("Port on this machine", port),
          h("div", { class: "row" }, [confirmButton("Switch it on", "Confirm: the app starts again", () => turn({ on: true, port: Number(port.value) }, told))]),
        ])
        : h("p", { class: "muted", text: "Turn on receiver_enabled where this app is set up." }),
      told,
    ];
  }

  /** What leads to the receiver, and what is in the way of it. */
  function reachRows(s) {
    const rows = [];
    if (s.certificate && s.certificate.kind === "ssl_missing") {
      rows.push(h("p", { class: "notice", text: "Your certificate in /ssl is gone. Until it is back the receiver uses one of its own, which your senders do not know and refuse. To keep to that one, set receiver_certificate to own and give it to them." }));
    }
    if (s.port) {
      rows.push(copyRow("Address to send to", ingestAddress(s.port)).row);
    } else if (s.can_switch) {
      const told = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
      const port = portInput(8443);
      rows.push(
        h("p", { class: "notice", text: "The receiver runs, but no port of this machine leads to it, so nothing can reach it from outside." }),
        h("div", { class: "filters" }, [
          field("Port on this machine", port),
          h("div", { class: "row" }, [confirmButton("Open the port", "Confirm: the app starts again", () => turn({ on: true, port: Number(port.value) }, told))]),
        ]),
        told,
      );
    }
    const about = certificateRows(s.certificate && s.certificate.kind === "ssl_missing" ? null : s.certificate);
    if (about.length) rows.push(h("details", {}, [h("summary", { text: "What a sender has to know about the certificate" }), ...about]));
    return rows;
  }

  const showToken = (issued, name) => {
    render(tokenSlot, tokenPanel(issued, name, where, () => render(tokenSlot, [])));
    reveal(tokenSlot);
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

  function nodeRow(node, canChange) {
    const base = "api/receiver/nodes/" + encodeURIComponent(node.source_id);
    return [
      h("div", {}, [h("div", { text: node.name }), h("div", { class: "muted mono", text: node.source_id })]),
      h("span", { class: "pill " + (node.enabled ? "ok" : "warn"), text: node.enabled ? "enabled" : "disabled" }),
      node.quota_per_hour + " / hour",
      canChange ? h("div", { class: "actions" }, [
        confirmButton("Rotate token", "Confirm: old token stops working", () =>
          act(api("POST", base + "/rotate"), (issued) => showToken(issued, node.name)), "secondary"),
        button(node.enabled ? "Disable" : "Enable", () =>
          act(api("PATCH", base, { enabled: !node.enabled })), "secondary"),
        confirmButton("Revoke", "Confirm revoke", () => act(api("DELETE", base)), "danger"),
      ]) : "",
    ];
  }

  function renderForm() {
    const name = h("input", { id: "node-name", attrs: { type: "text", maxlength: "64", required: "", autocomplete: "off" } });
    const quota = h("input", { id: "node-quota", attrs: { type: "number", min: "1", max: "10000", step: "1", placeholder: "60" } });
    const register = h("button", { class: "btn", text: "Register", attrs: { type: "submit" } });
    controls = [name, quota, register];
    const form = h("form", {}, [
      h("h2", { class: "card-title", text: "Register a node" }),
      h("div", { class: "filters" }, [
        field("Name", name),
        field("Uploads per hour", quota),
        h("div", { class: "row" }, [register]),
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

  /** Why every upload is refused now, as an error code; "" if none is for that reason. */
  function refusal(st) {
    if (st.index_version || st.nodes_version) return "data_from_newer_release";
    if (st.index_damaged) return "index_damaged";
    if (st.index_being_rebuilt) return "index_being_rebuilt";
    if (st.disk_full) return "not_enough_disk_space";
    if (st.quota_reached) return "archive_quota_exceeded";
    return st.backup_running ? "backup_running" : "";
  }

  async function load() {
    const r = await api("GET", "api/receiver");
    if (!r.ok) {
      render(statusCard, h("p", { class: "placeholder", text: r.error }));
      render(listCard, []);
      return;
    }
    const s = r.data;
    where = { port: s.port, certificate: s.certificate };
    // The form is always here. What it needs is said above it, not found out by its absence.
    formCard.hidden = false;
    lockForm(!s.enabled ? "Switch the receiver on first." : !s.reachable ? "The receiver has to run first." : "");
    if (s.enabled) own.load();
    if (!s.enabled) {
      render(statusCard, switchOn(s));
      listCard.hidden = true;
      supportCard.hidden = true;
      return;
    }
    if (!s.reachable) {
      const why = s.stopped || {};
      render(statusCard, [
        h("div", { class: "stat-grid" }, [stat("Receiver", why.code ? "stopped" : "starting", "warn")]),
        h("p", { text: STOPPED[why.code] || "The receiver is starting. If this stays for more than a minute, the app log says why." }),
        why.text ? h("p", { class: "muted mono", text: why.text }) : null,
      ]);
      listCard.hidden = true;
      supportCard.hidden = true;
      if (!why.code || why.code === "crashed") again();
      return;
    }
    const st = s.status || {};
    const reason = refusal(st);
    const newer = reason === "data_from_newer_release";
    // Without the index, which has the audit log, no node can be changed either.
    const locked = newer || reason === "index_damaged" || reason === "index_being_rebuilt";
    if (locked) lockForm(newer ? "Not until the app is updated." : "Not until the index is there again.");
    listCard.hidden = false;
    supportCard.hidden = false;
    render(statusCard, [h("div", { class: "stat-grid" }, [
      reason ? stat("Receiver", "refusing uploads", "warn") : stat("Receiver", "running", "ok"),
      stat("Nodes", String(s.sources.length)),
      stat("Uploads held", String(st.uploads ?? "—")),
      stat("Observations", String(st.observations ?? "—")),
      stat("Storage used", storage(st)),
      // Without the index nobody knows what is due.
      st.index_version ? stat("Kept for", "nothing is deleted now", "warn") : stat("Kept for", (st.retention_days ?? "—") + " days"),
      stat("Quarantined", String(st.quarantined ?? "—"), st.quarantined ? "warn" : ""),
    ]), reason ? h("p", { class: "placeholder", text: ERRORS[reason] }) : null, ...reachRows(s)]);
    if (!s.sources.length) {
      render(listCard, h("p", { class: "placeholder", text: locked
        ? "No nodes can be shown or registered until " + (newer ? "the app is updated." : "the index is there again.")
        : "No nodes yet. Until one is registered, every upload is refused." }));
      return;
    }
    render(listCard, table(["Node", "State", "Quota", ""], s.sources.map((node) => nodeRow(node, !locked)), "Upload nodes"));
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
// How long "Searching" stays up after Search now: a little over one search.
const SEARCH_NOTE_MS = 12000;
// A few everyday scans offered as one-tap buttons; the full set is in the picker.
const QUICK_SCANS = [
  ["sniffbt_all", "BT scan"],
  ["scan_ap", "Wi-Fi APs"],
  ["scan_all", "Wi-Fi all"],
  ["wardrive", "Wardrive"],
];
function countsText(counts) {
  const c = counts || {};
  return (c.bt || 0) + " Bluetooth · " + (c.ap || 0) + " access points · " + (c.sta || 0) + " Wi-Fi clients";
}

/** What a Biscuit has seen since its scan started, one figure per kind. */
function countStats(counts) {
  const c = counts || {};
  return [
    stat("Bluetooth", String(c.bt || 0)),
    stat("Access points", String(c.ap || 0)),
    stat("Wi-Fi clients", String(c.sta || 0)),
  ];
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

/** What a command does beyond listening, in a sentence each; "" when it only listens. */
function commandEffects(c) {
  return (c.permanent ? " " + c.permanent + ". This cannot be undone, so it is asked first." : "")
    + (c.active ? " It transmits." : "")
    + (c.capture ? " It can capture credential material, such as handshakes or passwords." : "");
}

/**
 * The form that picks one command and gives its arguments: `row` for the
 * page, `about` with what the chosen command does, and `value()`.
 *
 * Every command is named by what it does, then by its catalogue key. What is
 * chosen and typed is also held in `kept` under `id`, so that it is still
 * there when the card around it is rebuilt: a picker that fell back to its
 * first entry would send another command than the one that was chosen.
 * `onChange` is called when another command is chosen.
 */
function commandForm(catalogue, attack, kept, id, trigger, onChange) {
  const groups = byCategory(catalogue, attack);
  const offered = new Map(Object.values(groups).flat().map((c) => [c.key, c]));
  const select = h("select", { attrs: { "aria-label": attack ? "Attack command" : "Command" } },
    Object.keys(groups).sort().map((cat) =>
      h("optgroup", { attrs: { label: cat } }, groups[cat].map((c) =>
        h("option", { text: c.summary + " · " + c.key, attrs: { value: c.key } })))));
  const args = h("input", {
    class: "text-input",
    attrs: { type: "text", autocomplete: "off", "aria-label": attack ? "Attack arguments" : "Command arguments" },
  });
  const about = h("p", { class: "muted", attrs: { role: "status" } });

  const was = kept.get(id);
  if (was && offered.has(was.key)) {
    select.value = was.key;
    args.value = was.args;
  }
  const describe = () => {
    const c = offered.get(select.value);
    if (!c) return;
    const params = c.params || [];
    args.disabled = params.length === 0;
    args.placeholder = params.length ? paramHint(params) : "no arguments";
    const takes = !params.length ? "" : (c.requires_args ? " Needs arguments: " : " Takes arguments: ") + paramHint(params) + ".";
    about.textContent = c.summary + "." + commandEffects(c) + takes;
  };
  const keep = () => kept.set(id, { key: select.value, args: args.value });
  select.addEventListener("change", () => {
    // What was typed was for the command chosen before.
    args.value = "";
    keep();
    describe();
    if (onChange) onChange();
  });
  args.addEventListener("input", () => {
    keep();
    if (onChange) onChange();
  });
  describe();
  return {
    row: h("div", { class: "actions" }, [select, args, trigger]),
    about,
    value: () => ({ key: select.value, args: args.value.trim(), summary: "", permanent: "", ...offered.get(select.value) }),
    clearArgs() {
      args.value = "";
      keep();
    },
  };
}

// How the view stays live without getting in the operator's way: the figures
// of a Biscuit (link, scan, counts, signal) are redrawn in place on every
// refresh, and its controls are left alone. Controls are rebuilt only when
// what they depend on changes (a Biscuit appears, connects, or its attack
// switch flips), never while the operator is typing, choosing or has an attack
// armed, and keyboard focus is put back where it was.

/** Mark a control so that a rebuild can put keyboard focus back on it. */
function keyed(el, key) {
  el.dataset.focusKey = key;
  return el;
}

/** True while the operator is part-way through something a rebuild would throw away, or a command is on its way. */
function busyIn(slot) {
  if (slot.querySelector('.armed, [aria-disabled="true"]')) return true;
  const active = document.activeElement;
  return Boolean(active) && slot.contains(active) && ["INPUT", "SELECT", "TEXTAREA"].includes(active.tagName);
}

/** Replace what `slot` shows, keeping keyboard focus on the same control, or on the card's title when that control is gone. */
function redrawKeepingFocus(slot, content) {
  const active = document.activeElement;
  const key = active && slot.contains(active) ? active.dataset.focusKey || "" : null;
  render(slot, content);
  if (key === null) return;
  const same = key ? [...slot.querySelectorAll("[data-focus-key]")].find((el) => el.dataset.focusKey === key) : null;
  // `slot` holds a whole card, or is a part of one.
  const target = same || (slot.closest(".card") || slot).querySelector(".card-title");
  if (target) target.focus({ preventScroll: true });
}

/**
 * Controls for one Biscuit, which `dev.name` names in every question.
 * `send(key, args, confirm)` returns the api()
 * result, and `why` puts a refusal into words; `id` names the Biscuit in focus
 * keys and in `kept`, which holds what was chosen and typed across a rebuild.
 */
function deviceControls(dev, catalogue, send, say, id, kept, why = refusalText) {
  const children = [];
  const run = (key, args, confirm) => {
    // What is asked for after a Stop can be stopped, whatever became of that one.
    if (key !== "stopscan") release(stop);
    return send(key, args, confirm);
  };
  const offered = new Set(catalogue.map((c) => c.key));
  const asked = (what) => "Confirm for " + dev.name + ": " + what;

  // One-tap everyday scans and a stop.
  const act = (key) => (event) => once(event.currentTarget, async () => {
    say("");
    const r = await run(key, "", "");
    if (!r.ok) say(why(r));
  });
  const quick = (key, label) => keyed(button(label, act(key), "secondary"), id + ":" + key);
  const quickRow = QUICK_SCANS.filter(([key]) => offered.has(key)).map(([key, label]) => quick(key, label));
  const stop = quick("stopscan", "Stop");
  if (offered.has("stopscan")) quickRow.push(stop);
  if (quickRow.length) children.push(h("div", { class: "actions" }, quickRow));

  // The full catalogue of benign commands: pick, give arguments if needed, run.
  // One that changes the Biscuit for good asks first, like an attack.
  const runBenign = keyed(confirmButton("Run", () => {
    const { summary, args, permanent } = benign.value();
    return permanent ? asked(summary + (args ? " (" + args + ")" : "")) : "";
  }, async () => {
    const { key, args, summary, permanent } = benign.value();
    say("");
    const r = await run(key, args, permanent ? key : "");
    if (!r.ok) {
      say(why(r));
      return;
    }
    benign.clearArgs();
    if (permanent) say("Sent to " + dev.name + ": " + summary + ".");
  }, "secondary"), id + ":run");
  const benign = commandForm(catalogue, false, kept, id + ":run", runBenign, runBenign.disarm);
  children.push(benign.row, benign.about);

  // Attacks: only when this Biscuit's master switch is on. Two-step confirm,
  // named after the chosen attack and taken back when the choice changes, and
  // the confirm echoes the key, which is what the gated path requires.
  if (dev.attacks_enabled) {
    const fire = keyed(confirmButton("Run attack", () => asked(attack.value().summary), async () => {
      const { key, args } = attack.value();
      say("");
      const r = await run(key, args, key);
      if (!r.ok) say(why(r)); else attack.clearArgs();
    }, "danger"), id + ":attack");
    const attack = commandForm(catalogue, true, kept, id + ":attack", fire, fire.disarm);
    children.push(h("div", { class: "attack-controls" }, [
      h("p", { class: "attack-lead", text: "Attacks: authorised use only" }),
      h("p", { class: "muted", text: "Only on equipment you own or are explicitly authorised to test. Every run is logged. Each one needs the master switch on, accepted terms and its own confirmation; Home Assistant or the bridge checks all three again." }),
      attack.row,
      attack.about,
    ]));
  }
  return children;
}

/**
 * The status line of one Biscuit's controls, as `{ el, say, text }`. There is
 * one element per Biscuit, moved into the card at every rebuild: what is said
 * by a control of the card before (a refusal that took a while, the end of a
 * search) still reaches the line that is on screen.
 */
function noteLine(notes, id) {
  if (!notes.has(id)) {
    const el = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
    notes.set(id, { el, say: (text) => { el.textContent = text || ""; }, text: () => el.textContent });
  }
  return notes.get(id);
}

/** The way from one Biscuit's controls to what it hears. */
function liveLink(target) {
  return h("div", { class: "row" }, [
    keyed(h("a", { class: "btn", href: liveRoute(target), text: "Live results" }), target + ":live"),
  ]);
}

/** A card's title, which takes focus when the control that had it is gone after a rebuild. */
function cardTitle(text) {
  return h("h2", { class: "card-title", text, attrs: { tabindex: "-1" } });
}

/** What the Home Assistant card's controls depend on; while it is unchanged only figures are redrawn. */
function remoteShape(remote, catalogue) {
  return JSON.stringify([
    Boolean(remote.enabled),
    Boolean(remote.reachable),
    remote.error || "",
    (remote.devices || []).map((d) => [d.device_id, Boolean(d.attacks_enabled), d.topics]),
    catalogue.map((c) => c.key),
    remote.setup || null,
    restarting(),
  ]);
}

/** What a Biscuit said about itself when it came back, in its own words; null when it said nothing. */
function healthTable(health) {
  const rows = Object.entries(health || {});
  if (!rows.length) return null;
  return h("div", {}, [
    h("p", { class: "muted", text: "What the Biscuit said about itself when it came back:" }),
    h("dl", { class: "details" }, rows.flatMap(([name, value]) => [h("dt", { text: name }), h("dd", { text: value })])),
  ]);
}

/** The figures of one Biscuit behind Home Assistant, redrawn on every refresh. */
function remoteFigures(d) {
  const link = linkState(d);
  return [
    h("div", { class: "stat-grid" }, [
      stat("Biscuit", d.name),
      stat("Link", link[0], link[1]),
      stat("Scan", scanLabel(d.scan_state), isScanning(d.scan_state) ? "ok" : ""),
      ...countStats(d.counts),
    ]),
    d.pending && !d.connected ? h("p", { class: "notice", text: d.name + " " + pendingText(d.released_for) }) : null,
    healthTable(d.health),
    h("div", { class: "muted mono", text: d.address + (d.firmware ? " · firmware " + d.firmware : "") }),
    h("div", { class: "muted", text: (PATH_LABELS[d.connection_path] || PATH_LABELS.unknown) + (d.proxy ? " (" + d.proxy + ")" : "") }),
  ];
}

/** The Home Assistant card: `el`, and `update(remote)` for a refresh that leaves its shape unchanged. */
function remoteCard(remote, { catalogue = [], topics = [], version }, refresh, notes, kept) {
  const title = cardTitle("Through Home Assistant");
  const lead = h("p", { class: "muted", text: "Biscuits that Home Assistant reaches through its Bluetooth proxies (The Cookie Jar's integration holds the link). Full control, the same the integration gives; an attack still passes the integration's own safeguards. The figures count what a scan reports; Live results lists the devices themselves." });
  const fixed = (children) => ({ el: h("div", { class: "card" }, children), update() {} });
  if (!remote.enabled) {
    return fixed([title, h("p", { class: "placeholder", text: ERRORS.ha_not_enabled })]);
  }
  const step = setupStep(remote.setup, version, refresh);
  // This is the view that others send to: what there is to do stands above.
  const here = (words) => words.replace(SEE_DEVICES, step ? " The notice above says what to do." : "");
  if (!remote.reachable) {
    const problem = here(restarting() ? ERRORS.ha_restarting : ERRORS[remote.error] || ERRORS.ha_unavailable);
    return fixed([title, lead, step || h("p", { class: "notice", text: problem })]);
  }
  if (!remote.devices.length) {
    return fixed([title, lead, step || h("p", { class: "placeholder", text: NO_BISCUIT })]);
  }
  const figures = new Map();
  /** Why the last command came to nothing: the Biscuit says so only after it was sent. */
  const showProblem = (el, d) => {
    const words = d ? remoteProblem(d.problem) : "";
    if (el.textContent !== words) el.textContent = words;
  };
  const cards = remote.devices.map((d) => {
    const id = "ha:" + d.device_id;
    const note = noteLine(notes, id);
    const run = async (key, args, confirm) => {
      const r = await api("POST", "api/control/devices/ha/" + encodeURIComponent(d.device_id) + "/command", { key, args, confirm });
      refresh();
      return r;
    };
    const why = (r) => here(whyRefused(r, d.topics, topics));
    const live = h("div", {}, remoteFigures(d));
    const problem = h("p", { class: "notice", attrs: { role: "status" } });
    showProblem(problem, d);
    figures.set(d.device_id, { live, problem });
    return h("section", { class: "subcard", attrs: { "aria-label": d.name } }, [live, liveLink(id), note.el, problem, ...deviceControls(d, catalogue, run, note.say, id, kept, why)]);
  });
  return {
    el: h("div", { class: "card" }, [title, lead, step, h("div", { class: "subcards" }, cards)]),
    update(next) {
      const now = new Map((next.devices || []).map((d) => [d.device_id, d]));
      for (const [deviceId, { live, problem }] of figures) {
        const d = now.get(deviceId);
        showProblem(problem, d);
        // Only while a rebuild is held back: never leave old figures standing.
        render(live, d ? remoteFigures(d) : h("p", { class: "notice", text: here(next.reachable ? ERRORS.ha_device_not_found : ERRORS[next.error] || ERRORS.ha_unavailable) }));
      }
    },
  };
}

/** What the local card's controls depend on; while it is unchanged only figures are redrawn. */
function localShape(local, catalogue) {
  return JSON.stringify([
    local.transport,
    local.connected,
    local.link.state,
    local.link.address,
    Boolean(local.attacks_enabled),
    catalogue.map((c) => c.key),
  ]);
}

/**
 * The Biscuits this app's own Bluetooth has found: `el`, and `update(local)`.
 *
 * Kept apart from the controls of the connected one, so that a Biscuit coming
 * into range or going out of it leaves those alone. The rows are drawn again
 * only when others are listed or another is connected; names and signal
 * change in place.
 */
function foundTable(id, connect) {
  const el = h("div");
  const cells = new Map();
  let shown = "";

  function draw(local, devices) {
    cells.clear();
    redrawKeepingFocus(el, devices.length ? table(["Biscuit", "Signal", ""], devices.map((d) => {
      const name = h("div");
      const signal = h("span");
      cells.set(d.address, { name, signal });
      return [
        h("div", {}, [name, h("div", { class: "muted mono", text: d.address })]),
        // In an element of its own: it is filled in below, and again and again.
        h("span", {}, [signal]),
        d.address === local.connected
          ? h("span", { class: "pill ok", text: "connected" })
          : keyed(button("Connect", (event) => once(event.currentTarget, () => connect(d.address)), "secondary"), id + ":connect:" + d.address),
      ];
    }), "Biscuits in range") : []);
  }

  function update(local) {
    // By address: the order they were found in changes from search to search.
    const devices = [...local.devices].sort((a, b) => a.address.localeCompare(b.address));
    const shape = JSON.stringify([local.connected, devices.map((d) => d.address)]);
    if (shape !== shown) {
      draw(local, devices);
      shown = shape;
    }
    for (const d of devices) {
      const cell = cells.get(d.address);
      cell.name.textContent = d.name || "Biscuit";
      cell.signal.textContent = signalText(d.rssi);
    }
  }
  return { el, update };
}

/** What the app is about to do about a Biscuit that it is not connected to now; "" for nothing. */
function waitingText(link) {
  if (link.state === "reconnecting") {
    return "Connecting to " + link.address + " again. The app keeps trying by itself, at least once a minute.";
  }
  if (link.state === "pending") return link.address + " " + pendingText(link.released_for);
  return "";
}

/** The card for this app's own Bluetooth: `el`, and `update(local)` for a refresh that leaves its shape unchanged. */
function localCard(local, catalogue, refresh, notes, kept) {
  const id = "local";
  const note = noteLine(notes, id);
  const say = note.say;
  const post = async (body) => {
    const r = await api("POST", "api/control/devices/local/command", body);
    setTimeout(refresh, 800);
    return r;
  };
  // For this Biscuit only: by the time it is sent the app may hold another.
  const run = (key, args, confirm) => post({ command: "run", key, args, confirm, address: local.connected });
  const children = [
    cardTitle("This app's Bluetooth"),
    h("p", { class: "muted", text: "Biscuits in range of the Bluetooth adapter of the machine this app runs on. The figures count the access points, Bluetooth devices and Wi-Fi clients that a scan reports, and those reports go to your MQTT broker. Live results lists the devices themselves, and whatever else a scan finds." }),
    note.el,
  ];
  if (local.transport !== "ble") {
    const serial = h("div");
    const updateSerial = (next) => render(serial, h("div", { class: "stat-grid" }, countStats(next.counts)));
    updateSerial(local);
    return {
      el: h("div", { class: "card" }, [
        cardTitle("On a serial cable"),
        h("p", { class: "muted", text: "This app listens to a Biscuit on a serial cable: it lists, counts and publishes what the Biscuit reports. A cable carries no commands, so start scans on the Biscuit itself, or reach it over Bluetooth." }),
        serial,
        liveLink("local"),
      ]),
      update: updateSerial,
    };
  }
  const live = h("div");
  // A command is queued, so why it failed is known only later: a connect that
  // timed out, an error the Biscuit sent back. It is shown here when it is.
  const problem = h("p", { class: "notice", attrs: { role: "status" } });
  children.push(problem);
  // The app searches by itself every so often; this asks for a search now.
  const search = keyed(button("Search now", (event) => once(event.currentTarget, async () => {
    say("");
    const r = await post({ command: "discover" });
    if (!r.ok) {
      say(refusalText(r));
      return;
    }
    const searching = "Searching. Biscuits in range appear here within a few seconds.";
    say(searching);
    // A search is over in seconds; do not leave the line saying otherwise.
    setTimeout(() => { if (note.text() === searching) say(""); }, SEARCH_NOTE_MS);
  }), "secondary"), id + ":discover");
  /** A button that changes the link: `body` is the command it sends. */
  const linkButton = (label, body) => keyed(button(label, (event) => once(event.currentTarget, async () => {
    say("");
    const r = await post(body);
    if (!r.ok) say(refusalText(r));
  }), "secondary"), id + ":" + body.command);
  if (local.connected) {
    children.push(live, liveLink("local"));
    children.push(h("div", { class: "row" }, [
      linkButton("Disconnect", { command: "disconnect" }),
      // It takes one connection at a time, so the phone app has to wait for this one.
      local.link.restores ? linkButton("Release for 10 minutes", { command: "release" }) : null,
      search,
    ]));
    const own = local.devices.find((d) => d.address === local.connected);
    const name = (own && own.name) || local.connected;
    children.push(...deviceControls({ ...local, name }, catalogue, run, say, id + ":" + local.connected, kept));
  }
  const waiting = h("p", { class: "notice", attrs: { role: "status" } });
  if (!local.connected && local.link.address) {
    const released = local.link.state === "pending";
    children.push(waiting, h("div", { class: "row" }, [
      released ? linkButton("Connect now", { command: "connect", address: local.link.address }) : null,
      linkButton(released ? "Do not take it back" : "Stop trying", { command: "disconnect" }),
    ]));
  }
  const found = foundTable(id, async (address) => {
    say("");
    const r = await post({ command: "connect", address });
    if (!r.ok) say(refusalText(r));
  });
  const none = h("p", { class: "placeholder" });
  children.push(found.el, none);
  if (!local.connected) children.push(h("div", { class: "row" }, [search]));

  const el = h("div", { class: "card" }, children);

  function update(next) {
    if (local.connected) {
      // A question about a Biscuit that has gone is not one any more.
      if (next.connected !== local.connected) for (const each of el.querySelectorAll(".armed")) each.disarm();
      render(live, next.connected === local.connected
        ? [
          h("div", { class: "stat-grid" }, [
            stat("Connected to", next.connected, "ok"),
            stat("Scan", scanLabel(next.scan_state), isScanning(next.scan_state) ? "ok" : ""),
            ...countStats(next.counts),
          ]),
          healthTable(next.health),
        ]
        // Only while a rebuild is held back: never leave old figures standing.
        : h("p", { class: "notice", text: "No longer connected to " + local.connected + "." }));
    }
    const text = waitingText(next.link);
    if (waiting.textContent !== text) waiting.textContent = text;
    found.update(next);
    const listed = Boolean(next.connected) || next.devices.length > 0;
    // While a Biscuit is connected a failed search does not matter.
    const relevant = next.connected && next.problem.startsWith("discover: ") ? "" : next.problem;
    const words = listed ? localProblem(relevant) : "";
    if (problem.textContent !== words) problem.textContent = words;
    problem.hidden = !words;
    // With a Biscuit it waits for, only what is wrong is worth a line.
    none.hidden = listed || (next.link.address && !next.problem);
    none.textContent = next.problem
      ? (next.link.address ? "" : "None found. ") + localProblem(next.problem)
      : "None found yet. The app keeps searching by itself; Search now looks straight away.";
  }
  update(local);
  return { el, update };
}

async function devicesView(main) {
  const staleSlot = h("div");
  const heldSlot = h("div");
  const remoteSlot = h("div");
  const localSlot = h("div", {}, [h("div", { class: "card" }, [h("p", { class: "placeholder", text: "Loading…" })])]);
  const boardsSlot = h("div");
  const adding = addBoard(() => load());
  adding.el.hidden = true;
  render(main, [
    ...viewHeader("Devices", "Every device this app can drive: Biscuits in range of its own Bluetooth or behind Home Assistant's, and other boards."),
    staleSlot,
    heldSlot,
    remoteSlot,
    localSlot,
    boardsSlot,
    adding.el,
    h("p", { class: "muted", text: "What a scan sees can be personal data. Use it only within an authorised scope, and keep it no longer than you need." }),
  ]);
  // Kept across a rebuild of a card, per Biscuit: its status line, and the
  // command chosen and arguments typed in each of its forms.
  const notes = new Map();
  const kept = new Map();
  const drawn = {}; // per slot: the card on screen and the shape it was built for
  let last = null; // the latest answer
  let timer = null;

  /** Bring one slot up to date; true when its controls have to wait for the operator. */
  function draw(name, slot, shape, build, data) {
    const was = drawn[name];
    if (was && was.shape === shape) {
      was.card.update(data);
      return false;
    }
    // Part-way through typing, choosing, an armed attack or a command: the
    // controls wait for the operator. The figures do not.
    if (was && busyIn(slot)) {
      was.card.update(data);
      return true;
    }
    const card = build();
    redrawKeepingFocus(slot, card.el);
    drawn[name] = { shape, card };
    return false;
  }

  /** Show or clear a notice above the cards. Said once, not on every round: it is announced to a screen reader. */
  function notice(slot, text) {
    if (slot.textContent !== text) render(slot, text ? h("p", { class: "notice", text, attrs: { role: "status" } }) : []);
  }

  function drawRemote(data) {
    const { homeassistant, catalogue = [] } = data;
    return draw("remote", remoteSlot, remoteShape(homeassistant, catalogue), () => remoteCard(homeassistant, data, load, notes, kept), homeassistant);
  }

  function show(r) {
    if (!r.ok) {
      if (!drawn.local) {
        render(localSlot, h("div", { class: "card" }, [h("p", { class: "placeholder", text: r.error })]));
      } else if (restarting()) {
        // As it should be: Home Assistant passes this page's requests on. The
        // card says so in place of the button that asked for the restart.
        drawRemote(last);
        notice(staleSlot, "Not refreshed while Home Assistant restarts. What is shown below may be out of date.");
      } else {
        // Never leave old figures looking current: say that they are not.
        notice(staleSlot, "Not refreshed. " + r.error + " What is shown below may be out of date.");
      }
      return;
    }
    notice(staleSlot, "");
    last = r.data;
    const catalogue = last.catalogue || [];
    const local = last.local;
    const { boards } = last;
    adding.el.hidden = !boards || boards.read_only;
    if (boards) adding.update(boards);
    const held = [
      boards ? draw("boards", boardsSlot, boardsShape(boards), () => boardsCard(boards, load, { notes: (id) => noteLine(notes, id), keyed, cardTitle }), boards) : false,
      drawRemote(last),
      draw("local", localSlot, localShape(local, catalogue), () => localCard(local, catalogue, load, notes, kept), local),
    ];
    notice(heldSlot, held.includes(true) ? "Something has changed. The controls below are brought up to date when you have finished with them." : "");
  }

  async function load() {
    clearTimeout(timer);
    // Stop refreshing once the operator has moved to another view.
    if (!remoteSlot.isConnected) return;
    const r = await api("GET", "api/control/devices");
    if (!remoteSlot.isConnected) return;
    try {
      show(r);
    } finally {
      clearTimeout(timer);
      timer = setTimeout(load, DEVICES_REFRESH_MS);
    }
  }
  await load();
}

// ---------------------------------------------------------------------------
// Navigation + router
// ---------------------------------------------------------------------------

function buildNav(navEl, activeId) {
  const built = groups().map((group) => {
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
  render(navEl, built);
}

/**
 * The route and its parameters: "#/data/observations?radio_type=BLE". `id` is the route's
 * place in the menu, which for a page of the radio is not all of its address.
 */
function currentRoute() {
  const raw = (location.hash || "").replace(/^#\/?/, "");
  const cut = raw.indexOf("?");
  const id = cut < 0 ? raw : raw.slice(0, cut);
  const params = new URLSearchParams(cut < 0 ? "" : raw.slice(cut + 1));
  const route = ROUTES.get(id) || radioRoute(id);
  return route ? { id: route.id, route, params } : { id: DEFAULT_ROUTE, route: ROUTES.get(DEFAULT_ROUTE), params: new URLSearchParams() };
}

/**
 * What the wardrive data views show while the receiver is off: one
 * explanation, instead of each view's own form with an error in it. These
 * views hold uploads, not live scans, and nobody should set up a receiver to
 * look for the results of one.
 */
function receiverOffView(label) {
  return [
    ...viewHeader(label, "What wardrive nodes upload to this app."),
    h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "The upload receiver is off" }),
      h("p", { text: "A wardrive node is a device that records while you travel and uploads its files here afterwards. These pages show those files. Scanning with a Biscuit does not need them." }),
      h("p", { class: "muted", text: "To receive uploads, or to add a file here yourself, switch the receiver on under Upload nodes." }),
      h("div", { class: "row" }, [h("a", { class: "btn", href: "#/data/nodes", text: "Upload nodes" }), h("a", { class: "btn", href: DEVICES_ROUTE, text: "Scan with a Biscuit" })]),
    ]),
  ];
}

let navigations = 0;
// What the page that is shown has to end when it is left, if it said so.
let leavePage = null;

async function routeTo(main, navEl) {
  const { id, route, params } = currentRoute();
  const mine = ++navigations;
  const current = () => mine === navigations;
  buildNav(navEl, id);
  // Each visit draws into an element of its own. A view that is still waiting
  // for an answer when the operator moves on then draws where nobody looks,
  // not over the page they are on, and must not take their focus either.
  const page = h("div");
  let view = route.view;
  if (id.startsWith("data/")) {
    const receiver = await api("GET", "api/receiver");
    if (!current()) return;
    // Where it can be switched on is no place to say only that it is off.
    if (id !== "data/nodes" && receiver.ok && receiver.data.enabled === false) view = () => receiverOffView(route.label);
  }
  if (leavePage) leavePage();
  leavePage = null;
  render(main, page);
  // A page that keeps something going says how it ends. If it says so after it was left,
  // that is now.
  const visit = { onLeave: (end) => (current() ? (leavePage = end) : end()) };
  const result = view(page, params, visit);
  // A view either renders into the page itself (async, live) or returns nodes.
  if (result && result.then) {
    await result;
  } else if (result) {
    render(page, result);
  }
  if (!current()) return;
  // A view may have put the focus on one of its own controls on purpose.
  if (!page.contains(document.activeElement) && !menuOpen()) main.focus({ preventScroll: false });
  document.title = "The Cookie Jar — " + route.label;
}

/** What the app says about itself when the page opens: its name, and whether it has a radio. */
async function loadNodeName(statusEl) {
  // Not fatal when it fails: the header label is cosmetic, and the radio's pages are missing.
  const r = await api("GET", "api/overview");
  if (!r.ok) return false;
  const s = r.data;
  statusEl.textContent = [s.name || "node", s.transport, s.version ? "version " + s.version : ""]
    .filter(Boolean)
    .join(" · ");
  return radioIs(s.radio);
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

function main() {
  const view = document.getElementById("view");
  const nav = document.getElementById("nav");
  const status = document.getElementById("node-status");
  const known = loadNodeName(status);
  // With large text the name takes two lines. What keeps clear of it asks for
  // the height it has.
  const header = document.querySelector(".app-header");
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--header-now", header.offsetHeight + "px");
  }).observe(header);
  // On a narrow screen the navigation is folded behind the Menu button (the
  // stylesheet decides when); it folds again once a view has been chosen.
  const toggle = document.getElementById("nav-toggle");
  const setMenu = (open) => {
    nav.classList.toggle("open", open);
    toggle.setAttribute("aria-expanded", String(open));
  };
  toggle.addEventListener("click", () => setMenu(!nav.classList.contains("open")));
  // It lies over the page, so it also goes away as a menu does: with Escape,
  // or by a press or the focus anywhere else.
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !nav.classList.contains("open")) return;
    setMenu(false);
    toggle.focus();
  });
  const elsewhere = (event) => {
    if (nav.classList.contains("open") && !nav.contains(event.target) && !toggle.contains(event.target)) setMenu(false);
  };
  document.addEventListener("pointerdown", elsewhere);
  document.addEventListener("focusin", elsewhere);
  const go = () => {
    setMenu(false);
    return routeTo(view, nav);
  };
  window.addEventListener("hashchange", go);
  // Choosing the page one is already on changes no address, so no route.
  nav.addEventListener("click", (event) => {
    if (event.target.closest("a")) setMenu(false);
  });
  // The skip link's target is an element, not a route: following it as a link
  // would leave the page.
  document.querySelector(".skip-link").addEventListener("click", (event) => {
    event.preventDefault();
    view.focus();
  });
  if (!location.hash) location.replace("#/" + DEFAULT_ROUTE);
  // An address of the radio means nothing before the app has said whether it has one. Every
  // other page is shown at once, and the menu gets the radio's group when that is known.
  if (isRadio(location.hash.replace(/^#\/?/, ""))) known.then(go);
  else go().then(() => known).then((radio) => radio && buildNav(nav, currentRoute().id));
}

main();
