// What arrives while devices listen: who sends, and what was heard last (receiver, GET /v1/live).
//
// It is read from the receiver's memory, so it is there before the data is in the archive. The
// page holds what it was told and asks for what is newer, so a whole drive can be on the map.
// The names in it come from other people's radios and are only ever set as text.

"use strict";

import { ageText } from "./biscuits.js";
import { route } from "./data.js";
import { contains, DRIVE_COLOURS, MapCanvas, MIN_ZOOM } from "./map.js";
import { legend, swatch, tileNotice } from "./mapview.js";
import { api, button, field, formatNumber, GROUPS, h, label, placeholder, render, select, stat, table, viewHeader } from "./ui.js";

const REFRESH_MS = 3000;
// As many as the receiver holds (shown.py); so many of them are in the list.
const MAX_HELD = 5000;
const MAX_LISTED = 200;
const FOLLOW_ZOOM = 16;
const EVERYONE = "all";
const FOLLOW = [[EVERYONE, "Everyone who sends"], ["", "Nobody"]];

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

const ORDERS = {
  last: ["Last heard", (a, b) => b.at - a.at],
  signal: ["Strongest first", (a, b) => (b.rssi ?? -999) - (a.rssi ?? -999)],
  often: ["Heard most often", (a, b) => b.seen - a.seen],
  name: ["Name", (a, b) => !a.name - !b.name || a.name.localeCompare(b.name)],
  id: ["Address and prefix", (a, b) => a.id.localeCompare(b.id)],
  maker: ["Maker", (a, b) => !a.maker - !b.maker || a.maker.localeCompare(b.maker) || a.id.localeCompare(b.id)],
  product: ["Brand and model", (a, b) => !a.product - !b.product || a.product.localeCompare(b.product)],
  kind: ["Kind", (a, b) => a.group.localeCompare(b.group) || a.what.localeCompare(b.what) || b.at - a.at],
};

function senderRow(one, way) {
  const name = one.name || "Without a name";
  return [
    way ? h("span", { class: "drive-line" }, [swatch(way.colour, "line"), way.letter + " · " + name]) : name,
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
    one.what ? label(one.what) : KINDS[one.kind] || label(one.kind),
    GROUPS[one.group] || "Unknown",
    one.name && one.id ? h("span", { class: "mono", text: one.id }) : "—",
    one.product || one.maker || "—",
    signal(one.rssi),
    formatNumber(one.seen),
    ageText((performance.now() - one.at) / 1000),
    one.from || "—",
  ];
}

export async function arrivingView(main) {
  const header = viewHeader("Arriving now", "What devices send while they listen, a few seconds after they heard it. It is stored too: every five minutes it becomes an upload, and is then under Observations and on the map.");
  render(main, [...header, placeholder("Loading…")]);
  const config = await api("GET", "api/data/map/config");
  if (!main.isConnected) return;

  const kind = select([["", "Any kind"], ...Object.entries(GROUPS)], "");
  const from = select([["", "Anybody"]], "");
  const order = select(Object.entries(ORDERS).map(([key, [text]]) => [key, text]), "last");
  const words = h("input", { attrs: { type: "search", maxlength: "64", autocomplete: "off" } });
  const follow = select(FOLLOW, EVERYONE);
  const senders = h("div");
  const counts = h("div");
  const list = h("div");
  const mapState = h("p", { class: "map-status", attrs: { role: "status" } });
  const legendSlot = h("div");
  const chosen = h("div");
  const pause = button("Pause", () => {
    isPaused = !isPaused;
    pause.textContent = isPaused ? "Go on" : "Pause";
    if (!isPaused) load();
  }, "secondary");

  let isPaused = false;
  let timer = null;
  let last = null;
  let run = "";
  let number = 0;
  let isPlaced = false;
  // By the page itself, and not by somebody's finger.
  let isMoving = false;
  let centre = null;
  const items = new Map();
  const ways = new Map();

  const canvas = h("canvas", {
    class: "map-canvas",
    attrs: { tabindex: "0", role: "application", "aria-roledescription": "map", "aria-label": "Map of what is being heard" },
  });
  const zoomButton = (text, name, by) => {
    const el = button(text, () => map.zoomBy(by), "secondary map-zoom");
    el.setAttribute("aria-label", name);
    return el;
  };
  const tiles = config.ok ? config.data.tiles : null;
  const mapCard = h("section", { class: "card", attrs: { "aria-label": "Map" } }, [
    h("div", { class: "filters" }, [
      field("Name, address, maker or model", words),
      field("Kind", kind),
      field("Heard by", from),
      field("Follow", follow),
      h("div", { class: "row" }, [pause]),
    ]),
    h("div", { class: "map-frame" }, [
      canvas,
      h("div", { class: "map-controls" }, [zoomButton("+", "Zoom in", 1), zoomButton("−", "Zoom out", -1), button("Fit", fitEveryone, "secondary")]),
      tiles && tiles.attribution ? h("p", { class: "map-credit", text: tiles.attribution }) : null,
    ]),
    mapState,
    chosen,
    legendSlot,
    h("p", { class: "muted", text: "A dot is where a device was heard best, not where it is. Aircraft and ships are where they say they are. A line is the way of a sender, its letter where it was last." }),
    config.ok ? tileNotice(config.data) : null,
  ]);

  render(main, [
    ...header,
    h("div", { class: "card" }, [h("h2", { class: "card-title", text: "Who sends" }), senders]),
    mapCard,
    counts,
    h("section", { class: "card", attrs: { "aria-label": "Heard last" } }, [
      h("h2", { class: "card-title", text: "Heard last" }),
      h("div", { class: "filters" }, [field("In order of", order)]),
      list,
    ]),
  ]);

  // -- what is chosen ----------------------------------------------------------

  function wanted() {
    const text = words.value.trim().toLowerCase();
    return [...items.values()].filter((one) =>
      (!kind.value || one.group === kind.value) &&
      (!from.value || one.source_id === from.value) &&
      (!text || [one.name, one.id, one.maker, one.product].some((said) => said.toLowerCase().includes(text))));
  }

  function drawList(shown) {
    if (last === null) return;
    const hours = Math.round(last.keep_seconds / 3600);
    render(list, [
      shown.length
        ? table(["Name", "What", "Kind", "Address", "Maker or model", "Signal", "Times", "Heard", "By"], [...shown].sort(ORDERS[order.value][1]).slice(0, MAX_LISTED).map(itemRow), "What was heard last")
        : placeholder((items.size ? "Nothing of that was heard" : "Nothing has arrived") + " in the last " + hours + " hours."),
      shown.length > MAX_LISTED ? h("p", { class: "muted", text: "And " + formatNumber(shown.length - MAX_LISTED) + " more. All of them are on the map if it is known where they were heard." }) : null,
    ]);
  }

  function drawCounts() {
    const found = {};
    for (const one of items.values()) found[one.group] = (found[one.group] || 0) + 1;
    const known = Object.keys(GROUPS).filter((group) => found[group]);
    render(counts, known.length
      ? h("div", { class: "card" }, [
          h("h2", { class: "card-title", text: "Devices heard" }),
          h("div", { class: "stat-grid" }, [stat("All", formatNumber(items.size)), ...known.map((group) => stat(GROUPS[group], formatNumber(found[group])))]),
        ])
      : []);
  }

  // -- the map -----------------------------------------------------------------

  const map = new MapCanvas(canvas, {
    tiles,
    onSelect: (marker) => {
      render(chosen, h("section", { attrs: { "aria-label": "Chosen on the map" } }, [
        h("div", { class: "row spread" }, [
          h("h2", { class: "card-title", text: formatNumber(marker.items.length) + (marker.items.length === 1 ? " device here" : " devices here") }),
          button("Close", () => {
            render(chosen, []);
            canvas.focus();
          }, "secondary"),
        ]),
        table(["Name", "What", "Kind", "Address", "Maker or model", "Signal", "Times", "Heard", "By"], marker.items.slice(0, 100).map(itemRow), "Devices at the chosen place"),
      ]));
    },
    onFit: fitEveryone,
    onMove: () => {
      // Somebody looks elsewhere. A window of another size is no such thing.
      const isElsewhere = isPlaced && !isMoving && map.center !== centre;
      centre = map.center;
      if (isElsewhere && (map.drag || follow.value === EVERYONE)) follow.value = "";
    },
  });

  function bounds() {
    const points = [...ways.values()].flatMap((way) => [...way.segments.flat(), [way.latitude, way.longitude]]);
    // Aircraft can be hundreds of kilometres away: they are not what the map is laid out by.
    if (!points.length) for (const one of items.values()) if (one.latitude !== null) points.push([one.latitude, one.longitude]);
    if (!points.length) return null;
    const lat = points.map(([value]) => value);
    const lon = points.map(([, value]) => value);
    return { south: Math.min(...lat), north: Math.max(...lat), west: Math.min(...lon), east: Math.max(...lon) };
  }

  function move(act) {
    isMoving = true;
    act();
    isMoving = false;
  }

  function fitAll() {
    const all = bounds();
    move(() => (all ? map.fit(all) : map.show({ lat: 20, lon: 0 }, MIN_ZOOM)));
  }

  function fitEveryone() {
    follow.value = EVERYONE;
    fitAll();
  }

  function goAlong(zoom = map.zoom) {
    if (follow.value === EVERYONE) {
      const area = map.area();
      const isInView = ({ latitude: lat, longitude: lon }) => contains(area, { south: lat, west: lon, north: lat, east: lon });
      if (![...ways.values()].every(isInView)) fitAll();
      return;
    }
    const way = ways.get(follow.value);
    if (way) move(() => map.show({ lat: way.latitude, lon: way.longitude }, zoom));
  }

  function drawMap(shown) {
    const placed = shown.filter((one) => one.latitude !== null);
    map.setAnswer({ items: placed.map((one) => ({ ...one, radio_type: one.radio })) });
    const mine = [...ways.values()].filter((way) => !from.value || way.source_id === from.value);
    map.setDrives(mine.map((way) => ({ ...way, letter: "" })));
    map.setSenders(mine.map((way) => ({ ...way, lat: way.latitude, lon: way.longitude })));
    if (!isPlaced && (placed.length || mine.length)) {
      isPlaced = true;
      fitAll();
    }
    goAlong();
    const text = placed.length || mine.length
      ? formatNumber(placed.length) + " of " + formatNumber(shown.length) + " devices have a place" + (mine.length ? " · " + formatNumber(mine.length) + (mine.length === 1 ? " sender says" : " senders say") + " where it is" : "") + "."
      : "No sender says where it is, so there is nothing on the map. A phone does if it may read its position; a board needs a GPS receiver.";
    if (mapState.textContent !== text) mapState.textContent = text;
  }

  // -- what arrives ------------------------------------------------------------

  function choices(control, first, entries) {
    if (document.activeElement === control) return;
    const before = control.value;
    const all = [...first, ...entries];
    if (!all.some(([value]) => value === before)) all.push([before, "Not there now"]);
    render(control, all.map(([value, text]) => h("option", { attrs: { value }, text })));
    control.value = before;
  }

  function draw() {
    // One line for each sender: a device that starts again begins a new session.
    const names = new Map(last.senders.map((one) => [one.source_id, one.name || "Without a name"]));
    choices(from, [["", "Anybody"]], [...names]);
    choices(follow, FOLLOW, [...ways.keys()].map((id) => [id, names.get(id) || "Not there now"]));
    render(senders, last.senders.length
      ? table(["Sender", "State", "Kept", "Heard again", "Not understood"], last.senders.map((one) => senderRow(one, ways.get(one.source_id))), "Who sends")
      : placeholder("Nobody sends live data. Register a device under Upload nodes, or have what this app's own devices hear kept there."));
    drawCounts();
    redraw();
  }

  function redraw() {
    const shown = wanted();
    drawMap(shown);
    // Whoever is on a link in the list by keyboard stays there.
    if (!list.contains(document.activeElement)) drawList(shown);
  }

  function take(answer) {
    if (answer.run !== run) {
      items.clear();
      ways.clear();
    }
    ({ run, number } = answer);
    const now = performance.now();
    // The newest is the last in the map, as in the receiver.
    for (const one of [...answer.items].reverse()) {
      items.delete(one.ref);
      items.set(one.ref, { ...one, at: now - one.last_age * 1000 });
    }
    for (const [ref, one] of items) {
      if (items.size <= MAX_HELD && now - one.at < answer.keep_seconds * 1000) break;
      items.delete(ref);
    }
    for (const way of answer.ways) {
      const known = ways.get(way.source_id);
      const index = known ? known.index : ways.size;
      // The line ends a little before where the sender is.
      const segments = way.segments.map((piece, i) => (i === way.segments.length - 1 ? [...piece, [way.latitude, way.longitude]] : piece));
      ways.set(way.source_id, { ...way, segments, index, colour: DRIVE_COLOURS[index % DRIVE_COLOURS.length], letter: String.fromCharCode(65 + (index % 26)) });
    }
    last = answer;
  }

  async function load() {
    clearTimeout(timer);
    const r = await api("GET", "api/data/live?" + new URLSearchParams({ run, number: String(number) }));
    clearTimeout(timer);
    if (!main.isConnected || !list.isConnected) return;
    if (r.ok) {
      take(r.data);
      if (r.data.more) return load();
      draw();
    } else {
      render(senders, placeholder(r.error));
    }
    if (!isPaused) timer = setTimeout(load, REFRESH_MS);
  }

  render(legendSlot, legend("markers", (hex) => map.colour(hex)));
  for (const control of [kind, from, order]) control.addEventListener("change", redraw);
  words.addEventListener("input", redraw);
  follow.addEventListener("change", () => (follow.value === EVERYONE ? fitAll() : goAlong(Math.max(FOLLOW_ZOOM, map.zoom))));
  await load();
}
