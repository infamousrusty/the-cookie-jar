// The boards other than a Biscuit, in the Devices and the Live results view:
// GhostESP, a Zigbee sniffer and so on (ADR-0070).
//
// A board is found by looking, asked who it is, and added. No address or port is
// typed here: the app gives each place that it found a word, and takes nothing
// else back. Names of places come from other people's devices and are only ever
// set as text.

"use strict";

import { api, button, confirmButton, ERRORS, field, h, once, render, setText, stat } from "./ui.js";
import { liveRoute, signalText } from "./biscuits.js";
import { EVERYDAY, TURN_SECONDS } from "./listen.js";

/** What Live results calls all boards together. */
export const TOGETHER = "boards";
const ONE = "board:";
export const boardTarget = (id) => ONE + id;
const isBoard = (target) => target === TOGETHER || target.startsWith(ONE);

/** Where a board, or all of them, is controlled; "" for a Biscuit. */
export function boardPath(target) {
  if (!isBoard(target)) return "";
  return "api/control/devices/" + (target === TOGETHER ? TOGETHER : "board/" + encodeURIComponent(target.slice(ONE.length)));
}

/** A sentence that was written for a Biscuit, for a board. Never for text with a name in it. */
export const saidOf = (device, text) => (device && device.board ? text.replaceAll("Biscuit", "board") : text);

const STATES = {
  ready: ["connected", "ok"],
  away: ["not connected", "warn"],
  asking: ["asking who it is", "warn"],
  other_firmware: ["does not answer as it did", "warn"],
  no_scans: ["too old to scan for this app", "warn"],
  off: ["switched off", ""],
};
/** How a board is doing, as [words, pill class]. */
export const boardState = (board) => STATES[board.state] || ["not known", "warn"];

// Why a link could not be opened (transports/link.py).
const CAUSES = {
  not_seen: "No Bluetooth adapter or proxy hears it at the moment.",
  passive_only: "Only proxies that make no connections hear it. One with active connections is needed.",
  connect_failed: "It did not answer. It takes one connection at a time, so something else may be using it.",
  not_allowed: "Home Assistant's side does not let the app reach it.",
  home_assistant_too_old: "Serial ports of ESPHome devices need Home Assistant 2026.5 or newer.",
  integration_missing: ERRORS.integration_missing,
  ha_unavailable: ERRORS.ha_unavailable,
  in_use: "Something else is using the port.",
  not_there: "There is nothing on that port now. Is it plugged in?",
  no_permission: "The app may not use that port. Add it to board_ports in the app's Configuration tab, then restart the app.",
  gateway_away: "Its gateway is not connected to the app. Is it switched on, and admitted under Radio?",
  gateway_busy: "Its gateway cannot give it to the app at the moment. The app tries again.",
};
const own = (words, key) => (Object.hasOwn(words, key) ? words[key] : "");

const PROBLEMS = {
  unreadable: "The app cannot make sense of what the board sends, and pauses for half a minute at a time.",
};
/** What a board reported, or why its scan does not run; "" for nothing. */
export function boardProblem(problem) {
  return !problem ? "" : own(PROBLEMS, problem) || own(ERRORS, problem) || "The board reported an error: " + problem;
}

const listed = (ids, titles) => ids.map((id) => titles.get(id) || id).join(", ");

/** Every board that Live results can show, and all of them together where there are several. */
export function listBoards(data) {
  const boards = ((data.boards || {}).devices || []).filter((b) => b.enabled);
  const found = boards.map((b) => ({
    target: ONE + b.device_id, id: b.device_id, name: b.name, link: boardState(b), commands: true, topics: b.topics, board: true,
  }));
  if (found.length < 2) return found;
  const some = found.some((b) => b.link[1] === "ok");
  return [...found, {
    target: TOGETHER, name: "All boards together", link: some ? ["connected", "ok"] : ["not connected", "warn"],
    commands: true, topics: [...new Set(boards.flatMap((b) => b.topics))], board: true, members: found,
  }];
}

/** What each of the boards that were started together does, one line each. */
export function partTexts(parts, titles) {
  return (parts || []).map(({ name, turns, waiting, left_out: out, problem }) => {
    const does = turns.map((ids) => listed(ids, titles)).join(", then ") || "nothing that it could listen for";
    if (out) return name + ": " + (waiting ? "not started. " + own(ERRORS, waiting) : "stopped, or given something else to do.");
    if (waiting) return name + ": " + does + ". Waiting: " + own(ERRORS, waiting);
    return name + ": " + does + "." + (problem ? " " + boardProblem(problem) : "");
  });
}

/**
 * Which boards listen together: `el`, `offer(members)`, `chosen()` and `everyone()`.
 * `changed` is called when the operator changes either.
 */
export function groupChooser(changed) {
  const out = new Set(); // left out by the operator; a board that is added later takes part
  let members = [];
  let shape = "";
  const boxes = h("div", { class: "listen-topics" });
  const box = (label, hint, checked, onChange) => {
    const input = h("input", { attrs: { type: "checkbox", id: "f-together-" + Math.random().toString(36).slice(2, 10) } });
    input.checked = checked;
    input.addEventListener("change", () => { onChange(input.checked); changed(); });
    return h("div", { class: "field checkbox" }, [
      input, h("label", { attrs: { for: input.id } }, [label, hint ? h("small", { class: "muted", text: hint }) : null]),
    ]);
  };
  let all = false;
  const el = h("fieldset", { class: "choices live-together" }, [
    h("legend", { text: "Boards that take part" }),
    boxes,
    box("Every board listens for everything it can", "For boards in different places. Otherwise they share the work out, so that each takes fewer turns.", false, (on) => { all = on; }),
  ]);
  return {
    el,
    chosen: () => members.filter((b) => !out.has(b.id)),
    everyone: () => all,
    offer(now) {
      members = now;
      const next = JSON.stringify(now.map((b) => [b.id, b.name, b.link[0]]));
      if (next === shape) return;
      shape = next;
      render(boxes, now.map((b) => box(b.name, b.link[1] === "ok" ? "" : b.link[0], !out.has(b.id), (on) => { out[on ? "delete" : "add"](b.id); })));
    },
  };
}

// -- the Devices view -----------------------------------------------------------------

const ROUTES = {
  serial: "USB or serial port",
  ha_serial: "Serial port of an ESPHome device",
  ha_bluetooth: "Bluetooth, through Home Assistant",
  gateway: "USB port of a gateway",
  tcp: "Network",
};

/** What the controls of the card depend on; while it is unchanged only figures are redrawn. */
export function boardsShape(boards) {
  return JSON.stringify([Boolean(boards), boards && boards.read_only, boards && boards.devices.map((b) => [b.device_id, b.name, b.enabled, b.topics])]);
}

function figures(b) {
  const [words, pill] = boardState(b);
  return [
    h("div", { class: "stat-grid" }, [
      stat("Firmware", [b.firmware, b.version].filter(Boolean).join(" ")),
      stat("Link", words, pill),
      stat("Scan", b.scanning ? "listening" : "idle", b.scanning ? "ok" : ""),
      stat("In its list", String(b.heard)),
    ]),
    h("p", { class: "muted", text: [ROUTES[b.route] || "", b.board].filter(Boolean).join(" · ") }),
    ...[b.state === "away" ? own(CAUSES, b.why) : "", boardProblem(b.problem)].filter(Boolean).map((text) => h("p", { class: "notice", text })),
  ];
}

/** The added boards with their controls: `el` and `update(boards)`. */
export function boardsCard(boards, reload, { notes, keyed, cardTitle }) {
  const slots = new Map();
  const parts = boards.devices.map((b) => {
    const slot = h("div");
    slots.set(b.device_id, slot);
    const note = notes("board:" + b.device_id);
    const change = async (path, body, base = "api/control/boards/" + encodeURIComponent(b.device_id)) => {
      note.say("");
      const r = await api("POST", base + path, body);
      if (!r.ok) note.say(r.error);
      await reload();
      return r.ok;
    };
    const control = (path, body) => change(path, body, boardPath(boardTarget(b.device_id)));
    const press = (key, text, work, cls = "secondary") => keyed(button(text, (event) => once(event.currentTarget, work), cls), b.device_id + ":" + key);
    const name = h("input", { attrs: { type: "text", maxlength: 64, autocomplete: "off" } });
    name.value = b.name;
    return h("section", { class: "device" }, [
      h("h3", { text: b.name }),
      slot,
      b.enabled ? h("div", { class: "actions" }, [
        ...EVERYDAY.filter(([, ids]) => ids.every((id) => b.topics.includes(id)))
          .map(([text, ids]) => press("scan" + ids, text, () => control("/scan", { listen: ids, seconds: TURN_SECONDS }))),
        press("stop", "Stop", () => control("/command", { key: "stopscan", args: "", confirm: "" })),
        keyed(h("a", { class: "btn", href: liveRoute(boardTarget(b.device_id)), text: "Live results" }), b.device_id + ":live"),
      ]) : h("p", { class: "muted", text: "Switched off: the app leaves it and its port alone." }),
      boards.read_only ? null : h("details", {}, [
        h("summary", { text: "Name, switch off, remove" }),
        field("Name", name),
        h("div", { class: "actions" }, [
          press("name", "Save name", () => change("/name", { name: name.value })),
          press("enabled", b.enabled ? "Switch off" : "Switch on", () => change("/enabled", { enabled: !b.enabled })),
          keyed(confirmButton("Remove", "Remove " + b.name + "?", () => change("/remove", { confirm: "remove" }), "danger"), b.device_id + ":remove"),
        ]),
      ]),
      note.el,
    ]);
  });
  const update = (now) => now.devices.forEach((b) => slots.has(b.device_id) && render(slots.get(b.device_id), figures(b)));
  update(boards);
  return {
    el: h("div", { class: "card" }, [
      cardTitle("Other boards"),
      h("p", { class: "muted", text: "Boards with firmware of their own. The app only has them listen: it sends them no attack." }),
      boards.read_only ? h("p", { class: "notice", text: ERRORS.boards_read_only }) : null,
      ...parts,
      parts.length ? null : h("p", { class: "placeholder", text: "None added yet." }),
      parts.length > 1 ? h("div", { class: "row" }, [h("a", { class: "btn", href: liveRoute(TOGETHER), text: "Listen with several" })]) : null,
    ]),
    update,
  };
}

function whyNotAsked(place) {
  switch (place.why_not) {
    case "ours": return "Added already.";
    case "in_use": return "In use by " + (place.used_by.join(", ") || "something else") + ".";
    case "not_allowed": return "Not given to the app. Add it to board_ports in the app's Configuration tab, then restart the app.";
    case "needs_pin": return "It wants a PIN before it talks, which cannot be given here. Use its USB cable or its Wi-Fi.";
    case "no_connections": return "Heard, but only by proxies that make no connections.";
    default: return "";
  }
}

function outcomeText(said, titles) {
  const what = [said.firmware, said.version].filter(Boolean).join(" ") + (said.board ? " on " + said.board : "");
  switch (said.outcome) {
    case "found": return said.can_add ? what + ". It can listen for: " + listed(said.hears, titles) + "."
      : what + ". The app knows this firmware, but cannot read what its scans find, so it cannot be added.";
    case "silent": return "Nothing answered. It may be something else, or still starting: ask again in a few seconds.";
    case "unknown": return "Something answered, but it is no firmware that this app knows.";
    default: return "It could not be reached. " + own(CAUSES, said.why);
  }
}

/** "Add a board": look, ask, name. It keeps its own state, whatever is refreshed around it. */
export function addBoard(reload) {
  let titles = new Map();
  const say = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const list = h("div");

  function row(place) {
    const said = h("p", { attrs: { role: "status", "aria-live": "polite" } });
    const adding = h("div");
    const why = whyNotAsked(place);
    const ask = button("Ask who it is", () => once(ask, async () => {
      setText(said, "Asking. This takes up to a minute.");
      render(adding, []);
      const r = await api("POST", "api/control/boards/ask", { place: place.place });
      setText(said, r.ok ? outcomeText(r.data, titles) : r.error);
      if (!r.ok || !r.data.can_add) return;
      const name = h("input", { attrs: { type: "text", maxlength: 64, autocomplete: "off" } });
      name.value = r.data.firmware;
      const add = button("Add it", () => once(add, async () => {
        const added = await api("POST", "api/control/boards", { place: place.place, name: name.value });
        if (!added.ok) {
          setText(said, added.error);
          return;
        }
        setText(said, "Added. It is under Other boards.");
        render(adding, []);
        ask.hidden = true;
        await reload();
      }));
      render(adding, [field("Name", name), h("div", { class: "row" }, [add])]);
    }), "secondary");
    const about = [
      ROUTES[place.route], place.address === place.title ? "" : place.address, place.hint && "looks like: " + place.hint,
      place.rssi === null ? "" : signalText(place.rssi),
    ].filter(Boolean).join(" · ");
    const stick = place.can_ask && place.used_by.length
      ? "Home Assistant takes it for: " + place.used_by.join(", ") + ". Leave it alone if that is right." : "";
    return h("section", { class: "device" }, [
      h("h3", { text: place.title }),
      h("p", { class: "muted", text: about }),
      why || stick ? h("p", { text: why || stick }) : null,
      place.can_ask ? h("div", { class: "row" }, [ask]) : null,
      said,
      adding,
    ]);
  }

  const look = button("Look for boards", () => once(look, async () => {
    setText(say, "Looking. This takes a few seconds.");
    const r = await api("POST", "api/control/boards/look", {});
    if (!r.ok) {
      setText(say, r.error);
      return;
    }
    const { places, ports_error: ports, bluetooth_error: bluetooth, gateways } = r.data;
    render(list, places.map(row));
    setText(say, [
      places.length ? "Found " + places.length + (places.length === 1 ? " place" : " places") + " where a board could be."
        : "Nothing found. For a board on a cable of this machine, add its port to board_ports in the app's Configuration tab. For one over Bluetooth, switch its Bluetooth console on.",
      ...gateways.map((one) => "The gateway " + one.name + " is connected"
        + (one.devices ? "." : ", and offers no device: admit one there with cookie-jar-usb admit.")),
      ports ? "Home Assistant's list of ports is not available: " + (own(ERRORS, ports) || ports) : "",
      bluetooth ? "What its Bluetooth hears is not available: " + (own(ERRORS, bluetooth) || bluetooth) : "",
    ].filter(Boolean).join(" "));
  }));
  return {
    el: h("div", { class: "card" }, [
      h("h2", { class: "card-title", text: "Add a board" }),
      h("p", { text: "The app looks at the serial ports it was given, at those of its gateways, and at what Home Assistant's Bluetooth hears. Looking opens nothing. Asking sends the question that each known firmware answers, and nothing else." }),
      h("div", { class: "row" }, [look]),
      say,
      list,
    ]),
    update(boards) { titles = new Map(boards.topics.map((topic) => [topic.id, topic.title])); },
  };
}
