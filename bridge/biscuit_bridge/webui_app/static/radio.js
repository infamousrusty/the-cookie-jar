// The radio's part of the interface (ADR-0060).
//
// The radio is a platform of its own with pages of its own (assets/radio/…), which it also
// shows by itself where it does not run inside this app. Here they are pages of the app.
// This module has their place in the menu and the page that sets the radio up. When somebody
// opens one of the radio's pages it fetches them, tells them where they are, and keeps what
// they have in common: the connection, the sound, and who is there. Until then nothing of
// the radio is loaded.
//
// The rules of the interface hold for those pages too (ui.js), and they take its helpers
// from the same file.

import { api, button, confirmButton, field, h, once, placeholder, render, setText, viewHeader } from "./ui.js";

const BASE = "radio/";
// As the radio names its own pages (assets/radio/desk.js). A test compares the two.
export const RADIO_PAGES = [
  ["receivers", "Receivers"],
  ["scanner", "Scanner"],
  ["activity", "Activity"],
  ["decoders", "Decoders"],
  ["recordings", "Recordings"],
  ["bookmarks", "Bookmarks"],
  ["bands", "Band plans"],
  ["hardware", "Hardware"],
];
const SETUP = { id: BASE + "setup", label: "Set up", view: setupView };

// "none" where the app has no radio to offer, else "off" or "on" (api/overview).
let state = "none";

/** Take what the app says about its radio; true if that is news. */
export function radioIs(now) {
  const next = now === "on" || now === "off" ? now : "none";
  const changed = next !== state;
  state = next;
  return changed;
}

/** Whether this address is one of the radio's. */
export const isRadio = (id) => id.startsWith(BASE);

/** The radio's group of the menu, if there is one. */
export function radioNav() {
  if (state === "none") return [];
  const pages = state === "on" ? RADIO_PAGES.map(([name, label]) => ({ id: BASE + name, label })) : [];
  return [{ label: "Radio", items: [...pages, SETUP] }];
}

/**
 * The page at an address of the radio, or null. `id` is its place in the menu: the console
 * of one radio belongs to Receivers, and has no entry of its own.
 */
export function radioRoute(id) {
  if (!isRadio(id) || state === "none") return null;
  // While the radio is off its pages do not exist, and the way to them is this one.
  if (id === SETUP.id || state === "off") return SETUP;
  const address = id.slice(BASE.length);
  const name = address.split("/")[0];
  const entry = name === "console" ? RADIO_PAGES[0] : RADIO_PAGES.find(([page]) => page === name);
  if (!entry) return null;
  return {
    id: BASE + entry[0],
    label: name === "console" ? "Radio console" : entry[1],
    view: (root, _params, visit) => pageView(root, address, visit),
  };
}

// ---------------------------------------------------------------------------
// Setting it up: which stick, and whether at all
// ---------------------------------------------------------------------------

const LOOK_AGAIN_MS = 5000;
const ASK_AGAIN_MS = 3000;
// The app is back within half a minute. After this long it is not coming by itself.
const RESTART_MS = 3 * 60 * 1000;

// The port that is proposed for radios on other machines (radio_sticks.py).
const USUAL_PORT = 8444;

const REFUSALS = {
  radio_port_taken: "Something else on this machine uses that port. Choose another one.",
  radio_stick_gone: "That stick is no longer plugged in.",
  radio_changing: "The app is already starting again.",
  radio_not_changed: "Home Assistant did not take the change, so nothing was changed. The app's log says why.",
  radio_not_offered: "This app has no radio to switch on.",
};

const socketText = (place) => "USB socket " + place;

// While the app starts again because somebody asked it to here: the run that was asked to end,
// and until when to wait for the next. It outlasts the page that asked, because the menu has to
// follow whatever is open by then.
let leaving = null;

/** Wait for the next run of the app, and load everything anew when it answers. */
async function awaitNextRun() {
  while (leaving) {
    await new Promise((resolve) => { setTimeout(resolve, ASK_AGAIN_MS); });
    const r = await api("GET", "api/radio");
    if (r.ok && r.data.run !== leaving.run) return void location.reload();
    // The same run, and it is not on its way out: the Supervisor has refused.
    if ((r.ok && r.data.leaving === false) || Date.now() > leaving.until) leaving = null;
  }
}

function stickRow(stick, on, given, choose) {
  const inUse = on && stick.place === given;
  return h("li", { class: "biscuit-row" }, [
    h("div", { class: "biscuit-name" }, [
      h("strong", { text: stick.name }),
      h("span", { class: "muted", text: " " + [stick.serial ? "serial " + stick.serial : "", socketText(stick.place)].filter(Boolean).join(", ") }),
    ]),
    h("div", { class: "biscuit-state" }, [
      inUse
        ? h("span", { class: "pill ok", text: "in use" })
        : confirmButton(on && given ? "Use this one instead" : "Use this stick", "Press again: the app starts again", () => choose(stick.place), "secondary"),
    ]),
  ]);
}

/** Whether other machines may bring their radios, and the way to change it. */
function gateLines(gate, on, change) {
  if (!gate.open) {
    const port = h("input", { attrs: { type: "number", min: 1024, max: 65535, step: 1, value: USUAL_PORT } });
    return [
      h("p", { text: "A small computer near the antenna, or a gateway, can bring its radios into this app. It calls the app over HTTPS, at a port of the machine that runs Home Assistant. That port is closed now." }),
      h("div", { class: "filters" }, [field("Port", port)]),
      h("div", { class: "row" }, [
        confirmButton("Open the port", "Press again: the app starts again", () => port.reportValidity() && change("api/radio/gate/open", { port: port.valueAsNumber }), "secondary"),
      ]),
    ];
  }
  return [
    gate.port
      ? h("p", { text: "Port " + gate.port + " is open for them. Nobody gets in there without a text that works once, and your yes." })
      : h("p", { class: "notice", text: "They may join, but Home Assistant gives the app no port for them. Set one in the app's Configuration tab, under Network, and start the app again." }),
    h("div", { class: "row" }, [
      on && state === "on" ? h("a", { class: "btn", href: "#/" + BASE + "hardware", text: "Add a machine" }) : null,
      confirmButton("Close the port", "Press again: the app starts again", () => change("api/radio/gate/close"), "secondary"),
    ]),
    h("p", { class: "muted", text: "Machines that have joined stay known while it is closed, and come back when it is open again." }),
  ];
}

async function setupView(main) {
  const machines = h("div");
  const body = h("div", {}, [placeholder("Loading…")]);
  const said = h("p", { class: "notice", attrs: { role: "status", hidden: true } });
  const say = (text) => {
    setText(said, text);
    said.hidden = !text;
  };
  render(main, [
    ...viewHeader("Radio", "A software radio inside this app: a USB stick with an RTL2832U chip shows what is on the air around it. It receives, and never transmits."),
    h("div", { class: "card" }, [h("h2", { class: "card-title", text: "The stick" }), said, body]),
    h("div", { class: "card" }, [h("h2", { class: "card-title", text: "Radios on other machines" }), machines]),
    h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "What choosing a stick does" }),
      h("p", { text: "The app starts again, which takes about half a minute. For that time its own Bluetooth link to a Biscuit drops, and comes back by itself." }),
      h("p", { text: "Home Assistant then opens this one stick to the app, and nothing else on USB. The stick is known by the socket it is in: in another socket it has to be chosen again." }),
      h("p", { class: "muted", text: "Taken out while the app runs, the radio waits for it; after a minute the app lets go of it, and has to start again to use it. Taken out while the app is stopped, Home Assistant does not start the app until the stick is back in its socket, or until radio_stick is cleared in the app's Configuration tab." }),
    ]),
  ]);
  let timer = null;
  // The run of the app that has answered last.
  let run = "";
  // Whether this page says that the app is starting again.
  let waiting = false;
  // What is drawn. The same again is left as it is, with the focus and a press that waits
  // for its second one.
  let drawn = "";

  function draw(about) {
    const sticks = Array.isArray(about.sticks) ? about.sticks : [];
    const chosen = typeof about.place === "string" ? about.place : "";
    const given = typeof about.given === "string" ? about.given : "";
    const on = about.state === "on";
    const gate = about.gate || { open: false, port: null };
    run = about.run;
    const showing = JSON.stringify([on, chosen, given, sticks, gate]);
    if (showing === drawn) return;
    drawn = showing;
    const lines = [];
    if (on) {
      const there = sticks.some((stick) => stick.place === chosen);
      if (there && chosen === given) lines.push(h("p", { text: "The radio is on." }));
      else if (there) lines.push(h("p", { class: "notice", text: "The radio is on, and its stick is in " + socketText(chosen) + " again. The app has to start again to use it: choose it below." }));
      else if (chosen) lines.push(h("p", { class: "notice", text: "The radio is on and waits for its stick in " + socketText(chosen) + ", which is not plugged in. Plug it in there again, or choose another one." }));
      else if (gate.open) lines.push(h("p", { text: "The radio is on, without a stick of its own. It shows the radios of other machines." }));
      else lines.push(h("p", { class: "notice", text: "The radio is on and has no stick. Choose one." }));
    } else {
      lines.push(h("p", { text: "The radio is off, and nothing of it runs." }));
    }
    if (sticks.length) {
      lines.push(h("ul", { class: "biscuit-list" }, sticks.map((stick) => stickRow(stick, on, given, (place) => change("api/radio/use", { place })))));
    } else {
      lines.push(h("p", { class: "muted", text: "No stick is plugged in that the radio can use. Plug one into the machine that runs Home Assistant. If Home Assistant runs in a virtual machine, pass the stick through to it first, in the settings of the virtual machine. This page looks again by itself." }));
    }
    if (on) {
      lines.push(h("div", { class: "row" }, [
        // The menu has the radio's pages only if the app said so when this page was loaded.
        state === "on" ? h("a", { class: "btn", href: "#/" + BASE + RADIO_PAGES[0][0], text: "Open the radio" }) : null,
        confirmButton("Switch the radio off", "Press again: the app starts again", () => change("api/radio/off"), "secondary"),
      ]));
    }
    render(body, lines);
    render(machines, gateLines(gate, on, change));
  }

  function wait() {
    clearTimeout(timer);
    drawn = "";
    render(body, []);
    render(machines, []);
    say("The app is starting again, which takes about half a minute. This page carries on by itself.");
    // The button that was pressed is gone, and with it the focus.
    said.tabIndex = -1;
    said.focus();
    waiting = true;
    timer = setTimeout(load, ASK_AGAIN_MS);
  }

  async function change(path, wanted) {
    say("");
    const r = await api("POST", path, wanted);
    if (!r.ok) {
      say(REFUSALS[r.code] || r.error);
      return;
    }
    leaving = { run, until: Date.now() + RESTART_MS };
    awaitNextRun();
    wait();
  }

  async function load() {
    clearTimeout(timer);
    if (!body.isConnected) return;
    if (leaving) {
      timer = setTimeout(load, ASK_AGAIN_MS);
      return;
    }
    if (waiting) say("The app has not started again as it was asked to. Its log and the Supervisor's say why.");
    waiting = false;
    const r = await api("GET", "api/radio");
    if (!body.isConnected || leaving) return;
    // Somebody else has switched the radio on or off, and the menu does not know it yet.
    if (r.ok && r.data.state !== state && !r.data.leaving) return void location.reload();
    if (r.ok) draw(r.data);
    else if (!drawn) render(body, placeholder(r.error));
    timer = setTimeout(load, LOOK_AGAIN_MS);
  }
  if (leaving) wait();
  else await load();
}

// ---------------------------------------------------------------------------
// The radio's own pages
// ---------------------------------------------------------------------------

const STYLE = "assets/radio/sdr.css";
const LINE_LOST = "The radio is not answering. Trying again.";
const TOO_MANY = "Too many pages of the radio are open. Close one.";

// The radio's modules, once somebody has opened one of its pages.
let parts = null;
// Who is there, with the connection and the sound. It lasts for as long as this page of the
// browser does, whatever the app shows: what is heard goes on.
let desk = null;
let starting = null;
// What the open page says about the connection, and where.
let lineText = "";
let lineAt = null;

function showLine() {
  if (!lineAt) return;
  setText(lineAt, lineText);
  lineAt.hidden = !lineText;
}

/** The radio's style sheet, beside the app's own. Its rules reach the radio's parts only. */
function styled() {
  if (document.querySelector("link[data-radio]")) return Promise.resolve();
  return new Promise((resolve) => {
    const sheet = h("link", { attrs: { rel: "stylesheet", href: STYLE, "data-radio": true } });
    // Without it the pages are plain, and still work.
    sheet.addEventListener("load", resolve);
    sheet.addEventListener("error", resolve);
    document.head.append(sheet);
  });
}

/**
 * The connection on which everything of the radio arrives. A page cannot say with it that it
 * is this app's own page, as it does with every other request. So it asks for a ticket first,
 * which works once and for a moment (webui_app/radio.py).
 */
class WithTicket {
  constructor(address) {
    this.binaryType = "blob";
    this.onopen = this.onmessage = this.onclose = null;
    this.closed = false;
    this.socket = null;
    this.open(address);
  }

  async open(address) {
    const r = await api("POST", "api/radio/ticket");
    if (this.closed) return;
    if (!r.ok || typeof r.data.ticket !== "string") {
      this.closed = true;
      if (this.onclose) this.onclose();
      return;
    }
    const socket = new WebSocket(address + "?ticket=" + encodeURIComponent(r.data.ticket));
    socket.binaryType = this.binaryType;
    socket.onopen = () => this.onopen && this.onopen();
    socket.onmessage = (event) => this.onmessage && this.onmessage(event);
    socket.onclose = () => this.onclose && this.onclose();
    this.socket = socket;
  }

  send(data) {
    if (this.socket) this.socket.send(data);
  }

  close() {
    this.closed = true;
    if (this.socket) this.socket.close();
  }
}

async function loaded() {
  if (parts) return parts;
  // Where the pages are is said before the first of them is there.
  const [{ settle }, about] = await Promise.all([import("./radio/place.js"), api("GET", "api/radio")]);
  const gate = (about.ok && about.data.gate) || { open: false, port: null };
  settle({
    api: "api/radio/v1",
    headers: { "X-Cookie-Jar-Request": "1" },
    pages: "#/" + BASE,
    inHouse: true,
    joins: gate.open,
    // As this browser reaches Home Assistant, which is a good guess and no more.
    address: gate.port ? "https://" + location.hostname + ":" + gate.port : "",
  });
  const [{ Desk, askFirst, pageAt }, { ask }] = await Promise.all([import("./radio/desk.js"), import("./radio/server.js"), styled()]);
  parts = { Desk, askFirst, pageAt, ask };
  return parts;
}

async function begin() {
  const { Desk, askFirst, ask } = await loaded();
  const me = await ask("GET", "/me");
  let bar = document.getElementById("sound");
  if (!bar) {
    bar = h("div", { id: "sound", class: "sdr" });
    document.querySelector(".app-shell").append(bar);
  }
  lineText = "";
  const mine = new Desk(me, bar, {
    line: (up, code) => {
      lineText = up ? "" : code === "too_many" ? TOO_MANY : LINE_LOST;
      showLine();
    },
    out: () => {
      // The next page of the radio that is opened begins anew.
      if (desk === mine) desk = null;
      lineText = "Home Assistant no longer says who you are. Load this page again.";
      showLine();
    },
    confirm: (asking) => askFirst(asking, {
      title: "Please confirm",
      text: "This holds for everybody who uses the radio, so it asks once more. For the next five minutes it does not ask again.",
      send: () => ask("POST", "/me/confirmation"),
    }),
    connect: (address) => new WithTicket(address),
  });
  await mine.start();
  desk = mine;
  return mine;
}

function theDesk() {
  if (desk && !desk.over) return Promise.resolve(desk);
  if (!starting) starting = begin().finally(() => { starting = null; });
  return starting;
}

async function pageView(root, address, visit) {
  root.classList.add("sdr");
  let mine;
  try {
    mine = await theDesk();
  } catch (refusal) {
    // The radio's own words where it gave a reason, which its modules have then.
    const why = refusal && refusal.code !== undefined ? refusal.message : "The radio's pages could not be loaded. Load this page again.";
    const again = button("Try again", () => once(again, () => pageView(root, address, visit)), "secondary");
    render(root, [...viewHeader("Radio"), h("div", { class: "card" }, [h("p", { class: "placeholder", text: why }), h("div", { class: "row" }, [again])])]);
    return;
  }
  // Somebody who has moved on meanwhile is not shown this page after all.
  if (!root.isConnected) return;
  const line = h("p", { class: "notice", attrs: { role: "status", hidden: true } });
  const body = h("div");
  render(root, [line, body]);
  const page = parts.pageAt(address) || parts.pageAt(RADIO_PAGES[0][0]);
  const leave = page.view(body, mine) || (() => {});
  lineAt = line;
  showLine();
  visit.onLeave(() => {
    if (lineAt === line) lineAt = null;
    leave();
  });
}
