// Unified admin UI — the observation map.
//
// A small Web Mercator map drawn on one <canvas>: no third-party library, no
// HTML-string sinks, nothing positioned with inline styles. Points are drawn
// as markers (grouped into clusters by screen cell) or as a heatmap; a session
// can be drawn as a track.
//
// Tiles are fetched only when the operator configured a tile server (the
// server passes its template, and the page's Content-Security-Policy admits
// that origin alone). Without one the points sit on a plain latitude /
// longitude grid and the browser fetches nothing: a tile request would tell
// the tile server where the operator has been. Tile URLs are built by putting
// whole numbers in place of {z}, {x} and {y}; nothing else from anywhere is
// put in them.

"use strict";

const TILE = 256;
const MIN_ZOOM = 2;
const MAX_ZOOM = 19;
const MAX_LAT = 85.05112878;
// At most this many tiles are requested for one view, and kept in memory.
const MAX_TILES_PER_VIEW = 64;
const TILE_CACHE = 256;
// Points closer than this many screen pixels are one cluster.
const CLUSTER_CELL = 28;
const HEAT_CELL = 10;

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

/** A tile URL: whole numbers in place of the three placeholders, nothing else. */
export function tileUrl(template, z, x, y) {
  return template.replace("{z}", String(z)).replace("{x}", String(x)).replace("{y}", String(y));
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

export class PointMap {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {{tiles: ({url: string}|null), onSelect: function, onView: function}} options
   */
  constructor(canvas, options) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tiles = options.tiles || null;
    this.onSelect = options.onSelect || (() => {});
    this.onView = options.onView || (() => {});
    this.points = [];
    this.track = false;
    this.mode = "markers";
    this.zoom = MIN_ZOOM;
    this.center = { lat: 0, lon: 0 };
    this.hits = [];
    this.cache = new Map();
    this.frame = 0;
    this.drag = null;
    this.bind();
  }

  bind() {
    const canvas = this.canvas;
    canvas.addEventListener("pointerdown", (event) => {
      canvas.setPointerCapture(event.pointerId);
      this.drag = { x: event.clientX, y: event.clientY, moved: false, center: this.worldCenter() };
    });
    canvas.addEventListener("pointermove", (event) => {
      if (!this.drag) return;
      const dx = event.clientX - this.drag.x;
      const dy = event.clientY - this.drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 4) this.drag.moved = true;
      if (this.drag.moved) {
        this.center = unproject(this.drag.center.x - dx, this.drag.center.y - dy, this.zoom);
        this.schedule();
      }
    });
    const end = (event) => {
      if (!this.drag) return;
      const wasClick = !this.drag.moved;
      this.drag = null;
      if (wasClick && event.type === "pointerup") this.select(event);
    };
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);
    canvas.addEventListener(
      "wheel",
      (event) => {
        event.preventDefault();
        const rect = canvas.getBoundingClientRect();
        this.zoomAt(event.deltaY < 0 ? 1 : -1, event.clientX - rect.left, event.clientY - rect.top);
      },
      { passive: false },
    );
    canvas.addEventListener("dblclick", (event) => {
      const rect = canvas.getBoundingClientRect();
      this.zoomAt(1, event.clientX - rect.left, event.clientY - rect.top);
    });
    canvas.addEventListener("keydown", (event) => {
      const step = 80;
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
      if (moves[event.key]) {
        const c = this.worldCenter();
        this.center = unproject(c.x + moves[event.key][0], c.y + moves[event.key][1], this.zoom);
        this.schedule();
      } else if (event.key === "+" || event.key === "=") {
        this.zoomBy(1);
      } else if (event.key === "-" || event.key === "_") {
        this.zoomBy(-1);
      } else if (event.key === "0" || event.key === "f") {
        this.fit();
      } else {
        return;
      }
      event.preventDefault();
    });
    this.resizer = new ResizeObserver(() => this.schedule());
    this.resizer.observe(canvas);
  }

  destroy() {
    this.resizer.disconnect();
    this.cache.clear();
  }

  worldCenter() {
    return project(this.center.lat, this.center.lon, this.zoom);
  }

  size() {
    return { width: this.canvas.clientWidth || 640, height: this.canvas.clientHeight || 420 };
  }

  setPoints(points, options = {}) {
    this.points = points;
    this.track = Boolean(options.track);
    this.fit();
  }

  setMode(mode) {
    this.mode = mode === "heatmap" ? "heatmap" : "markers";
    this.schedule();
  }

  setTrack(track) {
    this.track = Boolean(track);
    this.schedule();
  }

  /** Centre on the points and choose the closest zoom that shows them all. */
  fit() {
    const pts = this.points;
    if (!pts.length) {
      this.center = { lat: 20, lon: 0 };
      this.zoom = MIN_ZOOM;
      this.schedule();
      return;
    }
    let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
    for (const p of pts) {
      minLat = Math.min(minLat, p.latitude);
      maxLat = Math.max(maxLat, p.latitude);
      minLon = Math.min(minLon, p.longitude);
      maxLon = Math.max(maxLon, p.longitude);
    }
    const { width, height } = this.size();
    let zoom = MAX_ZOOM - 2;
    for (; zoom > MIN_ZOOM; zoom--) {
      const a = project(maxLat, minLon, zoom);
      const b = project(minLat, maxLon, zoom);
      if (b.x - a.x <= width - 60 && b.y - a.y <= height - 60) break;
    }
    const a = project(maxLat, minLon, zoom);
    const b = project(minLat, maxLon, zoom);
    this.zoom = zoom;
    this.center = unproject((a.x + b.x) / 2, (a.y + b.y) / 2, zoom);
    this.schedule();
  }

  zoomBy(delta) {
    const { width, height } = this.size();
    this.zoomAt(delta, width / 2, height / 2);
  }

  /** Zoom by whole steps, keeping the world point under (sx, sy) where it is. */
  zoomAt(delta, sx, sy) {
    const next = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, this.zoom + delta));
    if (next === this.zoom) return;
    const { width, height } = this.size();
    const c = this.worldCenter();
    const under = unproject(c.x - width / 2 + sx, c.y - height / 2 + sy, this.zoom);
    const after = project(under.lat, under.lon, next);
    this.zoom = next;
    this.center = unproject(after.x - sx + width / 2, after.y - sy + height / 2, next);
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
      this.draw();
    });
  }

  select(event) {
    const rect = this.canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    let best = null;
    let bestDistance = Infinity;
    for (const hit of this.hits) {
      const d = Math.hypot(hit.x - x, hit.y - y);
      if (d <= hit.r + 4 && d < bestDistance) {
        best = hit;
        bestDistance = d;
      }
    }
    if (best) this.onSelect(best.group);
  }

  tile(z, x, y) {
    const key = z + "/" + x + "/" + y;
    let entry = this.cache.get(key);
    if (entry) {
      // Most recently used last, so the oldest is evicted first.
      this.cache.delete(key);
      this.cache.set(key, entry);
      return entry;
    }
    const image = new Image();
    entry = { image, ready: false, failed: false };
    image.decoding = "async";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("load", () => {
      entry.ready = true;
      this.schedule();
    });
    image.addEventListener("error", () => {
      entry.failed = true;
    });
    image.src = tileUrl(this.tiles.url, z, x, y);
    this.cache.set(key, entry);
    while (this.cache.size > TILE_CACHE) this.cache.delete(this.cache.keys().next().value);
    return entry;
  }

  draw() {
    const canvas = this.canvas;
    const ctx = this.ctx;
    const { width, height } = this.size();
    const ratio = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const style = getComputedStyle(canvas);
    const ink = style.color;
    ctx.fillStyle = style.backgroundColor;
    ctx.fillRect(0, 0, width, height);

    const z = this.zoom;
    const c = this.worldCenter();
    const ox = c.x - width / 2;
    const oy = c.y - height / 2;
    let tilesDrawn = 0;
    if (this.tiles) tilesDrawn = this.drawTiles(ox, oy, width, height, z);
    if (!tilesDrawn) this.drawGrid(ox, oy, width, height, z, ink);

    const visible = [];
    for (const p of this.points) {
      const w = project(p.latitude, p.longitude, z);
      const x = w.x - ox;
      const y = w.y - oy;
      if (x >= -20 && x <= width + 20 && y >= -20 && y <= height + 20) visible.push({ p, x, y });
    }
    if (this.track) this.drawTrack(ox, oy, z, ink);
    this.hits = [];
    if (this.mode === "heatmap") this.drawHeat(visible);
    else this.drawMarkers(visible);
    this.drawScale(height, z, ink);
    this.onView({ zoom: z, visible: visible.length, groups: this.hits.map((hit) => hit.group) });
  }

  drawTiles(ox, oy, width, height, z) {
    const world = 2 ** z;
    const x0 = Math.floor(ox / TILE);
    const x1 = Math.floor((ox + width) / TILE);
    const y0 = Math.max(0, Math.floor(oy / TILE));
    const y1 = Math.min(world - 1, Math.floor((oy + height) / TILE));
    let drawn = 0;
    let requested = 0;
    for (let tx = x0; tx <= x1; tx++) {
      for (let ty = y0; ty <= y1; ty++) {
        if (requested++ >= MAX_TILES_PER_VIEW) return drawn;
        const wrapped = ((tx % world) + world) % world;
        const entry = this.tile(z, wrapped, ty);
        if (entry.ready && !entry.failed) {
          this.ctx.drawImage(entry.image, tx * TILE - ox, ty * TILE - oy, TILE, TILE);
          drawn++;
        }
      }
    }
    return drawn;
  }

  drawGrid(ox, oy, width, height, z, ink) {
    const ctx = this.ctx;
    const step = gridStep(z);
    const topLeft = unproject(ox, oy, z);
    const bottomRight = unproject(ox + width, oy + height, z);
    ctx.save();
    ctx.strokeStyle = ink;
    ctx.globalAlpha = 0.15;
    ctx.lineWidth = 1;
    ctx.fillStyle = ink;
    ctx.font = "11px system-ui, sans-serif";
    const labels = [];
    for (let lon = Math.ceil(topLeft.lon / step) * step; lon <= bottomRight.lon; lon += step) {
      const x = Math.round(project(0, lon, z).x - ox) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.stroke();
      labels.push([formatDegrees(lon, step), x + 3, 12]);
    }
    for (let lat = Math.ceil(bottomRight.lat / step) * step; lat <= topLeft.lat; lat += step) {
      const y = Math.round(project(lat, 0, z).y - oy) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
      // Clear of the scale bar in the bottom-left corner.
      if (y < height - 40) labels.push([formatDegrees(lat, step), 4, y - 3]);
    }
    ctx.globalAlpha = 0.55;
    for (const [text, x, y] of labels) ctx.fillText(text, x, y);
    ctx.restore();
  }

  drawTrack(ox, oy, z, ink) {
    const ordered = [...this.points]
      .filter((p) => typeof p.timestamp === "string")
      .sort((a, b) => (a.timestamp < b.timestamp ? -1 : a.timestamp > b.timestamp ? 1 : 0));
    if (ordered.length < 2) return;
    const ctx = this.ctx;
    ctx.save();
    ctx.strokeStyle = ink;
    ctx.globalAlpha = 0.6;
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.beginPath();
    ordered.forEach((p, index) => {
      const w = project(p.latitude, p.longitude, z);
      if (index === 0) ctx.moveTo(w.x - ox, w.y - oy);
      else ctx.lineTo(w.x - ox, w.y - oy);
    });
    ctx.stroke();
    ctx.restore();
  }

  drawMarkers(visible) {
    const ctx = this.ctx;
    const cells = new Map();
    for (const v of visible) {
      const key = Math.floor(v.x / CLUSTER_CELL) + ":" + Math.floor(v.y / CLUSTER_CELL);
      if (!cells.has(key)) cells.set(key, []);
      cells.get(key).push(v);
    }
    ctx.save();
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = "bold 11px system-ui, sans-serif";
    for (const members of cells.values()) {
      const x = members.reduce((sum, m) => sum + m.x, 0) / members.length;
      const y = members.reduce((sum, m) => sum + m.y, 0) / members.length;
      const group = members.map((m) => m.p);
      const r = members.length === 1 ? 6 : Math.min(18, 9 + Math.log2(members.length) * 1.6);
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = members.length === 1 ? colourFor(group[0].radio_type) : "#1f2937";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      if (members.length > 1) {
        ctx.fillStyle = "#ffffff";
        ctx.fillText(members.length > 999 ? "999+" : String(members.length), x, y);
      }
      this.hits.push({ x, y, r, group });
    }
    ctx.restore();
  }

  drawHeat(visible) {
    const ctx = this.ctx;
    const cells = new Map();
    for (const v of visible) {
      const key = Math.floor(v.x / HEAT_CELL) + ":" + Math.floor(v.y / HEAT_CELL);
      const cell = cells.get(key) || { x: 0, y: 0, n: 0, group: [] };
      cell.x += v.x;
      cell.y += v.y;
      cell.n += 1;
      cell.group.push(v.p);
      cells.set(key, cell);
    }
    let max = 1;
    for (const cell of cells.values()) max = Math.max(max, cell.n);
    ctx.save();
    ctx.globalCompositeOperation = "multiply";
    for (const cell of cells.values()) {
      const x = cell.x / cell.n;
      const y = cell.y / cell.n;
      const weight = Math.log1p(cell.n) / Math.log1p(max);
      const r = 14 + weight * 16;
      const gradient = ctx.createRadialGradient(x, y, 0, x, y, r);
      gradient.addColorStop(0, "rgba(220, 38, 38, " + (0.25 + weight * 0.6).toFixed(3) + ")");
      gradient.addColorStop(1, "rgba(250, 204, 21, 0)");
      ctx.fillStyle = gradient;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fill();
      this.hits.push({ x, y, r: Math.min(r, 14), group: cell.group });
    }
    ctx.restore();
  }

  drawScale(height, z, ink) {
    const metresPerPixel = (156543.03392 * Math.cos((this.center.lat * Math.PI) / 180)) / 2 ** z;
    const metres = roundDown(metresPerPixel * 120);
    const pixels = metres / metresPerPixel;
    const text = metres >= 1000 ? metres / 1000 + " km" : metres + " m";
    const ctx = this.ctx;
    const x = 12;
    const y = height - 22;
    ctx.save();
    ctx.strokeStyle = ink;
    ctx.fillStyle = ink;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(x, y - 5);
    ctx.lineTo(x, y);
    ctx.lineTo(x + pixels, y);
    ctx.lineTo(x + pixels, y - 5);
    ctx.stroke();
    ctx.font = "11px system-ui, sans-serif";
    ctx.fillText(text, x + 4, y - 8);
    ctx.restore();
  }
}
