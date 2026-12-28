// The Live results page with a stand-in for the app behind it.
//
// `app` holds what the app would answer; a test changes it and calls `later()`
// to let the page ask again. `sent` is every write the page made.

import assert from "node:assert/strict";
import { mock } from "node:test";

import { all, choose, press, tick, visible } from "./dom.mjs";
import { liveView } from "./live.js";

export { all, assert, choose, press, tick, visible };

const TOPICS = [
  { id: "networks", title: "Networks", hint: "", radio: "wifi" },
  { id: "clients", title: "Clients", hint: "", radio: "wifi" },
  { id: "probes", title: "Looking", hint: "", radio: "wifi" },
  { id: "bluetooth", title: "Bluetooth devices", hint: "", radio: "bluetooth" },
  { id: "airtag", title: "AirTags", hint: "", radio: "bluetooth" },
];
const EVERY_TOPIC = TOPICS.map((topic) => topic.id);

/** A Biscuit behind Home Assistant. */
export const biscuit = (id, name, more = {}) => ({
  device_id: id, name, connected: true, available: true, topics: EVERY_TOPIC, ...more,
});

/** A board that is no Biscuit, and hears what is in `topics`. */
export const board = (id, name, topics, more = {}) => ({
  device_id: id, name, firmware: "GhostESP", version: "2.2.2", board: "", route: "serial", enabled: true,
  state: "ready", why: "", problem: "", scanning: false, topics, heard: 0, ...more,
});
export const BOARD_TOPICS = [
  { id: "networks", title: "Networks", hint: "", radio: "wifi" },
  { id: "bluetooth", title: "Bluetooth devices", hint: "", radio: "bluetooth" },
  { id: "zigbee", title: "Zigbee devices", hint: "", radio: "802.15.4" },
];

/** What the app says of the scans that take turns. */
export const rota = (chosen, more = {}) => ({
  chosen, turns: chosen.map((id) => [id]), now: 0, next: chosen.length > 1 ? 1 : 0,
  seconds: 60, left: chosen.length > 1 ? 40 : null, waiting: "", refused: [], ended: "", ended_age: null, ...more,
});

/** What a Biscuit has heard. */
export const heard = (more = {}) => ({
  items: [], total: 0, full: [], keep_seconds: 1800, frames: null,
  connected: true, scan_state: "idle", scan_known: true, problem: "", rota: null, ...more,
});

export const item = (ref, more = {}) => ({
  ref, kind: "bt", what: "", id: ref, name: "", detail: "BLE", channel: null, band: "", network: "", asks: [],
  found_by: "", burst: 0, burst_age: null, rssi: -50, best: -50, seen: 1, first_age: 1, last_age: 1, ...more,
});

export const app = {
  version: "9.9.9",
  homeassistant: { enabled: true, reachable: true, devices: [biscuit("a", "Kitchen"), biscuit("b", "Shed")] },
  local: { transport: "ble", connected: "" },
  heard: { a: heard(), b: heard() }, // or { status, ...answer } for a failure
  boards: null, // or { devices, topics }: the boards other than a Biscuit
  plan: { shared: [], unheard: [] }, // who of them would listen for what
  planned: "", // what the page asked that for
  refusal: null, // the answer to the next writes, as { status, error, reason }
  slow: {}, // by Biscuit: a promise that the answers to its writes wait for
  listed: 0, // how often the page has asked for the Biscuits
};
export const sent = [];

async function answer(method, path, body) {
  const url = new URL(path, "http://page/app/");
  if (url.pathname.endsWith("/boards/plan")) {
    app.planned = url.search;
    return app.plan;
  }
  if (url.pathname.endsWith("/scans/plan")) {
    return { turns: url.searchParams.get("listen").split(",").map((id) => [id]) };
  }
  if (method === "GET" && url.pathname.endsWith("/control/devices")) {
    app.listed += 1;
    return { version: app.version, topics: TOPICS, catalogue: [], homeassistant: app.homeassistant, local: app.local, boards: app.boards };
  }
  const [, id, what] = /\/devices\/(?:ha\/|board\/)?([a-z]+)\/(.*)$/.exec(url.pathname);
  if (method === "GET") return app.heard[id];
  sent.push([id, what, body]);
  await app.slow[id];
  return app.refusal || {};
}

globalThis.fetch = async (path, { method, body }) => {
  const { status = 200, ...data } = await answer(method, path, body && JSON.parse(body));
  // As it would arrive: the page never holds what a test goes on changing.
  const text = JSON.stringify(data);
  return { ok: status < 400, status, json: async () => JSON.parse(text) };
};

const real = setImmediate;
mock.timers.enable({ apis: ["setTimeout", "Date"] });
/** Let everything that is under way come to its end. */
export async function settle() {
  for (let i = 0; i < 20; i += 1) await new Promise((done) => real(done));
}
/** Let the page ask again, `rounds` times. It asks for the Biscuits themselves every fifth time. */
export async function later(rounds = 1) {
  for (let i = 0; i < rounds; i += 1) {
    mock.timers.tick(2000);
    await settle();
  }
}

/** Open the page, on this Biscuit. */
export async function open(target = "ha:a") {
  const main = document.createElement("main");
  document.body.replaceChildren(main);
  await liveView(main, new URLSearchParams({ device: target }));
  await settle();
  return main;
}

const only = (found, what) => {
  assert.equal(found.length, 1, what);
  return found[0];
};
export const picker = () => only(all(document.body, (el) => el.tagName === "DETAILS"), "one picker");
export const ticked = () => all(picker(), (el) => el.getAttribute("type") === "checkbox" && el.checked)
  .map((el) => el.id.slice("f-listen-".length));
/** What is said where a screen reader listens for it, and can be seen. */
export const announced = () => all(document.body, (el) => el.getAttribute("role") === "status" && visible(el) && el.textContent)
  .map((el) => el.textContent);
export const pills = () => all(document.body, (el) => el.classList.contains("pill") && visible(el)).map((el) => el.textContent);
export const names = () => all(document.body, (el) => el.classList.contains("live-name")).map((el) => el.textContent);
export const line = (cls) => only(all(document.body, (el) => el.classList.contains(cls)), cls);
export const biscuits = () => all(document.body, (el) => el.tagName === "SELECT")[0];
/** Two boards beside the Biscuits: one hears Wi-Fi and Bluetooth, and one Zigbee. */
export function withBoards() {
  app.boards = { topics: BOARD_TOPICS, read_only: false, devices: [
    board("attic", "Biscuit tin", ["networks", "bluetooth"]),
    board("hall", "Hall", ["zigbee"], { firmware: "802.15.4 sniffer", version: "" }),
  ] };
  Object.assign(app.heard, { attic: heard(), hall: heard(), boards: heard({ parts: [], unheard: [] }) });
}
export const labels = () => all(document.body, (el) => el.tagName === "BUTTON" && visible(el)).map((el) => el.textContent);
/** All that can be read on the page outside the controls. */
export const text = () => all(document.body, (el) => ["P", "LI", "SPAN", "DIV"].includes(el.tagName) && visible(el) && !el.children.length)
  .map((el) => el.textContent).join("\n");
export const boxesOf = (root) => all(root, (el) => el.getAttribute("type") === "checkbox");
