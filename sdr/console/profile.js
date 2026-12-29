// SDR console: the fields of a scan profile. scanning.js reads and writes what is in them.

"use strict";

import { button, field, h, render, select, setText } from "./ui.js";
import { MODES, found, modeChoices } from "./catalogue.js";
import { keyed, tick } from "./controls.js";
import { formatFrequency } from "./scale.js";
import { RESUMES, SCAN_MODES, readProfile, writeProfile } from "./scanning.js";

const MOST_RANGES = 64;
const MOST_PRIORITY = 16;
/** More bookmarks than this are not shown at once. Whoever looks for one types a part of it. */
const LISTED = 200;

const typed = (value, attrs = {}) => {
  const el = h("input", { attrs: { type: "text", autocomplete: "off", spellcheck: "false", inputmode: "decimal", ...attrs } });
  el.value = value;
  return el;
};

/**
 * Several entries of the same kind, each with a button that takes it away. `make` gives
 * {el, first, read} for one of them, `first` being its first field.
 */
function several({ title, one, more, most, make }) {
  const entries = [];
  const list = h("div", { class: "entries" });
  const add = button(more, () => {
    put();
    entries.at(-1).first.focus();
  }, "secondary");
  const show = () => {
    add.hidden = entries.length >= most;
    entries.forEach((entry, at) => setText(entry.legend, one + " " + (at + 1)));
  };
  const put = (value) => {
    const entry = make(value);
    entry.legend = h("legend");
    const away = button("Remove", () => {
      const at = entries.indexOf(entry);
      entries.splice(at, 1);
      entry.box.remove();
      show();
      ((entries[at] ?? entries[at - 1])?.first ?? add).focus();
    }, "secondary");
    keyed([away], "", one);
    entry.box = h("fieldset", { class: "entry" }, [entry.legend, ...entry.rows, away]);
    entries.push(entry);
    list.append(entry.box);
    show();
  };
  return {
    el: h("section", { attrs: { "aria-label": title } }, [h("h3", { class: "card-subtitle", text: title }), list, h("div", { class: "row" }, [add])]),
    put,
    read: () => entries.map((entry) => entry.read()),
    each: (work) => entries.forEach(work),
  };
}

/** Bookmarks to tick. Those that are ticked stay so while others are looked for. */
function ticking(bookmarks, chosen) {
  const ticked = new Set(chosen);
  const find = h("input", { attrs: { type: "search", autocomplete: "off" } });
  const list = h("div", { class: "ticks", attrs: { role: "group", "aria-label": "Bookmarks" } });
  const said = h("p", { class: "muted", attrs: { role: "status" } });
  let shown = [];
  const count = () => setText(said, ticked.size + " ticked" + (shown.length > LISTED ? ". The first " + LISTED + " of " + shown.length + " are shown. Type a part of a name to see others." : "."));
  const show = () => {
    shown = found(bookmarks, find.value);
    render(list, shown.slice(0, LISTED).map((one) => tick(one.name + ", " + formatFrequency(one.frequency_hz), ticked.has(one.bookmark_id), (on) => {
      if (on) ticked.add(one.bookmark_id);
      else ticked.delete(one.bookmark_id);
      count();
    }).row));
    count();
  };
  const all = (on) => {
    for (const { bookmark_id: id } of shown) {
      if (on) ticked.add(id);
      else ticked.delete(id);
    }
    show();
  };
  find.addEventListener("input", show);
  // Enter sends the whole form, and nobody means that here.
  find.addEventListener("keydown", (event) => event.key === "Enter" && event.preventDefault());
  show();
  return {
    el: h("div", {}, [
      field("Find a bookmark", find),
      list,
      said,
      h("div", { class: "row" }, [button("Tick all that are found", () => all(true), "secondary"), button("Untick all that are found", () => all(false), "secondary")]),
    ]),
    // In the order of the list, which is that of their frequencies.
    read: () => bookmarks.map(({ bookmark_id: id }) => id).filter((id) => ticked.has(id)),
  };
}

const part = (title, rows, open = false) => h("details", { class: "part", attrs: { open: open || null } }, [h("summary", { text: title }), ...rows]);

/** The fields for a profile, and `read`, which gives what is in them or throws. */
export function profileFields(profile, bookmarks) {
  const start = writeProfile(profile);
  const name = typed(start.name, { maxlength: 80, inputmode: null, spellcheck: null });
  const mode = select(Object.entries(SCAN_MODES), start.mode);

  const ranges = several({
    title: "Ranges",
    one: "Range",
    more: "Add a range",
    most: MOST_RANGES,
    make(value = { low: "", high: "", step: "12.5", width: "12.5", mode: "nfm" }) {
      const [low, high, step, width] = [value.low, value.high, value.step || "12.5", value.width].map((one) => typed(one));
      const receive = select(modeChoices(), value.mode);
      receive.addEventListener("change", () => {
        width.value = String(MODES[receive.value][1] / 1000);
      });
      const steps = field("Step (kHz)", step);
      return {
        rows: [h("div", { class: "entry-fields" }, [field("From (MHz)", low), field("To (MHz)", high), field("Mode", receive), field("Width of a signal (kHz)", width), steps])],
        first: low,
        steps,
        read: () => ({ low: low.value, high: high.value, step: step.value, width: width.value, mode: receive.value }),
      };
    },
  });
  if (start.ranges.length) start.ranges.forEach(ranges.put);
  else ranges.put();
  const marks = ticking(bookmarks, start.bookmarks);

  const priority = several({
    title: "Priority channels",
    one: "Priority channel",
    more: "Add a priority channel",
    most: MOST_PRIORITY,
    make(value = { bookmark_id: "", every: "5" }) {
      const which = select([["", "Choose a bookmark"], ...bookmarks.map((one) => [one.bookmark_id, one.name + ", " + formatFrequency(one.frequency_hz)])], value.bookmark_id);
      const every = typed(value.every);
      return {
        rows: [h("div", { class: "entry-fields" }, [field("Bookmark", which), field("Look again after (seconds)", every)])],
        first: which,
        read: () => ({ bookmark_id: which.value, every: every.value }),
      };
    },
  });
  start.priority.forEach(priority.put);
  const lockouts = h("textarea", { attrs: { rows: 4, spellcheck: "false", "aria-describedby": "lockouts-help" } });
  lockouts.value = start.lockouts;

  const threshold = select([["above_noise", "Above the noise"], ["fixed", "At a fixed level"]], start.threshold);
  const [above, level, hysteresis, noiseTime, narrowest] = [start.above, start.level, start.hysteresis, start.noiseTime, start.narrowest].map((one) => typed(one));
  const resume = select(Object.entries(RESUMES), start.resume);
  const [after, limit, measure, settle] = [start.after, start.limit, start.measure, start.settle].map((one) => typed(one));
  const repeat = tick("Begin again at the end", start.repeat, () => {});
  const rows = {
    above: field("At least so far above the noise (dB)", above),
    level: field("At least this level (dBFS)", level),
    after: field("How long (seconds)", after),
  };
  const fit = () => {
    ranges.el.hidden = mode.value === "bookmarks";
    marks.el.hidden = mode.value !== "bookmarks";
    ranges.each((one) => (one.steps.hidden = mode.value !== "range"));
    rows.above.hidden = threshold.value !== "above_noise";
    rows.level.hidden = threshold.value !== "fixed";
    rows.after.hidden = resume.value === "person";
  };
  // A range that was added has a step too, whatever the mode is.
  ranges.el.addEventListener("click", fit);
  for (const choice of [mode, threshold, resume]) choice.addEventListener("change", fit);
  fit();

  return {
    rows: [
      field("Name", name),
      field("What it goes through", mode),
      ranges.el,
      marks.el,
      part("What counts as a signal", [
        field("A signal is", threshold),
        rows.above,
        rows.level,
        field("It is over when it falls so far below that (dB)", hysteresis),
        field("Leave out what is narrower than (kHz), or nothing", narrowest),
        field("Where a signal can fill all that is heard, the noise rises within (seconds)", noiseTime),
      ]),
      part("How long it stays with a signal", [
        h("p", { class: "muted", text: "It stays there to be listened to. A search is quickest if it goes on after a while of 0 seconds, whether the signal is over or not: it then notes every signal and stays with none." }),
        field("The scan goes on", resume),
        rows.after,
        field("Never longer than (seconds), or nothing", limit),
      ]),
      part("Priority channels and lockouts", [
        priority.el,
        field("Never look at", lockouts),
        h("p", { id: "lockouts-help", class: "muted", text: "In each line a frequency in MHz, or two with “to” between them, such as 121.5 or 118 to 119.2." }),
      ], start.priority.length > 0 || start.lockouts !== ""),
      part("Pace", [
        field("Listen to each place for (milliseconds)", measure),
        field("Wait after tuning (milliseconds)", settle),
        repeat.row,
      ]),
    ],
    read: () => readProfile({
      name: name.value,
      mode: mode.value,
      ranges: mode.value === "bookmarks" ? [] : ranges.read(),
      bookmarks: marks.read(),
      priority: priority.read(),
      lockouts: lockouts.value,
      threshold: threshold.value,
      above: above.value,
      level: level.value,
      hysteresis: hysteresis.value,
      noiseTime: noiseTime.value,
      narrowest: narrowest.value,
      settle: settle.value,
      measure: measure.value,
      resume: resume.value,
      after: after.value,
      limit: limit.value,
      repeat: repeat.box.checked,
    }),
  };
}
