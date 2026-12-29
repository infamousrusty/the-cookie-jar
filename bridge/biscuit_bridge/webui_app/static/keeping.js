// What the app's own devices hear (Biscuits, boards, the radio): kept or not, one switch each.
// The server decides what of it is kept (recorder.py).

import { api, button, confirmButton, h, render, table } from "./ui.js";

const KINDS = { local: "Biscuit", ha: "Biscuit in Home Assistant", board: "Board", radio: "Radio" };

// Why nothing comes from one that is on, by the code of the server.
const PROBLEMS = {
  away: "not there now",
  no_decoders: "this radio has no decoders",
  receiver_unavailable: "waits for the receiver",
  receiver_error: "waits for the receiver",
  integration_missing: "Home Assistant does not answer",
  ha_unavailable: "Home Assistant does not answer",
  ha_device_not_found: "not there now",
};

const NOTICE = {
  radio: "Confirm: keep what it understands",
  other: "Confirm: keep what it hears",
};

function ago(seconds) {
  if (seconds === null || seconds === undefined) return "";
  return seconds < 90 ? "just now" : seconds < 5400 ? Math.round(seconds / 60) + " min ago" : Math.round(seconds / 3600) + " h ago";
}

function state(one) {
  if (!one.is_on) return h("span", { class: "pill", text: "not kept" });
  const problem = one.problem && (PROBLEMS[one.problem] || "waits");
  const details = problem || (one.stored ? one.stored + " kept, " + ago(one.last_age) : "nothing heard yet");
  return h("div", {}, [
    h("span", { class: "pill " + (problem ? "warn" : "ok"), text: "kept" }),
    h("div", { class: "muted", text: details }),
  ]);
}

/** The card for the page "Upload nodes". ``load`` shows it anew. */
export function ownDevicesCard() {
  const list = h("div");
  const message = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const card = h("div", { class: "card" }, [
    h("h2", { class: "card-title", text: "This app's own devices" }),
    h("p", { class: "muted", text: "They need no token. While one is switched on here, what it hears is kept with everything else, under the same limits. Bluetooth devices keep the name that your privacy setting gives them. Wi-Fi clients, key fobs and tyre sensors are never kept. A device only hears something while it scans." }),
    list,
    message,
  ]);
  card.hidden = true;

  function show(devices) {
    render(list, table(["Device", "What it hears", ""], devices.map((one) => [
      h("div", {}, [h("div", { text: one.name }), h("div", { class: "muted", text: KINDS[one.kind] || "" })]),
      state(one),
      one.is_on
        ? button("Stop keeping", () => turn(one.key, false), "secondary")
        : confirmButton("Keep it", NOTICE[one.kind] || NOTICE.other, () => turn(one.key, true)),
    ]), "This app's own devices"));
  }

  async function turn(key, on) {
    const r = await api("POST", "api/receiver/own", { key, on });
    message.textContent = r.ok ? "" : r.error;
    if (r.ok) show(r.data.devices);
  }

  async function load() {
    const r = await api("GET", "api/receiver/own");
    const devices = (r.ok && r.data.devices) || [];
    card.hidden = !devices.length;
    if (devices.length) show(devices);
  }

  return { card, load };
}
