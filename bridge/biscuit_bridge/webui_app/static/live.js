// "Live results": what a Biscuit has heard in the last half hour, one row for
// each access point, Bluetooth device or Wi-Fi client (ADR-0028).
//
// The list lives in memory where the Biscuit is connected (Home Assistant, or
// this app) and nowhere else: nothing here is saved. This page asks for it
// every couple of seconds and changes rows in place, so that text can be read
// and copied while a scan is running. Names come from other people's radios
// and are only ever set as text.

import { api, button, ERRORS, field, formatNumber, h, once, render, select, setText, viewHeader } from "./ui.js";
import { setupHint } from "./setup.js";
import { DEVICES_ROUTE, isScanning, linkState, liveRoute, localProblem, refusalText, scanLabel, signalText } from "./biscuits.js";

const REFRESH_MS = 2000;
// The Biscuits themselves (names, links) change seldom: every fifth round.
const BISCUITS_EVERY = 5;
// Why there is no Biscuit to listen to, although Home Assistant answers.
const UNUSABLE = new Set(["integration_missing", "integration_outdated", "app_outdated"]);
// A device not heard for this long is shown as quiet. A Biscuit that scans Wi-Fi
// reports a network once or twice a minute, and a client many times.
const QUIET_SECONDS = { ap: 180, bt: 60, sta: 60 };

const KINDS = [
  ["ap", "Access points", "Access point"],
  ["bt", "Bluetooth", "Bluetooth"],
  ["sta", "Wi-Fi clients", "Wi-Fi client"],
];
const KIND_LABEL = Object.fromEntries(KINDS.map(([kind, , one]) => [kind, one]));
// A client never says a name; its row is headed by its identifier instead.
const UNNAMED = { ap: "Hidden network", bt: "No name given" };
// The everyday scans, by catalogue key: the button, and the words while it runs.
const SCANS = [
  ["scan_all", "Scan Wi-Fi", "scanning Wi-Fi"],
  ["sniffbt_all", "Scan Bluetooth", "scanning Bluetooth"],
];
const STOP = "stopscan";

const WEAKEST = -999;
const strength = (item) => (item.rssi === null ? WEAKEST : item.rssi);
const SORTS = [
  ["signal", "Strongest first", (a, b) => strength(b) - strength(a)],
  ["recent", "Last heard first", (a, b) => a.last_age - b.last_age],
  ["new", "Newest first", (a, b) => a.first_age - b.first_age],
  ["name", "Name", (a, b) => Number(!a.name) - Number(!b.name) || a.name.localeCompare(b.name)],
];

/** Every Biscuit whose list can be shown, as {target, name, link, commands}. */
function listBiscuits(data) {
  const found = [];
  for (const d of (data.homeassistant || {}).devices || []) {
    found.push({ target: "ha:" + d.device_id, name: d.name, link: linkState(d), commands: true });
  }
  const local = data.local || {};
  if (local.transport === "uart") {
    // The app only listens on a cable, so there is no link to report.
    found.push({ target: "local", name: "Biscuit on a serial cable", link: null, commands: false });
  } else if (local.connected) {
    found.push({ target: "local", name: local.connected, link: ["connected", "ok"], commands: true });
  } else if (local.heard_from) {
    // Its list outlives the connection, for as long as anything is in it.
    found.push({ target: "local", name: local.heard_from, link: ["not connected", "warn"], commands: false });
  }
  return found;
}

function pathOf(target) {
  return target === "local"
    ? "api/control/devices/local"
    : "api/control/devices/ha/" + encodeURIComponent(target.slice("ha:".length));
}

function ageText(seconds) {
  if (seconds < 5) return "now";
  if (seconds < 90) return Math.round(seconds) + " s ago";
  return Math.round(seconds / 60) + " min ago";
}

/** An access point's security as the Biscuit gives it ("[WPA2_PSK]"), in words. */
function detailText(item) {
  return item.detail.replace(/[[\]]+/g, " ").replace(/_/g, " ").trim();
}

/** The network a client is on: by its name where that is in the list (`names`, by address), or else by its address. */
function networkText(item, names) {
  // An older integration does not say it.
  if (!item.network) return "";
  return "On " + (names.get(item.network.toUpperCase()) || item.network);
}

/** One device's row: `el`, and `update(item, about)` which changes only what is different. */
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
    update(item, about) {
      const client = item.kind === "sta";
      setText(name, item.name || (client ? item.id : UNNAMED[item.kind]));
      name.classList.toggle("muted", !item.name && !client);
      name.classList.toggle("mono", client);
      setText(id, client ? "" : item.id);
      setText(kind, KIND_LABEL[item.kind]);
      setText(detail, about);
      setText(channel, item.channel === null ? "" : "Channel " + item.channel);
      setText(band, item.band);
      setText(signal, signalText(item.rssi));
      meter.hidden = item.rssi === null;
      if (item.rssi !== null) meter.value = item.rssi;
      setText(best, item.best === null || item.best === item.rssi ? "" : "best " + item.best);
      setText(last, ageText(item.last_age));
      setText(seen, item.seen === 1 ? "once" : formatNumber(item.seen) + " times");
      el.classList.toggle("live-quiet", item.last_age > QUIET_SECONDS[item.kind]);
    },
  };
}

/** The table of heard devices: `el`, and `show(items, about)` in the order given, with what `about` says of each. */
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

  function show(items, about) {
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
      row.update(item, about(item));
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
        const count = o.kind ? items.filter((item) => item.kind === o.kind).length : items.length;
        setText(o.el, o.text + " " + formatNumber(count));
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
  let heard = null; // the last answer about `target`
  let paused = false;
  let round = 0;
  let timer = null;

  // -- the Biscuit and its scans ----------------------------------------------
  const picker = h("select");
  const pickerField = field("Biscuit", picker);
  const link = h("span", { class: "pill", attrs: { hidden: true } });
  const scan = h("span", { class: "pill", attrs: { hidden: true } });
  const note = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const problem = h("p", { class: "notice", attrs: { role: "status", hidden: true } });
  const say = (text) => { note.textContent = text || ""; };
  const instead = h("p", { class: "notice", attrs: { role: "status", hidden: true } });
  // Why a command came to nothing is known only after it was sent.
  const trouble = h("p", { class: "notice", attrs: { role: "status", hidden: true } });

  const run = (key) => async (event) => {
    const el = event.currentTarget;
    await once(el, async () => {
      say("");
      // Acting on the Biscuit that is shown is choosing it.
      const asked = wanted = target;
      const command = asked === "local" ? { command: "run", key, args: "", confirm: "" } : { key, args: "", confirm: "" };
      const r = await api("POST", pathOf(asked) + "/command", command);
      if (asked !== target) return;
      if (!r.ok) say(refusalText(r));
      await refresh();
    });
  };
  const scans = h("div", { class: "actions" }, [
    ...SCANS.map(([key, text]) => button(text, run(key), "secondary")),
    button("Stop", run(STOP), "secondary"),
  ]);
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
    say("");
    const asked = wanted = target;
    const r = await api("POST", pathOf(asked) + "/heard/clear", {});
    if (asked !== target) return;
    if (!r.ok) say(r.error);
    else if (heard) heard = { ...heard, items: [], total: 0, crowded_out: 0 };
    draw();
  }), "secondary");
  const list = deviceTable();
  const empty = h("p", { class: "placeholder" });
  const extent = h("p", { class: "muted" });

  const nothing = h("div", { class: "card", attrs: { hidden: true } });
  const controls = h("div", { class: "card", attrs: { hidden: true } }, [
    h("div", { class: "live-biscuit" }, [pickerField, link, scan]),
    instead,
    scans,
    cable,
    note,
    trouble,
    devices,
  ]);
  const results = h("div", { class: "card", attrs: { hidden: true } }, [
    kinds.el,
    h("div", { class: "live-tools" }, [field("Search", search), field("Sort by", order), pause, clear]),
    list.el,
    empty,
    extent,
  ]);
  const loading = h("p", { class: "placeholder", text: "Loading…" });
  render(main, [
    ...viewHeader("Live results", "What your Biscuit hears, one line for each device, kept up to date while this page is open."),
    problem,
    nothing,
    controls,
    results,
    loading,
    h("p", { class: "muted", text: "This is kept in memory only, and a device is forgotten half an hour after it was last heard. What a scan hears can be personal data: use it only within an authorised scope." }),
  ]);

  picker.addEventListener("change", () => {
    target = wanted = picker.value;
    heard = null;
    say("");
    // The address says which Biscuit is shown, without a visit to a new page.
    history.replaceState(null, "", liveRoute(target));
    drawBiscuit();
    draw();
    refresh();
  });

  // -- drawing --------------------------------------------------------------------

  /** Show a notice, or none for "". The same words again are not said again. */
  function notice(el, text) {
    setText(el, text);
    el.hidden = !text;
  }

  /** Say what keeps the page from being current; once, not on every round. */
  function complain(r) {
    notice(problem, r.error + (heard ? " What is shown may be out of date." : ""));
  }

  const current = () => known.find((b) => b.target === target);

  /** What the Biscuit is doing, in words where there are any. */
  function doing(state) {
    const everyday = SCANS.find(([key]) => key === state);
    if (everyday) return everyday[2];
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
    notice(instead, wanted === target ? "" : "The Biscuit shown here before is not available at the moment. This is " + biscuit.name + ".");
    link.hidden = !biscuit.link;
    if (biscuit.link) {
      setText(link, biscuit.link[0]);
      link.className = "pill " + biscuit.link[1];
    }
    scan.hidden = !biscuit.link || !heard;
    if (heard) {
      setText(scan, doing(heard.scan_state));
      scan.className = "pill" + (isScanning(heard.scan_state) ? " ok" : "");
    }
    scans.hidden = !biscuit.commands;
    cable.hidden = biscuit.commands;
    setText(cable, biscuit.link
      ? "Connect to this Biscuit again under Devices to scan with it."
      : "A cable carries no commands: start scans on the Biscuit itself.");
    const reported = (heard && heard.problem) || "";
    notice(trouble, !reported || reported.startsWith("discover: ") ? ""
      : target === "local" ? localProblem(reported) : "The Biscuit reported an error: " + reported);
  }

  /** What a row says about its device, for the search to look in. */
  function wordsOf(item, about) {
    return [item.name || UNNAMED[item.kind] || "", item.id, about, item.detail, KIND_LABEL[item.kind]];
  }

  function draw() {
    const items = heard ? heard.items : [];
    kinds.update(items);
    const names = new Map(items.filter((item) => item.kind === "ap").map((item) => [item.id.toUpperCase(), item.name]));
    const about = (item) => (item.kind === "sta" ? networkText(item, names) : detailText(item));
    const words = search.value.trim().toLowerCase();
    const shown = items.filter((item) =>
      (!kinds.chosen() || item.kind === kinds.chosen())
      && (!words || wordsOf(item, about(item)).some((text) => text.toLowerCase().includes(words))));
    const compare = SORTS.find(([value]) => value === order.value)[2];
    // Equal ones keep one order from round to round, instead of trading places.
    shown.sort((a, b) => compare(a, b) || a.ref.localeCompare(b.ref));
    list.show(shown, about);

    empty.hidden = !heard || shown.length > 0;
    if (heard) {
      setText(empty, items.length
        ? "Nothing in the list matches."
        : paused
          ? "Nothing in the list. Resume to see what the Biscuit hears."
          : isScanning(heard.scan_state)
            ? "Listening. What the Biscuit hears appears here within seconds."
            : "Nothing heard yet." + (current().commands ? " Start a scan above." : ""));
      const parts = [];
      if (paused) parts.push("Paused: the list is not being updated.");
      if (heard.total > items.length) {
        parts.push("Showing the " + formatNumber(items.length) + " heard most recently, of " + formatNumber(heard.total) + ".");
      }
      if (heard.crowded_out) {
        parts.push("The list is full: " + formatNumber(heard.crowded_out) + " heard longest ago made room for newer ones.");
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
      h("p", { text: "Connect a Biscuit first: through Home Assistant and a Bluetooth proxy, or to this app's own Bluetooth." }),
      hint || unreachable ? h("p", { class: "notice", text: hint || ERRORS[remote.error] || ERRORS.ha_unavailable }) : null,
      local.problem && !(remote.devices || []).length ? h("p", { class: "muted", text: "This app's own Bluetooth: " + localProblem(local.problem) }) : null,
      h("div", { class: "row" }, [h("a", { class: "btn", href: DEVICES_ROUTE, text: "Open Devices" })]),
    ]);
  }

  // -- asking ---------------------------------------------------------------------

  async function askBiscuits() {
    const r = await api("GET", "api/control/devices");
    if (!main.isConnected) return;
    if (!r.ok) {
      complain(r);
      return;
    }
    summaries = new Map((r.data.catalogue || []).map((c) => [c.key, c.summary]));
    const remote = r.data.homeassistant || {};
    const found = listBiscuits(r.data);
    // Home Assistant not answering says nothing about its Biscuits: keep them.
    // That it has no integration for them that this app can use is an answer.
    known = remote.enabled && !remote.reachable && !UNUSABLE.has(remote.error)
      ? [...known.filter((b) => b.target !== "local"), ...found]
      : found;
    const before = target;
    if (wanted !== target && known.some((b) => b.target === wanted)) {
      target = wanted;
      heard = null;
    }
    if (!current()) {
      // The one asked for is not there (any more): one that is connected, or any.
      const next = known.find((b) => b.link && b.link[1] === "ok") || known[0];
      target = next ? next.target : "";
      wanted = wanted || target;
      heard = null;
    }
    if (target !== before) {
      say("");
      draw(); // nothing of the other one's list stays under this one's name
    }
    loading.hidden = true;
    nothing.hidden = known.length > 0;
    controls.hidden = results.hidden = !known.length;
    if (known.length) {
      drawBiscuit();
    } else {
      notice(problem, "");
      const shape = JSON.stringify([r.data.homeassistant, r.data.local]);
      if (nothing.dataset.shape !== shape) {
        drawNothing(r.data);
        nothing.dataset.shape = shape;
      }
    }
  }

  async function askHeard() {
    const asked = target;
    const r = await api("GET", pathOf(asked) + "/heard");
    // Another Biscuit was chosen while this was on its way.
    if (!main.isConnected || asked !== target) return;
    if (!r.ok) {
      complain(r);
      // Whether there are Biscuits to listen to at all is then the question.
      if (heard && UNUSABLE.has(r.code)) round = 0;
      return;
    }
    notice(problem, "");
    // Paused holds the list still, not what the Biscuit is doing.
    heard = paused && heard ? { ...heard, scan_state: r.data.scan_state, problem: r.data.problem } : r.data;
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
