// Unified admin UI — what the views about a Biscuit share.
//
// The Overview, Devices and Live results views say the same things about a
// Biscuit: how it is doing, and why a command or a search failed. The words are
// kept here once. A code that is not listed is never shown as if it were known.

"use strict";

import { ERRORS, SEE_DEVICES } from "./ui.js";

export const DEVICES_ROUTE = "#/control/devices";

/** The Live results view of one Biscuit: "local", or "ha:" and its Home Assistant device id. */
export function liveRoute(target) {
  return "#/control/live?device=" + encodeURIComponent(target);
}

// Friendly text for the shared core's refusal tokens (api() passes `reason`).
const REFUSALS = {
  terms_not_accepted: "The usage terms have not been accepted for this Biscuit.",
  attacks_disabled: "Attacks are switched off for this Biscuit. Turn the master switch on first.",
  attack_requires_confirm: "Confirm the attack to run it.",
  unknown_key: "That command is not in the catalogue.",
  args_required: "That command needs arguments.",
  bad_value: "One of the arguments is not valid.",
  value_too_long: "An argument is too long.",
  empty_value: "An argument is empty.",
  duplicate_param: "An argument is given twice.",
  unknown_param: "That command does not take one of those arguments.",
  malformed_args: "The arguments are malformed.",
  not_connected: "Connect to the Biscuit first.",
  audit_unavailable: "Nothing was sent: the audit log could not be written. The disk may be full.",
  // The Biscuit's own answer to a scan that was sent to it (scan_rota.py).
  not_taken: "The Biscuit answered that it does not run it.",
  refused: "The command was refused.",
};

// Said by both halves when a link was closed on purpose (stops.py).
const STOP_NOT_CONFIRMED = "The Biscuit did not confirm the stop before the last disconnect. A scan or an attack that was started on it may still be running. Connect to it: press Stop for a scan, and stop a portal or Karma with its own command. Or switch it off.";

// What the bridge's own Bluetooth reports, as short codes (ble_transport.py).
const LOCAL_PROBLEMS = {
  no_bluetooth_adapter: "This machine has no Bluetooth adapter the app can use.",
  bluetooth_unavailable: "Bluetooth on this machine cannot be used. Its adapter may be off, or its Bluetooth service not running.",
  device_not_found: "The Biscuit was not found. It may be out of range, or connected to something else: it accepts one connection at a time.",
  connect_timeout: "The Biscuit did not answer in time. It may be out of range, or connected to something else: it accepts one connection at a time.",
  link_lost: "The connection to the Biscuit was lost. It may be switched off or out of range.",
  command_not_sent: "The Biscuit is connected, but the command could not be sent to it. Try again.",
  bluetooth_failed: "The Bluetooth adapter refused. Try again, and check the app log if it keeps happening.",
  other_biscuit: ERRORS.other_biscuit,
  stop_not_confirmed: STOP_NOT_CONFIRMED,
  audit_unavailable: "The attack was not sent: the audit log could not be written. The disk may be full.",
  internal_error: "The app hit an error. The app log has the details.",
};

/** What a Biscuit reported, in its own words; the codes are for when it gave none (parser.py). */
function reported(problem) {
  if (problem === "biscuit_refused") return "The Biscuit refused the last command and did not say why.";
  if (problem === "stop_not_confirmed") return STOP_NOT_CONFIRMED;
  if (problem === "biscuit_error") return "The Biscuit reported an error and did not say which.";
  return "The Biscuit reported an error: " + problem;
}

/** The last thing that went wrong on this app's own Bluetooth, in words; "" for none. */
export function localProblem(problem) {
  if (!problem) return "";
  const search = problem.startsWith("discover: ");
  const code = search ? problem.slice("discover: ".length) : problem;
  const words = Object.hasOwn(LOCAL_PROBLEMS, code) ? LOCAL_PROBLEMS[code] : "";
  if (search) return "The last search failed. " + (words || "Reported: " + code);
  // Anything else is what the connected Biscuit itself reported.
  return words || reported(code);
}

/** What a Biscuit is doing, in words. An integration that says nothing of it leaves that not known. */
export function scanLabel(state) {
  if (!state) return "not known";
  return state === "idle" ? "idle" : "running " + state;
}

/** Whether a scan is running, as far as that is known. */
export function isScanning(state) {
  return Boolean(state) && state !== "idle";
}

/** How a Biscuit behind Home Assistant is doing, as [words, pill class]. */
export function linkState(d) {
  if (d.connected) return ["connected", "ok"];
  if (d.pending) return ["pending", "warn"];
  // For a short while after a loss the integration still counts it as there. Whether
  // it connects again by itself is an option.
  return [d.available ? "connection lost" : "not connected", "warn"];
}

// What the app's own link to a Biscuit is doing, by its state (link.py).
const LINK_STATES = {
  connected: ["connected", "ok"],
  reconnecting: ["reconnecting", "warn"],
  pending: ["pending", "warn"],
};

/** What a released Biscuit is waited for, after its name. `seconds`: how long it is still left alone. */
export function pendingText(seconds) {
  const minutes = Math.ceil(seconds / 60);
  return "is released, so that its phone app or another program can use it. " + (minutes > 0
    ? "It is connected again as soon as whoever takes it lets go of it, or in " + (minutes === 1 ? "a minute." : minutes + " minutes.")
    : "It has not come back yet, and is connected as soon as it is heard.");
}

/** How this app's own link is doing, as [words, pill class]. */
export function ownLink(state) {
  return Object.hasOwn(LINK_STATES, state) ? LINK_STATES[state] : ["not connected", "warn"];
}

/** The message a refused run shows: the specific interlock when we have it. */
export function refusalText(r) {
  return reasonText(r.code === "command_refused" ? r.reason : r.code) || r.error;
}

// What a side that is older than this app answers to a command or an argument that is new.
const UNHEARD_OF = ["unknown_key", "unknown_param", "bad_value"];

/**
 * Why a Biscuit did not take a command that this app offers. `able` is what its
 * side can listen for, of all `topics`: one that is older can do fewer.
 */
export function whyRefused(r, able, topics) {
  const older = Boolean(able) && able.length < topics.length && UNHEARD_OF.includes(r.reason);
  return refusalText(r) + (older ? " Home Assistant's side is older than this app." + SEE_DEVICES : "");
}

/** Why something was refused, or failed, by its code; "" for a code without words. */
export function reasonText(code) {
  const words = [REFUSALS, LOCAL_PROBLEMS, ERRORS].find((table) => Object.hasOwn(table, code));
  return words ? words[code] : "";
}

/** What went wrong with a Biscuit behind Home Assistant, in its own words; "" for none. */
export function remoteProblem(problem) {
  return problem ? reported(problem) : "";
}

export function ageText(seconds) {
  if (seconds < 5) return "now";
  if (seconds < 90) return Math.round(seconds) + " s ago";
  if (seconds < 7200) return Math.round(seconds / 60) + " min ago";
  return Math.round(seconds / 3600) + " h ago";
}

export function signalText(rssi) {
  return rssi === null ? "—" : rssi + " dBm";
}
