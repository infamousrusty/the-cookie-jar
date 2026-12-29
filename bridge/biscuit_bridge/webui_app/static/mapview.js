// Unified admin UI — the map page (data/map).
//
// Everything recorded with a position, however much there is: the receiver
// answers for the area in view, with counts by area while there are many
// observations and with the single observations once there are few (ADR-0029).
// map.js draws; this module asks, and lists beside the canvas what is on it,
// so nothing depends on seeing the canvas. An observation opens and is
// reviewed beside or under the map, without leaving it.
//
// Where the map was left is kept in this module's memory for as long as the
// page is open, and never in the address: an address ends up in the browser's
// history, and this one would say where the operator has been. The security
// rules are those of ui.js.

"use strict";

import {
  api,
  button,
  collapsible,
  field,
  formatNumber,
  formatTime,
  h,
  label,
  placeholder,
  render,
  reveal,
  select,
  table,
  viewHeader,
} from "./ui.js";
import {
  MAP_FILTERS,
  exportLink,
  filterSummary,
  go,
  loadFacets,
  observationForm,
  observationPanel,
  pick,
  pill,
  problemCard,
  route,
  rssiText,
  savedSearches,
  withPosition,
} from "./data.js";
import {
  DRIVE_COLOURS,
  MAX_ZOOM,
  MIN_ZOOM,
  MapCanvas,
  RADIO_COLOURS,
  areaParams,
  assignColours,
  boundsOf,
  colourFor,
  contains,
  stillCovers,
} from "./map.js";

// Each request covers the view and this much of its size on every side, so
// that a small move needs no other.
const MARGIN = 0.3;
// The map asks once it has been still for this long.
const SETTLE_MS = 200;
// An answer that takes longer than this is worth a word.
const SLOW_MS = 600;
const LISTED_GROUPS = 20;
const LISTED_OBSERVATIONS = 100;

// Why a configured tile server is not used, in the operator's terms.
const TILE_REFUSALS = {
  tile_url_length: "the address is empty or longer than 512 characters",
  tile_url_characters: "the address has spaces, control or non-ASCII characters",
  tile_url_placeholders: "it needs {z}, {x} and {y} once each, may have {r} once, all in the path or query, and no other braces",
  tile_url_invalid: "the address could not be read",
  tile_url_credentials: "it contains a user name or password",
  tile_url_fragment: "it contains a # fragment",
  tile_url_host: "the host name is not valid",
  tile_url_plain_http: "plain http is accepted only to a private or loopback IP address; use https",
  tile_url_scheme: "it must start with https:// (or http:// to a private address)",
  tile_attribution: "the attribution must be printable text of at most 200 characters",
};

const TECH_NAMES = { WIFI: "Wi-Fi", BLE: "Bluetooth LE", BLUETOOTH: "Bluetooth", CELLULAR: "Cellular" };

// How the map was left: for this page's lifetime, in memory only.
let left = { filters: null, center: null, zoom: 0, mode: "markers", drives: true };
// Choosing an upload loads the page again, with these filters; the focus
// belongs on that control.
let chosenUploadFor = null;

/** What the operator should know about the background of the map (also in Settings). */
export function tileNotice(config) {
  if (config.tiles) {
    return h("p", { class: "muted map-note" }, [
      "Map tiles come from ",
      h("span", { class: "mono", text: config.tiles.origin }),
      ", which learns which area you look at. ",
      config.tiles.attribution
        ? "Tiles: " + config.tiles.attribution
        : h("strong", { text: "No credit is shown for them. Most tile providers require one: put theirs in the app option map_tile_attribution." }),
    ]);
  }
  const reason = config.refused ? TILE_REFUSALS[config.refused] : null;
  return h("div", { class: "notice" }, [
    config.refused
      ? h("strong", { text: "The configured tile server is not used: " + (reason || "it was not accepted") + ". " })
      : h("strong", { text: "Map tiles are off. " }),
    "Points are drawn on a latitude and longitude grid, and nothing is fetched from outside Home Assistant. " +
      "To show streets, set the app option map_tile_url to a tile server you run or trust.",
  ]);
}

function techName(radioType) {
  return TECH_NAMES[radioType] || label(radioType);
}

/** A dot in one of the map's colours. Set through the CSSOM, never a style attribute. */
export function swatch(colour, cls) {
  const dot = h("span", { class: "swatch" + (cls ? " " + cls : "") });
  if (colour) dot.style.backgroundColor = colour;
  return dot;
}

/** What the colours mean; `inked` gives a colour as the canvas shows it. */
export function legend(mode, inked) {
  if (mode === "heatmap") {
    return h("p", { class: "muted", text: "Darker red: more observations, compared with the busiest place in view." });
  }
  const items = Object.keys(RADIO_COLOURS).map((key) => [swatch(inked(colourFor(key))), techName(key)]);
  items.push([swatch(inked(colourFor(""))), "Other"], [swatch("", "cluster"), "A count, in the colour of the most common"]);
  return h("ul", { class: "legend", attrs: { "aria-label": "Legend" } }, items.map((item) => h("li", {}, item)));
}

/**
 * Draws a list that folds away again only when what is in it has changed, open
 * or closed as it was left. `atFirst()` says how it begins.
 */
function foldingList(slot, atFirst) {
  let open = null;
  let drawn = "";
  return (key, summary, content) => {
    if (key === drawn) return;
    drawn = key;
    if (open === null) open = atFirst();
    render(slot, key ? collapsible(summary, content(), open, (now) => (open = now)) : []);
  };
}

/** A place for one message, spoken by a screen reader when it changes and not each time it is set. */
function announcer() {
  const slot = h("div", { class: "map-problem", attrs: { role: "status" } });
  let said = "";
  function say(text, content = text) {
    if (text === said) return;
    said = text;
    render(slot, text ? h("div", { class: "notice" }, content) : []);
  }
  return { slot, say };
}

function formatDistance(metres) {
  if (metres < 1000) return Math.round(metres) + " m";
  const km = metres / 1000;
  return (km < 100 ? km.toFixed(1) : formatNumber(Math.round(km))) + " km";
}

function technologies(counts) {
  return Object.entries(counts)
    .sort((a, b) => b[1] - a[1])
    .map(([key, count]) => techName(key) + " " + formatNumber(count))
    .join(", ");
}

/**
 * Keeps one layer of the map up to date.
 *
 * Asks for the area in view and a margin, one request at a time: a request is
 * not sent while another is on its way, and once that one is back only the
 * newest view counts. Nothing is asked for while what is held still covers
 * the view. `take(answer)` gets each result of `api`; `asking()` is called as
 * a request is sent.
 */
export function layer(map, path, parameters, take, asking = () => {}) {
  let held = null;
  let busy = false;
  let again = false;
  let edition = 0;
  const covers = () => stillCovers(held, map.area(), Math.round(map.zoom));

  async function update() {
    if (!map.canvas.isConnected || map.pinch) return;
    if (covers()) return;
    const zoom = Math.round(map.zoom);
    if (busy) {
      again = true;
      return;
    }
    busy = true;
    again = false;
    asking();
    const asked = edition;
    const area = map.area(MARGIN);
    const query = new URLSearchParams(parameters(zoom));
    for (const [name, value] of Object.entries(areaParams(area))) query.set(name, value);
    const r = await api("GET", path + "?" + query.toString());
    busy = false;
    if (!map.canvas.isConnected) return;
    const outdated = asked !== edition;
    held = r.ok && !outdated ? { area, zoom, complete: Boolean(r.data.items) && !r.data.truncated && !r.data.more } : null;
    take(r);
    if (again || outdated) update();
  }

  return {
    update,
    /** Whether what is held is everything there is to know about the view. */
    covers,
    /** Ask again although the view is the same: the records have changed. */
    refresh() {
      edition++;
      held = null;
      update();
    },
  };
}

export async function mapView(main, params) {
  const filters = pick(params, MAP_FILTERS);
  // Read once, and for the page it was meant for: the operator may have gone
  // elsewhere before that one had loaded.
  const toUpload = chosenUploadFor === filters.toString();
  chosenUploadFor = null;
  const header = viewHeader("Map", "Where you were when each observation was received.");
  render(main, [...header, problemCard("Loading…")]);
  const readSummary = () => api("GET", "api/data/map/summary?" + filters.toString());
  const [config, first, facets, sessions, saved] = await Promise.all([
    api("GET", "api/data/map/config"),
    readSummary(),
    loadFacets(),
    api("GET", "api/data/sessions?limit=200"),
    savedSearches("data/map", filters),
  ]);
  if (!config.ok || !first.ok) {
    render(main, [...header, problemCard(config.ok ? first.error : config.error)]);
    return;
  }
  // The operator went on to another page while this one was loading.
  if (!main.isConnected) return;
  let summary = first.data;

  // -- controls --------------------------------------------------------------

  const upload = filters.get("upload_id") || "";
  const choices = (sessions.ok ? sessions.data.items : [])
    .filter((s) => (s.mapped_observations || 0) > 0)
    .map((s) => [s.upload_id, formatTime(s.received_at) + " · " + formatNumber(s.mapped_observations) + " on the map"]);
  // An upload older than the list, or with nothing to show, is still the one chosen.
  if (upload && !choices.some(([id]) => id === upload)) choices.unshift([upload, "The chosen upload"]);
  const uploadChoice = select([["", "All uploads"], ...choices], upload);
  uploadChoice.addEventListener("change", () => {
    chosenUploadFor = onlyUpload(uploadChoice.value);
  });
  function onlyUpload(id) {
    const next = new URLSearchParams(filters);
    if (id) next.set("upload_id", id);
    else next.delete("upload_id");
    go("data/map", next);
    return pick(next, MAP_FILTERS).toString();
  }
  const modeChoice = select([["markers", "Markers"], ["heatmap", "Heatmap"]], left.mode);
  const drivesOn = h("input", { attrs: { type: "checkbox", id: "f-drives" } });
  drivesOn.checked = left.drives;

  const canvas = h("canvas", {
    class: "map-canvas",
    attrs: { tabindex: "0", role: "application", "aria-roledescription": "map", "aria-label": "Map of observations", "aria-describedby": "map-help" },
  });
  const status = h("p", { id: "map-status", class: "map-status", attrs: { role: "status", "aria-live": "polite" } });
  const problem = announcer();
  const tileProblem = announcer();
  const driveProblem = announcer();
  const legendSlot = h("div");
  const detail = h("div");
  const chosenList = h("div");
  const inView = h("div");
  const drivesList = h("div");
  const control = (text, name, act) => {
    const el = button(text, act, "secondary map-zoom");
    el.setAttribute("aria-label", name);
    return el;
  };
  const fitAll = () => (summary.bounds ? map.fit(summary.bounds) : map.show({ lat: 20, lon: 0 }, MIN_ZOOM));
  const credit = config.data.tiles && config.data.tiles.attribution;

  const layout = h("div", { class: "map-layout" }, [
    h("section", { class: "card", attrs: { "aria-label": "Map" } }, [
      h("div", { class: "filters" }, [
        field("Upload", uploadChoice),
        field("Show as", modeChoice),
        h("div", { class: "field checkbox" }, [drivesOn, h("label", { attrs: { for: "f-drives" }, text: "Draw the drives" })]),
      ]),
      h("div", { class: "map-frame" }, [
        canvas,
        h("div", { class: "map-controls" }, [
          control("+", "Zoom in", () => map.zoomBy(1)),
          control("−", "Zoom out", () => map.zoomBy(-1)),
          button("Fit", fitAll, "secondary"),
        ]),
        credit ? h("p", { class: "map-credit", text: credit }) : null,
      ]),
      status,
      // Below the map: one that comes or goes must not move it under a finger.
      problem.slot,
      driveProblem.slot,
      tileProblem.slot,
      legendSlot,
      h("p", {
        id: "map-help",
        class: "muted",
        text:
          "Drag to move; pinch, double-tap or use the wheel to zoom. With the keyboard: arrow keys, + and −, and 0 to fit. " +
          "Choose a place with observations to zoom into it or, up close, to list and review what is there.",
      }),
    ]),
    h("div", {}, [
      detail,
      chosenList,
      drivesList,
      h("div", { class: "row" }, [
        h("a", { class: "btn secondary", text: "List these observations", href: route("data/observations", withPosition(filters)) }),
        exportLink(withPosition(filters)),
      ]),
      // Last: it is as long as there are places in view.
      inView,
    ]),
  ]);

  render(main, [
    ...header,
    // Folded away so the map comes first, on a small screen too; the summary
    // says which filters apply.
    collapsible("Filters: " + filterSummary(Object.fromEntries(filters)), observationForm(filters, facets, "data/map", false), false),
    layout,
    h("section", { class: "card", attrs: { "aria-labelledby": "map-about" } }, [
      h("h2", { id: "map-about", class: "card-title", text: "About this map" }),
      h("p", {
        class: "muted",
        text:
          "A position is where the receiver was, not where the device is: a signal carries tens of metres, and often much further." +
          (facets.retention_days ? " Uploads are kept for " + formatNumber(facets.retention_days) + " days, then deleted here too." : ""),
      }),
      h("p", {
        class: "muted",
        text:
          "Networks whose name asks not to be mapped (ending in _nomap, or with _optout in it) are never on the map. Neither are observations " +
          "marked “Leave off the map”, nor positions of 0, 0, which a receiver without a fix reports. The list of these observations has them all.",
      }),
      tileNotice(config.data),
    ]),
    collapsible("Saved searches", saved, false),
  ]);

  // -- choosing what is on the map -------------------------------------------

  /** Open one observation next to the map, ready to review. */
  function openOne(item) {
    map.setChosen({ lat: item.latitude, lon: item.longitude });
    // An element for each opening: a late answer for an earlier choice is
    // drawn where nobody sees it.
    const slot = h("div");
    render(detail, slot);
    observationPanel(slot, item.id, recordsChanged, () => {
      map.setChosen(null);
      canvas.focus();
    });
  }

  let group = [];
  let groupOpener = null;

  function drawGroup() {
    const more = group.length - LISTED_OBSERVATIONS;
    const card = h("section", { class: "card", attrs: { "aria-label": "Chosen observations", tabindex: "-1" } }, [
      h("div", { class: "row spread" }, [
        h("h2", { class: "card-title", text: formatNumber(group.length) + (group.length === 1 ? " observation here" : " observations here") }),
        button("Close", () => {
          closeGroup();
          canvas.focus();
          if (groupOpener.isConnected) groupOpener.focus();
        }, "secondary"),
      ]),
      table(
        ["Observed", "Technology", "Detection", "Name / SSID", "Address", "Signal", ""],
        group.slice(0, LISTED_OBSERVATIONS).map((item) => [
          formatTime(item.timestamp),
          pill(techName(item.radio_type)),
          pill(label(item.detection_category)),
          item.ssid || "(unnamed)",
          h("span", { class: "mono", text: item.mac || "—" }),
          rssiText(item.rssi),
          button("Inspect", () => openOne(item), "secondary"),
        ]),
        "Observations at the chosen point",
        { lead: 3 },
      ),
      more > 0
        ? h("p", {
            class: "muted",
            text:
              "And " + formatNumber(more) + " more. " +
              (map.zoom < MAX_ZOOM ? "Zoom in to separate them." : "Use the filters, or open them as a list, to see those."),
          })
        : null,
    ]);
    render(chosenList, card);
    return card;
  }

  function closeGroup() {
    group = [];
    render(chosenList, []);
  }

  function choose(marker) {
    if (marker.items.length === 1) {
      closeGroup();
      openOne(marker.items[0]);
      return;
    }
    map.setChosen(null);
    render(detail, []);
    group = marker.items;
    groupOpener = document.activeElement || canvas;
    const card = drawGroup();
    card.focus({ preventScroll: true });
    reveal(card);
  }

  // -- the same in words -----------------------------------------------------

  let answer = null;
  let moreDrives = false;
  let describeTimer = 0;
  let slowTimer = 0;
  // Beside the map there is room for the lists, and they do not move it.
  const beside = () => getComputedStyle(layout).display === "grid";
  const drawInView = foldingList(inView, beside);
  const drawDrivesInView = foldingList(drivesList, beside);

  function say(text, drives = "") {
    // Written again, the same words may be read out again.
    if (status.textContent === text + drives + ".") return;
    status.textContent = text + drives + ".";
    canvas.setAttribute("aria-label", "Map of observations. " + text + ".");
  }

  /** What is in view, once the answer for it is here. Until then what was said stays, but not for long. */
  function describe(markers, drives) {
    clearTimeout(slowTimer);
    if (!points.covers()) {
      // Nothing is on its way after a failure, which has said so itself.
      if (answer !== "failed") slowTimer = setTimeout(() => say("Loading the observations in view"), status.textContent ? SLOW_MS : 0);
      return;
    }
    // A marker at the edge stands for observations on both sides of it.
    const area = map.area();
    const onCanvas = ({ latitude: lat, longitude: lon }) => contains(area, { south: lat, west: lon, north: lat, east: lon });
    const total = answer.items
      ? answer.items.filter(onCanvas).length
      : answer.cells.filter(onCanvas).reduce((sum, cell) => sum + cell.count, 0);
    const all = formatNumber(summary.total) + " observations";
    let text = formatNumber(total) + " of " + all + " in view";
    if (!summary.total) text = "Nothing on the map";
    else if (answer.truncated && !total) text = "None of the newest " + formatNumber(answer.items.length) + " observations around here is in view";
    else if (answer.truncated) text = "The newest " + formatNumber(answer.items.length) + " of " + formatNumber(answer.in_view) + " observations here are drawn, of " + all + " on the map";
    else if (total === summary.total) text = "All " + all + " in view";
    // A count belongs to an area that may lie partly outside the view.
    else if (answer.cells) text = "About " + text;
    // The drives held may still be those of the view before.
    const known = lines.covers();
    say(text, known ? driveText(drives) : "");
    listMarkers(markers);
    if (known || !drives.length) listDrives(drives);
  }

  function driveText(drives) {
    if (!drives.length) return moreDrives ? " · zoom in to see older drives" : "";
    const distance = drives.reduce((sum, drive) => sum + drive.distance_m, 0);
    const count = formatNumber(drives.length) + (drives.length === 1 ? " drive" : " drives");
    return " · " + (moreDrives ? "the newest " : "") + count + ", " + formatDistance(distance);
  }

  function listMarkers(markers) {
    const largest = [...markers].sort((a, b) => b.count - a.count).slice(0, LISTED_GROUPS);
    // A redraw that changes nothing here must not take the focus from the list.
    const key = largest.length ? JSON.stringify([markers.length, largest.map((m) => [m.count, m.radioTypes, m.items ? m.items[0].id : m.place])]) : "";
    drawInView(key, "In view, as a list", () => h("div", {}, [
      table(
        ["Place", "Technologies", "For example", ""],
        largest.map((marker) => [
          formatNumber(marker.count) + (marker.count === 1 ? " observation" : " observations"),
          technologies(marker.radioTypes),
          marker.items ? marker.items[0].ssid || marker.items[0].mac || "(unnamed)" : "—",
          marker.items
            ? button(marker.items.length > 1 ? "List" : "Inspect", () => choose(marker), "secondary")
            : button("Zoom in", () => {
                // The list is about to be replaced: carry on from the map.
                canvas.focus();
                map.choose(marker);
              }, "secondary"),
        ]),
        "The largest numbers in view",
      ),
      markers.length > largest.length
        ? h("p", { class: "muted", text: "The " + largest.length + " largest of " + formatNumber(markers.length) + " places in view. Zoom in for the others." })
        : null,
    ]));
  }

  // -- drives ----------------------------------------------------------------

  let colours = new Map();

  function takeDrives(items, more) {
    colours = assignColours(items.map((drive) => drive.upload_id), colours);
    moreDrives = more;
    map.setDrives(
      items.map((drive) => {
        const index = colours.get(drive.upload_id);
        return { ...drive, colour: DRIVE_COLOURS[index], letter: String.fromCharCode(65 + index) };
      }),
    );
  }

  function listDrives(drives) {
    const key = drives.length ? JSON.stringify([moreDrives, drives.map((drive) => [drive.upload_id, drive.letter])]) : "";
    drawDrivesInView(key, "Drives in view (" + (moreDrives ? "the newest " : "") + drives.length + ")", () => h("div", {}, [
      table(
        ["Line", "Received", "Distance", ""],
        drives.map((drive) => [
          h("span", { class: "drive-line" }, [swatch(inked(drive.colour), "line"), drive.letter]),
          formatTime(drive.received_at),
          formatDistance(drive.distance_m),
          h("div", { class: "row" }, [
            button("Show whole", () => {
              // The map may be out of sight.
              canvas.focus();
              map.fit(boundsOf(drive.segments));
            }, "secondary"),
            upload ? button("All uploads", () => onlyUpload(""), "secondary") : button("Only this", () => onlyUpload(drive.upload_id), "secondary"),
          ]),
        ]),
        "Drives in view",
      ),
      h("p", {
        class: "muted",
        text:
          "One upload is one line. It is drawn whole, whatever the other filters are, and stops where nothing was recorded for half an hour or the position jumped. " +
          "An upload recorded in one place is no drive." +
          (moreDrives ? " Zoom in, or choose dates, for older drives." : ""),
      }),
    ]));
  }

  // -- asking ----------------------------------------------------------------

  /** A button to ask again. It goes away with the message, so the focus moves to the map. */
  function retry(ask_) {
    return button("Try again", () => {
      canvas.focus({ preventScroll: true });
      ask_.refresh();
    }, "secondary");
  }

  function takeAnswer(r) {
    if (!r.ok) {
      answer = "failed";
      clearTimeout(slowTimer);
      say("The observations here could not be loaded");
      problem.say(r.error, [r.error + " ", retry(points)]);
      return;
    }
    answer = r.data;
    map.setAnswer(answer);
    if (answer.in_view > summary.total) recount();
    explain();
  }

  /** Why there is less on the map than one might expect. */
  function explain() {
    if (answer.truncated) {
      problem.say("There are more observations in this spot than the map can draw. Use the filters to see the others.");
    } else if (!summary.total) {
      problem.say(
        filters.toString()
          ? "Nothing that matches these filters can be shown on the map."
          : "Nothing to show yet. The map fills with the uploads of wardrive nodes that record where they were.",
      );
    } else {
      problem.say("");
    }
  }

  function takeLines(r) {
    if (!drivesOn.checked) return;
    if (r.ok) takeDrives(r.data.items, r.data.more);
    else takeDrives([], false);
    // The dots are complete without the lines, but a missing line must not
    // look like a road that was never driven.
    const text = r.ok ? "" : "The drives could not be loaded. " + r.error;
    driveProblem.say(text, [text + " ", retry(lines)]);
  }

  let settle = 0;
  const map = new MapCanvas(canvas, {
    tiles: config.data.tiles,
    onSelect: choose,
    onFit: fitAll,
    onMove: () => {
      left = { ...left, filters: filters.toString(), center: map.center, zoom: Math.round(map.zoom) };
      clearTimeout(settle);
      settle = setTimeout(ask, SETTLE_MS);
    },
    onDraw: (markers, drives) => {
      clearTimeout(describeTimer);
      describeTimer = setTimeout(() => describe(markers, drives), SETTLE_MS);
    },
    onTiles: (ok) => {
      tileProblem.say(ok ? "" : "No map tile could be loaded. ", [
        h("strong", { text: "No map tile could be loaded. " }),
        "The tile server at ",
        h("span", { class: "mono", text: config.data.tiles.origin }),
        " did not answer this browser, refused it, or has no tiles for this area and zoom. The map goes on with the plain grid.",
      ]);
    },
  });
  const inked = (hex) => map.colour(hex);
  render(legendSlot, legend(left.mode, inked));
  const shared = Object.fromEntries(filters);
  // A failure is over once it is asked again: the next one is said again.
  const points = layer(map, "api/data/map/view", (zoom) => ({ ...shared, zoom: String(zoom) }), takeAnswer, () => {
    if (answer !== "failed") return;
    answer = null;
    problem.say("");
    say("Loading the observations in view");
  });
  const lines = layer(map, "api/data/map/tracks", () => shared, takeLines, () => driveProblem.say(""));
  function ask() {
    points.update();
    if (drivesOn.checked) lines.update();
  }

  /** Read again how much there is, and say so. */
  async function recount() {
    const r = await readSummary();
    if (!r.ok) return;
    summary = r.data;
    if (answer && answer !== "failed") explain();
    map.schedule();
  }

  /** A review was saved: it may have taken the observation off the map. */
  function recordsChanged({ id, leftOff }) {
    points.refresh();
    if (drivesOn.checked) lines.refresh();
    recount();
    if (!leftOff || !group.some((item) => item.id === id)) return;
    group = group.filter((item) => item.id !== id);
    if (group.length) drawGroup();
    else closeGroup();
  }

  modeChoice.addEventListener("change", () => {
    left.mode = modeChoice.value;
    render(legendSlot, legend(left.mode, inked));
    map.setMode(left.mode);
  });
  drivesOn.addEventListener("change", () => {
    left.drives = drivesOn.checked;
    driveProblem.say("");
    if (drivesOn.checked) lines.refresh();
    else takeDrives([], false);
  });

  map.setMode(left.mode);
  // Back to where the map was left; other filters show all they match.
  if (left.center && left.filters === filters.toString()) map.show(left.center, left.zoom);
  else fitAll();
  if (toUpload) uploadChoice.focus();
}
