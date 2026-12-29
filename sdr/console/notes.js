// SDR console: what this browser remembers for the person who uses it, such as the last
// frequency of each radio. Nothing of it leaves the browser, and everything works without.

"use strict";

const NAME = "sdr.console.1";

function read(store) {
  try {
    const found = JSON.parse(store().getItem(NAME) || "{}");
    return found && typeof found === "object" && !Array.isArray(found) ? found : {};
  } catch {
    // Written by something else, or the browser keeps nothing for this page.
    return {};
  }
}

function write(store, value) {
  try {
    store().setItem(NAME, JSON.stringify(value));
  } catch {
    // Full, or not allowed.
  }
}

// Even to name them is refused in some browsers, so that happens where it is caught.
const forGood = () => localStorage;
const forThisTab = () => sessionStorage;

/**
 * What was remembered under this name, over `usual`. `fits` has a function for each part
 * that says whether a value is one that the page could have written, so an old or damaged
 * note does no harm. A part without one is not read.
 */
export function recall(name, usual, fits) {
  const kept = read(forGood)[name];
  if (!kept || typeof kept !== "object") return { ...usual };
  const good = Object.entries(fits).filter(([key, fit]) => fit(kept[key]));
  return { ...usual, ...Object.fromEntries(good.map(([key]) => [key, kept[key]])) };
}

export function remember(name, value) {
  write(forGood, { ...read(forGood), [name]: value });
}

/** One of these values. */
export const oneOf = (values) => (value) => values.includes(value);
/** A number from `low` to `high`. */
export const between = (low, high) => (value) => typeof value === "number" && low <= value && value <= high;
/** This, or nothing. */
export const orNull = (fit) => (value) => value === null || fit(value);

// --- which radios this one tab controls ---
//
// Each with the number of its reservation. That is what one tab and another one of the same
// person differ in. The note outlives a new load of the page. A tab that is a copy of
// another one begins with the same notes; radio.js finds that out.

/** The reservation under which this tab controls a radio, or `null`. */
export function held(deviceId) {
  const lease = read(forThisTab)[deviceId];
  return typeof lease === "string" ? lease : null;
}

/** All of them, as [radio, reservation]. */
export function allHeld() {
  return Object.entries(read(forThisTab)).filter(([, lease]) => typeof lease === "string");
}

export function hold(deviceId, leaseId) {
  write(forThisTab, { ...read(forThisTab), [deviceId]: leaseId });
}

export function letGo(deviceId) {
  const { [deviceId]: _, ...others } = read(forThisTab);
  write(forThisTab, others);
}
