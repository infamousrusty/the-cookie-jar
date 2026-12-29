// SDR console: a canvas with exactly one pixel for each of the screen's, whatever its
// density, as the app's map has it (ADR-0033). What is drawn takes its colours and
// its text from the style sheet: custom properties of the canvas.

"use strict";

const COLOURS = ["ground", "ink", "faint", "line", "fill", "hold", "noise", "tuned", "band", "mark", "saved", "one", "other", "squelch"];
/** The style sheet can change at any time: another screen, more contrast, larger text. */
const LOOK_AGAIN_MS = 1000;

export class Surface {
  /** `onChange` is called whenever everything has to be drawn again. */
  constructor(canvas, onChange) {
    this.canvas = canvas;
    this.context = canvas.getContext("2d");
    this.looked = -Infinity;
    this.exact = null;
    this.observer = new ResizeObserver(([entry]) => {
      const [box] = entry.devicePixelContentBoxSize || [];
      this.exact = box ? { width: box.inlineSize, height: box.blockSize } : null;
      this.looked = -Infinity;
      onChange();
    });
    try {
      this.observer.observe(canvas, { box: "device-pixel-content-box" });
    } catch {
      // Safari does not know this box. Then it is worked out, and can be one pixel off.
      this.observer.observe(canvas);
    }
  }

  destroy() {
    this.observer.disconnect();
  }

  /** Get the canvas ready to be drawn on. Lengths are then in pixels of the page. */
  begin() {
    const { canvas, context } = this;
    const now = performance.now();
    if (now - this.looked > LOOK_AGAIN_MS) this.look(now);
    const { width, height, scale } = this.size;
    context.setTransform(scale, 0, 0, scale, 0, 0);
    context.font = this.font;
    context.textBaseline = "middle";
    return { context, canvas, width, height, scale, unit: this.unit, colours: this.colours };
  }

  look(now) {
    this.looked = now;
    const { canvas } = this;
    const ratio = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || 1;
    const height = canvas.clientHeight || 1;
    const right = this.exact && Math.abs(this.exact.width - width * ratio) < 1.5 + ratio;
    const across = Math.max(1, right ? this.exact.width : Math.round(width * ratio));
    const down = Math.max(1, right ? this.exact.height : Math.round(height * ratio));
    // Setting either of them clears the canvas, also to what it was.
    if (canvas.width !== across) canvas.width = across;
    if (canvas.height !== down) canvas.height = down;
    this.size = { width, height, scale: across / width };
    const style = getComputedStyle(canvas);
    this.unit = (parseFloat(style.fontSize) || 12) / 12;
    this.font = style.fontSize + " " + style.fontFamily;
    this.colours = Object.fromEntries(COLOURS.map((name) => [name, style.getPropertyValue("--" + name).trim()]));
  }
}

/** Where a thin line lies on whole pixels of the screen. */
export function crisp(value, scale) {
  return (Math.floor(value * scale) + 0.5) / scale;
}

/** Text with a ground of its own, so that it can be read on anything. */
export function label(paper, text, x, y, { align = "left", ink = paper.colours.ink } = {}) {
  const { context, unit, width } = paper;
  const wide = context.measureText(text).width + 8 * unit;
  const left = align === "centre" ? x - wide / 2 : align === "right" ? x - wide : x;
  const at = Math.max(0, Math.min(width - wide, left));
  context.globalAlpha = 0.85;
  context.fillStyle = paper.colours.ground;
  context.fillRect(at, y - 8 * unit, wide, 16 * unit);
  context.globalAlpha = 1;
  context.fillStyle = ink;
  context.textAlign = "left";
  context.fillText(text, at + 4 * unit, y);
  return { left: at, right: at + wide };
}
