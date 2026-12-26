// What is left to do before Home Assistant can reach a Biscuit (ADR-0034).
//
// The server names one step (`homeassistant.setup` in
// `GET api/control/devices`, worked out in ha_setup.py); this module has the
// words for it and the way to take it. The Devices view offers the step; the
// other views say what it is and lead there.

import { api, confirmButton, ERRORS, h, setText } from "./ui.js";

// Opens Home Assistant's own dialog for adding this integration. The path is
// Home Assistant's, not this app's: ingress shows the app in a frame of the
// same origin, and the link opens in the page around it.
const ADD_IN_HA = "/_my_redirect/config_flow_start?domain=the_cookie_jar";
const SEE_IN_HA = "/config/integrations/integration/the_cookie_jar";

const FAILURES = {
  no_access: "it was not allowed to write to Home Assistant's configuration folder.",
  no_space: "there is no space left on Home Assistant's disk. Make room first.",
  unusual_folder: "the custom_components folder, or the app's own .the_cookie_jar beside it, is a link, which the app does not follow.",
  not_an_integration: "there is something else in its place, which Home Assistant cannot load either."
    + " Delete custom_components/the_cookie_jar in Home Assistant's configuration folder and restart the app.",
  incomplete: "the integration in this app is damaged. Install the app again.",
  write_failed: "writing it did not work.",
};

// The steps that a restart of Home Assistant completes.
const RESTARTS = new Set(["restart", "unload"]);
// How long after a restart was asked for one of them still means that it is on
// its way, and not that it is wanted again.
const RESTART_MS = 5 * 60 * 1000;
let restartAskedAt = -Infinity;

/** Whether Home Assistant is on its way through a restart this page asked for. */
export function restarting() {
  return Date.now() - restartAskedAt < RESTART_MS;
}

function versions(setup, version) {
  return "Home Assistant runs version " + setup.loaded + " of the integration, and this app is version " + version + ".";
}

const A_RESTART = " That takes a minute or two, in which automations do not run. This page carries on by itself afterwards.";

// The two do not go together (handshake.py), so the app shows no Biscuit to stop.
const APART = new Set(["older", "behind"]);
const STOP_IN_HA = " A Biscuit that is scanning can be stopped in Home Assistant, with the Stop scan button of its device.";

/** Whether the two versions work together, and which to update. */
function together(setup) {
  if (setup.fits === "behind") return " The integration does not work with an app this old. Update the app." + STOP_IN_HA;
  if (setup.fits === "newer") return " The integration is ahead, and still works with this app. Update the app.";
  return (setup.fits === "older"
    ? " The app needs a newer one and does not use this one."
    : " They work together, and are made to be the same: update the older of the two.")
    + (setup.installer === "elsewhere"
      ? " The integration was not installed by this app, so it is updated where you installed it."
      : " The app was told to leave the integration alone, so it is updated by you, or by the app once its option"
        + " \"Home Assistant integration\" is set to \"install\".")
    + (setup.fits === "older" ? STOP_IN_HA : "");
}

/** What a step that ends with a restart or a repair adds while the app cannot use what is loaded. */
function meanwhile(setup) {
  return APART.has(setup.fits) ? " Until then the app does not use the integration." + STOP_IN_HA : "";
}

const WORDS = {
  restart: (setup, version) => (setup.loaded
    ? versions(setup, version) + " The app's own is in place and is loaded when Home Assistant restarts."
      + meanwhile(setup)
    : "The Cookie Jar's integration is in place. Home Assistant loads it when it restarts.") + A_RESTART,
  unload: (setup) => "The Cookie Jar's integration has been taken out of Home Assistant, which goes on using it until it restarts."
    + " A Biscuit that is still set up in it stops working then. If you have put the integration back yourself since,"
    + " restart this app instead." + meanwhile(setup) + A_RESTART,
  add: () => "Add your Biscuit to Home Assistant. Switch it on and disconnect the Biscuit app from it first:"
    + " it accepts one connection. You are asked for its firmware version, and for its serial number if it has one;"
    + " both are in the Biscuit app.",
  idle: () => "Home Assistant has a Biscuit of yours, and is not running it: it is still starting, was disabled or could not be set up."
    + " Home Assistant shows which.",
  renew: () => "A Biscuit of yours is still set up in Biscuit Recon, the earlier name of The Cookie Jar's integration."
    + " Take it over: its entities keep their ids and history, and its options, name and area stay."
    + " With several Biscuits, do this for each of them.",
  differs: (setup, version) => versions(setup, version) + together(setup),
  absent: (setup) => "The Cookie Jar's integration is not in Home Assistant."
    + (setup.installer === "left" ? " If you have put it there yourself, restart Home Assistant. If not, set" : " Set")
    + " the option \"Home Assistant integration\" in this app's Configuration tab to \"install\", and restart the app.",
  failed: (setup, version) => (setup.loaded ? versions(setup, version) + " " : "")
    + "The app could not put its integration into Home Assistant: "
    + (FAILURES[setup.reason] || FAILURES.write_failed) + " The app's log has the details. It tries again when the app is restarted."
    + meanwhile(setup),
};

/** Where a copy is that somebody had changed and the app has taken away; "" if there was none. */
function keptText(setup) {
  if (!setup || !setup.changed) return "";
  return "The integration in Home Assistant had been changed since the app put it there. The changed copy is kept in"
    + " Home Assistant's configuration folder, under " + setup.changed + "."
    + (["installed", "updated", "current"].includes(setup.installer)
      ? " The app's own is back in its place. If Home Assistant has not been restarted since then, it may still run the"
        + " changed copy: restart it once. To look after the integration yourself, set the option"
        + " \"Home Assistant integration\" to \"leave\"."
      : "");
}

/** The button that restarts Home Assistant, on a second press. */
function restartButton(refresh, say) {
  return confirmButton("Restart Home Assistant", "Press again to restart it", async () => {
    const r = await api("POST", "api/control/homeassistant/restart", { confirm: "restart" });
    if (!r.ok) {
      // Home Assistant passes this page's requests on, so an answer can be lost
      // to the restart itself.
      say(r.code ? r.error : "No answer came back. If Home Assistant is restarting, this page carries on by itself when it is back.");
      return;
    }
    restartAskedAt = Date.now();
    refresh(); // not waited for: this button is busy until here
  });
}

function haLink(text, href) {
  return h("a", { class: "btn", text, attrs: { href, target: "_top" } });
}

const ACTIONS = {
  restart: restartButton,
  unload: restartButton,
  add: () => haLink("Add your Biscuit", ADD_IN_HA),
  idle: () => haLink("Show it in Home Assistant", SEE_IN_HA),
  renew: () => haLink("Take over your Biscuit", ADD_IN_HA),
};

/** What to say about the step, and what to press for it, if there is anything. */
function stepOf(setup, version) {
  const step = setup ? setup.step : "";
  if (step && !RESTARTS.has(step)) restartAskedAt = -Infinity;
  if (step && restarting()) return { text: ERRORS.ha_restarting };
  return { text: WORDS[step] ? WORDS[step](setup, version) : "", action: ACTIONS[step] };
}

/** The step in words, for a view that does not offer it; "" when there is none. */
export function setupHint(setup, version) {
  const { text, action } = stepOf(setup, version);
  return action ? text + " The button for it is under Devices." : text;
}

/** The step in words with the way to take it, or null. `refresh` asks the server again. */
export function setupStep(setup, version, refresh) {
  const { text, action } = stepOf(setup, version);
  const kept = keptText(setup);
  if (!text && !kept) return null;
  const said = h("p", { class: "form-message", attrs: { role: "status" } });
  return h("div", {}, [
    kept ? h("p", { class: "notice", text: kept }) : null,
    text ? h("p", { class: "notice", text }) : null,
    action ? h("div", { class: "row" }, [action(refresh, (words) => setText(said, words))]) : null,
    action ? said : null,
  ]);
}
