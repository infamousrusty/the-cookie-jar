// What arrives while devices listen: who sends, and what was heard last (receiver, GET /v1/live).
//
// It is read from the receiver's memory, so it is there before the data is in the archive. The
// names in it come from other people's radios and are only ever set as text.

"use strict";

import { ageText } from "./biscuits.js";
import { route } from "./data.js";
import { api, button, field, formatNumber, GROUPS, h, label, placeholder, render, select, table, viewHeader } from "./ui.js";

const REFRESH_MS = 3000;

// The technology in the device's record, by the kind of line. What is not here has none of its own.
const TECHNOLOGY = { ap: "WIFI", bt: "BLE", zigbee: "ZIGBEE", aircraft: "ADS_B", ship: "AIS", station: "APRS" };

const KINDS = {
  ap: "Access point",
  bt: "Bluetooth device",
  zigbee: "Zigbee or Thread device",
  sensor: "Sensor",
  aircraft: "Aircraft",
  ship: "Ship",
  station: "Amateur station",
};

function signal(value) {
  return typeof value === "number" ? value + " dBm" : "—";
}

function senderRow(one) {
  return [
    one.name || "Without a name",
    h("span", { class: "pill " + (one.is_connected ? "ok" : ""), text: one.is_connected ? "connected" : "last sent " + ageText(one.last_age) }),
    formatNumber(one.kept),
    formatNumber(one.thinned),
    one.skipped ? h("span", { class: "pill warn", text: formatNumber(one.skipped) }) : "0",
  ];
}

function itemRow(one) {
  const technology = TECHNOLOGY[one.kind];
  const name = one.name || one.id || "Without a name";
  return [
    technology && one.id
      ? h("a", { href: route("data/devices", new URLSearchParams({ profile_technology: technology, profile_address: one.id })), text: name })
      : name,
    one.kind === "find" ? label(one.what) : KINDS[one.kind] || label(one.kind),
    GROUPS[one.group] || "Unknown",
    one.name && one.id ? h("span", { class: "mono", text: one.id }) : "—",
    signal(one.rssi),
    formatNumber(one.seen),
    ageText(one.last_age),
    one.from || "—",
  ];
}

export async function arrivingView(main) {
  const kind = select([["", "Any kind"], ...Object.entries(GROUPS)], "");
  const from = select([["", "Anybody"]], "");
  const senders = h("div");
  const items = h("div");
  const pause = button("Pause", () => {
    isPaused = !isPaused;
    pause.textContent = isPaused ? "Go on" : "Pause";
    if (!isPaused) load();
  }, "secondary");
  let isPaused = false;
  let last = null;
  let timer = null;

  function drawItems() {
    if (last === null) return;
    const shown = last.items.filter((one) => (!kind.value || one.group === kind.value) && (!from.value || one.source_id === from.value));
    render(items, shown.length
      ? table(["Name", "What", "Kind", "Address", "Signal", "Times", "Heard", "By"], shown.map(itemRow), "What was heard last")
      : placeholder(last.items.length ? "Nothing of that was heard in the last " + Math.round(last.keep_seconds / 60) + " minutes." : "Nothing has arrived in the last " + Math.round(last.keep_seconds / 60) + " minutes."));
  }

  function draw() {
    const chosen = from.value;
    // One line for each sender: a device that starts again begins a new session.
    const names = new Map(last.senders.map((one) => [one.source_id, one.name || "Without a name"]));
    if (chosen && !names.has(chosen)) names.set(chosen, "Not there now");
    if (document.activeElement !== from) {
      render(from, [["", "Anybody"], ...names].map(([value, text]) => h("option", { attrs: { value }, text })));
      from.value = chosen;
    }
    render(senders, last.senders.length
      ? table(["Sender", "State", "Kept", "Heard again", "Not understood"], last.senders.map(senderRow), "Who sends")
      : placeholder("Nobody sends live data. Register a device under Upload nodes, or have what this app's own devices hear kept there."));
    // Whoever is on a link in the list by keyboard stays there.
    if (!items.contains(document.activeElement)) drawItems();
  }

  async function load() {
    clearTimeout(timer);
    const r = await api("GET", "api/data/live");
    clearTimeout(timer);
    if (!main.isConnected || !items.isConnected) return;
    if (r.ok) {
      last = r.data;
      draw();
    } else {
      last = null;
      render(senders, placeholder(r.error));
      render(items, []);
    }
    if (!isPaused) timer = setTimeout(load, REFRESH_MS);
  }

  kind.addEventListener("change", drawItems);
  from.addEventListener("change", drawItems);
  render(main, [
    ...viewHeader("Arriving now", "What devices send while they listen, a few seconds after they heard it. It is stored too: every five minutes it becomes an upload, and is then under Observations and on the map."),
    h("div", { class: "card" }, [h("h2", { class: "card-title", text: "Who sends" }), senders]),
    h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "Heard last" }),
      h("div", { class: "filters" }, [field("Kind", kind), field("Heard by", from), h("div", { class: "row" }, [pause])]),
    ]),
    h("div", { class: "card" }, [items]),
  ]);
  await load();
}
