// Unified admin UI — the map itself: one <canvas>, its maths and its gestures.
//
// A small Web Mercator map with no third-party library, no HTML-string sinks
// and nothing positioned with inline styles. It draws what mapview.js gives
// it: single observations (grouped where they overlap on screen), counts by
// area, a heatmap of either, and drives as lines. It fetches nothing but
// tiles.
//
// Tiles are fetched only when the operator configured a tile server (the
// server passes its template, and the page's Content-Security-Policy admits
// that origin alone). Without one everything sits on a plain latitude /
// longitude grid and the browser fetches nothing: a tile request would tell
// the tile server where the operator has been. Tile URLs are built by putting
// whole numbers in place of {z}, {x} and {y}, and "@2x" or nothing in place of
// {r}; nothing else from anywhere is put in them.
//
// The canvas has exactly as many pixels as the screen gives it, at any ratio,
// and lines and tiles have their edges between two of them (ADR-0033). Sizes
// are for text of 12px and grow with the text of the page.

"use strict";

const TILE = 256;
export const MIN_ZOOM = 1;
export const MAX_ZOOM = 19;
const MAX_LAT = 85.05112878;
// At most this many tiles are requested for one view, and kept in memory.
const MAX_TILES_PER_VIEW = 64;
const TILE_CACHE = 256;
// A tile that failed is asked for again after this long, if it is still in view.
const TILE_RETRY_MS = 30000;
// The size of text that every other size below, and in the drawing, goes with.
const TEXT = 12;
// Observations closer than this many pixels are one group.
const GROUP_CELL = 28;
const HEAT_CELL = 10;
// How far apart the receiver's counts lie (CELL_PIXELS in map_layers.py).
const COUNT_CELL = 40;
// A drive that measures less than this on the screen gets no letter.
const LETTER_FROM_PX = 48;
// A pointer that moves less than this has tapped, not dragged.
const TAP_SLOP = 6;
const DOUBLE_TAP_MS = 320;
const DOUBLE_TAP_PX = 32;
// The page is being enlarged until nothing changed for this long.
const ZOOM_SETTLE_MS = 150;

// Marker colours by radio type. Chosen to stay distinguishable on the light
// grid and on typical map tiles; the legend repeats them in words.
export const RADIO_COLOURS = {
  WIFI: "#b45309",
  BLE: "#2563eb",
  BLUETOOTH: "#0e7490",
  CELLULAR: "#7c3aed",
};
const OTHER_COLOUR = "#4b5563";

export function colourFor(radioType) {
  return RADIO_COLOURS[radioType] || OTHER_COLOUR;
}

// Drives. A white edge under each line keeps it readable on tiles. As many
// colours as drives are asked for at once; a letter on the line and in the list
// below the map says the same without colour.
export const DRIVE_COLOURS = [
  "#be123c", "#15803d", "#1d4ed8", "#a21caf", "#c2410c", "#0f766e", "#6d28d9", "#4d7c0f", "#1f2937", "#a16207",
];

/**
 * A colour (its place in DRIVE_COLOURS) for each drive, none used twice while
 * there are enough. `before` maps drives to the colours they had: a drive keeps
 * its colour while others come into view and leave it.
 */
export function assignColours(ids, before) {
  const free = new Set(DRIVE_COLOURS.keys());
  const now = new Map();
  for (const id of ids) if (free.delete(before.get(id))) now.set(id, before.get(id));
  for (const id of ids) {
    if (now.has(id)) continue;
    const [next = now.size % DRIVE_COLOURS.length] = free;
    free.delete(next);
    now.set(id, next);
  }
  return now;
}

// ---------------------------------------------------------------------------
// Maths. Pure, and tested on their own (bridge/tests/test_map_page.py).
// ---------------------------------------------------------------------------

/** World pixel position of a latitude / longitude at zoom z. */
export function project(lat, lon, z) {
  const size = TILE * 2 ** z;
  const clamped = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat));
  const sin = Math.sin((clamped * Math.PI) / 180);
  return {
    x: ((lon + 180) / 360) * size,
    y: (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * size,
  };
}

/** Latitude / longitude of a world pixel position at zoom z. */
export function unproject(x, y, z) {
  const size = TILE * 2 ** z;
  const n = Math.PI - (2 * Math.PI * y) / size;
  return { lat: (180 / Math.PI) * Math.atan(Math.sinh(n)), lon: (x / size) * 360 - 180 };
}

/** A longitude in [-180, 180). */
export function normalLon(lon) {
  return ((((lon + 180) % 360) + 360) % 360) - 180;
}

/**
 * A tile URL: whole numbers in place of the three placeholders and, where the
 * template has {r}, "@2x" for a screen that shows more than one pixel for each
 * of the page's. Nothing else.
 */
export function tileUrl(template, z, x, y, dense = false) {
  return template
    .replace("{z}", String(z))
    .replace("{x}", String(x))
    .replace("{y}", String(y))
    .replace("{r}", dense ? "@2x" : "");
}

/**
 * Where to draw a line so that both its edges lie between two pixels of the
 * screen: `scale` is how many of them there are to one of the page's, `pixels`
 * how many the line is wide. Anywhere else it is a wider, paler line.
 */
export function crisp(value, scale, pixels = 0) {
  return (Math.round(value * scale - pixels / 2) + pixels / 2) / scale;
}

// More than this and an iPhone before iOS 18 draws nothing at all.
const MAX_PIXELS = 4096 * 4096;

/**
 * How many pixels a canvas of this size on the page needs to have one for each
 * of the screen's. `measured` is what the browser said it covers, if it did:
 * only the browser knows how it rounds. It counts while it agrees with the
 * size and ratio of now, and not from before the window went elsewhere.
 */
export function canvasPixels(width, height, ratio, measured) {
  const near = (exact, about) => Math.abs(exact - about) < 1.5;
  if (measured && near(measured.width, width * ratio) && near(measured.height, height * ratio)) return measured;
  const most = Math.min(ratio, Math.sqrt(MAX_PIXELS / (width * height)));
  const whole = most < ratio ? Math.floor : Math.round;
  return { width: Math.max(1, whole(width * most)), height: Math.max(1, whole(height * most)) };
}

/**
 * The same amounts of red, green and blue on the scale of a screen that shows
 * more colours than sRGB: the same hue, richer.
 */
export function richer(hex) {
  const part = (from) => (parseInt(hex.slice(from, from + 2), 16) / 255).toFixed(3);
  return "color(display-p3 " + part(1) + " " + part(3) + " " + part(5) + ")";
}

/**
 * The rectangle a view shows, grown by `margin` times its size on each side.
 * `west` is greater than `east` where it crosses the 180th meridian.
 */
export function viewArea(center, zoom, width, height, margin = 0) {
  const c = project(center.lat, center.lon, zoom);
  const halfWidth = width * (0.5 + margin);
  const halfHeight = height * (0.5 + margin);
  const top = unproject(0, c.y - halfHeight, zoom).lat;
  const bottom = unproject(0, c.y + halfHeight, zoom).lat;
  const size = TILE * 2 ** zoom;
  // Beyond the last parallel a Web Mercator map draws, take everything.
  const area = { south: bottom <= -MAX_LAT ? -90 : bottom, north: top >= MAX_LAT ? 90 : top };
  if (halfWidth * 2 >= size) return { ...area, west: -180, east: 180 };
  return {
    ...area,
    west: normalLon(((c.x - halfWidth) / size) * 360 - 180),
    east: normalLon(((c.x + halfWidth) / size) * 360 - 180),
  };
}

function lonWidth(area) {
  return area.east - area.west === 360 ? 360 : (((area.east - area.west) % 360) + 360) % 360;
}

/** Whether every part of `inner` lies in `outer`. */
export function contains(outer, inner) {
  // A few centimetres: rounding must not ask for the same area again.
  const slack = 1e-6;
  if (inner.south < outer.south - slack || inner.north > outer.north + slack) return false;
  const width = lonWidth(outer);
  if (width === 360) return true;
  if (lonWidth(inner) > width + slack) return false;
  const offset = (((inner.west - outer.west) % 360) + 360) % 360;
  // An inner edge a hair to the west of the outer one wraps round to about 360.
  const start = offset > 360 - slack ? 0 : offset;
  return start + lonWidth(inner) <= width + 2 * slack;
}

/** The area as a request carries it: rounded outwards, six decimals. */
export function areaParams(area) {
  const down = (value, limit) => Math.max(-limit, Math.floor(value * 1e6) / 1e6).toFixed(6);
  const up = (value, limit) => Math.min(limit, Math.ceil(value * 1e6) / 1e6).toFixed(6);
  return {
    south: down(area.south, 90),
    west: down(area.west, 180),
    north: up(area.north, 90),
    east: up(area.east, 180),
  };
}

/**
 * Whether an answer still holds everything for a new view.
 *
 * Single observations that were all given stay right for any view inside
 * their area, so zooming in asks for nothing. Counts belong to one zoom, and
 * so does an answer that holds only the newest observations.
 */
export function stillCovers(answer, area, zoom) {
  if (!answer || !contains(answer.area, area)) return false;
  return answer.complete || answer.zoom === zoom;
}

/**
 * How far out a map of this width goes: one step less where the world would be
 * there twice. On a very wide map it is narrower than the map even so, and has
 * no tiles on either side of it.
 */
export function lowestZoom(width) {
  return width > TILE * 2 ** MIN_ZOOM ? MIN_ZOOM + 1 : MIN_ZOOM;
}

/** Centre and closest whole zoom that show a rectangle with a border. */
export function fitArea(bounds, width, height, border = 30) {
  const wide = bounds.west > bounds.east ? 360 : 0;
  const lowest = lowestZoom(width);
  const corners = (z) => [project(bounds.north, bounds.west, z), project(bounds.south, bounds.east + wide, z)];
  let zoom = MAX_ZOOM - 2;
  for (; zoom > lowest; zoom--) {
    const [a, b] = corners(zoom);
    if (b.x - a.x <= Math.max(1, width - 2 * border) && b.y - a.y <= Math.max(1, height - 2 * border)) break;
  }
  const [a, b] = corners(zoom);
  const middle = unproject((a.x + b.x) / 2, (a.y + b.y) / 2, zoom);
  return { zoom, center: { lat: middle.lat, lon: normalLon(middle.lon) } };
}

/** The rectangle around the lines of one drive, also across the 180th meridian. */
export function boundsOf(segments) {
  const vertices = segments.flat();
  const start = vertices[0][1];
  // Counted from the first vertex, a drive never jumps from 180 to -180.
  const along = vertices.map(([, lon]) => normalLon(lon - start));
  const lats = vertices.map(([lat]) => lat);
  return {
    south: Math.min(...lats),
    west: normalLon(start + Math.min(...along)),
    north: Math.max(...lats),
    east: normalLon(start + Math.max(...along)),
  };
}

/** Whether two boxes, each given by its centre and half its size, have a part in common. */
export function overlap(a, b) {
  return Math.abs(a.x - b.x) < a.halfWidth + b.halfWidth && Math.abs(a.y - b.y) < a.halfHeight + b.halfHeight;
}

/** Whether the line from `a` to `b` touches the rectangle from (0, 0) to (width, height). */
export function crosses(a, b, width, height) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  let from = 0;
  let to = 1;
  for (const [step, room] of [[-dx, a.x], [dx, width - a.x], [-dy, a.y], [dy, height - a.y]]) {
    if (step === 0 && room < 0) return false;
    if (step < 0) from = Math.max(from, room / step);
    if (step > 0) to = Math.min(to, room / step);
  }
  return from <= to;
}

/**
 * Wheel events as whole zoom steps. A mouse sends one large event for each
 * notch, a trackpad dozens of small ones for one swipe. A notch is one step;
 * small events add up to one. Never two steps within an eighth of a second.
 *
 * Browsers report a pinch on a trackpad as wheel events with Ctrl held, small
 * ones: 69 pixels in all for fingers twice as far apart.
 */
export class WheelSteps {
  constructor() {
    this.sum = 0;
    this.seen = -Infinity;
    this.stepped = -Infinity;
  }

  /** The step (-1, 0 or 1) for one event at time `now` in milliseconds. */
  take(deltaY, deltaMode, now, pinch = false) {
    const pixels = deltaY * (deltaMode === 1 ? 33 : deltaMode === 2 ? 400 : 1);
    if (now - this.seen > 250 || Math.sign(pixels) !== Math.sign(this.sum)) this.sum = 0;
    this.seen = now;
    this.sum += pixels;
    if (now - this.stepped < 125) return 0;
    if (Math.abs(pinch ? this.sum : pixels) < 50 && Math.abs(this.sum) < 120) return 0;
    const step = this.sum < 0 ? 1 : -1;
    this.sum = 0;
    this.stepped = now;
    return step;
  }
}

/** The largest "round" value (1, 2 or 5 times a power of ten) not above `limit`. */
function roundDown(limit) {
  const power = 10 ** Math.floor(Math.log10(limit));
  for (const step of [5, 2, 1]) if (step * power <= limit) return step * power;
  return power;
}

/** Zoom-dependent spacing of grid lines, in degrees. */
function gridStep(z) {
  const degreesPer100px = (360 / (TILE * 2 ** z)) * 100;
  return Math.min(30, roundDown(degreesPer100px * 1.5));
}

function formatDegrees(value, step) {
  const digits = Math.max(0, Math.min(6, Math.ceil(-Math.log10(step))));
  return value.toFixed(digits) + "°";
}

/** A count that fits in a marker: 950, 1.2k, 34k, 5.6M. */
export function shortCount(n) {
  if (n < 1000) return String(n);
  const [value, unit] = n < 999500 ? [n / 1000, "k"] : [n / 1e6, "M"];
  return (value < 9.95 ? value.toFixed(1).replace(/\.0$/, "") : String(Math.round(value))) + unit;
}

/** The most common key of a {name: count} object. */
export function commonest(counts) {
  let best = "";
  let most = -1;
  for (const [name, count] of Object.entries(counts)) {
    if (count > most) {
      best = name;
      most = count;
    }
  }
  return best;
}

/**
 * Counts by area as fewer, larger ones: one for each square of `size` pixels of
 * the world at this zoom. With large text the discs would otherwise lie on top
 * of each other, and hide each other's numbers.
 */
export function mergeCounts(cells, size, zoom) {
  const squares = new Map();
  for (const { latitude, longitude, count, radio_types: types } of cells) {
    const { x, y } = project(latitude, longitude, zoom);
    const key = Math.floor(x / size) + ":" + Math.floor(y / size);
    let square = squares.get(key);
    if (!square) squares.set(key, (square = { x: 0, y: 0, count: 0, radio_types: {} }));
    square.x += x * count;
    square.y += y * count;
    square.count += count;
    for (const [name, part] of Object.entries(types)) square.radio_types[name] = (square.radio_types[name] || 0) + part;
  }
  return [...squares.values()].map(({ x, y, count, radio_types }) => {
    const { lat, lon } = unproject(x / count, y / count, zoom);
    return { latitude: lat, longitude: lon, count, radio_types };
  });
}

/**
 * The marker a tap at `point` means: of those under it the one drawn on top
 * (single observations lie over counts, and a large count over a small one), or
 * else the nearest within `slack` pixels of its edge. Where they are not
 * `stacked`, as in a heatmap, it is the nearest of them all.
 */
export function markerAt(markers, point, slack, stacked = true) {
  let top = null;
  let near = null;
  let nearest = Infinity;
  const height = (marker) => (marker.count === 1 ? Infinity : marker.count);
  for (const marker of markers) {
    const d = Math.hypot(marker.x - point.x, marker.y - point.y);
    if (stacked && d <= marker.r) {
      if (!top || height(marker) >= height(top)) top = marker;
    } else if (d <= marker.r + slack && d < nearest) {
      near = marker;
      nearest = d;
    }
  }
  return top || near;
}

// ---------------------------------------------------------------------------
// The canvas
// ---------------------------------------------------------------------------

/**
 * One marker as drawn: a single observation, a group of them, or a count for
 * an area. `items` is null for a count: the observations were not fetched.
 */
function markerOf(x, y, items, radioTypes, count, unit) {
  return { x, y, items, radioTypes, count, r: unit * (count === 1 ? 6 : Math.min(20, 9 + Math.log2(count) * 1.2)) };
}

/**
 * How far the whole page is enlarged on top of devicePixelRatio, which leaves
 * out a pinch and the "Page zoom" of Home Assistant's phone apps. Only the
 * outermost page knows; this one is a frame in it, from the same address.
 */
function pageZoom() {
  try {
    return Math.max(1, window.top.visualViewport.scale) || 1;
  } catch {
    return 1;
  }
}

/** Whether this browser knows colours outside sRGB, and the screen it is on now shows them. */
function wideColours() {
  return CSS.supports("color", "color(display-p3 0 0 0)") && window.matchMedia("(color-gamut: p3)").matches;
}

/**
 * A canvas for the colours of a wide screen, on such a screen: anywhere else it
 * would be slower to draw, for nothing. A map that is moved to another screen
 * keeps the canvas it has until it is opened again.
 */
function drawingContext(canvas) {
  try {
    const wide = wideColours() && canvas.getContext("2d", { colorSpace: "display-p3" });
    if (wide) return wide;
  } catch {
    // A browser may know the wish and not be able to grant it.
  }
  return canvas.getContext("2d");
}

/** Whether what is drawn here now may be outside sRGB. */
function isWide(ctx) {
  const settings = ctx.getContextAttributes ? ctx.getContextAttributes() : {};
  return settings.colorSpace === "display-p3" && wideColours();
}

export class MapCanvas {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {{tiles: ({url: string}|null), onSelect: function, onMove: function,
   *          onDraw: function, onTiles: function, onFit: function}} options
   *   onSelect(marker): a marker was chosen. onMove(): the centre or zoom
   *   changed. onDraw(markers, drives): what is on the canvas now. onTiles(ok):
   *   whether any tile of the view arrived, once all of them have been answered.
   *   onFit(): the key 0 asks for everything to be shown.
   */
  constructor(canvas, options) {
    this.canvas = canvas;
    this.ctx = drawingContext(canvas);
    // The canvas on the screen, in the screen's own pixels, where the browser says.
    this.exact = null;
    this.tiles = options.tiles || null;
    this.onSelect = options.onSelect || (() => {});
    this.onMove = options.onMove || (() => {});
    this.onDraw = options.onDraw || (() => {});
    this.onTiles = options.onTiles || (() => {});
    this.onFit = options.onFit || (() => {});
    this.observations = [];
    this.cells = [];
    this.drives = [];
    this.chosen = null;
    this.senders = [];
    this.mode = "markers";
    this.zoom = MIN_ZOOM;
    this.center = { lat: 20, lon: 0 };
    this.markers = [];
    this.cache = new Map();
    this.frame = 0;
    this.pointers = new Map();
    this.drag = null;
    this.pinch = null;
    this.lastTap = null;
    this.choice = 0;
    this.retry = 0;
    this.wheel = new WheelSteps();
    this.unit = 1;
    this.family = "sans-serif";
    this.wide = isWide(this.ctx);
    this.bind();
  }

  bind() {
    const canvas = this.canvas;
    canvas.addEventListener("pointerdown", (event) => {
      if (event.pointerType === "mouse" && event.button !== 0) return;
      clearTimeout(this.choice);
      canvas.setPointerCapture(event.pointerId);
      this.pointers.set(event.pointerId, this.at(event));
      // A second finger turns a drag into a pinch; a third changes nothing.
      if (this.pointers.size === 1) this.beginDrag(false);
      else if (this.pointers.size === 2) this.beginPinch();
    });
    canvas.addEventListener("pointermove", (event) => {
      if (!this.pointers.has(event.pointerId)) return;
      this.pointers.set(event.pointerId, this.at(event));
      if (this.pinch) this.movePinch();
      else if (this.drag) this.moveDrag();
    });
    const end = (event) => {
      if (!this.pointers.delete(event.pointerId)) return;
      if (this.pinch) {
        if (this.pointers.size < 2) this.endPinch();
        // Of three fingers one was lifted: go on from where the other two are.
        else this.pinch = this.fingers();
        // The finger that stays goes on moving the map, and is no tap.
        if (this.pointers.size === 1) this.beginDrag(true);
        return;
      }
      const tapped = this.drag && !this.drag.moved && event.type === "pointerup";
      this.drag = null;
      if (tapped) this.tap(this.at(event), event.timeStamp);
    };
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);
    canvas.addEventListener(
      "wheel",
      (event) => {
        event.preventDefault();
        const step = this.wheel.take(event.deltaY, event.deltaMode, event.timeStamp, event.ctrlKey);
        const { x, y } = this.at(event);
        if (step) this.zoomAt(step, x, y);
      },
      { passive: false },
    );
    canvas.addEventListener("keydown", (event) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      const step = 80;
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
      if (moves[event.key]) this.panBy(...moves[event.key]);
      else if (event.key === "+" || event.key === "=") this.zoomBy(1);
      else if (event.key === "-" || event.key === "_") this.zoomBy(-1);
      else if (event.key === "0") this.onFit();
      else return;
      event.preventDefault();
    });
    this.resizer = new ResizeObserver(() => {
      // The page was left. Nothing else tells, in a browser without the box below.
      if (!canvas.isConnected) return void this.destroy();
      // A phone turned on its side may now be too far out.
      if (this.zoom < lowestZoom(this.size().width)) this.show(this.center, this.zoom);
      this.schedule();
      this.onMove();
    });
    this.resizer.observe(canvas);
    this.watchPixels();
    this.watchRatio();
    this.watchZoom();
  }

  /** Where the browser says it, take from it how many of the screen's pixels the canvas covers. */
  watchPixels() {
    this.counter = new ResizeObserver(([entry]) => {
      const [box] = entry.devicePixelContentBoxSize;
      this.exact = { width: box.inlineSize, height: box.blockSize };
      this.schedule();
    });
    try {
      this.counter.observe(this.canvas, { box: "device-pixel-content-box" });
    } catch {
      // Safari does not say. Then it is worked out, and can be one pixel off.
    }
  }

  /** Draw again when the window goes to a screen of another density: the canvas keeps its size, not its pixels. */
  watchRatio() {
    this.density = window.matchMedia("(resolution: " + window.devicePixelRatio + "dppx)");
    this.onDensity = () => {
      this.watchRatio();
      this.schedule();
    };
    this.density.addEventListener("change", this.onDensity, { once: true });
  }

  /**
   * Draw again when the page is enlarged with two fingers. The outermost page
   * tells, and stays when this one goes, by itself or with its frame: it must
   * not hold on to a map nobody sees. A page the browser keeps for "Back" is
   * kept with everything in it, and comes back as it was.
   */
  watchZoom() {
    this.onZoom = () => {
      clearTimeout(this.zoomed);
      this.zoomed = setTimeout(() => this.schedule(), ZOOM_SETTLE_MS);
    };
    this.forgetZoom = (event) => {
      if (event && event.persisted) return;
      window.removeEventListener("pagehide", this.forgetZoom);
      clearTimeout(this.zoomed);
      try {
        window.top.visualViewport.removeEventListener("resize", this.onZoom);
      } catch {
        // There was nothing to listen to.
      }
    };
    try {
      window.top.visualViewport.addEventListener("resize", this.onZoom);
      window.addEventListener("pagehide", this.forgetZoom);
    } catch {
      // A page from elsewhere is outermost. The map is drawn for its size alone.
    }
  }

  destroy() {
    this.resizer.disconnect();
    this.counter.disconnect();
    this.density.removeEventListener("change", this.onDensity);
    this.forgetZoom();
    clearTimeout(this.choice);
    clearTimeout(this.retry);
    this.cache.clear();
  }

  /** Where an event is, in the canvas's own pixels. */
  at(event) {
    const rect = this.canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  /** The size of the canvas on the page, which need not be a whole number. */
  size() {
    const { width, height } = this.canvas.getBoundingClientRect();
    return { width: width || 640, height: height || 420 };
  }

  /** Give the canvas one pixel for each of the screen's, and return how many that is to one of the page's. */
  fitToScreen(width, height) {
    const { width: across, height: down } = canvasPixels(width, height, (window.devicePixelRatio || 1) * pageZoom(), this.exact);
    if (this.canvas.width !== across || this.canvas.height !== down) {
      this.canvas.width = across;
      this.canvas.height = down;
    }
    return { x: across / width, y: down / height };
  }

  /** A colour as this canvas and the screen it is on can show it. */
  colour(hex) {
    return this.wide ? richer(hex) : hex;
  }

  /** The font of the page, `size` times the canvas's text. */
  font(weight = "normal", size = 1) {
    return weight + " " + size * TEXT * this.unit + "px " + this.family;
  }

  /** The rectangle in view, grown by `margin` times its size on each side. */
  area(margin = 0) {
    const { width, height } = this.size();
    return viewArea(this.center, this.zoom, width, height, margin);
  }

  // -- moving ----------------------------------------------------------------

  /** Put the world pixel (x, y) of zoom `zoom` in the middle. */
  moveTo(x, y, zoom) {
    const size = TILE * 2 ** zoom;
    const middle = unproject(x, Math.max(0, Math.min(size, y)), zoom);
    const zoomed = zoom !== this.zoom;
    this.zoom = zoom;
    this.center = { lat: middle.lat, lon: normalLon(middle.lon) };
    // A drag counts in the pixels of the zoom it began at. If the wheel or a key
    // changes that while the button is held, it begins again from here.
    if (zoomed && this.drag) this.beginDrag(this.drag.moved);
    this.schedule();
    this.onMove();
  }

  /** Show `center` at a whole zoom. */
  show(center, zoom) {
    const next = Math.max(lowestZoom(this.size().width), Math.min(MAX_ZOOM, Math.round(zoom)));
    const c = project(center.lat, center.lon, next);
    this.moveTo(c.x, c.y, next);
  }

  fit(bounds) {
    const { width, height } = this.size();
    const { center, zoom } = fitArea(bounds, width, height);
    this.show(center, zoom);
  }

  panBy(dx, dy) {
    const c = project(this.center.lat, this.center.lon, this.zoom);
    this.moveTo(c.x + dx, c.y + dy, this.zoom);
  }

  zoomBy(delta) {
    const { width, height } = this.size();
    this.zoomAt(delta, width / 2, height / 2);
  }

  /** Zoom by whole steps, keeping the place under (x, y) where it is. */
  zoomAt(delta, x, y) {
    this.zoomTo(Math.round(this.zoom) + delta, x, y, x, y);
  }

  /** Zoom to `zoom` and bring the place now under `from` to `to`. */
  zoomTo(zoom, fromX, fromY, toX, toY) {
    const { width, height } = this.size();
    const next = Math.max(lowestZoom(width), Math.min(MAX_ZOOM, zoom));
    const c = project(this.center.lat, this.center.lon, this.zoom);
    const scale = 2 ** (next - this.zoom);
    const x = (c.x - width / 2 + fromX) * scale - toX + width / 2;
    const y = (c.y - height / 2 + fromY) * scale - toY + height / 2;
    this.moveTo(x, y, next);
  }

  // -- gestures --------------------------------------------------------------

  beginDrag(moved) {
    const [start] = this.pointers.values();
    this.drag = { start, moved, center: project(this.center.lat, this.center.lon, this.zoom) };
  }

  moveDrag() {
    const [now] = this.pointers.values();
    const dx = now.x - this.drag.start.x;
    const dy = now.y - this.drag.start.y;
    if (Math.hypot(dx, dy) > TAP_SLOP) this.drag.moved = true;
    if (this.drag.moved) this.moveTo(this.drag.center.x - dx, this.drag.center.y - dy, this.zoom);
  }

  fingers() {
    const [a, b] = this.pointers.values();
    // Two fingers that meet have no distance to compare with.
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, apart: Math.max(20, Math.hypot(a.x - b.x, a.y - b.y)) };
  }

  beginPinch() {
    this.drag = null;
    this.pinch = this.fingers();
  }

  movePinch() {
    const now = this.fingers();
    this.zoomTo(this.zoom + Math.log2(now.apart / this.pinch.apart), this.pinch.x, this.pinch.y, now.x, now.y);
    this.pinch = now;
  }

  /** Tiles and counts exist for whole zooms, so a pinch ends on the nearest. */
  endPinch() {
    const { x, y } = this.pinch;
    this.pinch = null;
    this.zoomTo(Math.round(this.zoom), x, y, x, y);
  }

  tap(point, now) {
    const last = this.lastTap;
    if (last && now - last.now < DOUBLE_TAP_MS && Math.hypot(point.x - last.x, point.y - last.y) < DOUBLE_TAP_PX) {
      this.lastTap = null;
      this.zoomAt(1, point.x, point.y);
      return;
    }
    this.lastTap = { ...point, now };
    const best = markerAt(this.markers, point, 6 * this.unit, this.mode !== "heatmap");
    if (!best) return;
    // Not at once: the first half of a double tap must not open what is under
    // it, which would scroll the map away from the second half.
    this.choice = setTimeout(() => {
      if (this.canvas.isConnected) this.choose(best);
    }, DOUBLE_TAP_MS);
  }

  /** Zoom into a count; hand anything else to the page. */
  choose(marker) {
    if (marker.items === null) {
      this.show(marker.place, Math.min(MAX_ZOOM, Math.round(this.zoom) + 2));
    } else {
      this.onSelect(marker);
    }
  }

  // -- what is drawn ---------------------------------------------------------

  /** Single observations or counts by area; the other is emptied. */
  setAnswer({ items = [], cells = [] }) {
    this.observations = items;
    this.cells = cells;
    this.schedule();
  }

  /** Lines, newest first: `{segments: [[[lat, lon], …], …], colour, letter}`. */
  setDrives(drives) {
    this.drives = drives;
    this.schedule();
  }

  /** Where senders are now: `{lat, lon, colour, letter}`. */
  setSenders(senders) {
    this.senders = senders;
    this.schedule();
  }

  /** Ring the place the page shows details of; null for none. */
  setChosen(place) {
    this.chosen = place;
    this.schedule();
  }

  setMode(mode) {
    this.mode = mode === "heatmap" ? "heatmap" : "markers";
    this.schedule();
  }

  schedule() {
    // The view was left: stop observing a canvas nobody can see.
    if (!this.canvas.isConnected) {
      this.destroy();
      return;
    }
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (this.canvas.isConnected) this.draw();
    });
  }

  tile(z, x, y, dense) {
    const key = z + "/" + x + "/" + y + (dense ? "@2x" : "");
    let entry = this.cache.get(key);
    if (entry && !(entry.failed && performance.now() - entry.failed > TILE_RETRY_MS)) {
      // Most recently used last, so the oldest is evicted first.
      this.cache.delete(key);
      this.cache.set(key, entry);
      return entry;
    }
    const image = new Image();
    entry = { image, ready: false, failed: 0 };
    image.decoding = "async";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("load", () => {
      entry.ready = true;
      this.schedule();
    });
    image.addEventListener("error", () => {
      entry.failed = performance.now();
      this.schedule();
    });
    image.src = tileUrl(this.tiles.url, z, x, y, dense);
    this.cache.delete(key);
    this.cache.set(key, entry);
    while (this.cache.size > TILE_CACHE) this.cache.delete(this.cache.keys().next().value);
    return entry;
  }

  draw() {
    const canvas = this.canvas;
    const ctx = this.ctx;
    const { width, height } = this.size();
    const scale = this.fitToScreen(width, height);
    ctx.setTransform(scale.x, 0, 0, scale.y, 0, 0);
    ctx.imageSmoothingQuality = "high";
    const style = getComputedStyle(canvas);
    this.unit = parseFloat(style.fontSize) / TEXT || 1;
    this.family = style.fontFamily || "sans-serif";
    this.wide = isWide(ctx);
    const ink = style.color;
    ctx.fillStyle = style.backgroundColor;
    ctx.fillRect(0, 0, width, height);

    const z = this.zoom;
    const c = project(this.center.lat, this.center.lon, z);
    const world = TILE * 2 ** z;
    const frame = { ox: c.x - width / 2, oy: c.y - height / 2, width, height, z, scale };
    // A place is drawn at whichever of its copies round the world is nearest
    // to the middle, so a view across the 180th meridian is whole. The next
    // place of a line is drawn at the copy nearest to the one before.
    frame.place = (lat, lon, near = width / 2) => {
      const w = project(lat, lon, z);
      return { x: w.x - frame.ox + world * Math.round((near + frame.ox - w.x) / world), y: w.y - frame.oy, world: w };
    };
    // Tiles for one world, also where the map is wider: the markers are there
    // once. The grid goes on, as nothing in it says that a place is there.
    ctx.save();
    ctx.beginPath();
    ctx.rect((width - world) / 2, 0, world, height);
    ctx.clip();
    const tiles = Boolean(this.tiles) && this.drawTiles(frame);
    ctx.restore();
    if (!tiles) this.drawGrid(frame, ink);
    // As far outside as anything drawn there still reaches in.
    const reach = this.unit * (this.mode === "heatmap" ? 40 : 20) + 2;
    const inSight = (p) => p.x >= -reach && p.x <= width + reach && p.y >= -reach && p.y <= height + reach;
    const markers = this.gather(frame, this.unit * (this.mode === "heatmap" ? HEAT_CELL : GROUP_CELL), inSight);
    const numbered = markers.filter((m) => m.count > 1);
    if (this.mode === "heatmap") this.drawHeat(markers);
    else this.drawDiscs(numbered);
    // Markers lie along the roads that were driven and would hide the lines, so
    // a line goes over the large ones, and only their numbers over the line.
    const shown = this.drawDrives(frame);
    const covered = this.covered(frame);
    const letters = this.placeLetters(shown, covered, frame);
    if (this.mode !== "heatmap") {
      this.drawDiscs(markers.filter((m) => m.count === 1));
      this.drawNumbers(numbered, letters, covered, width);
    }
    this.drawLetters(letters);
    this.drawLetters(this.senders.map((one) => ({ ...frame.place(one.lat, one.lon), drive: one })), 1.3);
    if (this.chosen) this.drawChosen(frame.place(this.chosen.lat, this.chosen.lon));
    this.drawScale(frame, ink);
    this.onDraw(
      markers.filter((m) => m.x >= 0 && m.x <= width && m.y >= 0 && m.y <= height),
      shown.map(({ drive }) => drive),
    );
  }

  /**
   * Counts as they came, or fewer of them where the text is large; single
   * observations grouped by a grid of `size` pixels. The grids lie on the world
   * and not on the screen, so that the groups stay as they are while the map is
   * moved. Counts are put together at a whole zoom for the same reason: during a
   * pinch they would be other ones in every frame.
   */
  gather(frame, size, near) {
    this.markers = [];
    const crowded = this.unit > 1.2 && this.mode !== "heatmap";
    const cells = crowded ? mergeCounts(this.cells, COUNT_CELL * this.unit, Math.round(frame.z)) : this.cells;
    for (const cell of cells) {
      const p = frame.place(cell.latitude, cell.longitude);
      if (!near(p)) continue;
      const marker = markerOf(p.x, p.y, null, cell.radio_types, cell.count, this.unit);
      marker.place = { lat: cell.latitude, lon: cell.longitude };
      this.markers.push(marker);
    }
    const groups = new Map();
    for (const item of this.observations) {
      const p = frame.place(item.latitude, item.longitude);
      if (!near(p)) continue;
      const key = Math.floor(p.world.x / size) + ":" + Math.floor(p.world.y / size);
      let group = groups.get(key);
      if (!group) groups.set(key, (group = { x: 0, y: 0, items: [], types: {} }));
      group.x += p.x;
      group.y += p.y;
      group.items.push(item);
      group.types[item.radio_type] = (group.types[item.radio_type] || 0) + 1;
    }
    for (const { x, y, items, types } of groups.values()) {
      this.markers.push(markerOf(x / items.length, y / items.length, items, types, items.length, this.unit));
    }
    return this.markers;
  }

  /** Draw the tiles of the view; whether any was there to draw. */
  drawTiles({ ox, oy, width, height, z, scale }) {
    // During a pinch the zoom is between two levels: scale the nearer one.
    const level = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(z)));
    const span = TILE * 2 ** (z - level);
    const count = 2 ** level;
    const x0 = Math.floor(ox / span);
    const x1 = Math.floor((ox + width) / span);
    const y0 = Math.max(0, Math.floor(oy / span));
    const y1 = Math.min(count - 1, Math.floor((oy + height) / span));
    let drawn = 0;
    let failed = 0;
    let asked = 0;
    for (let tx = x0; tx <= x1; tx++) {
      for (let ty = y0; ty <= y1; ty++) {
        if (asked >= MAX_TILES_PER_VIEW) break;
        asked++;
        const entry = this.tile(level, ((tx % count) + count) % count, ty, window.devicePixelRatio > 1);
        if (entry.ready) {
          // From pixel to pixel: anywhere else each tile is blurred, with a seam to the next.
          const left = crisp(tx * span - ox, scale.x);
          const top = crisp(ty * span - oy, scale.y);
          const right = crisp((tx + 1) * span - ox, scale.x);
          const bottom = crisp((ty + 1) * span - oy, scale.y);
          this.ctx.drawImage(entry.image, left, top, right - left, bottom - top);
          drawn++;
        } else if (entry.failed) {
          failed++;
        }
      }
    }
    // Nothing else draws a map at rest, so a short outage would last until it
    // is moved.
    if (failed && !this.retry) {
      this.retry = setTimeout(() => {
        this.retry = 0;
        this.schedule();
      }, TILE_RETRY_MS + 100);
    }
    if (drawn) this.onTiles(true);
    else if (failed && failed === asked) this.onTiles(false);
    return drawn > 0;
  }

  drawGrid({ ox, oy, width, height, z, scale }, ink) {
    const { ctx, unit } = this;
    // A hairline: one of the page's pixels, in whole pixels of the screen.
    const thin = Math.max(1, Math.round(scale.x));
    const step = gridStep(z);
    const topLeft = unproject(ox, oy, z);
    const bottomRight = unproject(ox + width, oy + height, z);
    ctx.save();
    ctx.strokeStyle = ink;
    ctx.globalAlpha = 0.15;
    ctx.lineWidth = thin / scale.x;
    ctx.fillStyle = ink;
    ctx.font = this.font();
    const labels = [];
    // Large text does not fit between two lines: then only every second, third…
    // is named, counted on the world, so that a name stays with its line.
    const widest = ctx.measureText("-" + formatDegrees(180, step)).width + 8 * unit;
    const every = Math.ceil(widest / ((step / 360) * TILE * 2 ** z));
    for (let lon = Math.ceil(topLeft.lon / step) * step; lon <= bottomRight.lon; lon += step) {
      const x = crisp(project(0, lon, z).x - ox, scale.x, thin);
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.stroke();
      if (Math.round(lon / step) % every === 0) labels.push([formatDegrees(normalLon(lon), step), x + 3, 12 * unit]);
    }
    for (let lat = Math.ceil(bottomRight.lat / step) * step; lat <= topLeft.lat; lat += step) {
      const y = crisp(project(lat, 0, z).y - oy, scale.y, thin);
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
      // Clear of the scale bar in one corner and the first longitude in the other.
      if (y > 28 * unit && y < height - 40 * unit) labels.push([formatDegrees(lat, step), 4, y - 3]);
    }
    ctx.globalAlpha = 0.7;
    for (const [text, x, y] of labels) ctx.fillText(text, x, y);
    ctx.restore();
  }

  /** Draw the lines. Gives back the drives of which a part is on the canvas. */
  drawDrives(frame) {
    const ctx = this.ctx;
    const { width, height } = frame;
    ctx.save();
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    const shown = [];
    // Oldest first, so that the newest drive is on top where they share a road.
    for (const drive of [...this.drives].reverse()) {
      const lines = drive.segments.map((segment) => {
        let last;
        return segment.map(([lat, lon]) => (last = frame.place(lat, lon, last && last.x)));
      });
      if (!lines.some((line) => line.some((p, i) => i > 0 && crosses(line[i - 1], p, width, height)))) continue;
      shown.unshift({ drive, lines });
      ctx.beginPath();
      for (const line of lines) line.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
      ctx.lineWidth = 6 * this.unit;
      ctx.strokeStyle = "rgba(255, 255, 255, 0.8)";
      ctx.stroke();
      ctx.lineWidth = 3 * this.unit;
      ctx.strokeStyle = this.colour(drive.colour);
      ctx.stroke();
    }
    ctx.restore();
    return shown;
  }

  /** Where the letter of each drive goes: on its line, about half way, clear of the others. */
  placeLetters(shown, covered, { width, height }) {
    const letters = [];
    const half = 10 * this.unit;
    const edge = 12 * this.unit;
    const clear = (p) =>
      letters.every((other) => Math.hypot(other.x - p.x, other.y - p.y) > 22 * this.unit) &&
      covered.every((other) => !overlap({ x: p.x, y: p.y, halfWidth: half, halfHeight: half }, other));
    for (const { drive, lines } of shown) {
      // One that is still under way has its letter where the sender is.
      if (!drive.letter) continue;
      const places = lines.flat().filter((p) => p.x > edge && p.x < width - edge && p.y > edge && p.y < height - edge);
      // From far away a drive is a dot. A letter there would only hide the count under it.
      const spread = (values) => Math.max(...values) - Math.min(...values);
      if (Math.max(spread(places.map((p) => p.x)), spread(places.map((p) => p.y))) < LETTER_FROM_PX * this.unit) continue;
      const tries = [0.5, 0.25, 0.75, 0.4, 0.6, 0.1, 0.9].map((part) => places[Math.floor(part * places.length)]);
      const at = tries.find((place) => place && clear(place));
      if (at) letters.push({ x: at.x, y: at.y, drive });
    }
    return letters;
  }

  drawLetters(letters, size = 1) {
    const ctx = this.ctx;
    ctx.save();
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = this.font("bold");
    ctx.lineWidth = 2 * this.unit;
    for (const { x, y, drive } of letters) {
      ctx.beginPath();
      ctx.arc(x, y, 9 * size * this.unit, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.strokeStyle = this.colour(drive.colour);
      ctx.stroke();
      ctx.fillStyle = this.colour(drive.colour);
      ctx.fillText(drive.letter, x, y + 0.5);
    }
    ctx.restore();
  }

  drawDiscs(markers) {
    const ctx = this.ctx;
    ctx.save();
    ctx.lineWidth = 2 * this.unit;
    ctx.strokeStyle = "#ffffff";
    // The largest last, on top: its number is the one worth reading.
    for (const marker of [...markers].sort((a, b) => a.count - b.count)) {
      ctx.beginPath();
      ctx.arc(marker.x, marker.y, marker.r, 0, Math.PI * 2);
      ctx.fillStyle = this.colour(colourFor(commonest(marker.radioTypes)));
      ctx.fill();
      ctx.stroke();
    }
    ctx.restore();
  }

  /** What lies over the map: its buttons, the credit, and the scale. */
  covered(frame) {
    const at = this.canvas.getBoundingClientRect();
    const boxes = [...this.canvas.parentElement.children]
      .filter((el) => el !== this.canvas)
      .map((el) => el.getBoundingClientRect());
    const scale = this.scale(frame);
    return [
      ...boxes.map((box) => ({ x: box.left - at.left + box.width / 2, y: box.top - at.top + box.height / 2, halfWidth: box.width / 2, halfHeight: box.height / 2 })),
      { x: scale.x + scale.width / 2, y: scale.y + scale.height / 2, halfWidth: scale.width / 2, halfHeight: scale.height / 2 },
    ];
  }

  /** The numbers of the large markers, whole or not at all: "359" without its first digit is another number. */
  drawNumbers(markers, letters, covered, width) {
    const ctx = this.ctx;
    ctx.save();
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = this.font("bold", 0.95);
    ctx.lineJoin = "round";
    ctx.lineWidth = 4 * this.unit;
    const half = 10 * this.unit;
    const taken = [...letters.map(({ x, y }) => ({ x, y, halfWidth: half, halfHeight: half })), ...covered];
    const drawn = [];
    for (const marker of [...markers].sort((a, b) => b.count - a.count)) {
      const text = shortCount(marker.count);
      const own = { x: marker.x, y: marker.y, halfWidth: ctx.measureText(text).width / 2 + 1, halfHeight: 6 * this.unit };
      // Under a larger disc, which has a number of its own to say.
      const under = drawn.some((m) => Math.hypot(m.x - marker.x, m.y - marker.y) < m.r);
      drawn.push(marker);
      const cutOff = own.x < own.halfWidth || own.x > width - own.halfWidth;
      if (under || cutOff || taken.some((other) => overlap(own, other))) continue;
      taken.push(own);
      // An edge in the colour of the disc keeps a line from crossing the number.
      ctx.strokeStyle = this.colour(colourFor(commonest(marker.radioTypes)));
      ctx.strokeText(text, marker.x, marker.y);
      ctx.fillStyle = "#ffffff";
      ctx.fillText(text, marker.x, marker.y);
    }
    ctx.restore();
  }

  drawHeat(markers) {
    const ctx = this.ctx;
    let max = 1;
    for (const marker of markers) max = Math.max(max, marker.count);
    ctx.save();
    ctx.globalCompositeOperation = "multiply";
    for (const marker of markers) {
      const weight = Math.log1p(marker.count) / Math.log1p(max);
      const r = this.unit * (14 + weight * (marker.items === null ? 26 : 16));
      const gradient = ctx.createRadialGradient(marker.x, marker.y, 0, marker.x, marker.y, r);
      gradient.addColorStop(0, "rgba(220, 38, 38, " + (0.25 + weight * 0.6).toFixed(3) + ")");
      gradient.addColorStop(1, "rgba(250, 204, 21, 0)");
      ctx.fillStyle = gradient;
      ctx.beginPath();
      ctx.arc(marker.x, marker.y, r, 0, Math.PI * 2);
      ctx.fill();
      marker.r = Math.min(r, 14 * this.unit);
    }
    ctx.restore();
  }

  drawChosen({ x, y }) {
    const ctx = this.ctx;
    ctx.save();
    for (const [width, colour] of [[6, "#ffffff"], [3, "#111827"]]) {
      ctx.beginPath();
      ctx.arc(x, y, 15 * this.unit, 0, Math.PI * 2);
      ctx.lineWidth = width * this.unit;
      ctx.strokeStyle = colour;
      ctx.stroke();
    }
    ctx.restore();
  }

  /** The scale bar: its text, its length, and the plate it is drawn on. */
  scale({ height, z }) {
    const metresPerPixel = (156543.03392 * Math.cos((this.center.lat * Math.PI) / 180)) / 2 ** z;
    const { unit } = this;
    const metres = roundDown(metresPerPixel * 120 * unit);
    const bar = metres / metresPerPixel;
    const text = metres >= 1000 ? metres / 1000 + " km" : metres + " m";
    return { text, bar, x: 6, y: height - 16 - 28 * unit, width: Math.max(bar, 60 * unit) + 12, height: 28 * unit };
  }

  drawScale(frame, ink) {
    const { text, bar, x: left, y: top, width, height } = this.scale(frame);
    const { ctx, unit } = this;
    const thick = Math.max(1, Math.round(2 * unit * frame.scale.x));
    const x = crisp(left + 6, frame.scale.x, thick);
    const y = crisp(top + 22 * unit, frame.scale.y, thick);
    ctx.save();
    // It lies over the tiles, and over markers and lines in that corner.
    ctx.fillStyle = "rgba(255, 255, 255, 0.85)";
    ctx.fillRect(left, top, width, height);
    ctx.strokeStyle = ink;
    ctx.fillStyle = ink;
    ctx.lineWidth = thick / frame.scale.x;
    ctx.beginPath();
    ctx.moveTo(x, y - 5 * unit);
    ctx.lineTo(x, y);
    ctx.lineTo(x + bar, y);
    ctx.lineTo(x + bar, y - 5 * unit);
    ctx.stroke();
    ctx.font = this.font();
    ctx.fillText(text, x + 4, y - 8 * unit);
    ctx.restore();
  }
}
