// "Choose what to listen for", and the line that says what is listened for now
// (ADR-0035).
//
// The operator ticks topics. Which scans that takes is worked out by the app,
// and so is the preview here, so the page never promises something else than
// what happens. The scans take turns in the app, not in this page: they go on
// when it is closed.

import { api, button, field, formatNumber, h, once, release, render, SEE_DEVICES, select } from "./ui.js";
import { reasonText } from "./biscuits.js";

// The everyday choices, on buttons. One scan hears each of them, on a Biscuit.
export const EVERYDAY = [
  ["Scan Wi-Fi", ["networks", "clients"]],
  ["Scan Bluetooth", ["bluetooth"]],
  ["Scan both", ["networks", "bluetooth"]],
  ["Scan Zigbee and Thread", ["zigbee"]],
];
export const TURN_SECONDS = 60; // of no account for a single scan

const RADIOS = [["wifi", "Wi-Fi"], ["bluetooth", "Bluetooth"], ["both", "Wi-Fi and Bluetooth"], ["802.15.4", "Zigbee and Thread"]];
const PLAN = "api/control/scans/plan?listen=";
const TURNS = [["15", "15 seconds"], ["30", "30 seconds"], ["60", "1 minute"], ["120", "2 minutes"], ["300", "5 minutes"]];
// A Wi-Fi scan reports a network once or twice a minute.
const USUAL_TURN = "60";
// A device is forgotten this long after it was last heard.
const REMEMBERED_SECONDS = 1800;
// What there is some of nearly everywhere. The other topics are searches, and
// most of the time a search finds nothing.
const EVERYWHERE = ["networks", "clients", "beacons", "bluetooth", "zigbee"];

function roundText(seconds) {
  return seconds < 120 ? seconds + " seconds" : "about " + formatNumber(Math.round(seconds / 60)) + " minutes";
}

/** Topics as the operator reads them: "Networks, AirTags only". */
const listed = (ids, titles) => ids.map((id) => titles.get(id) || id).join(", ");

/** What the scans that were chosen are doing (`rota` in the answer `heard`), or "" for none. */
export function rotaText({ rota, connected, scan_known: known }, titles) {
  if (!rota || rota.ended) return "";
  // Only a board's single scan is started again by the app.
  if (rota.turns.length === 1 && rota.waiting) return "To be listened for: " + listed(rota.turns[0], titles) + ". " + reasonText(rota.waiting) + " The app keeps trying.";
  // Known only while it was told so over the present link: it may have been off and on since.
  if (rota.turns.length === 1) return connected && known ? "Listening for: " + listed(rota.turns[0], titles) + "." : "";
  const next = listed(rota.turns[rota.next], titles);
  if (rota.waiting) {
    return ["Taking turns. This scan could not be started: " + next + ".", reasonText(rota.waiting), "The app keeps trying."].filter(Boolean).join(" ");
  }
  // One was refused, and is passed over (`refusedText`).
  if (rota.now === null) return "Taking turns. Next: " + next + ".";
  const now = listed(rota.turns[rota.now], titles);
  if (!connected) return "Taking turns. The Biscuit is not connected; the app tries the next scan in " + rota.left + " s. Next: " + next + ".";
  return "Taking turns. Now: " + now + " (" + rota.left + " s left). Next: " + next + ".";
}

/** Every text that `rotaText` has in one round, at its longest. */
export function roundTexts({ rota }, titles) {
  if (!roundSeconds(rota)) return [];
  return rota.turns.map((_, now) => rotaText({ rota: { ...rota, now, next: (now + 1) % rota.turns.length, left: rota.seconds, waiting: "" }, connected: true }, titles));
}

/**
 * What nobody listens for although it was chosen, and why; "" for nothing. An
 * empty list would else read as "there is none of these here". What a scan that
 * does run hears as well is not among it.
 */
export function refusedText(rota, titles) {
  if (!rota || rota.ended) return "";
  const missing = new Set(rota.refused.map(({ turn }) => turn));
  const heard = new Set(rota.turns.filter((_, turn) => !missing.has(turn)).flat());
  const why = new Map();
  for (const { turn, why: code } of rota.refused) {
    why.set(code, new Set([...(why.get(code) || []), ...rota.turns[turn].filter((id) => !heard.has(id))]));
  }
  return [...why].map(([code, ids]) => ["Not listened for: " + listed([...ids], titles) + ".", reasonText(code)].filter(Boolean).join(" ")).join(" ");
}

const ENDED = {
  taken_over: "The Biscuit was stopped, or given another command, from somewhere else.",
  restarted: "Home Assistant cannot say whether somebody stopped the Biscuit meanwhile, for example because it was restarted.",
};
// Of a connection that is there again, only that it was lost is still news. What
// there was to do about it has been done.
const LOST = Object.fromEntries([
  ...["link_lost", "not_connected"].map((code) => [code, "The connection to the Biscuit was lost."]),
  ...["integration_missing", "integration_outdated", "app_outdated", "ha_unavailable", "ha_unauthorized", "ha_device_not_found"]
    .map((code) => [code, "The app could not use the Biscuit through Home Assistant for a while."]),
]);

/** Why the scans no longer take turns, or "" while they do; `failing` is what stands in the way now, as a code. */
export function endedText({ rota, connected }, failing = "") {
  if (!rota || !rota.ended) return "";
  return "The scans no longer take turns. " + (ENDED[rota.ended]
    || (connected && rota.ended !== failing && LOST[rota.ended]) || reasonText(rota.ended)
    || "The Biscuit did not take the next one.");
}

/** What stands in the place of the list while the Biscuit scans and nothing is in it. */
export function nothingYetText({ rota, connected }) {
  if (roundSeconds(rota) && (!connected || rota.waiting)) return "Nothing in the list. The app goes on when it can reach the Biscuit again.";
  const chosen = rota && !rota.ended ? rota.chosen : null;
  if (!chosen) return "Listening. What the Biscuit hears appears here.";
  if (chosen.some((id) => EVERYWHERE.includes(id))) return "Listening. What the Biscuit hears appears here within seconds.";
  if (chosen.every((id) => id === "frames")) return "This scan counts frames and lists no devices.";
  return "Nothing found so far. It appears here when the Biscuit hears it.";
}

/** How long it is until a topic has its turn again: 0 when one scan hears everything. */
export function roundSeconds(rota) {
  return rota && !rota.ended && rota.turns.length > 1 ? rota.turns.length * rota.seconds : 0;
}

/**
 * The folded picker: `el`; `offer(target, topics, able)` for the Biscuit that is
 * shown, with every topic and the ids its side of the app can do, and the
 * address that says what a choice comes to;
 * `reflect(rota)` to show what is running; `renamed(before, now)` for a Biscuit that has
 * another target now; `quiet()` to take back why a start failed, once
 * something else has been done; and `focus()`. `start(ids, seconds, say)` is called to begin and
 * resolves to whether it did; it gives `say` the reason when it did not. `touched()` is
 * called when the operator makes a choice for the Biscuit that is shown.
 */
export function listenPicker(start, touched) {
  let titles = new Map();
  let shape = "";
  let asked = 0; // the last preview asked for
  let planAt = PLAN;
  // The choice made for each Biscuit: `ids` as wanted, also what it cannot do
  // at the moment; `open` while it is being made and has not been started; and
  // `running`, the one last shown because it was running.
  const choices = new Map();
  const blank = () => ({ ids: new Set(), seconds: USUAL_TURN, open: false, running: "" });
  let mine = blank();
  const boxes = new Map();

  const groups = h("div", { class: "listen-groups" });
  const older = h("p", { class: "notice", attrs: { hidden: true } });
  const turn = select(TURNS, USUAL_TURN);
  const turnField = field("Time for each turn", turn);
  const preview = h("p", { attrs: { role: "status", "aria-live": "polite" } });
  const order = h("ol", { class: "listen-order", attrs: { hidden: true } });
  const summary = h("summary", { text: "Choose what to listen for" });
  // Next to the button: the picker is longer than a screen.
  const refused = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  const say = (text) => { refused.textContent = text; };
  const begin = button("Start listening", () => once(begin, async () => {
    say("");
    const sent = choice();
    if (!(await start(chosen(), Number(turn.value), say)) || choice() !== sent) return;
    mine.open = false;
    // Folded away, so that the results are in view; the line above says what
    // runs. Not when the operator went on to something else meanwhile.
    const active = document.activeElement;
    if (active !== begin && active !== document.body) return;
    el.open = false;
    summary.focus();
  }));
  const none = button("Untick all", () => {
    mine.ids.clear();
    tick();
    changed();
  }, "secondary");
  const el = h("details", { class: "listen" }, [
    summary,
    h("p", { class: "muted", text: "Tick as much as you like. One device runs one scan at a time: where one scan hears several of these it is used, and scans that cannot be combined take turns and fill the same list. The Bluetooth scans also ask the devices nearby for their name, as a phone does." }),
    older,
    groups,
    preview,
    order,
    turnField,
    h("div", { class: "actions" }, [begin, none]),
    refused,
  ]);

  const chosen = () => [...boxes].filter(([, box]) => box.checked).map(([id]) => id);
  const choice = () => JSON.stringify([chosen(), turn.value]);

  /** Show the choice for this Biscuit. */
  function tick() {
    for (const [id, input] of boxes) input.checked = !input.disabled && mine.ids.has(id);
    turn.value = mine.seconds;
  }

  /** The operator ticked, or unticked, something. */
  function changed() {
    touched();
    mine.open = chosen().length > 0;
    say("");
    show();
  }

  /** Say what the choice comes to, as the app would run it. */
  async function show() {
    const number = ++asked;
    const ids = chosen();
    // Unticking stays possible: a disabled button gives up keyboard focus.
    begin.disabled = !ids.length;
    if (!ids.length) return tell("Nothing is ticked yet.", []);
    const r = await api("GET", planAt + ids.join(","));
    if (number !== asked) return; // the choice has changed since
    if (r.ok && r.data.shared) share(r.data);
    else tell(r.ok ? "" : r.error, r.ok ? r.data.turns : []);
  }

  let turns = [];
  function tell(trouble, plan) {
    turns = plan;
    const several = turns.length > 1;
    turnField.hidden = order.hidden = !several;
    render(order, several ? turns.map((ids) => h("li", { text: listed(ids, titles) })) : []);
    preview.textContent = trouble || (several ? severalText() : "One scan hears all of this.");
  }

  /** What boards do: one by itself like a Biscuit, or each its part. */
  function share({ shared, unheard }) {
    if (shared.length === 1) return tell("", shared[0].turns);
    turns = [];
    turnField.hidden = !shared.some((one) => one.turns.length > 1);
    order.hidden = false;
    render(order, shared.map((one) => h("li", { text: one.name + ": " + (one.turns.map((ids) => listed(ids, titles)).join(", then ") || "nothing") })));
    preview.textContent = "This is who listens for what."
      + (unheard.length ? " None of them can listen for: " + listed(unheard, titles) + "." : "");
  }

  function severalText() {
    const round = turns.length * Number(turn.value);
    return "This takes " + turns.length + " scans, one after another. Each has its turn again after " + roundText(round) + "."
      + (round > REMEMBERED_SECONDS ? " The list remembers a device for half an hour, so choose less or a shorter turn." : "");
  }
  turn.addEventListener("change", () => {
    touched();
    mine.seconds = turn.value;
    mine.open = true;
    say("");
    if (turns.length) tell("", turns);
  });

  function offer(target, topics, able, plan = PLAN) {
    const theirs = choices.get(target) || blank();
    choices.set(target, theirs);
    if (theirs !== mine) {
      mine = theirs;
      release(begin); // a start on the other Biscuit may take long
      say("");
      tick();
      show();
    }
    titles = new Map(topics.map((topic) => [topic.id, topic.title]));
    const now = JSON.stringify([topics.map((topic) => topic.id), able, plan]);
    if (now === shape) return;
    shape = now;
    planAt = plan;
    boxes.clear();
    const box = (topic) => {
      const input = h("input", { attrs: { type: "checkbox", id: "f-listen-" + topic.id, disabled: !able.includes(topic.id) || null } });
      input.addEventListener("change", () => {
        if (input.checked) mine.ids.add(topic.id);
        else mine.ids.delete(topic.id);
        changed();
      });
      boxes.set(topic.id, input);
      return h("div", { class: "field checkbox" }, [
        input,
        h("label", { attrs: { for: input.id } }, [topic.title, topic.hint ? h("small", { class: "muted", text: topic.hint }) : null]),
      ]);
    };
    render(groups, RADIOS.map(([radio, name]) => [name, topics.filter((topic) => topic.radio === radio)])
      .filter(([, some]) => some.length)
      .map(([name, some]) => h("fieldset", { class: "choices" }, [h("legend", { text: name }), h("div", { class: "listen-topics" }, some.map(box))])));
    older.hidden = able.length >= topics.length;
    older.textContent = older.hidden ? "" : "Home Assistant's side is older than this app and cannot do what is greyed out." + SEE_DEVICES;
    tick();
    show();
  }

  /** Tick what is running, unless the operator is in the middle of a choice. */
  function reflect(rota) {
    const now = rota && !rota.ended ? JSON.stringify([rota.chosen, rota.seconds]) : "";
    if (now === mine.running) return;
    mine.running = now;
    if (!now || mine.open) return;
    mine.ids = new Set(rota.chosen);
    if (rota.turns.length > 1 && TURNS.some(([value]) => value === String(rota.seconds))) mine.seconds = String(rota.seconds);
    tick();
    show();
  }

  /** The choice stays with the Biscuit. */
  function renamed(before, now) {
    if (!choices.has(before) || choices.has(now)) return;
    choices.set(now, choices.get(before));
    choices.delete(before);
  }

  return { el, offer, reflect, renamed, quiet: () => say(""), titles: () => titles, focus: () => summary.focus() };
}
