// "Live results": what a Biscuit, or another board, has heard in the last half hour, one row for
// each access point, Bluetooth device, Wi-Fi client or detection (ADR-0028).
//
// The list lives in memory where the Biscuit is connected (Home Assistant, or
// this app) and nowhere else: nothing here is saved. This page asks for it
// every couple of seconds and changes rows in place, so that text can be read
// and copied while a scan is running. Names come from other people's radios
// and are only ever set as text.

import { api, button, ERRORS, field, formatNumber, h, once, release, render, select, setText, viewHeader } from "./ui.js";
import { setupHint } from "./setup.js";
import { ageText, DEVICES_ROUTE, linkState, liveRoute, localProblem, ownLink, remoteProblem, scanLabel, signalText, whyRefused } from "./biscuits.js";
import { aboutText, isOf, KINDS, kindText, unnamedText } from "./heard.js";
import { boardPath, boardProblem, groupChooser, listBoards, partTexts, saidOf, TOGETHER } from "./boards.js";
import { endedText, EVERYDAY, listenPicker, nothingYetText, refusedText, rotaText, roundSeconds, roundTexts, TURN_SECONDS } from "./listen.js";

const REFRESH_MS = 2000;
// The Biscuits themselves (names, links) change seldom: every fifth round.
const BISCUITS_EVERY = 5;
// The integration in Home Assistant and this app do not go together: it is not used.
const APART = new Set(["integration_outdated", "app_outdated"]);
// A device not heard for this long is shown as quiet. A Biscuit that scans Wi-Fi
// reports a network once or twice a minute, and a client many times. A sniffer goes
// through the sixteen Zigbee channels, and a sensor there says little.
const QUIET_SECONDS = { ap: 180, bt: 60, sta: 60, find: 180, zigbee: 600 };

// The words for those scans when they were started somewhere else, by catalogue key.
const SCANNING = {
  scan_all: "scanning Wi-Fi",
  sniffbt_all: "scanning Bluetooth",
  wardriveall: "scanning Wi-Fi and Bluetooth",
};
const STOP = "stopscan";
// The parts of the list, for when one of them had to make room (`full`).
const PLACES = {
  devices: "devices",
  found: "detections",
  searched: "devices that a search reported",
  disconnects: "disconnect frames",
};

const WEAKEST = -999;
const strength = (item) => (item.rssi === null ? WEAKEST : item.rssi);
const SORTS = [
  ["signal", "Strongest first", (a, b) => strength(b) - strength(a)],
  ["recent", "Last heard first", (a, b) => a.last_age - b.last_age],
  ["new", "Newest first", (a, b) => a.first_age - b.first_age],
  ["name", "Name", (a, b) => Number(!a.name) - Number(!b.name) || a.name.localeCompare(b.name)],
];

// For so long, Home Assistant without its integration is taken to be starting.
const STARTING_MS = 600000;

const NOT_CONNECTED = ["not connected", "warn"];
// Home Assistant says with these that it holds no link to that Biscuit.
const UNLINKED = ["integration_missing", "ha_device_not_found"];
// What is known of a Biscuit's list as long as only its turns are.
const NOTHING_HEARD = { items: [], total: 0, full: [], keep_seconds: 0, frames: null, connected: false, scan_state: "idle", scan_known: false, problem: "" };

/** That list, some seconds later: nothing in it was heard just now, and what is old is forgotten. */
function aged(answer, seconds) {
  const later = (age) => (age === null ? null : age + seconds);
  const items = answer.items.map((item) => ({ ...item, first_age: later(item.first_age), last_age: later(item.last_age), burst_age: later(item.burst_age) }))
    .filter((item) => item.last_age < answer.keep_seconds);
  return {
    ...answer, items, total: answer.total - (answer.items.length - items.length),
    frames: answer.frames && { ...answer.frames, age: later(answer.frames.age) },
  };
}

/** Every Biscuit and board whose list can be shown, as {target, name, link, commands, topics}; `board` for a board. */
function listBiscuits(data) {
  const found = [];
  const remote = data.homeassistant || {};
  for (const d of remote.devices || []) {
    found.push({ target: "ha:" + d.device_id, name: d.name, address: d.address, link: linkState(d), commands: true, topics: d.topics });
  }
  // Home Assistant is starting, say. The turns wait for it in the app, and it
  // must be possible to stop them meanwhile.
  for (const d of remote.taking_turns || []) {
    found.push({ target: "ha:" + d.device_id, name: d.name || "Biscuit", address: d.address, link: NOT_CONNECTED, commands: true, topics: (data.topics || []).map((topic) => topic.id) });
  }
  const local = data.local || {};
  if (local.transport === "uart") {
    // The app only listens on a cable, so there is no link to report.
    found.push({ target: "local", name: "Biscuit on a serial cable", link: null, commands: false });
  } else if (local.connected) {
    found.push({ target: "local", name: local.connected, link: ownLink("connected"), commands: true, topics: local.topics });
  } else if (local.heard_from) {
    // Its list outlives the connection, for as long as anything is in it.
    found.push({ target: "local", name: local.heard_from, link: ownLink(local.link.state), commands: false });
  }
  return [...found, ...listBoards(data)];
}

function pathOf(target) {
  return boardPath(target) || (target === "local"
    ? "api/control/devices/local"
    : "api/control/devices/ha/" + encodeURIComponent(target.slice("ha:".length)));
}

/** One device's row: `el`, and `update(item, about, quiet)` which changes only what is different. */
function deviceRow() {
  const name = h("div", { class: "live-name" });
  const id = h("div", { class: "muted mono" });
  const kind = h("div");
  const detail = h("div", { class: "muted" });
  const channel = h("div");
  const band = h("div", { class: "muted" });
  const meter = h("meter", { attrs: { min: -100, max: -30, "aria-hidden": "true" } });
  const signal = h("span");
  const best = h("span", { class: "muted" });
  const last = h("div");
  const seen = h("div", { class: "muted" });
  const cell = (cls, children) => h("td", { class: cls, attrs: { role: "cell" } }, children);
  const el = h("tr", { attrs: { role: "row" } }, [
    cell("live-device", [name, id]),
    cell("live-kind", [kind, detail]),
    cell("live-channel", [channel, band]),
    cell("live-signal", [h("div", {}, [signal, " ", best]), meter]),
    cell("live-heard", [last, seen]),
  ]);
  return {
    el,
    update(item, about, quiet) {
      // What never says a name is headed by its identifier instead.
      const unnamed = unnamedText(item);
      const byId = !item.name && !unnamed;
      setText(name, item.name || unnamed || item.id);
      name.classList.toggle("muted", !item.name && !byId);
      name.classList.toggle("mono", byId);
      setText(id, byId ? "" : item.id);
      setText(kind, kindText(item));
      setText(detail, about);
      setText(channel, item.channel === null ? "" : "Channel " + item.channel);
      setText(band, item.band);
      setText(signal, signalText(item.rssi));
      meter.hidden = item.rssi === null;
      if (item.rssi !== null) meter.value = item.rssi;
      setText(best, item.best === null || item.best === item.rssi ? "" : "best " + item.best);
      setText(last, ageText(item.last_age));
      setText(seen, item.seen === 1 ? "once" : formatNumber(item.seen) + " times");
      el.classList.toggle("live-quiet", quiet);
    },
  };
}

/** The table of heard devices: `el`, and `show(items, about, quiet)` in the order given, with what those two say of each. */
function deviceTable() {
  const body = h("tbody", { attrs: { role: "rowgroup" } });
  const heading = (text) => h("th", { text, attrs: { scope: "col", role: "columnheader" } });
  // The roles are given because the stylesheet lays the table out as blocks on
  // a narrow screen, which would otherwise take its meaning from it.
  const list = h("table", { class: "table live-table", attrs: { role: "table" } }, [
    h("caption", { class: "sr-only", text: "Devices heard" }),
    h("thead", { attrs: { role: "rowgroup" } }, [
      h("tr", { attrs: { role: "row" } }, ["Device", "Type", "Channel", "Signal", "Last heard"].map(heading)),
    ]),
    body,
  ]);
  const el = h("div", { class: "table-wrap" }, [list]);
  const rows = new Map();

  /** True while the operator has text in the list selected, to copy it. */
  function selecting() {
    const selection = document.getSelection();
    // Wherever it was started: a drag from the headings runs into the list too.
    return Boolean(selection) && !selection.isCollapsed && selection.getRangeAt(0).intersectsNode(body);
  }

  function show(items, about, quiet) {
    const wanted = new Set(items.map((item) => item.ref));
    for (const [ref, row] of rows) {
      if (!wanted.has(ref)) {
        row.el.remove();
        rows.delete(ref);
      }
    }
    // Moving a row would drop the selection in it: they stay where they are
    // until it is gone.
    const still = selecting();
    items.forEach((item, index) => {
      let row = rows.get(item.ref);
      const fresh = !row;
      if (fresh) {
        row = deviceRow();
        rows.set(item.ref, row);
      }
      row.update(item, about(item), quiet(item));
      if (still && fresh) body.append(row.el);
      else if (!still && body.children[index] !== row.el) body.insertBefore(row.el, body.children[index] || null);
    });
    el.hidden = !items.length;
  }
  return { el, show };
}

/** Buttons that choose one kind, each with how many there are: `el`, `update(items)`, `chosen()`. */
function kindFilter(onChange) {
  let chosen = "";
  const options = [["", "All"], ...KINDS].map(([kind, text]) => {
    const el = button(text, () => {
      chosen = kind;
      mark();
      onChange();
    }, "secondary chip");
    return { kind, text, el };
  });
  const mark = () => options.forEach((o) => o.el.setAttribute("aria-pressed", String(o.kind === chosen)));
  mark();
  return {
    el: h("div", { class: "chips", attrs: { role: "group", "aria-label": "Show" } }, options.map((o) => o.el)),
    chosen: () => chosen,
    update(items) {
      for (const o of options) {
        const count = o.kind ? items.filter((item) => isOf(o.kind, item)).length : items.length;
        setText(o.el, o.text + " " + formatNumber(count));
        // Only some boards hear it, and most operators have none of those.
        if (o.kind === "zigbee") o.el.hidden = !count && chosen !== o.kind;
      }
    },
  };
}

export async function liveView(main, params) {
  // The Biscuit the operator chose, and the one that is shown: another only
  // while theirs is not listed.
  let wanted = params.get("device") || "";
  let target = wanted;
  let known = []; // the Biscuits last listed
  let summaries = new Map(); // what each catalogue command does, by key
  let topics = []; // everything that can be listened for, by a Biscuit
  let boardTopics = []; // and by some other board
  let heard = null; // the last answer about `target`
  let heardAt = 0; // when the list in it was as it is
  let failing = ""; // why it cannot be asked for now, as a code
  let missingSince = null; // when Home Assistant turned out to have no integration for them
  const orders = new Map(); // by Biscuit: a number for the last thing that was asked of it
  let answers = 0; // how many requests to change something have been answered
  let failed = ""; // the Biscuit that is shown, when the last of them came to nothing
  let said = { text: "", target: "", name: "" }; // under the buttons, and of which Biscuit
  let lastSaid = ""; // what it last reported to have gone wrong
  const addresses = new Map(); // by Biscuit: the device it is, whatever Home Assistant calls it
  let paused = false;
  let round = 0;
  let timer = null;

  // -- the Biscuit and its scans ----------------------------------------------
  const picker = h("select");
  const pickerField = field("Device", picker);
  const link = h("span", { class: "pill", attrs: { hidden: true } });
  const scan = h("span", { class: "pill", attrs: { hidden: true } });
  const note = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  // A notice is on the page before it says anything: a screen reader announces
  // a change of its text, and not always one that appears with its text.
  const announced = () => h("p", { class: "notice", attrs: { role: "status" } });
  const problem = announced();
  const drawNote = () => setText(note, (said.text && said.target !== target ? said.name + ": " : "") + said.text);
  /** Say it under the buttons, with the name of the Biscuit it is about whenever another one is shown. */
  function say(text, { target: about, name } = current() || { target, name: "" }) {
    said = { text, target: about, name };
    drawNote();
  }
  const instead = announced();
  // Why a command came to nothing is known only after it was sent.
  const trouble = announced();

  const whyNot = (r, biscuit) => whyRefused(r, biscuit && !biscuit.board && biscuit.topics, topics);

  /** Nothing of what was said before holds any more: the operator does something else. */
  function quiet() {
    say("");
    choice.quiet();
    failed = "";
  }

  /**
   * Ask something of the Biscuit that is shown; resolves, once that is
   * answered, to whether it was taken, and is what the operator last wanted of
   * the page. Why it was not is said in the words of `why`, and by `tell`
   * while that Biscuit is shown.
   */
  async function ask(path, body, tell = say, why = whyNot) {
    quiet();
    // Acting on the Biscuit that is shown is choosing it.
    const asked = wanted = target;
    const biscuit = current();
    const order = {};
    orders.set(asked, order);
    const r = await api("POST", pathOf(asked) + path, body);
    answers += 1;
    // Something else was asked of it meanwhile, and that is what counts now.
    if (orders.get(asked) !== order) return false;
    // Another one can be shown by now, and that this one was not stopped is news all the same.
    if (asked !== target) {
      if (!r.ok) say(why(r, biscuit), biscuit);
      return false;
    }
    if (!r.ok) {
      failed = asked;
      tell(why(r, biscuit));
    }
    // What became of the turns is in the answer. The rest is asked for now, which
    // can take long: no button waits for that.
    const rota = r.ok ? r.data.rota || null : r.data && r.data.rota;
    if (rota !== undefined && (heard || rota)) {
      heard = { ...(heard || NOTHING_HEARD), rota };
      drawBiscuit();
      draw();
    }
    refresh();
    return r.ok;
  }
  const group = groupChooser(() => drawBiscuit());
  const members = () => group.chosen().map((b) => b.id);
  const pressed = (work) => (event) => once(event.currentTarget, work);
  const halt = button("Stop", pressed(stop), "secondary");
  function listen(ids, seconds, tell) {
    release(halt); // what is asked for after a Stop can be stopped, whatever became of that one
    return ask("/scan", {
      listen: ids, seconds, ...(target === TOGETHER ? { boards: members(), everyone: group.everyone() } : {}),
    }, tell);
  }
  function stop() {
    const turning = Boolean(heard) && roundSeconds(heard.rota) > 0;
    return ask("/command", { ...(target === "local" ? { command: "run" } : {}), key: STOP, args: "", confirm: "" }, say, (r, biscuit) => {
      // The turns end in the app, whether or not the Biscuit can be told.
      const over = turning && Boolean(r.data) && r.data.rota === null;
      if (r.code === "outcome_unknown") return saidOf(biscuit, over ? "No more scans are started. " : "") + whyNot(r, biscuit);
      return saidOf(biscuit, over ? "No more scans are started, but the Biscuit could not be told to stop the one it runs. "
        : "The Biscuit could not be told to stop. ") + whyNot(r, biscuit);
    });
  }
  const everyday = EVERYDAY.map(([text, ids]) => [button(text, pressed(() => listen(ids, TURN_SECONDS)), "secondary"), ids]);
  const scans = h("div", { class: "actions" }, [
    ...everyday.map(([el]) => el),
    halt,
  ]);
  const turns = h("p", { class: "live-turns", attrs: { hidden: true } });
  const parts = h("ul", { attrs: { hidden: true } });
  const missing = announced();
  // Announced, unlike the line above, which counts down, and unlike its age.
  const over = h("span", { attrs: { role: "status" } });
  const overSince = h("span", { class: "muted" });
  const again = button("Listen again", () => once(again, async () => {
    const { chosen, seconds } = heard.rota;
    if (!(await listen(chosen, seconds))) return;
    // The button goes with what it was about, unless the operator went before it.
    const active = document.activeElement;
    if (active === again || active === document.body) choice.focus();
  }), "secondary");
  const ended = h("div", { class: "live-ended" }, [h("p", {}, [over, " ", overSince]), again]);
  // The picker says itself why a start came to nothing, unless it was folded meanwhile.
  const choice = listenPicker(
    (ids, seconds, tell) => listen(ids, seconds, (text) => (choice.el.open ? tell : say)(text)),
    () => { wanted = target; },
  );
  const cable = h("p", { class: "muted", attrs: { hidden: true } });
  const devices = h("a", { class: "text-link", href: DEVICES_ROUTE, text: "All commands and settings" });

  // -- the list -----------------------------------------------------------------
  const kinds = kindFilter(() => draw());
  const search = h("input", { attrs: { type: "search", maxlength: 64, autocomplete: "off", placeholder: "Name, address or type" } });
  search.addEventListener("input", () => draw());
  const order = select(SORTS.map(([value, text]) => [value, text]), SORTS[0][0]);
  order.addEventListener("change", () => draw());
  const pause = button("Pause", () => {
    paused = !paused;
    pause.textContent = paused ? "Resume" : "Pause";
    draw();
    if (!paused) refresh();
  }, "secondary");
  const clear = button("Clear list", () => once(clear, async () => {
    quiet();
    const asked = wanted = target;
    const biscuit = current();
    const r = await api("POST", pathOf(asked) + "/heard/clear", {});
    answers += 1;
    if (!r.ok) say(r.error, biscuit);
    else if (asked === target && heard) heard = { ...heard, items: [], total: 0, full: [], frames: null };
    draw();
  }), "secondary");
  const list = deviceTable();
  const frames = h("p", { attrs: { hidden: true } });
  const empty = h("p", { class: "placeholder" });
  const extent = h("p", { class: "muted" });

  const nothing = h("div", { class: "card", attrs: { hidden: true } });
  const controls = h("div", { class: "card", attrs: { hidden: true } }, [
    h("div", { class: "live-biscuit" }, [pickerField, link, scan]),
    instead,
    group.el,
    scans,
    turns,
    parts,
    missing,
    ended,
    note,
    trouble,
    choice.el,
    cable,
    devices,
  ]);
  const results = h("div", { class: "card", attrs: { hidden: true } }, [
    kinds.el,
    h("div", { class: "live-tools" }, [field("Search", search), field("Sort by", order), pause, clear]),
    frames,
    list.el,
    empty,
    extent,
  ]);
  const loading = h("p", { class: "placeholder", text: "Loading…" });
  render(main, [
    ...viewHeader("Live results", "What your Biscuit or board hears, one line for each device, kept up to date while this page is open."),
    problem,
    nothing,
    controls,
    results,
    loading,
    h("p", { class: "muted", text: "This is kept in memory only, and a device is forgotten half an hour after it was last heard. What a scan hears can be personal data: use it only within an authorised scope." }),
  ]);

  /** Show another Biscuit. Its buttons do not wait for what was asked of the one before. */
  function turnTo(next) {
    target = next;
    heard = null;
    failing = "";
    lastSaid = "";
    [...scans.children, again, clear].forEach(release);
  }

  picker.addEventListener("change", () => {
    turnTo(picker.value);
    wanted = target;
    quiet();
    // The address says which Biscuit is shown, without a visit to a new page.
    history.replaceState(null, "", liveRoute(target));
    drawBiscuit();
    draw();
    refresh();
  });

  // -- drawing --------------------------------------------------------------------

  /** Say what keeps the page from being current; once, not on every round. */
  function complain(r) {
    // It was there a moment ago, so nothing is to be installed.
    const starting = r.code === "integration_missing" && isStarting();
    setText(problem, r.error
      + (starting ? " If Home Assistant is starting, this passes by itself." : "")
      + (heard ? " What is shown may be out of date." : ""));
  }

  const current = () => known.find((b) => b.target === target);
  const isStarting = () => missingSince === null || Date.now() - missingSince < STARTING_MS;

  /** What the Biscuit is doing, in words where there are any. */
  function doing(state, rota) {
    if (roundSeconds(rota)) return "taking turns";
    if (rota && !rota.ended && state !== "idle") return "listening";
    if (Object.hasOwn(SCANNING, state)) return SCANNING[state];
    return summaries.has(state) ? "running " + summaries.get(state) : scanLabel(state);
  }

  function drawBiscuit() {
    const biscuit = current();
    if (!biscuit) return;
    const options = known.map((b) => [b.target, b.name]);
    const shape = JSON.stringify(options);
    if (picker.dataset.shape !== shape) {
      render(picker, options.map(([value, text]) => h("option", { text, attrs: { value } })));
      picker.dataset.shape = shape;
    }
    picker.value = target;
    const shown = biscuit.board ? "The device" : "The Biscuit";
    setText(instead, wanted === target ? "" : shown + " shown here before is not available at the moment. This is " + biscuit.name + ".");
    link.hidden = !biscuit.link;
    if (biscuit.link) {
      setText(link, biscuit.link[0]);
      link.className = "pill " + biscuit.link[1];
    }
    const takingTurns = Boolean(heard) && roundSeconds(heard.rota) > 0;
    // Nothing is said of a Biscuit that has not been told anything since it was connected to.
    scan.hidden = !biscuit.link || !heard || !(heard.scan_known || takingTurns);
    if (heard) {
      setText(scan, doing(heard.scan_state, heard.rota));
      scan.className = "pill" + (heard.scan_state === "idle" && !takingTurns ? "" : " ok");
    }
    scans.hidden = choice.el.hidden = !biscuit.commands;
    group.el.hidden = target !== TOGETHER;
    if (target === TOGETHER) group.offer(biscuit.members);
    if (biscuit.commands) {
      // A board does what its firmware can, and nothing else is offered: updating changes little there.
      const able = target === TOGETHER ? [...new Set(group.chosen().flatMap((b) => b.topics))] : biscuit.topics;
      const offered = biscuit.board ? boardTopics.filter((topic) => able.includes(topic.id)) : topics;
      for (const [el, ids] of everyday) el.hidden = !ids.every((id) => offered.some((topic) => topic.id === id));
      choice.offer(target, offered, able, biscuit.board ? planAt(biscuit) : undefined);
      if (heard) choice.reflect(heard.rota);
    }
    drawTurns();
    cable.hidden = biscuit.commands;
    setText(cable, biscuit.link
      ? "Connect to this Biscuit again under Devices to scan with it."
      : "A cable carries no commands: start scans on the Biscuit itself.");
    const rota = heard && heard.rota;
    // The app takes it back with the next command. What a Biscuit said when it
    // refused a scan holds for as long as the others take turns without that one.
    const refusing = rota && !rota.ended && rota.refused.length > 0;
    const reported = lastSaid = (heard && heard.problem) || (refusing ? lastSaid : "");
    // Said once when it is also why the turns ended.
    setText(trouble, reported.startsWith("discover: ") || (rota && rota.ended === reported) ? ""
      : biscuit.board ? boardProblem(reported) : target === "local" ? localProblem(reported) : remoteProblem(reported));
  }

  /** Where the app says what a choice for this board, or for those that take part, comes to. */
  function planAt(board) {
    const which = board.members ? members() : [board.id];
    return "api/control/boards/plan?boards=" + which.map(encodeURIComponent).join(",")
      + (board.members && group.everyone() ? "&everyone=1" : "") + "&listen=";
  }

  /** What has its turn, in a place as high as the longest text of the round: the list below stays still. */
  function drawTurns() {
    const biscuit = current();
    // Every topic there is: what runs need not be among what is offered now.
    const titles = new Map([...boardTopics, ...topics].map((topic) => [topic.id, topic.title]));
    const text = heard ? saidOf(biscuit, rotaText(heard, titles)) : "";
    const all = heard ? roundTexts(heard, titles).map((each) => saidOf(biscuit, each)) : [];
    const shape = JSON.stringify(all);
    if (!turns.firstChild || turns.dataset.shape !== shape) {
      render(turns, [h("span"), ...all.map((each) => h("span", { class: "live-turn-room", text: each, attrs: { "aria-hidden": "true" } }))]);
      turns.dataset.shape = shape;
    }
    setText(turns.firstChild, text);
    turns.hidden = !text;
    const rota = heard && heard.rota;
    const doings = heard ? partTexts(heard.parts, titles) : [];
    if (heard && (heard.unheard || []).length) doings.push("None of these boards can listen for: " + heard.unheard.map((id) => titles.get(id)).join(", ") + ".");
    if (parts.dataset.shape !== JSON.stringify(doings)) {
      parts.dataset.shape = JSON.stringify(doings);
      render(parts, doings.map((each) => h("li", { text: each })));
    }
    parts.hidden = !doings.length;
    setText(missing, saidOf(biscuit, refusedText(rota, titles)));
    setText(over, heard ? saidOf(biscuit, endedText(heard, failing)) : "");
    setText(overSince, rota && rota.ended ? "That was " + (rota.ended_age < 90 ? "just now" : ageText(rota.ended_age)) + "." : "");
    ended.classList.toggle("notice", Boolean(over.textContent));
    const { commands, topics: able } = biscuit;
    // Not for what this Biscuit's side of the app cannot do (any more): the list would stay empty.
    again.hidden = !over.textContent || !commands || !rota.chosen.every((id) => able.includes(id));
  }

  /** What a row says about its device, for the search to look in. */
  function wordsOf(item, about) {
    return [item.name || unnamedText(item), item.id, about, item.detail, kindText(item)];
  }

  /** The Biscuit's own count of what is in the air, or "" when it has not been asked for one. */
  function framesText(counts) {
    if (!counts) return "";
    const some = [["beacons", "beacons"], ["probes", "probe requests"], ["deauths", "disconnect frames"], ["data", "data frames"], ["eapol", "handshake frames"]];
    return "Frames counted since that scan began: " + some.map(([key, words]) => formatNumber(counts[key]) + " " + words).join(", ")
      + (counts.weakest === null ? "" : ", at " + counts.weakest + " to " + counts.strongest + " dBm")
      + " (" + ageText(counts.age) + ").";
  }

  function draw() {
    const items = heard ? heard.items : [];
    kinds.update(items);
    const names = new Map(items.filter((item) => item.kind === "ap").map((item) => [item.id.toUpperCase(), item.name]));
    const titles = new Map([...boardTopics, ...topics].map((topic) => [topic.id, topic.title]));
    const about = (item) => aboutText(item, names, titles);
    // What has its turn only now and then is not quiet between two of them.
    const round = roundSeconds(heard && heard.rota);
    const quiet = (item) => item.last_age > QUIET_SECONDS[item.kind] + round;
    const words = search.value.trim().toLowerCase();
    const shown = items.filter((item) =>
      (!kinds.chosen() || isOf(kinds.chosen(), item))
      && (!words || wordsOf(item, about(item)).some((text) => text.toLowerCase().includes(words))));
    const compare = SORTS.find(([value]) => value === order.value)[2];
    // Equal ones keep one order from round to round, instead of trading places.
    shown.sort((a, b) => compare(a, b) || a.ref.localeCompare(b.ref));
    list.show(shown, about, quiet);
    setText(frames, framesText(heard && heard.frames));
    frames.hidden = !frames.textContent;

    empty.hidden = !heard || shown.length > 0;
    if (heard) {
      setText(empty, saidOf(current(), items.length
        ? "Nothing in the list matches."
        : paused
          ? "Nothing in the list. Resume to see what the Biscuit hears."
          : (heard.scan_known && heard.scan_state !== "idle") || round
            ? nothingYetText(heard)
            : (heard.frames ? "No devices heard yet." : "Nothing heard yet.") + (current().commands ? " Start a scan above." : "")));
      const parts = [];
      if (paused) parts.push("Paused: the list is not being updated.");
      if (heard.total > items.length) {
        parts.push("Showing " + formatNumber(items.length) + " of " + formatNumber(heard.total) + ": what was found, and the devices heard most recently.");
      }
      if (heard.full.length) {
        parts.push("There is no room for more " + heard.full.map((place) => PLACES[place]).join(", or ") + ": those heard longest ago made way for newer ones.");
      }
      setText(extent, parts.join(" "));
    } else {
      setText(extent, "");
    }
  }

  function drawNothing(data) {
    const remote = data.homeassistant || {};
    const local = data.local || {};
    const unreachable = remote.enabled && !remote.reachable;
    const hint = setupHint(remote.setup, data.version);
    render(nothing, [
      h("h2", { class: "card-title", text: "No Biscuit to listen to" }),
      h("p", { text: "Connect a Biscuit first: through Home Assistant and a Bluetooth proxy, or to this app's own Bluetooth. Or add another board under Devices." }),
      hint || unreachable ? h("p", { class: "notice", text: hint || ERRORS[remote.error] || ERRORS.ha_unavailable }) : null,
      local.problem && !(remote.devices || []).length ? h("p", { class: "muted", text: "This app's own Bluetooth: " + localProblem(local.problem) }) : null,
      h("div", { class: "row" }, [h("a", { class: "btn", href: DEVICES_ROUTE, text: "Open Devices" })]),
    ]);
  }

  // -- asking ---------------------------------------------------------------------

  /**
   * Stay with the Biscuit that is wanted when Home Assistant has it under another
   * id now: The Cookie Jar has taken it over from Biscuit Recon (ADR-0034).
   */
  function follow(found) {
    found.filter((b) => b.address).forEach((b) => addresses.set(b.target, b.address));
    const address = addresses.get(wanted);
    if (!address || found.some((b) => b.target === wanted)) return;
    const same = found.find((b) => b.address === address);
    if (!same) return;
    const before = wanted;
    wanted = same.target;
    known = known.filter((b) => b.target !== before);
    if (said.target === before) said = { ...said, target: wanted };
    if (failed === before) failed = wanted;
    choice.renamed(before, wanted);
    history.replaceState(null, "", liveRoute(wanted));
  }

  async function askBiscuits() {
    const r = await api("GET", "api/control/devices");
    if (!main.isConnected) return;
    if (!r.ok) {
      complain(r);
      return;
    }
    summaries = new Map((r.data.catalogue || []).map((c) => [c.key, c.summary]));
    topics = r.data.topics || [];
    boardTopics = (r.data.boards || {}).topics || [];
    const remote = r.data.homeassistant || {};
    const found = listBiscuits(r.data);
    follow(found);
    const missing = remote.error === "integration_missing";
    // Those whose scans take turns are waited for by the app, and for longer.
    if (!missing) missingSince = null;
    else if (missingSince === null || (remote.taking_turns || []).length) missingSince = Date.now();
    // Home Assistant not answering says nothing about its Biscuits: keep them.
    // Nor does it for a while when it has no integration for them: it had, and is starting.
    // That the integration it has and this app do not go together is an answer.
    const unknown = remote.enabled && !remote.reachable && (missing ? isStarting() : !APART.has(remote.error));
    // Nor does the page turn away from one that it still says it could not stop.
    const kept = known.filter((b) => b.target.startsWith("ha:") && (unknown || b.target === failed) && !found.some((f) => f.target === b.target));
    if (missing || remote.reachable) kept.forEach((b) => { b.link = NOT_CONNECTED; });
    known = [...kept, ...found];
    const before = target;
    if (wanted !== target && known.some((b) => b.target === wanted)) turnTo(wanted);
    if (!current()) {
      // The one asked for is not there (any more): one that is connected, or any.
      const next = known.find((b) => b.link && b.link[1] === "ok") || known[0];
      turnTo(next ? next.target : "");
      wanted = wanted || target;
    }
    if (target !== before) {
      drawNote();
      draw(); // nothing of the other one's list stays under this one's name
    }
    loading.hidden = true;
    nothing.hidden = known.length > 0;
    controls.hidden = results.hidden = !known.length;
    if (known.length) {
      drawBiscuit();
    } else {
      setText(problem, "");
      const shape = JSON.stringify([r.data.homeassistant, r.data.local]);
      if (nothing.dataset.shape !== shape) {
        drawNothing(r.data);
        nothing.dataset.shape = shape;
      }
    }
  }

  async function askHeard() {
    const asked = target;
    const before = answers;
    const r = await api("GET", pathOf(asked) + "/heard");
    // Another Biscuit was chosen while this was on its way, or this one was
    // told something: the page has asked again since.
    if (!main.isConnected || asked !== target || before !== answers) return;
    const now = Date.now();
    if (!r.ok) {
      // Whether there are Biscuits to listen to at all is then the question, once.
      if (APART.has(r.code) && r.code !== failing) round = 0;
      failing = r.code || "";
      // The turns are the app's own: that is known all the same.
      if (r.data && (r.data.rota || (heard && r.data.rota === null))) {
        heard = { ...(heard || NOTHING_HEARD), rota: r.data.rota };
      }
      if (heard && !paused) {
        heard = aged(heard, (now - heardAt) / 1000);
        heardAt = now;
      }
      // Without a link nobody knows what it does.
      if (heard && UNLINKED.includes(r.code)) heard = { ...heard, connected: false, scan_known: false };
      complain(r);
      drawBiscuit();
      draw();
      return;
    }
    failing = "";
    setText(problem, "");
    // Paused holds the list still, not what the Biscuit is doing.
    const { connected, scan_state, scan_known, problem: reported, rota } = r.data;
    if (paused && heard) {
      heard = { ...heard, connected, scan_state, scan_known, problem: reported, rota };
    } else {
      heard = r.data;
      heardAt = now;
    }
    drawBiscuit();
    draw();
  }

  async function refresh() {
    clearTimeout(timer);
    // Stop refreshing once the operator has moved to another view.
    if (!main.isConnected) return;
    try {
      // Nobody is looking at a page in the background: ask nothing for it.
      if (!document.hidden) {
        if (!known.length || round % BISCUITS_EVERY === 0) await askBiscuits();
        round += 1;
        if (current() && main.isConnected) await askHeard();
      }
    } finally {
      clearTimeout(timer);
      if (main.isConnected) timer = setTimeout(refresh, REFRESH_MS);
    }
  }
  // The page can be used once the Biscuits are listed. The list follows: were it
  // waited for, the focus would move to the page while someone is typing in it.
  await askBiscuits();
  round = 1;
  if (known.length) refresh();
  else timer = setTimeout(refresh, REFRESH_MS);
}
