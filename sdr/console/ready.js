// SDR console: what a radio is mostly wanted for, ready to be used.
//
// Each entry stands for itself. One is a scan profile that only has to be saved, another a
// kind of decoder, which stays at its frequency for as long as it has the radio. The
// frequencies are those of the United Kingdom. Nothing here starts by itself.

"use strict";

import { FRESH } from "./scanning.js";

const MHZ = 1_000_000;
const range = (low, high, mode, bandwidth_hz) => ({ low_hz: Math.round(low * MHZ), high_hz: Math.round(high * MHZ), mode, bandwidth_hz });
/** Note every signal, and stay with none. */
const NOTED = { ...FRESH.timing, resume: "time", resume_after_s: 0 };
const search = (name, ranges, { detection = {}, timing = NOTED } = {}) => ({ ...FRESH, name, ranges, detection: { ...FRESH.detection, ...detection }, timing });

export const READY = [
  {
    name: "FM stations",
    how: "Goes from station to station and stays with each for 5 seconds. To stay with one, open the console of the radio.",
    // A station is never silent, so waiting for that would mean 30 seconds with each.
    profile: search("FM stations", [range(87.5, 108, "wfm", 200_000)], { timing: { ...NOTED, resume_after_s: 5 } }),
  },
  {
    name: "Weather stations and sensors",
    how: "Says what thermometers, rain and wind meters near you send. Stays at its frequency.",
    kind: "rtl433",
  },
  {
    name: "Weather balloons and satellites",
    how: "Notes when something is heard there. What balloons measure and the pictures of satellites are not decoded.",
    profile: search("Weather balloons and satellites", [range(137, 138, "nfm", 40_000), range(401, 406, "nfm", 12_500)]),
  },
  {
    name: "Aircraft",
    how: "Says which aircraft are heard, where they are, and how good the reception is. Stays at its frequency.",
    kind: "adsb",
  },
  {
    name: "Remote controls and sensors, 433 MHz",
    how: "Notes each short signal with its strength and how long it was, also of what no decoder knows. Not what it says.",
    profile: search("Remote controls and sensors, 433 MHz", [range(433.05, 434.79, "nfm", 25_000)]),
  },
  {
    name: "Remote controls and sensors, 868 MHz",
    how: "The same as at 433 MHz.",
    profile: search("Remote controls and sensors, 868 MHz", [range(868, 869.7, "nfm", 25_000)]),
  },
  {
    name: "Everything from 25 to 1,700 MHz",
    how: "An overview, in hundreds of places one after the other. One round takes minutes, and what is short is mostly missed.",
    // Narrower than this is mostly what the radio makes itself.
    profile: search("Everything from 25 to 1,700 MHz", [range(25, 1700, "nfm", 25_000)], { detection: { narrowest_hz: 5000 } }),
  },
];
