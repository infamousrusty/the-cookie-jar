// SDR console: the radios, the machines they are plugged into and their drivers.
//
// Everybody can read this page. Only an administrator gets its buttons, and the platform
// checks that again.

"use strict";

import { button, collapsible, confirmButton, field, formatTime, h, once, placeholder, render, select, setText, table, viewHeader } from "./ui.js";
import { replace } from "./controls.js";
import { errorText } from "./errors.js";
import { place, toPage } from "./place.js";
import { ratesOf, waysOf } from "./radio.js";
import { OLD, facts, stateOf } from "./receivers.js";
import { formatFrequency, formatLevel, formatWidth } from "./scale.js";

/** Machines and drivers are not on the stream, so they are asked for. */
const AGAIN_MS = 5000;
const NODE_STATES = {
  pending: ["asks to join", "warn"], online: ["connected", "ok"], offline: ["not connected", "warn"], revoked: ["shut out", "warn"],
};
const TRANSPORTS = { usb: "USB", serial: "serial line", network: "network", none: "none, it is simulated" };
const DELIVERS = { stream: "samples without a break", burst: "samples in bursts, with silence between them", spectrum: "finished spectra, and no samples" };

/** What a radio can do, as names and texts. */
export function abilities(capabilities) {
  const ranges = capabilities.frequency.map(
    ({ low_hz: low, high_hz: high, verified }) => formatFrequency(low) + " to " + formatFrequency(high) + (verified ? "" : " (accepted, not promised)"),
  );
  const ways = new Map();
  for (const { delivery, size } of waysOf(capabilities)) {
    const rates = ratesOf(capabilities, delivery, size).map(({ sps, reliable }) => formatWidth(sps, "S/s") + (reliable ? "" : " (can lose samples)"));
    ways.set(DELIVERS[delivery] + (size === null ? "" : ", " + size + " points"), rates.join(", "));
  }
  const { gain, correction } = capabilities;
  const value = (number) => (gain.unit === "db" ? formatLevel(number, "dB") : "step " + number);
  return [
    ["Connected by", TRANSPORTS[capabilities.transport] || capabilities.transport],
    ["Receives", ranges.join(", ")],
    ...[...ways].map(([way, rates]) => ["Delivers " + way, rates]),
    ["Gain", gain ? gain.values.length + " values from " + value(gain.values[0]) + " to " + value(gain.values.at(-1)) + (gain.automatic ? ", or automatic" : "") : "cannot be set"],
    ["Corrects its frequency", correction ? "in steps of " + correction.step_ppm + " ppm; the platform corrects the rest" : "no; the platform does"],
    ["Says whether its tuner holds", capabilities.lock_report === "reported" ? "yes" : "no"],
    ["Transmits", "no. The platform only receives"],
  ];
}

/** The page. Gives a function that leaves it. */
export function hardware(root, app) {
  const page = new Hardware(root, app);
  return () => page.leave();
}

class Hardware {
  constructor(root, app) {
    this.app = app;
    this.administrator = app.me.role === "administrator";
    this.cards = new Map();
    this.nodes = [];
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.radios = h("div", { class: "stack" });
    this.empty = placeholder("No radio is known yet. One that is plugged in appears here by itself.");
    this.machines = h("div", { attrs: { tabindex: "-1", role: "group", "aria-label": "Machines" } });
    this.drivers = h("div");
    render(root, [
      ...viewHeader("Hardware", "Radios, the machines they are plugged into, and their drivers."),
      this.trouble,
      h("section", { class: "card" }, [h("h2", { class: "card-title", text: "Radios" }), this.empty, this.radios]),
      h("section", { class: "card" }, [h("h2", { class: "card-title", text: "Machines" }), this.machines, this.administrator ? this.joining() : null]),
      h("section", { class: "card" }, [h("h2", { class: "card-title", text: "Drivers" }), this.drivers]),
    ]);
    app.stream.on.radios = () => this.follow();
    this.follow();
    this.read();
    this.clock = setInterval(() => document.hidden || this.read(), AGAIN_MS);
  }

  leave() {
    clearInterval(this.clock);
    delete this.app.stream.on.radios;
    this.gone = true;
  }

  async attempt(work) {
    setText(this.trouble, "");
    try {
      await work();
      await this.read();
    } catch (refusal) {
      setText(this.trouble, refusal.message + (refusal.detail ? " (" + refusal.detail + ")" : ""));
    }
  }

  act(label, work, cls = "secondary") {
    const el = button(label, () => once(el, () => this.attempt(work)), cls);
    return el;
  }

  // --- radios ---

  follow() {
    const radios = [...this.app.stream.radios.values()].sort((a, b) => a.device.name.localeCompare(b.device.name) || (a.device.device_id < b.device.device_id ? -1 : 1));
    this.empty.hidden = radios.length > 0 || !this.app.stream.complete;
    const known = new Set(radios.map(({ device }) => device.device_id));
    for (const [id, card] of this.cards) {
      if (known.has(id)) continue;
      card.el.remove();
      this.cards.delete(id);
    }
    for (const radio of radios) {
      const id = radio.device.device_id;
      if (!this.cards.has(id)) {
        this.cards.set(id, new RadioCard(id, this));
        this.radios.append(this.cards.get(id).el);
      }
      this.cards.get(id).show(radio);
    }
  }

  // --- machines and drivers ---

  /** Ask for the machines and drivers. */
  async read() {
    let nodes;
    let drivers;
    try {
      [{ nodes }, { drivers }] = await Promise.all([this.app.ask("GET", "/nodes"), this.app.ask("GET", "/drivers")]);
    } catch {
      return; // what is there stays, and the line above says that nothing comes
    }
    if (this.gone) return;
    this.app.setNodes(nodes);
    const found = JSON.stringify([nodes.map((node) => ({ ...node, last_seen_at: node.state === "online" ? "" : node.last_seen_at })), drivers]);
    if (found === this.shown) return;
    this.shown = found;
    // The button that somebody is at is a new one afterwards, or gone with its reason.
    const at = this.machines.contains(document.activeElement) ? document.activeElement : null;
    const key = at?.getAttribute("data-key");
    render(this.machines, table(
      ["Machine", "State", "Kind", "Software", "Last seen", ""],
      nodes.map((node) => this.machine(node)),
      "Machines with radios",
    ));
    if (at) ([...this.machines.querySelectorAll("button")].find((one) => one.getAttribute("data-key") === key) ?? this.machines).focus();
    const name = (id) => nodes.find((node) => node.node_id === id)?.name || "";
    const lines = drivers.flatMap((driver) => driver.nodes.map((on) => [
      driver.title || driver.name,
      name(on.node_id),
      h("span", { class: "pill " + (on.problem ? "warn" : "ok"), text: on.problem ? "does not work" : "works" }),
      on.problem ? errorText(on.problem) + (on.detail ? " " + on.detail : "") : "—",
    ]));
    render(this.drivers, lines.length ? table(["Driver", "Machine", "State", "Why"], lines, "Drivers") : placeholder("No machine with drivers is connected."));
  }

  machine(node) {
    const { ask, prove } = this.app;
    const change = (part) => () => prove(() => ask("PATCH", "/nodes/" + node.node_id, part));
    const confirmed = (label, again, work) => {
      const el = confirmButton(label, again, () => this.attempt(work), "danger");
      return el;
    };
    const [word, look] = NODE_STATES[node.state] || [node.state, ""];
    const buttons = [];
    if (this.administrator && node.kind === "remote") {
      if (node.state === "pending") buttons.push(this.act("Let it in", change({ admitted: true }), ""));
      if (node.state !== "revoked") buttons.push(confirmed("Shut out", "Shut it out for good", change({ admitted: false })));
      if (node.state !== "online") {
        buttons.push(confirmed("Forget", "Forget it with its radios", () => prove(() => ask("DELETE", "/nodes/" + node.node_id))));
      }
    }
    for (const one of buttons) {
      one.title = node.name; // said after the name of the button, which can change
      one.setAttribute("data-key", node.node_id + one.textContent);
    }
    return [
      node.name,
      h("span", { class: "pill " + look, text: word }),
      node.kind === "local" ? "this platform's own" : node.machine || "elsewhere",
      node.software || "—",
      node.state === "online" ? "now" : formatTime(node.last_seen_at),
      buttons.length ? h("div", { class: "row" }, buttons) : "",
    ];
  }

  joining() {
    if (!place.joins) {
      return h("p", { class: "muted" }, [
        "A machine near the antenna can bring its radios here too, once there is a port for it. ",
        h("a", { href: toPage("setup"), text: "Open one under Set up" }),
        ".",
      ]);
    }
    const name = h("input", { attrs: { type: "text", maxlength: 64, autocomplete: "off" } });
    const url = h("input", { attrs: { type: "url", autocomplete: "off", placeholder: "https://…" } });
    if (place.address) url.value = place.address;
    else if (location.protocol === "https:") url.value = location.origin;
    const text = h("textarea", { class: "mono", attrs: { rows: 4, readonly: true, "aria-label": "Text for the new machine" } });
    const given = h("div", { attrs: { hidden: true } }, [
      h("p", { text: "On the other machine, run sdrctl join and paste this. It works once and for a quarter of an hour. It holds a secret, so send it on a safe way." }),
      text,
    ]);
    const make = this.act("Make the text", async () => {
      const made = await this.app.prove(() => this.app.ask("POST", "/enrolments", { name: name.value.trim(), url: url.value.trim() }));
      text.value = made.text;
      given.hidden = false;
      text.focus();
      text.select();
    }, "");
    return collapsible("Add a machine", h("div", { class: "stack" }, [
      h("p", { class: "muted", text: "For radios at another place. It calls this platform over HTTPS, and nothing has to be opened there. Give the address as that machine reaches it." }),
      h("div", { class: "filters" }, [field("Its name", name), field("Address of this platform", url)]),
      h("div", { class: "row" }, [make]),
      given,
    ]), false);
  }
}

/** One radio on the page. Its fields are built once, so nobody is disturbed while they type. */
class RadioCard {
  constructor(id, page) {
    this.id = id;
    this.page = page;
    this.saved = {};
    this.pill = h("span", { class: "pill" });
    this.name = h("h3", { class: "card-subtitle", attrs: { tabindex: "-1" } });
    this.trouble = h("p", { class: "form-message" });
    this.about = facts(["Machine", "Where", "Driver", "Hardware", "Known since", "Last seen"]);
    this.buttons = h("div", { class: "row" });
    this.can = h("div");
    this.sessions = h("div");
    this.el = h("section", { class: "subcard" }, [
      h("div", { class: "row spread" }, [this.name, this.pill]),
      this.trouble,
      this.about.list,
      page.administrator ? this.form() : null,
      this.buttons,
      this.can,
      page.administrator || page.app.me.role === "operator" ? this.past() : null,
    ]);
  }

  form() {
    const text = (label, length) => h("input", { attrs: { type: "text", maxlength: length, autocomplete: "off", "aria-label": label } });
    this.fields = { name: text("Name", 64), model: text("Model", 80), antenna: text("Antenna", 80), driver: select([]) };
    const save = this.page.act("Save", async () => {
      const part = {};
      for (const [name, input] of Object.entries(this.fields)) if (input.value.trim() !== this.saved[name]) part[name] = input.value.trim();
      if (Object.keys(part).length) await this.page.app.ask("PATCH", "/devices/" + this.id, part);
    });
    return h("div", { class: "filters radio-form" }, [
      field("Name", this.fields.name),
      field("Model", this.fields.model),
      field("Antenna", this.fields.antenna),
      field("Driver", this.fields.driver),
      h("div", { class: "row" }, [save]),
    ]);
  }

  past() {
    const list = h("div");
    return collapsible("When it was open", list, false, async (open) => {
      if (!open) return;
      try {
        const { sessions } = await this.page.app.ask("GET", "/sessions?limit=20&device_id=" + this.id);
        render(list, sessions.length ? table(["From", "Until", "Frequency", "Lost samples", "Ended with"], sessions.map((one) => [
          formatTime(one.started_at),
          one.ended_at ? formatTime(one.ended_at) : "still open",
          formatFrequency(one.configuration.centre_hz),
          (one.dropped_samples + one.missing_samples).toLocaleString(),
          one.error ? errorText(one.error) : "—",
        ]), "When this radio was open") : placeholder("It was never open."));
      } catch (refusal) {
        render(list, placeholder(refusal.message));
      }
    });
  }

  show(radio) {
    const { device, status, capabilities } = radio;
    const { app } = this.page;
    setText(this.name, device.name);
    const [word, look] = app.stream.up ? stateOf(radio) : OLD;
    setText(this.pill, word);
    this.pill.className = "pill " + look;
    setText(this.trouble, status.error ? errorText(status.error) : "");
    this.about.set("Machine", app.node(device.node_id));
    this.about.set("Where", device.locator);
    this.about.set("Driver", device.driver);
    this.about.set("Hardware", [device.model, device.chip, device.firmware].filter(Boolean).join(", "));
    this.about.set("Known since", formatTime(device.created_at));
    this.about.set("Last seen", device.connected ? "now" : formatTime(device.last_seen_at));
    if (this.fields) this.fill(device);

    const offered = JSON.stringify(capabilities ?? null);
    if (offered !== this.offered) {
      this.offered = offered;
      render(this.can, capabilities ? collapsible("What it can do", h("div", {}, [
        h("dl", { class: "details" }, abilities(capabilities).flatMap(([name, text]) => [h("dt", { text: name }), h("dd", { text })])),
        h("ul", { class: "muted" }, capabilities.limitations.map((text) => h("li", { text }))),
      ]), false) : h("p", { class: "muted", text: "What it can do is known once it was open for the first time." }));
    }
    this.showButtons(device);
  }

  fill(device) {
    const { driver } = this.fields;
    const drivers = device.drivers.length ? device.drivers : [device.driver];
    if ([...driver.options].map((one) => one.value).join() !== drivers.join() && document.activeElement !== driver) {
      driver.replaceChildren(...drivers.map((name) => h("option", { attrs: { value: name }, text: name })));
      driver.value = this.saved.driver = device.driver;
    }
    for (const [name, input] of Object.entries(this.fields)) {
      // What somebody has typed and not saved yet stays.
      if (input.value === (this.saved[name] ?? "")) input.value = device[name];
      this.saved[name] = device[name];
    }
  }

  showButtons({ state, connected }) {
    if (!this.page.administrator || (state === this.state && connected === this.connected)) return;
    Object.assign(this, { state, connected });
    const change = (part) => () => this.page.app.ask("PATCH", "/devices/" + this.id, part);
    const found = [];
    if (state === "found" || state === "disabled") found.push(this.page.act("Put into service", change({ enabled: true }), ""));
    else found.push(this.page.act("Switch off", change({ enabled: false })));
    // One that is still there would be found again at once.
    if (!connected) {
      found.push(confirmButton("Forget", "Forget this radio", () => this.page.attempt(() => this.page.app.ask("DELETE", "/devices/" + this.id)), "danger"));
    }
    replace(this.buttons, found, this.name);
  }
}
