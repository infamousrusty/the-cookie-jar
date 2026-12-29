// SDR console: the fields for the settings of a radio. They are made from what the radio
// says about itself, so nothing is offered that it does not have.

"use strict";

import { button, field, h, once, render, select, setText } from "./ui.js";
import { decidesGain, ratesOf, waysOf } from "./radio.js";
import { formatWidth } from "./scale.js";

const WAYS = { stream: "Samples without a break", burst: "Samples in bursts", spectrum: "Finished spectra" };

/** A field with a tick beside its name. */
export function tick(text, checked, onChange) {
  const box = h("input", { id: "f-" + Math.random().toString(36).slice(2, 10), attrs: { type: "checkbox" } });
  box.checked = checked;
  box.addEventListener("change", () => onChange(box.checked));
  const row = h("div", { class: "field checkbox" }, [box, h("label", { attrs: { for: box.id }, text })]);
  return { row, box };
}

/**
 * A number to type. `onChange` gets it once it is complete, and only if it lies within the
 * limits; otherwise the field says so, and what was there comes back when it is left.
 */
export function number(label, { value, min, max, step, unit, onChange }) {
  const input = h("input", { attrs: { type: "number", min, max, step, inputmode: "decimal" } });
  const row = field(unit ? label + " (" + unit + ")" : label, input);
  let present = value;
  const show = (force) => {
    if (force || document.activeElement !== input) input.value = present === null ? "" : String(present);
  };
  input.addEventListener("change", () => {
    const wanted = input.valueAsNumber;
    const good = Number.isFinite(wanted) && wanted >= min && wanted <= max;
    input.setAttribute("aria-invalid", String(!good));
    if (good) onChange((present = wanted));
  });
  input.addEventListener("blur", () => {
    input.removeAttribute("aria-invalid");
    show();
  });
  show();
  return {
    row,
    input,
    set(fresh, force = false) {
      if (fresh === present && !force) return;
      present = fresh;
      show(force);
    },
  };
}

/**
 * Put these buttons in the place of others. Whoever had just pressed one of those goes on
 * from the first of these, or from `next` where there is none.
 */
export function replace(place, buttons, next) {
  const pressed = place.contains(document.activeElement);
  render(place, buttons);
  if (pressed) (buttons[0] ?? next).focus();
}

/** Choose the value in a list, but `force`d only if somebody has it open just now. */
export function choose(list, value, force = false) {
  if (list.value !== String(value) && (force || document.activeElement !== list)) list.value = String(value);
}

/**
 * The settings of a radio. `change` sends a part of them. Gives the fields, and `show`,
 * which puts in what is in force: nothing here claims a setting that the radio has not. A
 * field that is being used is left alone, unless the change was refused (`force`).
 */
export function radioControls(capabilities, change) {
  const has = (operation) => capabilities.operations.includes(operation);
  const rows = [];
  const shows = [];

  const ways = waysOf(capabilities);
  if (ways.length > 1) {
    const name = ({ delivery, size, experimental }) =>
      WAYS[delivery] + (size === null ? "" : ", " + size + " points") + (experimental ? " (experimental)" : "");
    const list = select(ways.map((way, index) => [index, name(way)]));
    list.addEventListener("change", () => {
      const { delivery, size } = ways[Number(list.value)];
      const [first] = ratesOf(capabilities, delivery, size).filter(({ reliable }) => reliable);
      const part = { delivery, sample_rate_sps: (first || ratesOf(capabilities, delivery, size)[0]).sps };
      change(size === null ? part : { ...part, spectrum_size: size });
    });
    rows.push(field("Delivers", list));
    shows.push((settings, force) => {
      choose(list, ways.findIndex((way) => way.delivery === settings.delivery && way.size === (settings.spectrum_size ?? null)), force);
    });
  }

  if (has("set_sample_rate")) {
    const list = select([]);
    let shown = "";
    list.addEventListener("change", () => change({ sample_rate_sps: Number(list.value) }));
    rows.push(field("Sample rate", list));
    shows.push((settings, force) => {
      const { delivery, spectrum_size: size, sample_rate_sps: now } = settings;
      const rates = ratesOf(capabilities, delivery, size ?? null);
      if (!rates.some(({ sps }) => sps === now)) rates.push({ sps: now, reliable: true });
      const key = JSON.stringify(rates);
      if (key !== shown && (force || document.activeElement !== list)) {
        shown = key;
        list.replaceChildren(
          ...rates.map(({ sps, reliable }) =>
            h("option", { attrs: { value: sps }, text: formatWidth(sps, "S/s") + (reliable ? "" : " (can lose samples)") }),
          ),
        );
      }
      choose(list, now, force);
    });
  }

  if (has("set_gain")) gainControl(capabilities, change, rows, shows);

  if (has("set_frequency")) {
    // Every radio takes one, because the platform corrects what the radio cannot.
    const ppm = number("Correction", {
      value: 0, min: -1000, max: 1000, step: 0.1, unit: "ppm",
      onChange: (value) => change({ correction_ppm: value }),
    });
    rows.push(ppm.row);
    shows.push((settings, force) => ppm.set(settings.correction_ppm, force));
  }

  return {
    rows,
    show(settings, force = false) {
      for (const show of shows) show(settings, force);
    },
  };
}

function gainControl(capabilities, change, rows, shows) {
  const { values, unit, automatic } = capabilities.gain;
  const text = (value) => (unit === "db" ? value.toFixed(1).replace("-", "−") + " dB" : "step " + value);
  // Whoever takes over from the radio begins in the middle.
  const middle = Math.floor(values.length / 2);
  const slider = h("input", { attrs: { type: "range", min: 0, max: values.length - 1, step: 1, value: middle } });
  const said = h("output", { class: "gain-value", attrs: { "aria-hidden": "true" } });
  const show = (index) => {
    setText(said, text(values[index]));
    slider.setAttribute("aria-valuetext", text(values[index]));
  };
  slider.addEventListener("input", () => {
    show(Number(slider.value));
    change({ gain: values[Number(slider.value)] });
  });
  const row = field("Gain", slider);
  row.classList.add("gain");
  row.append(said);
  let auto = null;
  if (automatic) {
    auto = tick("Automatic gain", false, (on) => change(on ? { automatic_gain: true } : { gain: values[Number(slider.value)] }));
    rows.push(auto.row);
  }
  rows.push(row);
  shows.push((settings, force) => {
    const decides = decidesGain(capabilities, settings);
    if (auto) auto.box.checked = decides;
    slider.disabled = decides;
    if (decides || settings.gain === null || settings.gain === undefined) {
      setText(said, decides ? "the radio decides" : "as the radio begins");
      return;
    }
    if (document.activeElement === slider && !force) return;
    slider.value = String(values.indexOf(settings.gain));
    show(Number(slider.value));
  });
}

/** Whether nobody knows if a request has done anything. */
export const unanswered = (refusal) => refusal.code === "";
export const PERHAPS = " It may be saved all the same, so look before you save it again.";

/** What was refused, with what the platform says about it. */
export function why(refusal) {
  return refusal.message + (refusal.detail ? " (" + refusal.detail + ")" : "");
}

/** For the address of a change: it is meant for the record as it was seen here. */
export const seenAs = ({ changed_at: at }) => "?seen=" + encodeURIComponent(at);

/**
 * Write a record anew, unless somebody else has been quicker. Then the next try puts this in
 * the place of theirs. `present` gives the record as it is now, or `undefined`.
 */
export function rewriting(app, path, record, present) {
  let seen = record;
  return async (wanted) => {
    try {
      await app.ask("PUT", path + seenAs(seen), wanted);
    } catch (refusal) {
      if (refusal.code !== "changed_meanwhile") throw refusal;
      seen = (await present()) ?? seen;
      refusal.message += " Save again to put yours in its place.";
      throw refusal;
    }
  };
}

/**
 * Fields over the page. `save` runs when they are sent, and what it throws is said there,
 * so nothing that was typed is lost. Gives the dialog; closing it ends it without `save`.
 * The browser goes back to the button that opened it. If that was made anew behind it,
 * `back` gives the one to go to.
 */
export function sheet(title, rows, label, save, back) {
  const id = "sheet-" + Math.random().toString(36).slice(2, 10);
  const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
  const go = h("button", { class: "btn", text: label, attrs: { type: "submit" } });
  const form = h("form", { attrs: { novalidate: true } }, [
    ...rows,
    trouble,
    h("div", { class: "row" }, [go, button("Cancel", () => dialog.close(), "secondary")]),
  ]);
  const dialog = h("dialog", { class: "card sheet sdr", attrs: { "aria-labelledby": id } }, [h("h2", { class: "card-title", id, text: title }), form]);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    once(go, async () => {
      setText(trouble, "");
      try {
        await save();
        dialog.close();
      } catch (refusal) {
        setText(trouble, why(refusal) + (unanswered(refusal) ? PERHAPS : ""));
      }
    });
  });
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (document.activeElement === document.body) back()?.focus();
  });
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

/** Give buttons a name by which they are found again when their list is made anew. */
export function keyed(buttons, about, title) {
  for (const one of buttons) {
    one.setAttribute("data-key", about + one.textContent);
    one.title = title; // said after the name of the button, which can change
  }
  return buttons;
}

/** The name of the button in `place` that somebody is at, if there is one. */
export function keyIn(place) {
  return place.contains(document.activeElement) ? document.activeElement.getAttribute("data-key") : null;
}

/** The button with this name, if it can be used, or `otherwise`. */
export function withKey(place, key, otherwise) {
  return [...place.querySelectorAll("[data-key]")].find((one) => one.getAttribute("data-key") === key && !one.disabled) ?? otherwise;
}

/** A button that stays pressed. */
export function toggle(label, pressed, onChange) {
  const el = button(label, () => {
    const now = el.getAttribute("aria-pressed") !== "true";
    el.setAttribute("aria-pressed", String(now));
    onChange(now);
  }, "secondary chip");
  el.setAttribute("aria-pressed", String(pressed));
  return el;
}
