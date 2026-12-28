// What one entry of a device's list is, in words (ADR-0028, ADR-0035).
//
// The Biscuit names things in short codes. A code that is not listed here is
// shown as it came, never as if it were known. Names come from other people's
// radios: these functions return text, and it is only ever set as text.

"use strict";

import { ageText } from "./biscuits.js";
import { formatNumber } from "./ui.js";

/** The kinds of entry, as [kind, the word for many, the word for one]. */
export const KINDS = [
  ["ap", "Access points", "Access point"],
  ["bt", "Bluetooth", "Bluetooth"],
  ["sta", "Wi-Fi clients", "Wi-Fi client"],
  ["find", "Detections", "Detection"],
  ["zigbee", "Zigbee and Thread", "Zigbee or Thread device"],
];
const KIND_LABEL = Object.fromEntries(KINDS.map(([kind, , one]) => [kind, one]));
const UNNAMED = { ap: "Hidden network", bt: "No name given", find: "No name given" };

const FINDS = {
  flock: "Flock camera",
  pineapple: "Wi-Fi Pineapple",
  pwnagotchi: "Pwnagotchi",
  meta: "Meta or Ray-Ban glasses",
  nyanbox: "nyanBOX",
  biscuit: "Biscuit",
  disconnect: "Disconnect frames",
};

// How a Flock camera was told, and whether that is only a lead: an address
// says who made the radio in a device, which is not always who made the device.
const FLOCK = {
  MFR: ["by what it announces", true],
  NAME: ["by its name", true],
  WPROBE: ["by its address and how it looks for a network", true],
  WIE4: ["by its address and its fingerprint", true],
  WIEC: ["by its fingerprint alone", false],
  SNAME: ["by a name of ten digits", false],
};
const FLOCK_BY_ADDRESS = ["by its address alone", false];
const FLOCK_ADDRESS_ONLY = ["OUI", "SOUI", "COUI", "WADDR1", "WADDR2"];

const PINEAPPLE = {
  SUSP_OUI: "by its address alone",
  "TAG+SUSP_CAP": "by its unusual settings",
  OTHER: "",
};

const TRACKERS = {
  AIRTAG: "AirTag",
  FMNA: "Find My accessory",
  DULT: "Tracker (DULT standard)",
  IBEACON: "iBeacon",
};

// How a Biscuit was told that did not announce its model. The service
// identifier is one that many home-made devices use as well.
const POSSIBLE_BISCUIT = {
  NAME: "by its name",
  SNAME: "by its name",
  UUID: "by a service identifier that other devices use too",
};

const FRAMES = { deauth: "Deauthentication", disassoc: "Disassociation" };

const own = (words, key) => (Object.hasOwn(words, key) ? words[key] : undefined);

function flockMethod(item) {
  return FLOCK_ADDRESS_ONLY.includes(item.detail) ? FLOCK_BY_ADDRESS : own(FLOCK, item.detail);
}

/** What it is: "Access point", "Possible Flock camera". */
export function kindText(item) {
  if (item.kind !== "find") return KIND_LABEL[item.kind];
  const lead = item.what === "pineapple"
    || (item.what === "flock" && !(flockMethod(item) || [])[1])
    || (item.what === "biscuit" && Object.hasOwn(POSSIBLE_BISCUIT, item.detail));
  return (lead ? "Possible " : "") + (own(FINDS, item.what) || item.what);
}

/**
 * Whether an entry is one of `kind`, for the filter. A Bluetooth device that a
 * scan was looking for is a detection too, although the Biscuit reports it as
 * any other device.
 */
export function isOf(kind, item) {
  return item.kind === kind || (kind === "find" && Boolean(item.found_by));
}

/** What stands for its name where it has none; "" where its identifier heads the row instead. */
export function unnamedText(item) {
  return item.what === "disconnect" ? "" : own(UNNAMED, item.kind) || "";
}

/** The network a device is on: by its name where that is in the list (`names`, by address), or else by its address. */
function networkText(item, names) {
  // An older integration does not say it.
  if (!item.network) return "";
  return "On " + (names.get(item.network.toUpperCase()) || item.network);
}

function detectionText(item, names) {
  const plain = item.detail;
  switch (item.what) {
    case "flock": return (flockMethod(item) || [plain])[0];
    case "pineapple": return own(PINEAPPLE, plain) ?? plain;
    case "pwnagotchi": return plain ? "says it holds " + plain + (plain === "1" ? " handshake" : " handshakes") : "";
    case "meta": return "by what it announces";
    case "biscuit": return plain === "MODEL" ? "by the model it announces" : own(POSSIBLE_BISCUIT, plain) || plain;
    case "disconnect": {
      const [frame, to] = plain.split(" ");
      const said = (own(FRAMES, frame) || frame) + (to === "all" ? " of everyone" : " of one device");
      // Only given when there were more than the vendor takes for normal.
      const when = item.burst_age < 90 ? "" : ", " + ageText(item.burst_age);
      const many = item.burst ? formatNumber(item.burst) + " within a minute" + when + ", which can be an attack" : "";
      return [said, networkText(item, names), many].filter(Boolean).join(". ");
    }
    default: return plain;
  }
}

function clientText(item, names) {
  const network = networkText(item, names);
  // An older integration does not say what a client asks for.
  const asks = (item.asks || []).map((name) => "“" + name + "”").join(", ");
  // Without a name or a network, that it asked is why it is listed.
  const looking = asks ? "Looking for " + asks : item.detail === "asked" && !network ? "Looking for a network" : "";
  return [network, looking].filter(Boolean).join(". ");
}

/**
 * What there is to say of an entry beside its name. `names` holds the listed
 * networks' names, by address, and `titles` what each topic is called.
 */
export function aboutText(item, names, titles) {
  if (item.kind === "find") return detectionText(item, names);
  if (item.kind === "sta") return clientText(item, names);
  if (item.kind === "zigbee") return [item.network && "In network " + item.network, item.detail].filter(Boolean).join(", ");
  // An access point's security comes as "[WPA2_PSK]".
  const plain = own(TRACKERS, item.detail) || item.detail.replace(/[[\]]+/g, " ").replace(/_/g, " ").trim();
  // Which scan reported it is a fact. That it is what the scan looks for is
  // the Biscuit's word, and firmware that does not know a kind of device
  // reports them all.
  const by = item.found_by ? "Found by the scan “" + (titles.get(item.found_by) || item.found_by) + "”" : "";
  return [plain, by].filter(Boolean).join(". ");
}
