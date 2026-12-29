// SDR console: all receivers at a glance.

"use strict";

import { button, formatNumber, formatTime, h, once, placeholder, render, setText, viewHeader } from "./ui.js";
import { errorText } from "./errors.js";
import { toPage } from "./place.js";
import { decidesGain } from "./radio.js";
import { bandOf, formatFrequency, formatLevel, formatWidth } from "./scale.js";

const STATES = {
  found: ["found, not in service", "warn"],
  ready: ["ready", "ok"],
  in_use: ["in use", "ok"],
  lost: ["not connected", "warn"],
  failed: ["does not work", "warn"],
  disabled: ["switched off", ""],
};

/** What is seen of a radio while the line is lost was told before that. */
export const OLD = ["no news", "warn"];

/** How a radio is, in words, and the look of it. */
export function stateOf({ device, status }) {
  if (status.session_id && status.state === "lost") return ["lost, is looked for", "warn"];
  if (device.state === "disabled" && !device.connected) return ["switched off, not connected", ""];
  return STATES[status.state] || STATES[device.state] || [status.state, ""];
}

/** Who has a radio. */
export function holderOf(lease, me, here = false) {
  if (!lease) return "";
  const since = " since " + new Date(lease.acquired_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (lease.holder_id !== me.user.user_id) return "Used by " + lease.holder_name + since;
  return here ? "You control it" : "You use it elsewhere" + since;
}

/** What the gain of a radio is. */
export function gainOf(configuration, capabilities) {
  if (!capabilities?.gain) return "cannot be set";
  if (decidesGain(capabilities, configuration)) return "automatic";
  if (configuration.gain === null || configuration.gain === undefined) return "as the radio begins";
  return capabilities.gain.unit === "db" ? formatLevel(configuration.gain, "dB") : "step " + configuration.gain;
}

/** A list of names and values whose values can change in place. */
export function facts(names) {
  const values = new Map(names.map((name) => [name, h("dd")]));
  const list = h("dl", { class: "details" }, names.flatMap((name) => [h("dt", { text: name }), values.get(name)]));
  return {
    list,
    set(name, text) {
      setText(values.get(name), text || "—");
    },
  };
}

const FACTS = [
  "Hardware", "Connection", "Antenna", "Frequency", "Hears", "Sample rate", "Gain", "In use", "Level", "Tuner", "Lost samples", "Processor", "Last seen",
];

/** The page. Gives a function that leaves it. */
export function receivers(root, app) {
  const cards = new Map();
  const list = h("div", { class: "receivers" });
  const empty = placeholder("");
  render(root, [...viewHeader("Receivers", "Every radio that the platform knows, as it is now."), empty, list]);

  const follow = () => {
    const radios = [...app.stream.radios.values()].sort((a, b) => a.device.name.localeCompare(b.device.name) || (a.device.device_id < b.device.device_id ? -1 : 1));
    empty.hidden = radios.length > 0;
    setText(empty, app.stream.complete ? "No radio is known yet. Plug one in: it appears here and under Hardware by itself." : "Connecting to the platform.");
    const known = new Set();
    const order = [];
    for (const radio of radios) {
      const id = radio.device.device_id;
      known.add(id);
      if (!cards.has(id)) cards.set(id, card(id, app));
      cards.get(id).show(radio);
      order.push(cards.get(id).el);
    }
    for (const id of cards.keys()) if (!known.has(id)) cards.delete(id);
    // Moving a card would take the focus out of it.
    if (order.length !== list.children.length || order.some((el, at) => el !== list.children[at])) render(list, order);
  };
  app.stream.on.radios = follow;
  follow();
  return () => delete app.stream.on.radios;
}

function card(id, app) {
  const name = h("h2", { class: "card-title" });
  const pill = h("span", { class: "pill" });
  const simulated = h("span", { class: "pill warn", text: "simulated" });
  const trouble = h("p", { class: "form-message" });
  const about = facts(FACTS);
  const open = h("a", { class: "btn", text: "Open the console", href: toPage("console", id) });
  let failure = "";
  // One that this tab has started goes on while another page is open, so it can be stopped here.
  const stop = button("Stop", () => once(stop, async () => {
    failure = "";
    try {
      await app.control(id).stop();
      open.focus();
    } catch (refusal) {
      failure = refusal.message;
      setText(trouble, failure);
    }
  }), "secondary");
  const el = h("section", { class: "card receiver" }, [
    h("div", { class: "row spread" }, [name, h("span", { class: "row" }, [simulated, pill])]),
    trouble,
    about.list,
    h("div", { class: "row" }, [open, stop]),
  ]);
  return {
    el,
    show({ device, status, capabilities, lease }) {
      const here = app.control(id).holder === "here";
      stop.hidden = !here || !app.stream.up;
      stop.setAttribute("aria-label", "Stop " + device.name);
      setText(name, device.name);
      const [word, look] = app.stream.up ? stateOf({ device, status }) : OLD;
      setText(pill, word);
      pill.className = "pill " + look;
      simulated.hidden = !device.simulated;
      setText(trouble, failure || (status.overload ? "The radio is overloaded. Lower the gain." : status.error ? errorText(status.error) : ""));
      open.hidden = ["found", "disabled"].includes(device.state);
      open.setAttribute("aria-label", "Open the console of " + device.name);
      const { configuration } = status;
      const running = Boolean(status.session_id && configuration);
      const { node } = app;
      about.set("Hardware", [device.model, device.chip, device.firmware].filter(Boolean).join(", "));
      about.set("Connection", [node(device.node_id), "driver " + device.driver].filter(Boolean).join(", "));
      about.set("Antenna", device.antenna);
      about.set("Frequency", running ? formatFrequency(configuration.centre_hz) : "");
      about.set("Hears", running ? bandOf(configuration) : "");
      about.set("Sample rate", running ? formatWidth(configuration.sample_rate_sps, "S/s") : "");
      about.set("Gain", running ? gainOf(configuration, capabilities) : "");
      about.set("In use", holderOf(lease, app.me, here));
      const { level_dbfs: level, locked, load } = status;
      about.set("Level", running && typeof level === "number" ? formatLevel(level) : "");
      about.set("Tuner", running ? (locked === true ? "holds its frequency" : locked === false ? "does not hold its frequency" : "does not say whether it holds its frequency") : "");
      about.set("Lost samples", running ? formatNumber(status.dropped_samples + status.missing_samples) : "");
      about.set("Processor", running && typeof load === "number" ? Math.round(load * 100) + " % of a core" : "");
      about.set("Last seen", device.connected ? "now" : formatTime(device.last_seen_at));
    },
  };
}
