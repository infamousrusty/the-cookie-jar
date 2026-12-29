// SDR console: what each code of the platform means to the person in front of it.
//
// A code that is not here is never shown as text. A test compares this with the codes
// (sdr/cookie_jar_sdr/contracts/errors.py).

"use strict";

import { place } from "./place.js";

const ERRORS = {
  bad_frame: "The platform sent something that this page does not understand. Load the page again.",
  bad_record: "That was not understood. Check what you have typed.",
  newer_schema: "This page is older than the platform. Load it again.",
  not_offered: "This radio cannot do that.",
  out_of_range: "That is outside of what this radio offers.",
  not_signed_in: "Your sign-in has ended. Sign in again.",
  sign_in_failed: "The name or the password is wrong.",
  too_many_attempts: "Too many wrong passwords from here. Wait a quarter of an hour.",
  not_allowed: "Your role does not allow this.",
  password_needed: "Give your password again for this.",
  foreign_request: "The request did not come from this page, and was refused.",
  weak_password: "That password is too short or too easy to guess. Take 15 characters or more.",
  not_found: "It no longer exists.",
  name_taken: "That name is taken.",
  last_administrator: "At least one administrator must remain.",
  too_many: "There are as many of these as there can be.",
  too_large: "That is too large.",
  too_many_requests: "That was too much at once. Try again in a moment.",
  unavailable: "The platform is not ready. Try again in a moment.",
  internal_error: "The platform has failed. Its log says why.",
  in_use: "Somebody else is using this radio.",
  no_lease: "You no longer control this radio.",
  not_enabled: "An administrator has to put this radio into service first.",
  not_running: "This radio is not running.",
  changed_meanwhile: "Somebody has changed this in the meantime.",
  still_used: "Something else needs this: a scan profile, or the choice of the plan in use.",
  built_in: "This comes with the platform and stays as it is. Copy it to change it.",
  node_offline: "The machine with this radio is not connected.",
  node_not_admitted: "An administrator has not let this machine in.",
  join_refused: "The text to join is wrong, used or too old.",
  no_answer: "The radio did not answer in time.",
  radio_lost: "The radio is gone. Check its plug.",
  radio_busy: "Another program has this radio open.",
  held_by_system: "The television driver of Linux has this radio. Run sdr/host/install.sh, and plug it in again.",
  no_permission: "The platform may not open this radio. Run sdr/host/install.sh.",
  radio_failed: "The radio does not work. The log of the agent says why.",
  driver_missing: "A library of the driver is missing. The log of the agent says which.",
  driver_failed: "The driver has stopped, and is started again.",
  wrong_setting: "A setting of the driver is not understood.",
  interrupted: "The platform was started again in the meantime.",
  nothing_to_scan: "Nothing is left to scan: there is no channel, or all of them are locked out.",
  notice_needed: "An administrator has to accept the notice about listening first. It is under Band plans.",
  not_for_everyone: "Silent: the band plan in use does not say that this is meant for everyone.",
  storage_full: "There is no room for more recordings.",
  storage_failed: "The disk does not take or give the file. The log of the platform says why.",
  not_renewed: "Nobody held on to this radio, so it was closed.",
};

/** The same in the app of Home Assistant, where that is something else. */
const IN_HOUSE = {
  not_signed_in: "Home Assistant has not said who you are. Open the app from its sidebar again.",
  not_allowed: "The radio is for administrators of Home Assistant.",
  password_needed: "This was not confirmed.",
  held_by_system: "Another program or driver of this machine has this radio. Stop the other app that uses it, or plug the stick in again.",
  no_permission: "Home Assistant has not opened this stick to the app. Choose it again under Set up.",
  not_enabled: "Put this radio into service first, under Hardware.",
  notice_needed: "Somebody has to accept the notice about listening first. It is under Band plans.",
};

/** What says more than the code does. */
const DETAILS = {
  "notice_needed recording": "Somebody has to accept the notice about recording first. It is under Recordings.",
  "notice_needed decoding": "Somebody has to accept the notice about decoding first. It is under Decoders.",
  "not_for_everyone correction_ppm":
    "Silent: the frequency of this radio is corrected, and so near to the edge of a band it may hear what is not meant for everyone.",
};

/** Whether there is a sentence of its own for what the platform says about this code. */
export const saysMore = (code, detail) => Object.hasOwn(DETAILS, code + " " + detail);

/** The sentence for a code, and perhaps for what the platform says about it. */
export function errorText(code, detail = "") {
  const more = code + " " + detail;
  if (Object.hasOwn(DETAILS, more)) return DETAILS[more];
  if (place.inHouse && Object.hasOwn(IN_HOUSE, code)) return IN_HOUSE[code];
  return Object.hasOwn(ERRORS, code) ? ERRORS[code] : "The platform refused this.";
}
