// Unified admin UI — what the views about a Biscuit share.
//
// The Overview, Devices and Live results views say the same things about a
// Biscuit: how it is doing, and why a command or a search failed. The words are
// kept here once. A code that is not listed is never shown as if it were known.

"use strict";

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
  refused: "The command was refused.",
};

// What the bridge's own Bluetooth reports, as short codes (ble_transport.py).
const LOCAL_PROBLEMS = {
  no_bluetooth_adapter: "This machine has no Bluetooth adapter the app can use.",
  bluetooth_unavailable: "Bluetooth on this machine cannot be used. Its adapter may be off, or its Bluetooth service not running.",
  device_not_found: "The Biscuit was not found. It may be out of range, or connected to something else: it accepts one connection at a time.",
  connect_timeout: "The Biscuit did not answer in time. It may be out of range, or connected to something else: it accepts one connection at a time.",
  link_lost: "The connection to the Biscuit was lost. It may be switched off or out of range. Connect to it again under Devices.",
  bluetooth_failed: "The Bluetooth adapter refused. Try again, and check the app log if it keeps happening.",
  internal_error: "The app hit an error. The app log has the details.",
};

/** The last thing that went wrong on this app's own Bluetooth, in words; "" for none. */
export function localProblem(problem) {
  if (!problem) return "";
  const search = problem.startsWith("discover: ");
  const code = search ? problem.slice("discover: ".length) : problem;
  const words = Object.hasOwn(LOCAL_PROBLEMS, code) ? LOCAL_PROBLEMS[code] : "";
  if (search) return "The last search failed. " + (words || "Reported: " + code);
  // Anything else is what the connected Biscuit itself reported.
  return words || "The Biscuit reported an error: " + code;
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
  if (d.available) return ["online", "ok"];
  return d.connected ? ["connected, quiet", "warn"] : ["not connected", "warn"];
}

/** The message a refused run shows: the specific interlock when we have it. */
export function refusalText(r) {
  if (r.code === "command_refused" && r.reason) return REFUSALS[r.reason] || r.error;
  return r.error;
}

export function signalText(rssi) {
  return rssi === null ? "—" : rssi + " dBm";
}
