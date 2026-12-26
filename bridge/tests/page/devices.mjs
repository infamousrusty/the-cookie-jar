// The whole interface, started as a browser starts it and opened on Devices,
// with a stand-in for the app behind it.
//
// `app` holds what the app would answer; `sent` is every write the page made.

import assert from "node:assert/strict";
import { mock } from "node:test";

import { all, choose, Element, press, visible } from "./dom.mjs";

export { all, assert, choose, press, visible };

const command = (key, summary, more = {}) => ({
  key, summary, category: "Commands", class: "passive", attack: false, requires_args: false,
  fixed_params: "", params: [], permanent: "", active: false, capture: false, ...more,
});
const FILE = [{ name: "file", kind: "file", required: true, allowed: null }];

/** A Biscuit behind Home Assistant. */
export const biscuit = (id, name, more = {}) => ({
  device_id: id, name, address: "02:00:00:00:00:0" + id, connected: true, available: true, topics: [],
  scan_state: "idle", counts: { bt: 0, ap: 0, sta: 0 }, attacks_enabled: false, problem: "", firmware: "", ...more,
});

export const app = {
  homeassistant: { enabled: true, reachable: true, devices: [biscuit("1", "Kitchen"), biscuit("2", "Shed")] },
  local: {
    transport: "serial", connected: "", devices: [], counts: { bt: 0, ap: 0, sta: 0 }, problem: "",
    link: { state: "disconnected", address: "", released_for: 0, restores: false },
  },
  catalogue: [
    command("scan_ap", "Wi-Fi AP scan"),
    command("stopscan", "Stop"),
    command("fw_updateall", "Update firmware", { class: "managing", permanent: "Other firmware is installed" }),
    command("portal_delete", "Delete portal", {
      class: "managing", permanent: "The page is deleted", requires_args: true, params: FILE,
    }),
    command("atk_rickroll", "Rickroll", { class: "attack", attack: true }),
  ],
  refusal: null, // the answer to the next writes, as { status, error }
};
export const sent = [];
/** The write that asks for a command on a Biscuit behind Home Assistant. */
export const order = (id, key, args = "", confirm = "") => ["ha/" + id + "/command", { key, args, confirm }];

globalThis.fetch = async (path, { method, body }) => {
  let answer = {};
  if (method !== "GET") {
    sent.push([path.replace(/^api\/control\/devices\//, ""), JSON.parse(body)]);
    answer = app.refusal || {};
  } else if (path === "api/control/devices") {
    answer = { version: "9.9.9", topics: [], catalogue: app.catalogue, homeassistant: app.homeassistant, local: app.local };
  }
  const { status = 200, ...data } = answer;
  const text = JSON.stringify(data);
  return { ok: status < 400, status, json: async () => JSON.parse(text) };
};

const real = setImmediate;
mock.timers.enable({ apis: ["setTimeout", "Date"] });
/** Let everything that is under way come to its end. */
export async function settle() {
  for (let i = 0; i < 20; i += 1) await new Promise((done) => real(done));
}
/** Let the page ask the app again. */
export async function later() {
  mock.timers.tick(5000);
  await settle();
}

// What index.html has, as far as app.js looks for it.
const part = (tag, id, cls = "") => {
  const el = new Element(tag);
  if (id) el.setAttribute("id", id);
  el.className = cls;
  document.body.append(el);
  return el;
};
part("a", "", "skip-link");
part("header", "", "app-header");
part("button", "nav-toggle");
part("div", "node-status");
part("nav", "nav");
const view = part("main", "view");
export const question = part("p", "question");
globalThis.window = { addEventListener() {}, matchMedia: () => ({ matches: false }) };
globalThis.location = { hash: "#/control/devices", replace() {} };
globalThis.ResizeObserver = class { observe() {} };
document.addEventListener = () => {};

/** Start the interface, on Devices. */
export async function open() {
  await import("./app.js");
  await settle();
}

const only = (found, what) => {
  assert.equal(found.length, 1, what);
  return found[0];
};
/** What is on the page for the Biscuit of this name, found as a screen reader finds it. */
export const card = (name) => only(
  all(document.body, (el) => el.tagName === "SECTION" && el.getAttribute("aria-label") === name), "region " + name);
export const picker = (name, label = "Command") => only(
  all(card(name), (el) => el.getAttribute("aria-label") === label), label);
/** The button of this kind, whatever it says at the moment. */
export const button = (name, kind) => only(
  all(card(name), (el) => el.tagName === "BUTTON" && el.dataset.focusKey.endsWith(":" + kind)), kind);
/** Press a button with a mouse or a finger, in the strictest browser: Safari gives the focus to what is around it. */
export const click = (el) => {
  if (el.fire("mousedown")) view.focus();
  el.fire("click", { detail: 1 });
};
export const said = (name) => all(card(name), (el) => el.getAttribute("role") === "status").map((el) => el.textContent);
